"""
pikpak_service.py
~~~~~~~~~~~~~~~~~
PikPak 离线下载服务封装。
支持：
- 磁力/种子离线下载
- 下载状态轮询
- 文件直链获取（用于上传到 Telegram）
- Token 自动刷新持久化
"""
import asyncio
import json
import os
from typing import Any, Optional
from loguru import logger

try:
    from pikpakapi import PikPakApi as _PikPakApi  # type: ignore[import]
    _PIKPAK_AVAILABLE = True
except ImportError:
    _PikPakApi = None  # type: ignore[assignment]
    _PIKPAK_AVAILABLE = False

# alias used in runtime code
PikPakApi = _PikPakApi


TOKEN_FILE = "data/pikpak_token.json"


class PikPakService:
    """
    PikPak 离线下载服务。
    用法：
        svc = PikPakService(username, password)
        await svc.login()
        task_id, file_id = await svc.offline_download(magnet)
        status = await svc.get_task_status(task_id)
        url = await svc.get_download_url(file_id)
    """

    def __init__(self, username: str = "", password: str = ""):
        if not _PIKPAK_AVAILABLE:
            raise RuntimeError("pikpakapi 未安装，请运行 pip install pikpakapi")
        self.username = username
        self.password = password
        self._client: Any = None
        self._folder_id: str = ""  # 番剧下载专用文件夹 ID

    async def _token_refresh_callback(self, client: Any):
        """Token 刷新后自动保存到文件。"""
        self._save_token(client)
        logger.debug("PikPak token 已刷新并保存")

    def _save_token(self, client: Any):
        os.makedirs("data", exist_ok=True)
        try:
            with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                json.dump({"encoded_token": client.encode_token()}, f)
            logger.debug(f"PikPak token 已保存 | file={TOKEN_FILE}")
        except Exception:
            logger.exception("保存 PikPak token 失败")

    def _load_token(self) -> Optional[str]:
        try:
            if os.path.exists(TOKEN_FILE):
                with open(TOKEN_FILE, "r", encoding="utf-8") as f:
                    return json.load(f).get("encoded_token")
        except Exception:
            logger.warning("读取 PikPak token 失败，将重新登录")
        return None

    async def login(self) -> bool:
        """登录 PikPak，优先使用缓存 token，失败则用账密重新登录。"""
        encoded_token = self._load_token()
        try:
            if encoded_token:
                self._client = PikPakApi(  # type: ignore[misc]
                    encoded_token=encoded_token,
                    token_refresh_callback=self._token_refresh_callback,
                )
                self._client.decode_token()
                # 验证 token 是否有效
                await self._client.get_quota_info()
                logger.info("PikPak token 登录成功")
                return True
        except Exception:
            logger.warning("PikPak token 失效，尝试账密重新登录")

        try:
            self._client = PikPakApi(  # type: ignore[misc]
                username=self.username,
                password=self.password,
                token_refresh_callback=self._token_refresh_callback,
            )
            await self._client.login()
            self._save_token(self._client)
            logger.info(f"PikPak 账密登录成功 | user={self.username}")
            return True
        except Exception:
            logger.exception(f"PikPak 登录失败 | user={self.username}")
            return False

    async def set_encoded_token(self, encoded_token: str) -> bool:
        """直接使用 encoded_token 初始化客户端并持久化。

        适用于从其它客户端/浏览器中导出的 token，避免在配置中保存明文密码。
        """
        encoded_token = (encoded_token or "").strip()
        if not encoded_token:
            logger.warning("set_encoded_token: 空 token")
            return False
        try:
            self._client = PikPakApi(  # type: ignore[misc]
                encoded_token=encoded_token,
                token_refresh_callback=self._token_refresh_callback,
            )
            # 验证 token 是否有效
            self._client.decode_token()
            await self._client.get_quota_info()
            self._save_token(self._client)
            logger.info("PikPak encoded_token 设置成功并通过验证")
            return True
        except Exception:
            logger.exception("PikPak encoded_token 设置失败")
            self._client = None
            return False

    async def ensure_folder(self, folder_name: str = "TGBangumiBot") -> str:
        """确保专用下载文件夹存在，返回 folder_id。"""
        if self._folder_id:
            return self._folder_id
        try:
            result = await self._client.create_folder(name=folder_name)
            self._folder_id = result.get("file", {}).get("id", "")
            logger.info(f"PikPak 文件夹已创建/获取 | name={folder_name} id={self._folder_id}")
            return self._folder_id
        except Exception:
            logger.exception("创建 PikPak 文件夹失败")
            return ""

    async def offline_download(self, magnet: str, folder_id: str = "") -> tuple[str, str]:
        """
        提交离线下载任务。
        返回 (task_id, file_id)，失败返回 ('', '')。
        """
        if not self._client:
            logger.error("PikPak 未登录")
            return "", ""
        try:
            if not folder_id:
                folder_id = await self.ensure_folder()
            result = await self._client.offline_download(
                file_url=magnet,
                parent_id=folder_id or None,
            )
            task = result.get("task", {})
            task_id = task.get("id", "")
            file_id = task.get("file_id", "")
            logger.info(f"PikPak 离线下载已提交 | task_id={task_id} file_id={file_id} magnet={magnet[:60]}")
            return task_id, file_id
        except Exception:
            logger.exception(f"PikPak 提交离线下载失败 | magnet={magnet[:60]}")
            return "", ""

    async def get_task_status(self, task_id: str) -> dict:
        """
        查询离线任务状态。
        返回 dict，含 status: 'running'|'complete'|'error'|'unknown'
        """
        if not self._client:
            return {"status": "error", "message": "未登录"}
        try:
            result = await self._client.get_task_list(limit=100)
            tasks = result.get("tasks", [])
            for task in tasks:
                if task.get("id") == task_id:
                    phase = task.get("phase", "").upper()
                    name  = task.get("name", "")
                    prog  = task.get("progress", 0)
                    file_id = task.get("file_id", "")
                    if phase == "PHASE_TYPE_COMPLETE":
                        return {"status": "complete", "file_id": file_id, "name": name, "progress": 100}
                    elif phase == "PHASE_TYPE_ERROR":
                        return {"status": "error", "message": task.get("message", "未知错误"), "name": name}
                    elif phase in ("PHASE_TYPE_RUNNING", "PHASE_TYPE_PENDING"):
                        return {"status": "running", "progress": prog, "name": name, "file_id": file_id}
                    else:
                        return {"status": "unknown", "phase": phase, "name": name}
            return {"status": "not_found"}
        except Exception:
            logger.exception(f"查询 PikPak 任务状态失败 | task_id={task_id}")
            return {"status": "error", "message": "查询失败"}

    async def wait_for_completion(
        self,
        task_id: str,
        poll_interval: int = 30,
        timeout: int = 7200,
    ) -> tuple[bool, str]:
        """
        轮询等待离线任务完成。
        返回 (success, file_id)。
        """
        elapsed = 0
        logger.info(f"PikPak 等待下载完成 | task_id={task_id} timeout={timeout}s")
        while elapsed < timeout:
            status = await self.get_task_status(task_id)
            s = status.get("status")
            if s == "complete":
                file_id = status.get("file_id", "")
                logger.info(f"PikPak 下载完成 | task_id={task_id} file_id={file_id}")
                return True, file_id
            elif s == "error":
                logger.error(f"PikPak 下载失败 | task_id={task_id} msg={status.get('message')}")
                return False, ""
            else:
                prog = status.get("progress", 0)
                logger.debug(f"PikPak 下载中 | task_id={task_id} progress={prog}% elapsed={elapsed}s")
            await asyncio.sleep(poll_interval)
            elapsed += poll_interval
        logger.error(f"PikPak 等待超时 | task_id={task_id} timeout={timeout}s")
        return False, ""

    async def get_download_url(self, file_id: str) -> str:
        """获取文件直链（用于下载后上传到 Telegram）。"""
        if not self._client or not file_id:
            return ""
        try:
            result = await self._client.get_download_url(file_id)
            url = result.get("web_content_link") or result.get("download_url") or ""
            logger.debug(f"PikPak 直链获取成功 | file_id={file_id} url={url[:60]}")
            return url
        except Exception:
            logger.exception(f"获取 PikPak 直链失败 | file_id={file_id}")
            return ""

    async def delete_file(self, file_id: str) -> bool:
        """删除 PikPak 上的文件（上传完成后清理）。"""
        if not self._client or not file_id:
            return False
        try:
            await self._client.delete_forever([file_id])
            logger.info(f"PikPak 文件已删除 | file_id={file_id}")
            return True
        except Exception:
            logger.exception(f"删除 PikPak 文件失败 | file_id={file_id}")
            return False

    async def get_file_info(self, file_id: str) -> dict:
        """获取文件信息（文件名、大小等）。"""
        if not self._client or not file_id:
            return {}
        try:
            result = await self._client.get_file_list(parent_id=file_id, limit=1)
            files = result.get("files", [])
            return files[0] if files else {}
        except Exception:
            logger.exception(f"获取 PikPak 文件信息失败 | file_id={file_id}")
            return {}

    @property
    def is_available(self) -> bool:
        return _PIKPAK_AVAILABLE and self._client is not None
