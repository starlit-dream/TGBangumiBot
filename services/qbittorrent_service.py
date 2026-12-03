import re as _re
import threading

import requests
from loguru import logger


class QBittorrentService:
    """QBittorrent 服务封装（支持懒登录、会话失效 403 自动重登与线程安全）。"""

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        eager_login: bool = True,
    ):
        self.host = (host or "").rstrip("/")
        self.username = username
        self.password = password
        self.session = requests.Session()
        self._lock = threading.RLock()
        self._logged_in = False
        logger.info(f"正在初始化 QBittorrent 客户端 | host={self.host} user={self.username!r}")
        if eager_login:
            try:
                self._login()
            except Exception:
                logger.warning(
                    f"QBittorrent 初始登录失败，将在后续调用时自动重试 | host={self.host}"
                )

    @property
    def is_connected(self) -> bool:
        return self._logged_in

    def close(self) -> None:
        with self._lock:
            try:
                self.session.close()
            except Exception:
                pass
            self._logged_in = False

    def _login(self) -> None:
        """登录 QBittorrent Web API。"""
        url = f"{self.host}/api/v2/auth/login"
        with self._lock:
            try:
                response = self.session.post(
                    url,
                    data={"username": self.username, "password": self.password},
                    headers={"Referer": self.host},
                    timeout=10,
                )
                if response.status_code not in (200, 204):
                    self._logged_in = False
                    logger.error(
                        f"QBittorrent 登录请求失败 | url={url} "
                        f"status={response.status_code} body={response.text[:200]!r}"
                    )
                    raise Exception(f"QBittorrent 登录失败: HTTP {response.status_code}")
                # qBittorrent 5.x 登录成功返回 204 无正文；4.x 返回 200 + "Ok."
                if response.status_code == 200 and response.text.strip() != "Ok.":
                    self._logged_in = False
                    logger.error(
                        f"QBittorrent 登录被拒绝（用户名/密码错误？）| url={url} "
                        f"response={response.text.strip()!r}"
                    )
                    raise Exception("QBittorrent 登录失败: 认证被拒绝")
                self._logged_in = True
                logger.info(f"QBittorrent 登录成功 | host={self.host}")
            except Exception:
                self._logged_in = False
                logger.exception(f"QBittorrent 登录异常 | url={url}")
                raise

    def _request(self, method: str, path: str, **kwargs) -> requests.Response | None:
        """带自动登录与 403 会话刷新重试的统一请求入口。"""
        url = f"{self.host}{path}"
        headers = dict(kwargs.pop("headers", None) or {})
        headers.setdefault("Referer", self.host)
        with self._lock:
            if not self._logged_in:
                try:
                    self._login()
                except Exception:
                    return None
            for attempt in range(2):
                resp = self.session.request(method, url, headers=headers, **kwargs)
                if resp.status_code == 403 and attempt == 0:
                    logger.warning(f"QBittorrent 会话过期（403），尝试重新登录 | path={path}")
                    self._logged_in = False
                    try:
                        self._login()
                    except Exception:
                        return None
                    continue
                return resp
        return None

    def add_torrent(self, torrent_url: str, save_path: str | None = None) -> bool:
        """添加种子到 QBittorrent。"""
        _m = _re.search(r"btih:([0-9a-fA-F]{8})", torrent_url)
        hash_prefix = _m.group(1).upper() if _m else "?"
        try:
            data: dict[str, str] = {"urls": torrent_url}
            if save_path:
                data["savepath"] = save_path
            response = self._request(
                "POST",
                "/api/v2/torrents/add",
                data=data,
                timeout=15,
            )
            if response is None:
                logger.error(f"添加种子失败：无法连接 QBittorrent | hash={hash_prefix}…")
                return False
            if response.status_code not in (200, 204):
                logger.error(
                    f"添加种子请求失败 | hash={hash_prefix}… "
                    f"status={response.status_code} body={response.text[:200]!r}"
                )
                return False
            body = response.text.strip()
            if response.status_code == 200 and body != "Ok.":
                logger.error(
                    f"QBittorrent 拒绝添加种子或返回异常正文 | hash={hash_prefix}… "
                    f"response={body[:120]!r}"
                )
                return False
            logger.info(f"种子已加入下载队列 | hash={hash_prefix}…")
            return True
        except Exception:
            logger.exception(f"添加种子异常 | hash={hash_prefix}…")
            return False

    def get_torrent_info(self, torrent_hash: str) -> dict | None:
        """获取单个种子的详细信息（含状态、保存路径）。"""
        try:
            response = self._request(
                "GET",
                "/api/v2/torrents/info",
                params={"hashes": torrent_hash.lower()},
                timeout=10,
            )
            if response is None or response.status_code != 200:
                return None
            data = response.json()
            return data[0] if isinstance(data, list) and data else None
        except Exception:
            logger.exception(f"获取种子信息异常 | hash={torrent_hash[:8]}…")
            return None

    def get_torrent_files(self, torrent_hash: str) -> list[dict]:
        """获取种子内文件列表，含每个文件的相对路径。"""
        try:
            response = self._request(
                "GET",
                "/api/v2/torrents/files",
                params={"hash": torrent_hash.lower()},
                timeout=10,
            )
            if response is None or response.status_code != 200:
                status = response.status_code if response is not None else "no_response"
                logger.error(f"获取种子文件列表失败 | hash={torrent_hash[:8]}… status={status}")
                return []
            data = response.json()
            return data if isinstance(data, list) else []
        except Exception:
            logger.exception(f"获取种子文件列表异常 | hash={torrent_hash[:8]}…")
            return []

    def delete_torrent(self, torrent_hash: str, delete_files: bool = True) -> bool:
        """从 qBittorrent 删除种子（可选同时删除本地文件）。"""
        try:
            response = self._request(
                "POST",
                "/api/v2/torrents/delete",
                data={"hashes": torrent_hash.lower(), "deleteFiles": str(delete_files).lower()},
                timeout=10,
            )
            if response is None or response.status_code not in (200, 204):
                status = response.status_code if response is not None else "no_response"
                logger.error(f"删除种子失败 | hash={torrent_hash[:8]}… status={status}")
                return False
            logger.info(f"种子已删除 | hash={torrent_hash[:8]}… delete_files={delete_files}")
            return True
        except Exception:
            logger.exception(f"删除种子异常 | hash={torrent_hash[:8]}…")
            return False

    def get_torrents(self) -> list:
        """获取当前所有种子信息。"""
        try:
            response = self._request(
                "GET",
                "/api/v2/torrents/info",
                timeout=15,
            )
            if response is None:
                logger.error("获取种子列表失败：无法连接 QBittorrent")
                return []
            if response.status_code != 200:
                logger.error(
                    f"获取种子列表失败 | status={response.status_code} body={response.text[:200]!r}"
                )
                return []
            data = response.json()
            if not isinstance(data, list):
                return []
            logger.debug(f"获取种子列表成功 | count={len(data)}")
            return data
        except Exception:
            logger.exception("获取种子列表异常")
            return []
