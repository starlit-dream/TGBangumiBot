import requests
from requests.auth import HTTPBasicAuth
from loguru import logger

class QBittorrentService:
    """QBittorrent 服务封装"""

    def __init__(self, host: str, username: str, password: str):
        self.host = host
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
                headers={"Referer": self.host}
            )
            if response.status_code != 200:
                logger.error(f"QBittorrent 登录失败: {response.text}")
                raise Exception("QBittorrent 登录失败")
        except Exception as e:
            logger.error(f"QBittorrent 登录异常: {e}")
            raise

    def add_torrent(self, torrent_url: str, save_path: str = None):
        """添加种子到 QBittorrent"""
        try:
            data = {"urls": torrent_url}
            if save_path:
                data["savepath"] = save_path

            response = self.session.post(
                f"{self.host}/api/v2/torrents/add",
                data=data,
                headers={"Referer": self.host}
            )
            if response.status_code != 200:
                logger.error(f"添加种子失败: {response.text}")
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
                headers={"Referer": self.host}
            )
            if response.status_code != 200:
                logger.error(f"获取种子列表失败: {response.text}")
                return []
            return response.json()
        except Exception as e:
            logger.error(f"获取种子列表异常: {e}")
            return []