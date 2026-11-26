import re as _re

import requests
from loguru import logger


class QBittorrentService:
    """QBittorrent 服务封装"""

    def __init__(self, host: str, username: str, password: str):
        self.host = (host or "").rstrip("/")
        self.username = username
        self.password = password
        self.session = requests.Session()
        logger.info(f"正在连接 QBittorrent | host={self.host} user={self.username!r}")
        self._login()

    def _login(self) -> None:
        """登录 QBittorrent Web API"""
        url = f"{self.host}/api/v2/auth/login"
        try:
            response = self.session.post(
                url,
                data={"username": self.username, "password": self.password},
                headers={"Referer": self.host},
                timeout=10,
            )
            if response.status_code not in (200, 204):
                logger.error(
                    f"QBittorrent 登录请求失败 | url={url} "
                    f"status={response.status_code} body={response.text[:200]!r}"
                )
                raise Exception(f"QBittorrent 登录失败: HTTP {response.status_code}")
            # qBittorrent 5.x 登录成功返回 204 无正文；4.x 返回 200 + "Ok."
            if response.status_code == 200 and response.text.strip() != "Ok.":
                logger.error(
                    f"QBittorrent 登录被拒绝（用户名/密码错误？）| url={url} "
                    f"response={response.text.strip()!r}"
                )
                raise Exception("QBittorrent 登录失败: 认证被拒绝")
            logger.info(f"QBittorrent 登录成功 | host={self.host}")
        except Exception:
            logger.exception(f"QBittorrent 登录异常 | url={url}")
            raise

    def _ensure_login(self) -> bool:
        """检查会话是否有效，失效则尝试重新登录。"""
        try:
            resp = self.session.get(
                f"{self.host}/api/v2/app/version",
                headers={"Referer": self.host},
                timeout=5,
            )
            if resp.status_code == 200:
                return True
            logger.warning(
                f"QBittorrent 会话已失效，尝试重新登录 | status={resp.status_code}"
            )
            self._login()
            return True
        except Exception:
            logger.exception("QBittorrent 重新登录失败")
            return False

    def add_torrent(self, torrent_url: str, save_path: str | None = None) -> bool:
        """添加种子到 QBittorrent"""
        _m = _re.search(r"btih:([0-9a-fA-F]{8})", torrent_url)
        hash_prefix = _m.group(1).upper() if _m else "?"

        if not self._ensure_login():
            logger.error(f"添加种子失败：无法连接 QBittorrent | hash={hash_prefix}…")
            return False
        try:
            data: dict[str, str] = {"urls": torrent_url}
            if save_path:
                data["savepath"] = save_path
            response = self.session.post(
                f"{self.host}/api/v2/torrents/add",
                data=data,
                headers={"Referer": self.host},
                timeout=15,
            )
            if response.status_code != 200:
                logger.error(
                    f"添加种子请求失败 | hash={hash_prefix}… "
                    f"status={response.status_code} body={response.text[:200]!r}"
                )
                return False
            if response.text.strip() == "Fails.":
                logger.error(
                    f"QBittorrent 拒绝添加种子 | hash={hash_prefix}… "
                    f"response={response.text.strip()!r}"
                )
                return False
            logger.info(f"种子已加入下载队列 | hash={hash_prefix}…")
            return True
        except Exception:
            logger.exception(f"添加种子异常 | hash={hash_prefix}…")
            return False

    def get_torrent_info(self, torrent_hash: str) -> dict | None:
        """获取单个种子的详细信息（含状态、保存路径）。"""
        if not self._ensure_login():
            return None
        try:
            response = self.session.get(
                f"{self.host}/api/v2/torrents/info",
                params={"hashes": torrent_hash.lower()},
                headers={"Referer": self.host},
                timeout=10,
            )
            if response.status_code != 200:
                return None
            data = response.json()
            return data[0] if data else None
        except Exception:
            logger.exception(f"获取种子信息异常 | hash={torrent_hash[:8]}…")
            return None

    def get_torrent_files(self, torrent_hash: str) -> list[dict]:
        """获取种子内文件列表，含每个文件的相对路径。"""
        if not self._ensure_login():
            return []
        try:
            response = self.session.get(
                f"{self.host}/api/v2/torrents/files",
                params={"hash": torrent_hash.lower()},
                headers={"Referer": self.host},
                timeout=10,
            )
            if response.status_code != 200:
                logger.error(f"获取种子文件列表失败 | hash={torrent_hash[:8]}… status={response.status_code}")
                return []
            return response.json()
        except Exception:
            logger.exception(f"获取种子文件列表异常 | hash={torrent_hash[:8]}…")
            return []

    def delete_torrent(self, torrent_hash: str, delete_files: bool = True) -> bool:
        """从 qBittorrent 删除种子（可选同时删除本地文件）。"""
        if not self._ensure_login():
            return False
        try:
            response = self.session.post(
                f"{self.host}/api/v2/torrents/delete",
                data={"hashes": torrent_hash.lower(), "deleteFiles": str(delete_files).lower()},
                headers={"Referer": self.host},
                timeout=10,
            )
            if response.status_code != 200:
                logger.error(f"删除种子失败 | hash={torrent_hash[:8]}… status={response.status_code}")
                return False
            logger.info(f"种子已删除 | hash={torrent_hash[:8]}… delete_files={delete_files}")
            return True
        except Exception:
            logger.exception(f"删除种子异常 | hash={torrent_hash[:8]}…")
            return False

    def get_torrents(self) -> list:
        """获取当前所有种子信息"""
        if not self._ensure_login():
            logger.error("获取种子列表失败：无法连接 QBittorrent")
            return []
        try:
            response = self.session.get(
                f"{self.host}/api/v2/torrents/info",
                headers={"Referer": self.host},
                timeout=15,
            )
            if response.status_code != 200:
                logger.error(
                    f"获取种子列表失败 | status={response.status_code} body={response.text[:200]!r}"
                )
                return []
            data = response.json()
            logger.debug(f"获取种子列表成功 | count={len(data)}")
            return data
        except Exception:
            logger.exception("获取种子列表异常")
            return []
