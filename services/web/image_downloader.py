import os
import re
import shutil
from urllib.parse import urlparse

import requests
from loguru import logger


class ImageDownloader:
    @staticmethod
    def download_image(image_url, temp_dir):
        """
        下载图片到本地临时目录

        :param image_url: 图片URL
        :param temp_dir: 临时目录路径
        :return: 本地图片路径，如果下载失败则返回空字符串
        """
        if not image_url:
            return ""
        try:
            with requests.get(image_url, timeout=10) as response:
                response.raise_for_status()
                path_part = urlparse(image_url).path
                file_name = os.path.basename(path_part)
                file_name = re.sub(r'[<>:"/\\|?*]+', "_", file_name).strip(" .")
                if not file_name:
                    file_name = "cover.jpg"
                os.makedirs(temp_dir, exist_ok=True)
                file_path = os.path.join(temp_dir, file_name)
                with open(file_path, "wb") as f:
                    f.write(response.content)
                return file_path
        except Exception as e:
            logger.error(f"下载图片失败: {e}")
            return ""

    @staticmethod
    def cleanup_temp_dir(temp_dir):
        """
        清理临时目录

        :param temp_dir: 临时目录路径
        """
        try:
            if os.path.exists(temp_dir):
                shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception as e:
            logger.error(f"清理临时文件失败: {e}")
