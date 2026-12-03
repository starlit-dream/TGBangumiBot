"""
pikpak_service.py
~~~~~~~~~~~~~~~~~
PikPak 离线下载服务封装。

PikPak 在这里的定位是「死种的备用取回通道」：公开种子没人做种时，
qBittorrent 会一直停在 metaDL，而 PikPak 云端往往有缓存副本，能直接秒存。

依赖 pikpakapi 的实际接口（不是早期版本那套方法名）：
- offline_download(file_url, parent_id) -> {"task": {...}}
- offline_list(size, phase=[...])       -> {"tasks": [...], "next_page_token": ...}
- offline_file_info(file_id)            -> 单个文件/文件夹的元数据
- file_list(parent_id=...)              -> 文件夹内容
- get_download_url(file_id)             -> {"medias": [{"link": {"url": ...}}], "web_content_link": ...}
- delete_forever([id])

几个容易踩的点：
1. offline_list 默认只返回 RUNNING + ERROR 两种 phase，COMPLETE 的任务查不到，
   必须显式把四种 phase 都列出来，否则永远等不到「完成」。
2. 磁力链转存成功后，file_id 可能指向一个文件夹（种子内含多个文件），
   get_download_url 对文件夹无效，需要下钻取里面最大的视频文件。
3. 秒传（云端已有）时接口直接返回 file 而不是 task，没有 task_id 可轮询。
"""
import asyncio
import json
import os
import re
from typing import Any, Optional

from loguru import logger

try:
    from pikpakapi import PikPakApi as _PikPakApi  # type: ignore[import]
    _PIKPAK_AVAILABLE = True
except ImportError:
    _PikPakApi = None  # type: ignore[assignment]
    _PIKPAK_AVAILABLE = False

PikPakApi = _PikPakApi

TOKEN_FILE = "data/pikpak_token.json"
FOLDER_FILE = "data/pikpak_folder.json"

# offline_list 必须显式列出全部 phase，否则 COMPLETE 的任务不可见
_ALL_PHASES = [
    "PHASE_TYPE_PENDING",
    "PHASE_TYPE_RUNNING",
    "PHASE_TYPE_COMPLETE",
    "PHASE_TYPE_ERROR",
]

_PHASE_STATUS = {
    "PHASE_TYPE_PENDING": "running",
    "PHASE_TYPE_RUNNING": "running",
    "PHASE_TYPE_COMPLETE": "complete",
    "PHASE_TYPE_ERROR": "error",
}

_VIDEO_EXT = (
    ".mkv", ".mp4", ".m4v", ".avi", ".ts", ".webm", ".mov", ".flv", ".rmvb",
)


def _safe_size(f: dict) -> int:
    """PikPak 的 size 有时是字符串，比较前统一成 int。"""
    try:
        return int(f.get("size") or 0)
    except (TypeError, ValueError):
        return 0


class PikPakService:
    """PikPak 离线下载服务。"""

    def __init__(self, username: str = "", password: str = ""):
        if not _PIKPAK_AVAILABLE:
            raise RuntimeError("pikpakapi 未安装，请运行 pip install pikpakapi")
        self.username = username
        self.password = password
        self._client: Any = None
        self._folder_id: str = ""
        self._last_name: str = ""
        self._last_root_id: str = ""

    @property
    def last_root_id(self) -> str:
        return self._last_root_id

    # ── token 持久化 ────────────────────────────────────────────────
    def _token_refresh_callback(self, client: Any):
        self._save_token(client)
        logger.debug("PikPak token 已刷新并保存")

    def _save_token(self, client: Any):
        os.makedirs("data", exist_ok=True)
        try:
            client.encode_token()  # 这个方法只负责写 self.encoded_token，不返回值
            token = getattr(client, "encoded_token", "") or ""
            if not token:
                logger.warning("PikPak token 为空，跳过保存")
                return
            tmp_path = f"{TOKEN_FILE}.tmp.{os.getpid()}"
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "encoded_token": token,
                            "device_id": getattr(client, "device_id", "") or "",
                        },
                        f,
                    )
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, TOKEN_FILE)
                try:
                    os.chmod(TOKEN_FILE, 0o600)
                except Exception:
                    pass
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass
                raise
        except Exception:
            logger.exception("保存 PikPak token 失败")

    def _load_token(self) -> tuple[Optional[str], str]:
        """返回 (encoded_token, device_id)。device_id 必须和签发 token 的那台设备一致，
        否则 PikPak 会回 captcha_invalid（换设备要做人机验证）。"""
        try:
            if os.path.exists(TOKEN_FILE):
                with open(TOKEN_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data.get("encoded_token"), (data.get("device_id") or "")
        except Exception:
            logger.warning("读取 PikPak token 失败，将重新登录")
        return None, ""

    async def login(self) -> bool:
        """登录 PikPak，优先缓存 token，失效再用账密。"""
        encoded_token, device_id = self._load_token()
        if encoded_token:
            try:
                client = PikPakApi(  # type: ignore[misc]
                    encoded_token=encoded_token,
                    device_id=device_id or None,
                    token_refresh_callback=self._token_refresh_callback,
                )
                client.decode_token()
                try:
                    await client.get_quota_info()
                except Exception:
                    logger.warning("PikPak 缓存 token 首轮校验失败，尝试刷新一次")
                    await client.refresh_access_token()
                    await client.get_quota_info()
                self._client = client
                self._save_token(client)
                logger.info("PikPak token 登录成功")
                return True
            except Exception:
                logger.warning("PikPak token 失效，尝试账密重新登录")

        if not (self.username and self.password):
            logger.warning("PikPak 未配置账密，且没有可用 token")
            return False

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
            self._client = None
            return False

    @staticmethod
    def normalize_token_input(raw: str) -> tuple[str, str]:
        """返回 (encoded_token, device_id)。device_id 没有就返回空串。"""
        """把用户粘贴的各种形态统一成 pikpakapi 要的 base64(JSON)。

        浏览器里能直接拿到的是 Cookie / localStorage 的 `credentials`，
        里面是 {"access_token", "refresh_token", ...}（可能 URL 编码过）；
        也可能是已经 base64 过的那串。两种都接受。
        """
        import base64
        import urllib.parse

        raw = (raw or "").strip().strip('"')
        # 从整段 Cookie 里捞 deviceid，PikPak 校验换设备时会用到
        device_id = ""
        m = re.search(r"(?i)deviceid=([^;\s]+)", raw)
        if m:
            device_id = urllib.parse.unquote(m.group(1)).strip().strip('"')
        if not raw:
            return "", device_id

        def _pick(obj: Any) -> str:
            if isinstance(obj, dict) and obj.get("access_token") and obj.get("refresh_token"):
                payload = {
                    "access_token": obj["access_token"],
                    "refresh_token": obj["refresh_token"],
                }
                return base64.b64encode(
                    json.dumps(payload).encode("utf-8")
                ).decode("ascii")
            return ""

        candidates: list[str] = [raw]
        # 整段 Cookie 里挑 credentials= 那一段
        for part in raw.split(";"):
            kv = part.strip()
            if kv.lower().startswith("credentials="):
                candidates.insert(0, urllib.parse.unquote(kv.split("=", 1)[1]))
        # 纯 JSON 或 URL 编码过的 JSON
        for c in list(candidates):
            candidates.append(urllib.parse.unquote(c))

        for cand in candidates:
            cand = cand.strip().strip('"')
            if not cand:
                continue
            try:
                picked = _pick(json.loads(cand))
                if picked:
                    return picked, device_id
            except Exception:
                pass
            try:
                pad = cand + "=" * (-len(cand) % 4)
                picked = _pick(json.loads(base64.b64decode(pad).decode("utf-8")))
                if picked:
                    return picked, device_id
            except Exception:
                pass
        return raw, device_id

    async def set_encoded_token(self, encoded_token: str) -> bool:
        """用浏览器导出的 token 登录并持久化，避免在配置里存明文密码。"""
        encoded_token, device_id = self.normalize_token_input(encoded_token)
        if not encoded_token:
            logger.warning("set_encoded_token: 空 token")
            return False
        try:
            client = PikPakApi(  # type: ignore[misc]
                encoded_token=encoded_token,
                device_id=device_id or None,
                token_refresh_callback=self._token_refresh_callback,
            )
            client.decode_token()
            try:
                await client.get_quota_info()
            except Exception as first_err:
                # 浏览器里拿到的 access_token 可能已经接近过期，或者和当前设备
                # 没绑定。先强制刷新一次再验，刷新的结果会连带换掉 refresh_token。
                logger.warning(f"首轮校验失败（{type(first_err).__name__}: {first_err}），尝试刷新 token")
                await client.refresh_access_token()
                await client.get_quota_info()
            self._client = client
            self._save_token(client)
            logger.info("PikPak encoded_token 设置成功并通过验证")
            return True
        except Exception:
            logger.exception("PikPak encoded_token 设置失败")
            return False

    async def login_with_password(self, username: str, password: str) -> bool:
        """用账号密码登录并落盘 token。

        浏览器导出的 token 属于网页客户端（client_id 不同、签名算法也不同），
        pikpakapi 拿它调 drive 接口会被判 captcha_invalid；账密登录走的是
        pikpakapi 自己的客户端身份，签名能对上。
        """
        if not (username and password):
            return False
        try:
            user_clean = username.strip()
            client = PikPakApi(  # type: ignore[misc]
                username=user_clean,
                password=password,
                token_refresh_callback=self._token_refresh_callback,
            )
            await client.login()
            await client.get_quota_info()
            self.username, self.password = user_clean, password
            self._client = client
            self._save_token(client)
            logger.info(f"PikPak 账密登录成功 | user={self.username}")
            return True
        except Exception as exc:
            logger.exception(f"PikPak 账密登录失败: {type(exc).__name__}: {exc}")
            return False

    async def quota_text(self) -> str:
        """返回一句人类可读的配额描述，失败返回空串。"""
        if not self._client:
            return ""
        try:
            info = await self._client.get_quota_info()
        except Exception:
            return ""
        quota = (info or {}).get("quota") or {}
        try:
            used = int(quota.get("usage") or 0)
            total = int(quota.get("limit") or 0)
        except (TypeError, ValueError):
            return ""
        if not total:
            return ""
        return f"已用 {used / 2**30:.2f} GiB / 共 {total / 2**30:.2f} GiB"

    # ── 文件夹 ────────────────────────────────────────────────────
    def _folder_cache_path(self) -> str:
        return FOLDER_FILE

    def _cached_folder(self, name: str) -> str:
        try:
            if os.path.exists(FOLDER_FILE):
                with open(FOLDER_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("name") == name and data.get("id"):
                    return data["id"]
        except Exception:
            logger.debug("读取 PikPak 文件夹缓存失败")
        return ""

    def _save_folder(self, name: str, folder_id: str) -> None:
        try:
            os.makedirs("data", exist_ok=True)
            with open(FOLDER_FILE, "w", encoding="utf-8") as f:
                json.dump({"name": name, "id": folder_id}, f)
        except Exception:
            logger.debug("写入 PikPak 文件夹缓存失败")

    async def ensure_folder(self, folder_name: str = "TGBangumiBot") -> str:
        """取回（或创建）专用文件夹 id。重启后复用，不再每次新建。"""
        if self._folder_id:
            return self._folder_id
        cached = self._cached_folder(folder_name)
        if cached:
            self._folder_id = cached
            return cached
        try:
            page_token = ""
            for _ in range(10):
                kw = {"size": 200, "parent_id": None}
                if page_token:
                    kw["next_page_token"] = page_token
                listing = await self._client.file_list(**kw)
                for f in listing.get("files", []):
                    if f.get("kind") == "drive#folder" and f.get("name") == folder_name:
                        self._folder_id = f.get("id", "")
                        self._save_folder(folder_name, self._folder_id)
                        logger.info(
                            f"PikPak 复用已有文件夹 | name={folder_name} id={self._folder_id}"
                        )
                        return self._folder_id
                page_token = listing.get("next_page_token") or ""
                if not page_token:
                    break
            result = await self._client.create_folder(name=folder_name)
            data = result.get("file") or {}
            self._folder_id = data.get("id", "")
            self._save_folder(folder_name, self._folder_id)
            logger.info(
                f"PikPak 文件夹已创建 | name={folder_name} id={self._folder_id}"
            )
            return self._folder_id
        except Exception:
            logger.exception("准备 PikPak 文件夹失败")
            return ""

    # ── 离线任务 ──────────────────────────────────────────────────
    async def offline_download(
        self, magnet: str, folder_id: str = "", name: str = ""
    ) -> tuple[str, str]:
        """提交离线下载。

        返回 (task_id, file_id)。秒传时 task_id 为空、file_id 有效。
        失败返回 ("", "")。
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
                name=name or None,
            )
            task = result.get("task") or {}
            file_obj = result.get("file") or {}
            task_id = task.get("id", "") or ""
            file_id = task.get("file_id", "") or file_obj.get("id", "") or ""
            if not task_id and not file_id:
                logger.warning(
                    f"PikPak 离线下载返回体无法识别 | keys={list(result.keys())}"
                )
                return "", ""
            logger.info(
                f"PikPak 离线任务已提交 | task_id={task_id} file_id={file_id} "
                f"magnet={magnet[:60]}"
            )
            return task_id, file_id
        except Exception:
            logger.exception(f"PikPak 提交离线下载失败 | magnet={magnet[:60]}")
            return "", ""

    async def _list_tasks(self, pages: int = 3) -> list[dict]:
        """拉取离线任务列表（含全部 phase），最多翻 pages 页。"""
        tasks: list[dict] = []
        token = None
        for _ in range(pages):
            data = await self._client.offline_list(
                size=200, next_page_token=token, phase=_ALL_PHASES
            )
            tasks.extend(data.get("tasks") or [])
            token = data.get("next_page_token") or ""
            if not token:
                break
        return tasks

    async def get_task_status(self, task_id: str, file_id: str = "") -> dict:
        """查询离线任务状态。

        返回 {"status": running|complete|error|not_found|unknown, ...}。
        任务已从列表消失但文件存在时，判为 complete。
        """
        if not self._client:
            return {"status": "error", "message": "未登录"}
        try:
            tasks = await self._list_tasks()
            for task in tasks:
                if task.get("id") != task_id:
                    continue
                phase = (task.get("phase") or "").upper()
                name = task.get("name") or ""
                progress = task.get("progress", 0)
                fid = task.get("file_id") or file_id
                status = _PHASE_STATUS.get(phase, "unknown")
                if status == "complete":
                    if name:
                        self._last_name = name
                    return {
                        "status": "complete",
                        "file_id": fid,
                        "name": name,
                        "progress": 100,
                    }
                if status == "error":
                    return {
                        "status": "error",
                        "message": task.get("message") or "任务失败",
                        "name": name,
                    }
                return {
                    "status": status,
                    "phase": phase,
                    "progress": progress,
                    "name": name,
                    "file_id": fid,
                }
            # 任务不在列表里：看文件是否已经落盘
            if file_id:
                info = await self._client.offline_file_info(file_id=file_id)
                if info and info.get("id"):
                    name = info.get("name") or ""
                    if name:
                        self._last_name = name
                    return {
                        "status": "complete",
                        "file_id": info.get("id"),
                        "name": name,
                        "progress": 100,
                    }
            return {"status": "not_found"}
        except Exception:
            logger.exception(f"查询 PikPak 任务状态失败 | task_id={task_id}")
            return {"status": "transient_error", "message": "查询失败"}

    async def _collect_folder_files(self, folder_id: str, max_depth: int = 4) -> list[dict]:
        """递归收集文件夹内所有文件（带深度限制）。"""
        collected: list[dict] = []
        queue: list[tuple[str, int]] = [(folder_id, 0)]
        while queue:
            cur_id, depth = queue.pop(0)
            listing = await self._client.file_list(size=500, parent_id=cur_id)
            for item in listing.get("files", []):
                kind = item.get("kind")
                if kind == "drive#file":
                    collected.append(item)
                elif kind == "drive#folder" and depth < max_depth and item.get("id"):
                    queue.append((item["id"], depth + 1))
        return collected

    async def _resolve_video_file(self, file_id: str) -> tuple[str, str]:
        """把 file_id 解析成具体的视频文件。

        种子内含多个文件或嵌套目录时 PikPak 会建文件夹，直链接口对文件夹无效，
        这里递归下钻取最大的视频文件。
        """
        try:
            info = await self._client.offline_file_info(file_id=file_id)
        except Exception:
            logger.exception(f"PikPak 文件信息读取失败 | file_id={file_id}")
            return file_id, ""
        if not info:
            return file_id, ""
        if info.get("kind") != "drive#folder":
            return info.get("id", file_id), info.get("name", "")
        try:
            files = await self._collect_folder_files(file_id, max_depth=4)
            if not files:
                return file_id, info.get("name", "")
            videos = [
                f
                for f in files
                if str(f.get("name", "")).lower().endswith(_VIDEO_EXT)
            ]
            pool = videos or files
            best = max(pool, key=_safe_size)
            logger.info(
                f"PikPak 文件夹下钻 | folder={info.get('name')} "
                f"files={len(files)} pick={best.get('name')}"
            )
            return best.get("id", file_id), best.get("name", "")
        except Exception:
            logger.exception(f"PikPak 文件夹遍历失败 | file_id={file_id}")
            return file_id, info.get("name", "")

    async def wait_for_completion(
        self,
        task_id: str,
        file_id: str = "",
        poll_interval: int = 20,
        timeout: int = 3600,
    ) -> tuple[bool, str]:
        """轮询等待离线任务完成，返回 (success, 视频文件 file_id)。"""
        if task_id:
            logger.info(f"PikPak 等待下载完成 | task_id={task_id} timeout={timeout}s")
        elapsed = 0
        last = ""
        transient_errors = 0
        while True:
            if task_id:
                status = await self.get_task_status(task_id, file_id)
            else:
                status = await self.get_task_status("", file_id)
            s = status.get("status")
            if s == "transient_error":
                transient_errors += 1
                if transient_errors >= 3:
                    logger.error(
                        f"PikPak 连续查询异常达到上限 | task_id={task_id} count={transient_errors}"
                    )
                    return False, ""
                await asyncio.sleep(poll_interval)
                elapsed += poll_interval
                continue
            transient_errors = 0
            if s == "complete":
                fid = status.get("file_id") or file_id
                if not fid:
                    logger.error(f"PikPak 完成但没有 file_id | task_id={task_id}")
                    return False, ""
                self._last_root_id = fid
                video_id, video_name = await self._resolve_video_file(fid)
                if video_name:
                    self._last_name = video_name
                logger.info(
                    f"PikPak 下载完成 | task_id={task_id} file_id={video_id} "
                    f"root_id={fid} name={video_name or self._last_name}"
                )
                return True, video_id
            if s == "error":
                logger.error(
                    f"PikPak 下载失败 | task_id={task_id} msg={status.get('message')}"
                )
                return False, ""
            if s in ("not_found", "unknown"):
                logger.error(
                    f"PikPak 任务状态异常 | task_id={task_id} status={s} "
                    f"phase={status.get('phase')}"
                )
                return False, ""
            prog = status.get("progress", 0)
            if prog != last:
                logger.debug(
                    f"PikPak 下载中 | task_id={task_id} progress={prog} elapsed={elapsed}s"
                )
                last = prog
            if elapsed >= timeout:
                logger.error(f"PikPak 等待超时 | task_id={task_id} timeout={timeout}s")
                return False, ""
            await asyncio.sleep(poll_interval)
            elapsed += poll_interval

    async def resolve_share_link(self, url: str, timeout: int = 25) -> str:
        """把 keepshare 之类的跳转链接解析成 mypikpak 分享链接。

        Mikan 每集行里的「在线观看」就是这种链接，服务器会 302 到
        https://mypikpak.com/s/<share_id>，不需要 KeepShare 账号。
        """
        import aiohttp

        if not url:
            return ""
        from urllib.parse import urlparse

        parsed_u = urlparse(url)
        host = (parsed_u.hostname or "").lower()
        if (host == "mypikpak.com" or host.endswith(".mypikpak.com")) and "/s/" in (parsed_u.path or ""):
            return url
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout)
            ) as session:
                async with session.get(
                    url, allow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}
                ) as resp:
                    final = str(resp.url)
                    if "mypikpak.com/s/" in final:
                        return final
                    logger.warning(
                        f"keepshare 未跳转到分享页 | status={resp.status} final={final[:100]}"
                    )
                    return ""
        except Exception:
            logger.exception(f"解析分享链接失败 | url={url[:100]}")
            return ""

    @staticmethod
    def _pick_video(files: list) -> dict:
        videos = [
            f
            for f in files
            if str(f.get("name", "")).lower().endswith(_VIDEO_EXT)
            and f.get("kind", "drive#file") == "drive#file"
        ]
        pool = videos or [f for f in files if f.get("kind") == "drive#file"]
        if not pool:
            return {}
        return max(pool, key=lambda f: _safe_size(f))

    async def _share_root_files(self, share_id: str, token: str) -> list:
        """列出分享根目录；只有一个文件夹时下钻一层。"""
        info = await self._client.get_share_info(
            f"https://mypikpak.com/s/{share_id}", None
        )
        files = (info or {}).get("files") if isinstance(info, dict) else None
        if not files:
            return []
        for _ in range(2):
            if any(f.get("kind") == "drive#file" for f in files):
                break
            folders = [f for f in files if f.get("kind") == "drive#folder"]
            if not folders:
                break
            detail = await self._client.get_share_folder(
                share_id, token, parent_id=folders[0].get("id")
            )
            files = (detail or {}).get("files") or []
        return files

    async def save_share_to_drive(
        self, share_link: str, folder_id: str = "", poll_timeout: int = 120
    ) -> tuple[str, str]:
        """把分享里的视频转存到自己的云盘，返回 (file_id, name)。

        PikPak 的转存是服务端拷贝，不消耗离线配额，也不需要重新做种。
        """
        if not self._client:
            logger.error("PikPak 未登录，无法转存分享")
            return "", ""
        try:
            info = await self._client.get_share_info(share_link, None)
            if not isinstance(info, dict):
                logger.warning(f"分享信息异常 | share_link={share_link[:80]}")
                return "", ""
            share = info.get("share") or {}
            share_id = share.get("id") or ""
            token = info.get("pass_code_token") or ""
            if not share_id:
                m = __import__("re").search(r"/s/([^/?]+)", share_link)
                share_id = m.group(1) if m else ""
            if not share_id:
                logger.warning(f"分享链接无法解析 share_id | {share_link[:80]}")
                return "", ""

            files = (info.get("files") or []) if info.get("files") else []
            if not any(f.get("kind", "drive#file") == "drive#file" for f in files):
                files = await self._share_root_files(share_id, token)
            pick = self._pick_video(files)
            if not pick:
                logger.warning(
                    f"分享里没有可用的视频文件 | share_id={share_id} "
                    f"files={len(files)}"
                )
                return "", ""

            target_name = pick.get("name", "")
            # 转存前记录根目录已有同名文件 ID，防止误命中并删除旧文件
            existing_ids: set[str] = set()
            try:
                pre_listing = await self._client.file_list(size=200, parent_id=None)
                for f in pre_listing.get("files", []):
                    if f.get("name") == target_name and f.get("id"):
                        existing_ids.add(f["id"])
            except Exception:
                pass
            await self._client.restore(share_id, token, [pick.get("id")])
            logger.info(
                f"PikPak 已请求转存 | share_id={share_id} name={target_name}"
            )

            # 转存是异步的，轮询 My Pack 根目录等新文件落地
            deadline = poll_timeout
            waited = 0
            new_id = ""
            while waited <= deadline:
                listing = await self._client.file_list(size=200, parent_id=None)
                for f in listing.get("files", []):
                    fid_cand = f.get("id", "")
                    if (
                        f.get("name") == target_name
                        and f.get("kind") == "drive#file"
                        and fid_cand
                        and fid_cand not in existing_ids
                    ):
                        new_id = fid_cand
                        break
                if new_id:
                    break
                await asyncio.sleep(3)
                waited += 3
            if not new_id:
                logger.warning(f"转存后未在根目录找到文件 | name={target_name}")
                return "", ""

            if folder_id:
                try:
                    await self._client.file_batch_move([new_id], to_parent_id=folder_id)
                except Exception:
                    logger.debug("转存文件移动到专用文件夹失败，留在根目录")

            self._last_root_id = new_id
            video_id, video_name = await self._resolve_video_file(new_id)
            if video_name:
                self._last_name = video_name
            logger.info(
                f"PikPak 转存完成 | file_id={video_id} name={video_name or target_name}"
            )
            return video_id, video_name or target_name
        except Exception:
            logger.exception(f"PikPak 转存分享失败 | {share_link[:80]}")
            return "", ""

    async def get_download_url(self, file_id: str) -> str:
        """取直链。优先 medias 的流式链接，退化到 web_content_link。"""
        if not self._client or not file_id:
            return ""
        try:
            result = await self._client.get_download_url(file_id=file_id)
            for media in result.get("medias") or []:
                url = ((media or {}).get("link") or {}).get("url") or ""
                if url:
                    return url
            url = result.get("web_content_link") or ""
            if not url:
                logger.warning(
                    f"PikPak 直链为空 | file_id={file_id} keys={list(result.keys())}"
                )
            return url
        except Exception:
            logger.exception(f"获取 PikPak 直链失败 | file_id={file_id}")
            return ""

    async def delete_file(self, file_id: str) -> bool:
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
        if not self._client or not file_id:
            return {}
        try:
            return await self._client.offline_file_info(file_id=file_id) or {}
        except Exception:
            logger.exception(f"获取 PikPak 文件信息失败 | file_id={file_id}")
            return {}

    async def quota(self) -> dict:
        if not self._client:
            return {}
        try:
            return await self._client.get_quota_info() or {}
        except Exception:
            logger.exception("读取 PikPak 空间信息失败")
            return {}

    async def close(self) -> None:
        client = self._client
        if client is None:
            return
        closer = getattr(client, "close", None) or getattr(
            client, "aclose", None
        )
        try:
            if closer:
                r = closer()
                if hasattr(r, "__await__"):
                    await r
        except Exception:
            logger.debug("关闭 PikPak 客户端失败")

    @property
    def last_name(self) -> str:
        return self._last_name

    @property
    def is_available(self) -> bool:
        return _PIKPAK_AVAILABLE and self._client is not None
