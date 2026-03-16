import requests
from loguru import logger

class QBittorrentService:
    """QBittorrent 服务封装"""

    def __init__(self, host: str, username: str, password: str):
        self.host = (host or "").rstrip("/")
        self.username = username
        self.password = password
        self.session = requests.Session()
        self._login()

    def _login(self):
        """登录 QBittorrent Web API"""
        try:
            response = self.session.post(
                f"{self.host}/api/v2/auth/login",
                data={"username": self.username, "password": self.password},
                headers={"Referer": self.host},
                timeout=10,
            )
            # qBittorrent 在认证失败时也可能返回 200，但 body 为 "Fails."
            if response.status_code != 200 or response.text.strip() != "Ok.":
                logger.error(f"QBittorrent 登录失败: {response.status_code} {response.text!r}")
                raise Exception("QBittorrent 登录失败")
        except Exception as e:
            logger.error(f"QBittorrent 登录异常: {e}")
            raise

    def add_torrent(self, torrent_url: str, save_path: str | None = None):
        """添加种子到 QBittorrent"""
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
            if response.status_code != 200 or response.text.strip() == "Fails.":
                logger.error(f"添加种子失败: {response.status_code} {response.text!r}")
                return False
            return True
        except Exception as e:
            logger.error(f"添加种子异常: {e}")
            return False

    def get_torrents(self):
        """获取当前所有种子信息"""
        try:
            response = self.session.get(
                f"{self.host}/api/v2/torrents/info",
                headers={"Referer": self.host},
                timeout=15,
            )
            if response.status_code != 200:
                logger.error(f"获取种子列表失败: {response.text}")
                return []
            return response.json()
        except Exception as e:
            logger.error(f"获取种子列表异常: {e}")
            return []
