import asyncio
import html as _html
import json
import os
import re
import shutil
import uuid
from datetime import datetime
from typing import Any

import aiohttp
from bs4 import BeautifulSoup
from loguru import logger
from utils.torrent_parser import parse_torrent_title, episode_matches, TorrentInfo

_WEEKDAY_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def _probe_video_meta(path: str) -> dict:
    """用 ffprobe 读时长与分辨率。

    本地 Bot API Server 不会自己解析视频元数据，客户端不传 duration/width/height
    就会全部落成 0，频道里那条视频就不显示总时长。
    """
    import subprocess

    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height:format=duration",
                "-of",
                "json",
                path,
            ],
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0:
            logger.warning(f"ffprobe 读取失败 | path={path} rc={proc.returncode}")
            return {}
        data = json.loads(proc.stdout.decode("utf-8", "ignore") or "{}")
    except Exception:
        logger.exception(f"ffprobe 异常 | path={path}")
        return {}

    meta: dict[str, int] = {}
    try:
        dur = float((data.get("format") or {}).get("duration") or 0)
        if dur > 0:
            meta["duration"] = int(round(dur))
    except Exception:
        pass
    streams = data.get("streams") or []
    if streams:
        try:
            w = int(streams[0].get("width") or 0)
            h = int(streams[0].get("height") or 0)
            if w and h:
                meta["width"] = w
                meta["height"] = h
        except Exception:
            pass
    return meta


def _extract_date_iso(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""

    # 2024-04-01 / 2024/4/1
    m = re.search(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"

    # 2024年4月1日
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"

    return ""


def _weekday_cn(date_iso: str) -> str:
    try:
        dt = datetime.strptime(date_iso, "%Y-%m-%d")
    except Exception:
        return ""
    return _WEEKDAY_CN[dt.weekday()]


def _season_cn(date_iso: str) -> str:
    try:
        month = datetime.strptime(date_iso, "%Y-%m-%d").month
    except Exception:
        return ""
    if 1 <= month <= 3:
        return "冬"
    if 4 <= month <= 6:
        return "春"
    if 7 <= month <= 9:
        return "夏"
    return "秋"


_HASHTAG_SAFE_RE = re.compile(
    r"[^0-9A-Za-z_\u3040-\u30ff\u31f0-\u31ff\u4e00-\u9fff\u3400-\u4dbf\uff66-\uff9fー]+"
)


def _make_hashtag_token(text: Any) -> str:
    """将任意字符串转为适合 Telegram hashtag 的 token。

    规则：
    - 去掉首尾空白
    - 空格替换为下划线
    - 去掉内部的 '#'
    - 保留 ASCII、中文、日文平假名/片假名、半角片假名、长音符等常见东亚文字
    - 其它字符统一替换为 '_'
    - 去掉首尾多余的 '_'
    """

    if text is None:
        return ""
    s = str(text).strip()
    if not s:
        return ""
    s = s.replace(" ", "_")
    s = s.replace("#", "")
    s = _HASHTAG_SAFE_RE.sub("_", s)
    s = s.strip("_")
    return s


def _infobox_value_to_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: list[str] = []
        for v in value:
            if v is None:
                continue
            if isinstance(v, str):
                s = v.strip()
                if s:
                    parts.append(s)
                continue
            if isinstance(v, dict):
                if "v" in v:
                    s = str(v["v"]).strip()
                    if s:
                        parts.append(s)
                    continue
                if "value" in v:
                    s = str(v["value"]).strip()
                    if s:
                        parts.append(s)
                    continue
            s = str(v).strip()
            if s:
                parts.append(s)
        return ", ".join(parts)
    if isinstance(value, dict):
        if "v" in value:
            return str(value["v"]).strip()
        if "value" in value:
            return str(value["value"]).strip()
    return str(value).strip()


def _infobox_to_map(infobox: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(infobox, list):
        return out
    for item in infobox:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not key:
            continue
        out[str(key).strip()] = _infobox_value_to_str(item.get("value"))
    return out


def _normalize_alias_key(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip())


def _build_alias_items(raw_aliases: list[str]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for alias in raw_aliases:
        key = _normalize_alias_key(alias)
        if not key:
            continue
        norm = key.casefold()
        if norm in seen:
            continue
        seen.add(norm)
        items.append({"key": key, "value": key})
    return items


class BangumiService:
    def __init__(
        self,
        data_dir: str = "data",
        bangumis_file: str = "bangumis.json",
        bgm_access_token: str = "",
        bgm_api_base: str = "https://api.bgm.tv",
        download_path: str = "downloads/cache",
        upload_timeout: int = 300,
        qbt_poll_interval: int = 30,
        qbt_poll_timeout: int = 7200,
        admin_id: int = 0,
        strict_subgroup: bool = False,
        pikpak_enabled: bool = True,
    ):
        self.data_dir = data_dir
        self.bangumis_file = os.path.join(data_dir, bangumis_file)
        os.makedirs(data_dir, exist_ok=True)

        self._bgm_access_token = (
            bgm_access_token or os.environ.get("BGM_ACCESS_TOKEN") or ""
        ).strip()
        self._bgm_api_base = (bgm_api_base or "https://api.bgm.tv").rstrip("/")
        self.download_path = download_path
        self.upload_timeout = upload_timeout
        self.qbt_poll_interval = qbt_poll_interval
        self.qbt_poll_timeout = qbt_poll_timeout
        self._admin_id = admin_id
        # 严格字幕组模式：只接受订阅里列出的字幕组，不做跨组兜底
        self.strict_subgroup = bool(strict_subgroup)
        # PikPak 兜底是全局开关：qBT 拿不到文件时才动用，不在单部番剧上控制
        self.pikpak_enabled = bool(pikpak_enabled)

        self.bangumis = self._load_bangumis()
        self._bgm_locks: dict[str, asyncio.Lock] = {}
        self._check_lock: asyncio.Lock | None = None
        self._bg_tasks: set[asyncio.Task] = set()

    def _get_bgm_lock(self, bgm_id: str | int) -> asyncio.Lock:
        key = str(bgm_id)
        lock = self._bgm_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._bgm_locks[key] = lock
        return lock

    def _get_check_lock(self) -> asyncio.Lock:
        if self._check_lock is None:
            self._check_lock = asyncio.Lock()
        return self._check_lock

    def is_checking(self) -> bool:
        return self._check_lock is not None and self._check_lock.locked()

    def save_bangumis(self) -> None:
        self._save_bangumis()

    def _bangumi_api_headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": "TGBangumiBot/1.0",
            "Accept": "application/json",
        }
        if self._bgm_access_token:
            headers["Authorization"] = f"Bearer {self._bgm_access_token}"
        return headers

    async def get_bangumi_info(self, bgm_id: int | str) -> dict:
        """获取 Bangumi 信息（API v0）。"""
        try:
            subject_id = int(str(bgm_id).strip())
        except Exception:
            logger.error(f"无效的 Bangumi ID（无法转为整数）: {bgm_id!r}")
            return {}
        if subject_id <= 0:
            logger.error(f"无效的 Bangumi ID（必须为正整数）: {bgm_id!r}")
            return {}

        try:
            return await self._fetch_bangumi_data(subject_id)
        except Exception:
            logger.exception(f"获取 Bangumi 数据异常 | bgm_id={subject_id}")
            return {}

    async def _fetch_bangumi_data(self, subject_id: int) -> dict:
        url = f"{self._bgm_api_base}/v0/subjects/{subject_id}"
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                url, headers=self._bangumi_api_headers()
            ) as response:
                if response.status == 200:
                    data = await response.json()
                elif response.status == 404:
                    logger.warning(
                        f"Bangumi API: 番剧不存在 | subject_id={subject_id} url={url}"
                    )
                    return {}
                else:
                    body = await response.text()
                    logger.error(
                        f"Bangumi API 返回异常状态码 | subject_id={subject_id} "
                        f"status={response.status} url={url} body={body[:300]!r}"
                    )
                    return {}

        infobox_raw = data.get("infobox") or []
        infobox = _infobox_to_map(infobox_raw)

        raw_air_date = (
            data.get("date")
            or data.get("air_date")
            or infobox.get("放送开始")
            or infobox.get("首播")
            or ""
        )
        air_date = _extract_date_iso(raw_air_date) or _extract_date_iso(
            infobox.get("放送开始") or ""
        )

        raw_end_date = infobox.get("放送结束") or infobox.get("完结") or ""
        end_date = _extract_date_iso(raw_end_date)

        weekday_cn = (infobox.get("放送星期") or infobox.get("放送日") or "").strip()
        if not weekday_cn and air_date:
            weekday_cn = _weekday_cn(air_date)

        season = _season_cn(air_date) if air_date else ""

        total_eps = data.get("total_episodes")
        if total_eps in (None, "", 0):
            total_eps = data.get("eps")
        if total_eps in (None, "", 0):
            # 有些条目会把“话数”写在 infobox 里
            inf_eps = infobox.get("话数") or infobox.get("集数") or ""
            if str(inf_eps).strip().isdigit():
                total_eps = int(str(inf_eps).strip())

        try:
            episodes = int(total_eps) if total_eps not in (None, "") else 0
        except Exception:
            episodes = 0

        images = data.get("images") or {}
        image_url = ""
        if isinstance(images, dict):
            image_url = (
                images.get("large")
                or images.get("medium")
                or images.get("common")
                or images.get("small")
                or ""
            )

        # 别名列表（来自 infobox 中的 "别名" 项），用于搜索和展示
        aliases_raw: list[str] = []
        for item in infobox_raw:
            if not isinstance(item, dict):
                continue
            if str(item.get("key") or "").strip() != "别名":
                continue
            val = item.get("value")
            if isinstance(val, list):
                for v in val:
                    name = ""
                    if isinstance(v, dict):
                        name = str(v.get("v") or v.get("value") or "").strip()
                    else:
                        name = str(v or "").strip()
                    if name:
                        aliases_raw.append(name)
            else:
                s = _infobox_value_to_str(val)
                for token in re.split(r"[、，,;/]", s):
                    token = str(token or "").strip()
                    if token:
                        aliases_raw.append(token)

        aliases = _build_alias_items(aliases_raw)

        return {
            "id": subject_id,
            "name": data.get("name") or "",
            "name_cn": data.get("name_cn") or "",
            "episodes": episodes,
            "status": data.get("air_status") or data.get("status") or "",
            "summary": data.get("summary") or "",
            "air_date": air_date,
            "end_date": end_date,
            "weekday_cn": weekday_cn,
            "season": season,
            "image_url": image_url,
            "rating": data.get("rating"),
            "type": data.get("type"),
            "tags": data.get("tags", []),
            "aliases": aliases,
            "alias_count": len(aliases),
        }

    def _migrate_entry(self, entry: dict) -> dict:
        if not isinstance(entry, dict):
            return {}

        if "mikan_id" in entry and "mikanid" not in entry:
            entry["mikanid"] = entry.get("mikan_id")
        if "enabled" in entry and "active" not in entry:
            entry["active"] = entry.get("enabled")
        if "main_name" in entry and "mainname" not in entry:
            entry["mainname"] = entry.get("main_name")

        entry.setdefault("nametag", [])
        # 迁移旧 sub 字符串 → subs 列表
        if "sub" in entry and "subs" not in entry:
            old_sub = (entry.get("sub") or "").strip()
            entry["subs"] = [old_sub] if old_sub else []
        entry.setdefault("subs", [])  # 字幕组列表（多字幕组）
        entry.setdefault("sub", "")  # 保留兼容字段（取 subs[0]）
        entry.setdefault("sublang", ["CHS"])
        entry.setdefault("format", ["MP4", "H264", "AAC"])
        entry.setdefault("extinf", [])
        entry.setdefault("ep", 0)
        entry.setdefault("epid", [])
        entry.setdefault("nowep", 0)
        entry.setdefault("sent_hashes", [])
        entry.setdefault("active", True)
        entry.setdefault("last_sent_hash", "")
        entry.setdefault("added_at", "")
        entry.setdefault("radio_msg1_id", 0)
        entry.setdefault("radio_msg2_id", 0)
        entry.setdefault("ep_message_ids", {})
        entry.setdefault("ep_message_meta", {})
        entry.setdefault("episodes_cache", [])
        entry.setdefault("episodes_cache_at", "")
        entry.setdefault("bgm_tags", [])  # 来自 bgm.tv 的 tag 列表（字符串）
        aliases = entry.get("aliases") or []
        if isinstance(aliases, list):
            migrated_aliases: list[dict[str, str]] = []
            seen_alias_keys: set[str] = set()
            for item in aliases:
                if isinstance(item, dict):
                    key = _normalize_alias_key(item.get("key") or "")
                    value = str(item.get("value") or "")
                else:
                    key = _normalize_alias_key(item)
                    value = key
                if not key:
                    continue
                norm = key.casefold()
                if norm in seen_alias_keys:
                    continue
                seen_alias_keys.add(norm)
                migrated_aliases.append({"key": key, "value": value})
            entry["aliases"] = migrated_aliases
        else:
            entry["aliases"] = []
        alias_count = entry.get("alias_count")
        if not isinstance(alias_count, int) or alias_count < len(entry["aliases"]):
            entry["alias_count"] = len(entry["aliases"])
        entry.setdefault("finished_notified", False)  # 是否已发过完结通知
        entry.setdefault("retry_queue", [])  # 下载失败重试队列
        entry.setdefault("subgroup_id", "")  # Mikan 字幕组 ID（用于 RSS）
        return entry

    def _load_bangumis(self) -> dict[str, dict]:
        if not os.path.exists(self.bangumis_file):
            return {}
        try:
            with open(self.bangumis_file, "r", encoding="utf-8-sig") as f:
                content = f.read()
                if not content.strip():
                    return {}
                data = json.loads(content)
                if not isinstance(data, dict):
                    raise ValueError("bangumis.json 顶层不是 JSON 对象")
                migrated: dict[str, dict] = {}
                for k, v in data.items():
                    migrated[str(k)] = self._migrate_entry(v)
                return migrated
        except Exception:
            logger.exception(f"读取 bangumis.json 失败 | path={self.bangumis_file}")
            # 备份损坏文件，避免后续保存静默覆盖原始数据
            try:
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                corrupt_bak = f"{self.bangumis_file}.corrupt.{ts}"
                shutil.copy2(self.bangumis_file, corrupt_bak)
                logger.error(f"已备份损坏的 bangumis.json | backup={corrupt_bak}")
            except Exception:
                logger.exception("备份损坏的 bangumis.json 失败")
            raise

    def _save_bangumis(self) -> None:
        tmp_path = ""
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            tmp_path = f"{self.bangumis_file}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.bangumis, f, ensure_ascii=False, indent=4)
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(self.bangumis_file):
                try:
                    shutil.copy2(self.bangumis_file, f"{self.bangumis_file}.bak")
                except Exception:
                    pass
            os.replace(tmp_path, self.bangumis_file)
            logger.debug(
                f"bangumis.json 已保存 | path={self.bangumis_file} entries={len(self.bangumis)}"
            )
        except Exception:
            logger.exception(f"保存 bangumis.json 失败 | path={self.bangumis_file}")
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    # ── Tag 过滤工具 ──────────────────────────────────────────────────────────

    _TAG_NOISE = re.compile(
        r"^(\d{4}年?\d{0,2}月?|TV|OVA|OAD|WEB|BD|日本|中国|中文|\d{4})$", re.IGNORECASE
    )

    @staticmethod
    def _calc_rating_line(rating: dict | None) -> str:
        """
        从 bgm.tv rating 字段计算评分行。
        格式：评分： 8.123 ± 1.456（口味统一）
        标准差评价：
          < 1.0  → 口味统一
          < 1.5  → 略有争议
          < 2.0  → 评价分歧
          >= 2.0 → 强烈争议
        """
        if not rating or not isinstance(rating, dict):
            return ""
        score = rating.get("score")
        count_dict = rating.get("count") or {}
        if not score:
            return ""
        try:
            score_f = float(score)
        except Exception:
            return ""
        # 加权标准差
        total_votes = 0
        weighted_sum = 0.0
        weighted_sq_sum = 0.0
        for k, v in count_dict.items():
            try:
                val = int(k)
                cnt = int(v)
            except Exception:
                continue
            total_votes += cnt
            weighted_sum += val * cnt
            weighted_sq_sum += val * val * cnt
        if total_votes > 0:
            mean = weighted_sum / total_votes
            variance = weighted_sq_sum / total_votes - mean * mean
            std = max(0.0, variance) ** 0.5
        else:
            std = 0.0
        if std < 1.0:
            std_label = "口味统一"
        elif std < 1.5:
            std_label = "略有争议"
        elif std < 2.0:
            std_label = "评价分歧"
        else:
            std_label = "强烈争议"
        return f"评分： {score_f:.3f} ± {std:.3f}（{std_label}）"

    @classmethod
    def _filter_bgm_tags(
        cls, raw_tags: list, top_n: int = 8, min_count: int = 50
    ) -> list[str]:
        """
        从 bgm.tv tags 列表中提取高质量标签。
        - 按 count 降序
        - 过滤纯年份/月份/平台噪声
        - 取前 top_n 个
        """
        if not isinstance(raw_tags, list):
            return []
        filtered: list[str] = []
        for t in sorted(raw_tags, key=lambda x: x.get("count", 0), reverse=True):
            name = str(t.get("name") or "").strip()
            count = int(t.get("count") or 0)
            if not name or count < min_count:
                continue
            if cls._TAG_NOISE.match(name):
                continue
            filtered.append(name)
            if len(filtered) >= top_n:
                break
        return filtered

    def add_bangumi(
        self,
        bgm_id: int | str,
        mikan_id: int | str,
        mainname: str | None = None,
        nametag: list[str] | None = None,
        subs: list[str] | None = None,
        sub: str | None = None,
        sublang: list[str] | None = None,
        format: list[str] | None = None,
        extinf: list[str] | None = None,
        ep: int | None = None,
        bgm_tags: list[str] | None = None,
        subgroup_id: str | None = None,
        bgm_data: dict | None = None,
    ) -> None:
        """添加番剧到列表（持久化到 data/bangumis.json）。"""
        try:
            bgm_id_str = str(int(str(bgm_id).strip()))
        except Exception:
            bgm_id_str = str(bgm_id).strip()

        try:
            mikan_id_int = int(str(mikan_id).strip())
        except Exception:
            mikan_id_int = 0

        try:
            ep_int = int(ep) if ep is not None else 0
        except Exception:
            ep_int = 0

        # subs 优先，兼容旧 sub 字符串
        if subs is None:
            subs = [(sub or "").strip()] if (sub or "").strip() else []
        subs = [s.strip() for s in subs if s.strip()]

        bgm_info = bgm_data or {}
        aliases = bgm_info.get("aliases") or []
        alias_count = bgm_info.get("alias_count")
        if not isinstance(alias_count, int):
            alias_count = len(aliases) if isinstance(aliases, list) else 0
        new_entry = {
            "bgmid": bgm_id_str,
            "mikanid": mikan_id_int,
            "mainname": (mainname or f"番剧{bgm_id_str}").strip(),
            "nametag": nametag or [],
            "bgm_tags": bgm_tags or [],
            "aliases": aliases if isinstance(aliases, list) else [],
            "alias_count": alias_count,
            "subs": subs,
            "sub": subs[0] if subs else "",
            "sublang": sublang or ["CHS"],
            "format": format or ["MP4", "H264", "AAC"],
            "extinf": extinf or [],
            "ep": ep_int,
            "epid": [],
            "nowep": 0,
            "active": True,
            "last_sent_hash": "",
            "added_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "subgroup_id": (subgroup_id or "").strip(),
        }
        self.bangumis[bgm_id_str] = self._migrate_entry(new_entry)
        self._save_bangumis()

    async def refresh_bgm_tags_for_all(
        self, delay_seconds: float = 0.5
    ) -> tuple[int, int]:
        """重新从 bgm.tv 拉取 tags，为所有番剧刷新 bgm_tags。

        返回 (成功数量, 失败数量)。为防止触发限流，每个条目之间会 sleep 一小段时间。
        """
        ok = 0
        fail = 0
        for bgm_id, entry in list(self.bangumis.items()):
            try:
                info = await self.get_bangumi_info(bgm_id)
                if not info:
                    logger.warning(
                        f"refresh_bgm_tags_for_all: 获取 Bangumi 信息失败 | bgm_id={bgm_id}"
                    )
                    fail += 1
                    continue
                raw_tags = info.get("tags") or []
                tags = self._filter_bgm_tags(raw_tags, top_n=8, min_count=50)
                entry["bgm_tags"] = tags
                logger.info(f"刷新 bgm_tags 成功 | bgm_id={bgm_id} tags={tags}")
                ok += 1
            except Exception:
                logger.exception(f"刷新 bgm_tags 失败 | bgm_id={bgm_id}")
                fail += 1
            if delay_seconds > 0:
                await asyncio.sleep(delay_seconds)
        self._save_bangumis()
        return ok, fail

    async def refresh_all_name_tags_and_localization(
        self,
        bot,
        file_channel,
        radio_channel=None,
        delay_seconds: float = 0.7,
    ) -> tuple[int, int]:
        """为所有番剧刷新名称标签、本地名称，并回刷频道消息。"""
        ok = 0
        fail = 0
        for bgm_id, entry in list(self.bangumis.items()):
            try:
                bgm_data = await self.get_bangumi_info(bgm_id)
                if not bgm_data:
                    logger.warning(
                        f"refresh_all_name_tags_and_localization: 获取 Bangumi 信息失败 | bgm_id={bgm_id}"
                    )
                    fail += 1
                    continue

                aliases_changed = self.sync_aliases_from_bgm(entry, bgm_data)
                localized_name = (
                    str(bgm_data.get("name_cn") or "").strip()
                    or str(bgm_data.get("name") or "").strip()
                )
                if localized_name and entry.get("mainname") != localized_name:
                    entry["mainname"] = localized_name

                name_priority = self._name_priority_list(bgm_data, entry)
                entry["nametag"] = name_priority
                self._save_bangumis()

                if file_channel:
                    await self.refresh_file_channel_titles(
                        bot, file_channel, str(bgm_id), bgm_data, entry
                    )

                if radio_channel:
                    await self.refresh_radio_titles(
                        bot, radio_channel, file_channel, str(bgm_id), bgm_data, entry
                    )

                logger.info(
                    f"刷新名称标签与本地化成功 | bgm_id={bgm_id} aliases_changed={aliases_changed} mainname={entry.get('mainname', '')!r}"
                )
                ok += 1
            except Exception:
                logger.exception(f"刷新名称标签与本地化失败 | bgm_id={bgm_id}")
                fail += 1
            if delay_seconds > 0:
                await asyncio.sleep(delay_seconds)
        return ok, fail

    def update_bangumi(self, bgm_id: str, field: str, value: Any) -> bool:
        """更新番剧指定字段。返回 True 表示成功。"""
        key = str(bgm_id).strip()
        if key not in self.bangumis:
            logger.warning(f"update_bangumi: 未找到番剧 {key}")
            return False
        self.bangumis[key][field] = value
        self._save_bangumis()
        logger.info(f"更新番剧 {key} 字段 {field} = {value!r}")
        return True

    def update_aliases(self, bgm_id: str, aliases: list[dict[str, str]]) -> bool:
        """更新别名列表并同步 alias_count。"""
        key = str(bgm_id).strip()
        if key not in self.bangumis:
            logger.warning(f"update_aliases: 未找到番剧 {key}")
            return False

        normalized_aliases: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in aliases:
            if not isinstance(item, dict):
                continue
            alias_key = _normalize_alias_key(item.get("key") or "")
            if not alias_key:
                continue
            norm = alias_key.casefold()
            if norm in seen:
                continue
            seen.add(norm)
            normalized_aliases.append(
                {"key": alias_key, "value": str(item.get("value") or "").strip()}
            )

        self.bangumis[key]["aliases"] = normalized_aliases
        self.bangumis[key]["alias_count"] = max(
            len(normalized_aliases),
            int(self.bangumis[key].get("alias_count") or 0),
        )
        self._save_bangumis()
        logger.info(f"更新番剧 {key} aliases | count={len(normalized_aliases)}")
        return True

    @staticmethod
    def _name_priority_list(bgm_data: dict, entry: dict) -> list[str]:
        names: list[str] = []
        for raw in [bgm_data.get("name_cn"), bgm_data.get("name")]:
            text = str(raw or "").strip()
            if text and text not in names:
                names.append(text)

        aliases = entry.get("aliases") or bgm_data.get("aliases") or []
        if isinstance(aliases, list):
            for item in aliases:
                if not isinstance(item, dict):
                    continue
                value = str(item.get("value") or "").strip()
                if not value:
                    continue
                if value not in names:
                    names.append(value)
        return names

    @staticmethod
    def _build_name_tags(bgm_data: dict, entry: dict) -> str:
        parts: list[str] = []
        for name in BangumiService._name_priority_list(bgm_data, entry):
            tok = _make_hashtag_token(name)
            if tok and f"#{tok}" not in parts:
                parts.append(f"#{tok}")
        return " ".join(parts)

    @staticmethod
    def _build_radio_name_line(bgm_data: dict, entry: dict) -> str:
        finished = bool(entry.get("finished_notified"))
        finished_mark = " 【已完结】" if finished else ""
        return (
            f"名称： {BangumiService._build_name_tags(bgm_data, entry)}{finished_mark}"
        )

    @staticmethod
    def _resolve_real_filename(
        got_name: str, got_path: str = "", fallback_title: str = ""
    ) -> str:
        """统一提取下载后得到的真实视频文件名（不带本地冲突时间戳，补齐扩展名）。"""
        raw = os.path.basename((got_name or "").strip())
        path_base = os.path.basename((got_path or "").strip())
        if not raw:
            raw = path_base or (fallback_title or "").strip()
        if raw and path_base:
            _, raw_ext = os.path.splitext(raw)
            _, path_ext = os.path.splitext(path_base)
            if not raw_ext and path_ext:
                raw = f"{raw}{path_ext}"
        return raw

    @staticmethod
    def _build_file_channel_body(
        bgm_id: str,
        name_tags: str,
        ep: int,
        fin_tag: str,
        sub_tag: str,
        lang_tags: str,
        season_text: str,
        fmt_tags: str,
        tag_line: str,
        original_name: str,
    ) -> str:
        return (
            f"名称： {name_tags}\n"
            f"集数：{ep}{fin_tag}\n"
            f"字幕组： {sub_tag}\n"
            f"语言： {lang_tags}\n"
            f"时间： {season_text}\n"
            f"格式： {fmt_tags}\n"
            + (f"标签： {tag_line}\n" if tag_line else "")
            + f"Bangumi：https://bgm.tv/subject/{bgm_id}\n"
            f"原始名称：{original_name}"
        )

    def sync_aliases_from_bgm(self, entry: dict, bgm_data: dict) -> bool:
        """按 alias_count 增量同步 aliases。返回是否有更新。"""
        remote_aliases = bgm_data.get("aliases") or []
        if not isinstance(remote_aliases, list):
            remote_aliases = []
        remote_count = bgm_data.get("alias_count")
        if not isinstance(remote_count, int):
            remote_count = len(remote_aliases)

        local_aliases = entry.get("aliases") or []
        if not isinstance(local_aliases, list):
            local_aliases = []
        local_count = entry.get("alias_count")
        if not isinstance(local_count, int):
            local_count = len(local_aliases)

        if remote_count <= local_count and local_aliases:
            return False

        seen = {
            _normalize_alias_key(item.get("key") or "").casefold()
            for item in local_aliases
            if isinstance(item, dict) and _normalize_alias_key(item.get("key") or "")
        }
        changed = False
        for item in remote_aliases:
            if not isinstance(item, dict):
                continue
            alias_key = _normalize_alias_key(item.get("key") or "")
            if not alias_key:
                continue
            norm = alias_key.casefold()
            if norm in seen:
                continue
            seen.add(norm)
            local_aliases.append({"key": alias_key, "value": alias_key})
            changed = True

        if changed or remote_count != local_count:
            entry["aliases"] = local_aliases
            entry["alias_count"] = max(remote_count, len(local_aliases))
            return True
        return False

    def remove_bangumi(self, bgm_id: str) -> str | None:
        key = str(bgm_id).strip()
        if key not in self.bangumis:
            logger.warning(f"番剧 {key} 不存在")
            return None
        name = (
            self.bangumis[key].get("mainname") or self.bangumis[key].get("name") or key
        )
        del self.bangumis[key]
        self._save_bangumis()
        return name

    def get_all_bangumis(self) -> dict[str, dict]:
        return self.bangumis

    async def refresh_file_channel_titles(
        self,
        bot,
        file_channel,
        bgm_id: str,
        bgm_data: dict,
        entry: dict,
        updated_fields: set[str] | None = None,
    ) -> None:
        """回刷文件频道标题。

        updated_fields 非空时，只用条目当前值重算这些字段对应的标签；
        为空时沿用消息里记录的历史快照（改名/别名场景不碰字幕组和格式）。
        """
        if not file_channel:
            return
        ep_meta = entry.get("ep_message_meta") or {}
        ep_message_ids = entry.get("ep_message_ids") or {}
        if not isinstance(ep_meta, dict) or not ep_meta:
            return

        fields = set(updated_fields or ())
        name_tags = self._build_name_tags(bgm_data, entry)
        ep_count = int(entry.get("ep") or bgm_data.get("episodes") or 0)
        subs_list = entry.get("subs") or ([entry["sub"]] if entry.get("sub") else [])
        cur_sub_tag = ""
        if subs_list:
            tok = _make_hashtag_token(subs_list[0])
            cur_sub_tag = f"#{tok}" if tok else ""
        cur_lang_tags = " ".join(
            f"#{tok}"
            for tok in (_make_hashtag_token(x) for x in (entry.get("sublang") or []))
            if tok
        )
        cur_fmt_tags = " ".join(
            f"#{tok}"
            for tok in (_make_hashtag_token(x) for x in (entry.get("format") or []))
            if tok
        )
        meta_dirty = False
        try:
          for ep_str, meta in list(ep_meta.items()):
            if not isinstance(meta, dict):
                continue
            message_id = meta.get("message_id") or ep_message_ids.get(str(ep_str))
            kind = meta.get("kind") or "caption"
            if not message_id:
                continue
            try:
                message_id = int(message_id)
                ep_num = int(ep_str)
            except Exception:
                continue

            fin_tag = str(meta.get("fin_tag") or "")
            sub_tag = str(meta.get("sub_tag") or "")
            lang_tags = str(meta.get("lang_tags") or "")
            fmt_tags = str(meta.get("fmt_tags") or "")
            if "ep" in fields or "nowep" in fields:
                fin_tag = " #fin" if ep_count and ep_num >= ep_count else ""
            if fields & {"sub", "subs"}:
                sub_tag = cur_sub_tag
            if "sublang" in fields:
                lang_tags = cur_lang_tags
            if "format" in fields:
                fmt_tags = cur_fmt_tags
            if fields:
                # 把重算结果写回快照，避免下一次回刷又退回旧值
                for key, val in (
                    ("fin_tag", fin_tag),
                    ("sub_tag", sub_tag),
                    ("lang_tags", lang_tags),
                    ("fmt_tags", fmt_tags),
                ):
                    if meta.get(key) != val:
                        meta[key] = val
                        meta_dirty = True
            body = self._build_file_channel_body(
                bgm_id=str(bgm_id),
                name_tags=name_tags,
                ep=ep_num,
                fin_tag=fin_tag,
                sub_tag=sub_tag,
                lang_tags=lang_tags,
                season_text=str(meta.get("season_text") or ""),
                fmt_tags=fmt_tags,
                tag_line=str(meta.get("tag_line") or ""),
                original_name=str(meta.get("original_name") or ""),
            )
            try:
                await self.edit_file_channel_title(
                    bot,
                    file_channel,
                    message_id=message_id,
                    kind=kind,
                    body=body,
                    bgm_id=str(bgm_id),
                    ep=str(ep_str),
                )
            except Exception:
                logger.exception(
                    f"回刷文件频道单集标题失败，继续处理后续集数 | bgm_id={bgm_id} ep={ep_str} msg_id={message_id}"
                )
        finally:
            if meta_dirty:
                self._save_bangumis()

    async def edit_file_channel_title(
        self,
        bot,
        file_channel,
        message_id: int,
        kind: str,
        body: str,
        bgm_id: str = "",
        ep: str = "",
    ) -> None:
        """主动编辑文件频道单条消息标题。"""
        try:
            if kind == "text":
                await bot.edit_message_text(
                    body,
                    chat_id=file_channel,
                    message_id=message_id,
                    disable_web_page_preview=True,
                )
            else:
                await bot.edit_message_caption(
                    chat_id=file_channel,
                    message_id=message_id,
                    caption=body,
                )
        except Exception as exc:
            if "message is not modified" in str(exc):
                logger.debug(f"文件频道标题未变化，跳过 | msg_id={message_id}")
                return
            logger.exception(
                f"编辑文件频道标题失败 | bgm_id={bgm_id} ep={ep} msg_id={message_id}"
            )
            raise

    async def refresh_radio_titles(
        self, bot, radio_channel, file_channel, bgm_id: str, bgm_data: dict, entry: dict
    ) -> None:
        """主动回刷合集频道两条消息。"""
        if not radio_channel:
            return
        episodes = await self.fetch_episodes(str(bgm_id))
        await self._push_radio_channel(
            bot,
            radio_channel,
            file_channel,
            str(bgm_id),
            bgm_data,
            entry,
            episodes,
        )

    async def edit_radio_title(
        self,
        bot,
        radio_channel,
        message_type: str,
        message_id: int,
        body: str,
        has_image: bool = False,
        bgm_id: str = "",
    ) -> None:
        """主动编辑合集频道单条消息标题。"""
        try:
            if message_type == "radio_msg1":
                if has_image:
                    await bot.edit_message_caption(
                        chat_id=radio_channel,
                        message_id=message_id,
                        caption=body,
                        parse_mode="HTML",
                    )
                else:
                    await bot.edit_message_text(
                        body,
                        chat_id=radio_channel,
                        message_id=message_id,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                    )
            else:
                await bot.edit_message_text(
                    body,
                    chat_id=radio_channel,
                    message_id=message_id,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
        except Exception:
            logger.exception(
                f"编辑合集频道标题失败 | bgm_id={bgm_id} type={message_type} msg_id={message_id}"
            )
            raise

    @staticmethod
    def _extract_magnet(row) -> tuple[str, str]:
        """
        从表格行提取磁力链接和标题。
        返回 (magnet, title)，失败时返回 ('', '')。
        Mikan 页面磁力链接可能在：
          1. td[0] input[data-magnet]
          2. td[1] a.js-magnet[data-clipboard-text]
          3. td[1] a.magnet-link-wrap href（旧版 /Home/Episode/{hash}，需拼接）
        标题在 td[1] a.magnet-link-wrap 的文字。
        """
        tds = row.select("td")
        magnet = ""
        title = ""

        # 标题
        if len(tds) > 1:
            title_a = tds[1].select_one("a.magnet-link-wrap")
            title = (
                title_a.get_text(strip=True) if title_a else tds[1].get_text(strip=True)
            )

        # 1. input[data-magnet]
        inp = row.select_one("input[data-magnet]")
        if inp:
            magnet = str(inp.get("data-magnet") or "")

        # 2. a.js-magnet[data-clipboard-text]
        if not magnet:
            js_a = row.select_one("a.js-magnet[data-clipboard-text]")
            if js_a:
                magnet = str(js_a.get("data-clipboard-text") or "")

        # 3. 旧版 a[href^='magnet']
        if not magnet:
            old_a = row.select_one("a[href^='magnet']")
            if old_a:
                magnet = str(old_a.get("href") or "")

        return magnet, title

    async def _process_torrent_row(
        self,
        row,
        bgm_id: str,
        info: dict,
        qbittorrent_service,
        pikpak_service,
        bot,
        radio_channel,
        file_channel,
        defer_retry: bool = False,
    ) -> bool:
        """处理单行种子数据。返回 True 表示已处理过该 hash（停止继续遍历）；False 表示是新条目已推送。"""
        mutated_hash = ""
        prev_last_hash = ""
        try:
            magnet, title = self._extract_magnet(row)
            if not magnet:
                return False

            # 兼容 SHA1（40位）和 SHA256（64位）btih hash
            match = re.search(r"btih:([0-9a-fA-F]{40,64})", magnet, re.IGNORECASE)
            if not match:
                logger.debug(f"行无有效 btih hash，跳过 | title={title!r}")
                return False
            torrent_hash = match.group(1).upper()

            if torrent_hash in (self.bangumis.get(str(bgm_id), {}).get("bad_hashes") or []):
                logger.debug(f"跳过已知死种 | hash={torrent_hash[:8]}…")
                return False

            if not title:
                title = "未知标题"

            if torrent_hash == (info.get("last_sent_hash") or ""):
                return True  # 已处理过，停止遍历

            entry = self.bangumis[bgm_id]
            sent_hashes: list = entry.setdefault("sent_hashes", [])
            if torrent_hash in sent_hashes:
                return False  # 已推送过的旧 hash，跳过不重复处理

            bgm_data = await self.get_bangumi_info(bgm_id)
            if not bgm_data:
                logger.error(
                    f"获取番剧信息失败，跳过推送 | bgm_id={bgm_id} name={entry.get('mainname', '?')} "
                    f"title={title!r}"
                )
                return False

            # 更新 entry：last_sent_hash + nowep 去重计数
            prev_last_hash = str(entry.get("last_sent_hash") or "")
            sent_hashes.append(torrent_hash)
            mutated_hash = torrent_hash
            entry["nowep"] = len(sent_hashes)
            # 若格式/语言偏好仍为默认值，尝试用当前标题自动补全。
            self._update_entry_from_torrent_info(entry, title)

            entry["last_sent_hash"] = torrent_hash
            if not entry.get("mainname"):
                entry["mainname"] = title.split(" ")[0]
            self._save_bangumis()

            mainname = (
                entry.get("mainname")
                or bgm_data.get("name_cn")
                or bgm_data.get("name")
                or title
            )
            ep_count = entry.get("ep") or bgm_data.get("episodes") or 0
            nowep = entry["nowep"]
            nametag = entry.get("nametag") or []
            subs_list = entry.get("subs") or (
                [entry["sub"]] if entry.get("sub") else []
            )
            sub = subs_list[0] if subs_list else ""  # 用于 caption 显示
            sublang = entry.get("sublang") or ["CHS"]
            fmt_list = entry.get("format") or ["MP4", "H264", "AAC"]
            year = (bgm_data.get("air_date") or "").split("-")[0]
            season = bgm_data.get("season") or ""
            season_text = f"#{year}年{season}季" if year and season else ""

            # ── 下载：qBittorrent 优先，失败才用 PikPak 兜底 ─────────────────
            # PikPak 有账号风控与配额成本，只有 qBT 确实拿不到文件时才动用。
            file_msg_id = 0
            got_path = ""
            got_name = ""
            pikpak_enabled = self.pikpak_enabled and pikpak_service is not None

            if qbittorrent_service:
                await asyncio.to_thread(qbittorrent_service.add_torrent, magnet)
                ok, file_path, filename = await self._wait_for_download(
                    torrent_hash, qbittorrent_service
                )
                if ok and file_path and os.path.exists(file_path):
                    got_path, got_name = file_path, filename
                    self._update_entry_from_torrent_info(entry, filename)
                    await asyncio.to_thread(
                        qbittorrent_service.delete_torrent,
                        torrent_hash,
                        False,
                    )
                else:
                    logger.warning(
                        f"qBittorrent 未取到文件 | hash={torrent_hash[:8]}… "
                        f"pikpak_enabled={pikpak_enabled}"
                    )
                    try:
                        await asyncio.to_thread(
                            qbittorrent_service.delete_torrent,
                            torrent_hash,
                            True,
                        )
                    except Exception:
                        logger.exception("清理失败种子异常")

            if not got_path and pikpak_enabled:
                logger.info(
                    f"qBittorrent 未拿到文件，改用 PikPak 兜底 | "
                    f"hash={torrent_hash[:8]}…"
                )
                got_path, got_name = await self._fetch_via_pikpak(
                    pikpak_service, row, magnet, title
                )

            if got_path and os.path.exists(got_path):
                real_name = self._resolve_real_filename(got_name, got_path, title)
                self._update_entry_from_torrent_info(entry, real_name)
                sublang = entry.get("sublang") or sublang
                fmt_list = entry.get("format") or fmt_list
                file_msg_id = await self._upload_video_to_file_channel(
                    bot,
                    file_channel,
                    got_path,
                    real_name,
                    bgm_id,
                    bgm_data,
                    entry,
                    nowep,
                    ep_count,
                    mainname,
                    nametag,
                    sub,
                    sublang,
                    fmt_list,
                    season_text,
                    title,
                )
                try:
                    os.remove(got_path)
                    logger.info(f"本地文件已删除 | path={got_path}")
                except Exception:
                    logger.exception(f"删除本地文件失败 | path={got_path}")
                if not file_msg_id:
                    logger.warning(
                        f"视频上传失败，回滚进度并加入重试队列 | bgm_id={bgm_id} hash={torrent_hash[:8]}…"
                    )
                    if not defer_retry:
                        self._enqueue_retry(
                            bgm_id,
                            magnet,
                            title,
                            self._extract_keepshare_link(row),
                        )
                    else:
                        if torrent_hash in sent_hashes:
                            sent_hashes.remove(torrent_hash)
                        entry["nowep"] = len(sent_hashes)
                        if entry.get("last_sent_hash") == torrent_hash:
                            entry["last_sent_hash"] = sent_hashes[-1] if sent_hashes else ""
                        self._save_bangumis()
                    return False
            elif not qbittorrent_service and not pikpak_enabled:
                # 既没有 qBT 也没开 PikPak：只能发文字占位
                file_msg_id = await self._send_file_channel_text(
                    bot,
                    file_channel,
                    bgm_id,
                    bgm_data,
                    entry,
                    nowep,
                    ep_count,
                    mainname,
                    nametag,
                    sub,
                    sublang,
                    fmt_list,
                    season_text,
                    title,
                )
            else:
                logger.warning(
                    f"qBittorrent 与 PikPak 都未取到文件，本集跳过 | "
                    f"hash={torrent_hash[:8]}…"
                )
                self._mark_bad_hash(bgm_id, torrent_hash)
                if not defer_retry:
                    self._enqueue_retry(
                        bgm_id,
                        magnet,
                        title,
                        self._extract_keepshare_link(row),
                    )
                else:
                    if torrent_hash in sent_hashes:
                        sent_hashes.remove(torrent_hash)
                    entry["nowep"] = len(sent_hashes)
                    if entry.get("last_sent_hash") == torrent_hash:
                        entry["last_sent_hash"] = sent_hashes[-1] if sent_hashes else ""
                    self._save_bangumis()
                return False

            # 记录文件频道消息 ID（已成功发出，异常时不再回滚）
            if file_msg_id:
                mutated_hash = ""
                ep_message_ids = entry.setdefault("ep_message_ids", {})
                ep_message_ids[str(nowep)] = file_msg_id
                self._save_bangumis()

            # ── 合集频道推送 ───────────────────────────────────────────────────
            episodes = await self.fetch_episodes(bgm_id)
            await self._push_radio_channel(
                bot, radio_channel, file_channel, bgm_id, bgm_data, entry, episodes
            )

            logger.info(
                f"推送成功 | bgm_id={bgm_id} name={mainname!r} ep={nowep}/{ep_count} "
                f"hash={torrent_hash[:8]}… title={title!r}"
            )

            # ── 完结检测 ────────────────────────────────────────────────────
            if (
                ep_count > 0
                and nowep >= ep_count
                and not entry.get("finished_notified")
            ):
                entry["finished_notified"] = True
                self._save_bangumis()
                logger.info(
                    f"番剧完结 | bgm_id={bgm_id} name={mainname!r} nowep={nowep} ep_count={ep_count}"
                )
                # 更新 radio msg1（加完结标记）
                msg1_id = entry.get("radio_msg1_id") or 0
                if msg1_id:
                    await self._update_radio_msg1(
                        bot, radio_channel, bgm_id, bgm_data, entry, msg1_id
                    )
                # 向 admin 私信
                if getattr(self, "_admin_id", 0):
                    try:
                        await bot.send_message(
                            self._admin_id,
                            f"🎉 番剧完结通知\n"
                            f"《{mainname}》已更新至第 {nowep} 集，达到预计集数 {ep_count}，全集完结。\n"
                            f"Bangumi：https://bgm.tv/subject/{bgm_id}",
                        )
                        logger.info(
                            f"完结私信已发送 | admin={self._admin_id} bgm_id={bgm_id}"
                        )
                    except Exception:
                        logger.exception(
                            f"发送完结私信失败 | admin={self._admin_id} bgm_id={bgm_id}"
                        )

            return False  # 新条目已推送，继续遍历剩余行

        except Exception:
            if mutated_hash and bgm_id in self.bangumis:
                try:
                    entry_rb = self.bangumis[bgm_id]
                    sh = entry_rb.get("sent_hashes")
                    if isinstance(sh, list) and mutated_hash in sh:
                        sh.remove(mutated_hash)
                    entry_rb["nowep"] = len(sh) if isinstance(sh, list) else 0
                    if entry_rb.get("last_sent_hash") == mutated_hash:
                        entry_rb["last_sent_hash"] = prev_last_hash or (sh[-1] if sh else "")
                    self._save_bangumis()
                    logger.warning(
                        f"异常回滚进度 | bgm_id={bgm_id} hash={mutated_hash[:8]}…"
                    )
                except Exception:
                    logger.exception(f"异常回滚进度失败 | bgm_id={bgm_id}")
            title_safe = ""
            try:
                tds = row.select("td")
                title_safe = (
                    tds[1].get_text(strip=True) if len(tds) > 1 else "(无法获取标题)"
                )
            except Exception:
                pass
            logger.exception(
                f"处理种子行失败 | bgm_id={bgm_id} name={info.get('mainname', '?')} title={title_safe!r}"
            )
            return False

    async def fetch_rss_updates(
        self,
        bgm_id: str,
        info: dict,
        qbittorrent_service,
        pikpak_service,
        bot,
        radio_channel,
        file_channel,
    ) -> None:
        """
        通过 Mikan RSS Feed 检查单个番剧更新。
        RSS URL: https://mikanani.me/RSS/Bangumi?bangumiId={mikan_id}&subgroupid={subgroup_id}
        """
        import xml.etree.ElementTree as ET

        mikan_id = info.get("mikanid") or info.get("mikan_id")
        subgroup_id = info.get("subgroup_id") or ""
        if not mikan_id:
            logger.warning(f"RSS 检查跳过：未配置 mikan_id | bgm_id={bgm_id}")
            return
        url = f"https://mikanani.me/RSS/Bangumi?bangumiId={mikan_id}"
        if subgroup_id:
            url += f"&subgroupid={subgroup_id}"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        timeout = aiohttp.ClientTimeout(total=20)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status != 200:
                        logger.warning(
                            f"RSS 请求失败 | bgm_id={bgm_id} mikan_id={mikan_id} status={resp.status}"
                        )
                        return
                    xml_text = await resp.text()
        except asyncio.TimeoutError:
            logger.error(
                f"RSS 请求超时 | bgm_id={bgm_id} mikan_id={mikan_id} url={url}"
            )
            return
        except Exception:
            logger.exception(
                f"RSS 请求异常 | bgm_id={bgm_id} mikan_id={mikan_id} url={url}"
            )
            return

        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            logger.error(f"RSS XML 解析失败 | bgm_id={bgm_id} mikan_id={mikan_id}")
            return

        ns = {"torrent": "https://mikanani.me/0.1/"}
        items = root.findall(".//item")
        if not items:
            logger.debug(f"RSS 无新条目 | bgm_id={bgm_id} mikan_id={mikan_id}")
            return

        logger.info(
            f"RSS 获取到 {len(items)} 条目 | bgm_id={bgm_id} mikan_id={mikan_id}"
        )

        # 构造伪 BeautifulSoup row 不现实，改为直接从 RSS item 提取 magnet 并调用精简处理逻辑
        sent_hashes: list = info.setdefault("sent_hashes", [])
        last_hash = info.get("last_sent_hash") or ""

        for item in items:
            # 提取磁力链接：<enclosure url="magnet:..."> 或 <link>
            magnet = ""
            enclosure = item.find("enclosure")
            if enclosure is not None:
                magnet = str(enclosure.get("url") or "")
            if not magnet:
                link = item.find("link")
                if link is not None and link.text:
                    magnet = link.text.strip()
            if not magnet or not magnet.startswith("magnet:"):
                # 尝试 torrent:link
                tl = item.find("torrent:link", ns)
                if tl is not None and tl.text:
                    magnet = tl.text.strip()
            if not magnet:
                continue

            match = re.search(r"btih:([0-9a-fA-F]{40,64})", magnet, re.IGNORECASE)
            if not match:
                continue
            torrent_hash = match.group(1).upper()

            if torrent_hash == last_hash:
                logger.debug(
                    f"RSS: 遇到已处理 hash，停止 | bgm_id={bgm_id} hash={torrent_hash[:8]}…"
                )
                break
            if torrent_hash in sent_hashes:
                continue

            title_el = item.find("title")
            title = (
                title_el.text.strip()
                if title_el is not None and title_el.text
                else "未知标题"
            )

            # 过滤字幕组（软过滤：subs 列表中任意一个匹配即通过）
            rss_subs = info.get("subs") or ([info["sub"]] if info.get("sub") else [])
            rss_subs_lower = [s.strip().lower() for s in rss_subs if s.strip()]
            if rss_subs_lower and not any(s in title.lower() for s in rss_subs_lower):
                logger.debug(
                    f"RSS: 标题不含任何字幕组过滤词，跳过 | subs={rss_subs_lower} title={title!r}"
                )
                continue
            sub = rss_subs[0] if rss_subs else ""  # 用于 caption 显示

            logger.info(
                f"RSS 发现新集 | bgm_id={bgm_id} title={title!r} hash={torrent_hash[:8]}…"
            )

            # 先获取番剧元数据，失败时不提前写入进度，避免永久跳集
            bgm_data = await self.get_bangumi_info(bgm_id)
            if not bgm_data:
                logger.error(f"RSS: 获取番剧信息失败 | bgm_id={bgm_id}")
                continue

            sent_hashes.append(torrent_hash)
            info["nowep"] = len(sent_hashes)
            info["last_sent_hash"] = torrent_hash
            self._save_bangumis()

            mainname = (
                info.get("mainname")
                or bgm_data.get("name_cn")
                or bgm_data.get("name")
                or title
            )
            ep_count = info.get("ep") or bgm_data.get("episodes") or 0
            nowep = info["nowep"]
            nametag = info.get("nametag") or []
            sublang = info.get("sublang") or ["CHS"]
            fmt_list = info.get("format") or ["MP4", "H264", "AAC"]
            year = (bgm_data.get("air_date") or "").split("-")[0]
            season = bgm_data.get("season") or ""
            season_text = f"#{year}年{season}季" if year and season else ""

            file_msg_id = 0
            got_path = ""
            got_name = ""
            pikpak_enabled = self.pikpak_enabled and pikpak_service is not None

            if qbittorrent_service:
                await asyncio.to_thread(qbittorrent_service.add_torrent, magnet)
                dl_ok, file_path, filename = await self._wait_for_download(
                    torrent_hash, qbittorrent_service
                )
                if dl_ok and file_path and os.path.exists(file_path):
                    got_path, got_name = file_path, filename
                    await asyncio.to_thread(
                        qbittorrent_service.delete_torrent,
                        torrent_hash,
                        False,
                    )
                else:
                    logger.warning(
                        f"RSS: qBT 未取到文件 | bgm_id={bgm_id} "
                        f"hash={torrent_hash[:8]}…"
                    )
                    try:
                        await asyncio.to_thread(
                            qbittorrent_service.delete_torrent,
                            torrent_hash,
                            True,
                        )
                    except Exception:
                        logger.exception("RSS: 清理失败种子异常")

            if not got_path and pikpak_enabled:
                logger.info(f"RSS: qBT 未拿到文件，改用 PikPak 兜底 | bgm_id={bgm_id}")
                got_path, got_name = await self._fetch_via_pikpak(
                    pikpak_service, None, magnet, title
                )

            if got_path and os.path.exists(got_path):
                real_name = self._resolve_real_filename(got_name, got_path, title)
                self._update_entry_from_torrent_info(info, real_name)
                sublang = info.get("sublang") or sublang
                fmt_list = info.get("format") or fmt_list
                file_msg_id = await self._upload_video_to_file_channel(
                    bot,
                    file_channel,
                    got_path,
                    real_name,
                    bgm_id,
                    bgm_data,
                    info,
                    nowep,
                    ep_count,
                    mainname,
                    nametag,
                    sub,
                    sublang,
                    fmt_list,
                    season_text,
                    title,
                )
                try:
                    os.remove(got_path)
                except Exception:
                    logger.exception(f"RSS: 删除本地文件失败 | path={got_path}")
                if not file_msg_id:
                    logger.warning(
                        f"RSS: 视频上传失败，入重试队列 | bgm_id={bgm_id} hash={torrent_hash[:8]}…"
                    )
                    self._enqueue_retry(bgm_id, magnet, title)
                    continue
            elif not qbittorrent_service and not pikpak_enabled:
                file_msg_id = await self._send_file_channel_text(
                    bot,
                    file_channel,
                    bgm_id,
                    bgm_data,
                    info,
                    nowep,
                    ep_count,
                    mainname,
                    nametag,
                    sub,
                    sublang,
                    fmt_list,
                    season_text,
                    title,
                )
            else:
                logger.warning(
                    f"RSS: qBT 与 PikPak 都未取到文件 | bgm_id={bgm_id}"
                )
                self._enqueue_retry(bgm_id, magnet, title)
                continue

            if file_msg_id:
                ep_message_ids = info.setdefault("ep_message_ids", {})
                ep_message_ids[str(nowep)] = file_msg_id
                self._save_bangumis()

            episodes = await self.fetch_episodes(bgm_id)
            await self._push_radio_channel(
                bot, radio_channel, file_channel, bgm_id, bgm_data, info, episodes
            )

            logger.info(
                f"RSS 推送成功 | bgm_id={bgm_id} name={mainname!r} ep={nowep}/{ep_count}"
            )

            # 完结检测
            if ep_count > 0 and nowep >= ep_count and not info.get("finished_notified"):
                info["finished_notified"] = True
                self._save_bangumis()
                logger.info(f"RSS: 番剧完结 | bgm_id={bgm_id} name={mainname!r}")
                msg1_id = info.get("radio_msg1_id") or 0
                if msg1_id:
                    await self._update_radio_msg1(
                        bot, radio_channel, bgm_id, bgm_data, info, msg1_id
                    )
                if self._admin_id:
                    try:
                        await bot.send_message(
                            self._admin_id,
                            f"🎉 番剧完结通知\n"
                            f"《{mainname}》已更新至第 {nowep} 集，全集完结。\n"
                            f"Bangumi：https://bgm.tv/subject/{bgm_id}",
                        )
                    except Exception:
                        logger.exception(f"RSS: 发送完结私信失败 | bgm_id={bgm_id}")

    async def check_all_rss_updates(
        self, qbittorrent_service, pikpak_service, bot, radio_channel, file_channel
    ) -> None:
        """RSS 模式：并发检查所有 active 番剧的 RSS 更新。"""
        lock = self._get_check_lock()
        if lock.locked():
            logger.info("上一轮检查尚未完成，跳过本次 RSS 检查")
            return
        async with lock:
            await self._check_all_rss_updates_impl(
                qbittorrent_service, pikpak_service, bot, radio_channel, file_channel
            )

    async def _check_all_rss_updates_impl(
        self, qbittorrent_service, pikpak_service, bot, radio_channel, file_channel
    ) -> None:
        logger.info("开始 RSS 检查所有番剧更新...")
        # 先处理重试队列
        for bgm_id, info in list(self.bangumis.items()):
            if info.get("retry_queue"):
                await self._process_retry_queue(
                    bgm_id,
                    info,
                    qbittorrent_service,
                    pikpak_service,
                    bot,
                    radio_channel,
                    file_channel,
                )
        tasks = []
        for bgm_id, info in self.bangumis.items():
            if not info.get("active", info.get("enabled", True)):
                continue
            tasks.append(
                self.fetch_rss_updates(
                    bgm_id,
                    info,
                    qbittorrent_service,
                    pikpak_service,
                    bot,
                    radio_channel,
                    file_channel,
                )
            )
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for res in results:
                if isinstance(res, Exception):
                    logger.error(f"RSS 单番检查异常: {res!r}")
        logger.info("RSS 检查完成")

    async def _check_single_bangumi_by_id(
        self,
        bgm_id: str,
        qbittorrent_service,
        pikpak_service,
        bot,
        radio_channel,
        file_channel,
    ) -> None:
        """按 bgm_id 检查单个番剧更新（供外部调用）。"""
        info = self.bangumis.get(str(bgm_id))
        if not info:
            logger.warning(f"_check_single_bangumi_by_id: 未找到番剧 {bgm_id}")
            return
        async with aiohttp.ClientSession() as session:
            await self._check_single_bangumi(
                session,
                str(bgm_id),
                info,
                qbittorrent_service,
                pikpak_service,
                bot,
                radio_channel,
                file_channel,
            )

    _RETRY_DELAYS = [0, 1800, 7200]  # 立即, 30min, 2h（秒）
    _RETRY_MAX = 3

    def _mark_bad_hash(self, bgm_id: str, torrent_hash: str) -> None:
        """记录判定为死种的 hash，后续轮次跳过。"""
        entry = self.bangumis.get(str(bgm_id))
        if not entry:
            return
        bad: list = entry.setdefault("bad_hashes", [])
        if torrent_hash not in bad:
            bad.append(torrent_hash)
            if len(bad) > 200:
                del bad[: len(bad) - 200]
            logger.info(f"记录死种 | bgm_id={bgm_id} hash={torrent_hash[:8]}…")

    async def _upload_retried_episode(
        self,
        bgm_id,
        entry: dict,
        torrent_hash: str,
        title: str,
        file_path: str,
        filename: str,
        bot,
        radio_channel,
        file_channel,
    ) -> int:
        """重试拿到文件后补做上传与状态推进。

        原先重试成功只是把条目移出队列，文件既不传也不记账，
        等于这一集被静默丢掉。
        """
        try:
            bgm_data = await self.get_bangumi_info(str(bgm_id)) or {}
        except Exception:
            logger.exception(f"重试上传：获取番剧信息失败 | bgm_id={bgm_id}")
            bgm_data = {}

        try:
            ti = parse_torrent_title(title)
            ep_no = ti.ep_start if 0 < ti.ep_start < 1000 else int(entry.get("nowep") or 1)
        except Exception:
            ep_no = int(entry.get("nowep") or 1)

        ep_count = entry.get("ep") or bgm_data.get("episodes") or 0
        mainname = (
            entry.get("mainname")
            or bgm_data.get("name_cn")
            or bgm_data.get("name")
            or title
        )
        nametag = entry.get("nametag") or []
        subs_list = entry.get("subs") or (
            [entry["sub"]] if entry.get("sub") else []
        )
        real_name = self._resolve_real_filename(filename, file_path, title)
        self._update_entry_from_torrent_info(entry, real_name)
        filename = real_name
        sub = subs_list[0] if subs_list else ""
        sublang = entry.get("sublang") or ["CHS"]
        fmt_list = entry.get("format") or ["MP4", "H264", "AAC"]
        year = (bgm_data.get("air_date") or "").split("-")[0]
        season = bgm_data.get("season") or ""
        season_text = f"#{year}年{season}季" if year and season else ""

        msg_id = 0
        try:
            msg_id = await self._upload_video_to_file_channel(
                bot,
                file_channel,
                file_path,
                filename,
                bgm_id,
                bgm_data,
                entry,
                ep_no,
                ep_count,
                mainname,
                nametag,
                sub,
                sublang,
                fmt_list,
                season_text,
                title,
            )
        except Exception:
            logger.exception(f"重试上传文件频道失败 | bgm_id={bgm_id}")

        if not msg_id:
            try:
                os.remove(file_path)
            except Exception:
                logger.debug("清理重试文件失败")
            return 0

        sent: list = entry.setdefault("sent_hashes", [])
        if torrent_hash and torrent_hash not in sent:
            sent.append(torrent_hash)
        entry["nowep"] = max(int(entry.get("nowep") or 0), ep_no)
        if torrent_hash:
            entry["last_sent_hash"] = torrent_hash
        entry.setdefault("ep_message_ids", {})[str(ep_no)] = msg_id
        self._save_bangumis()

        try:
            episodes = await self.fetch_episodes(str(bgm_id))
            if radio_channel:
                await self._push_radio_channel(
                    bot,
                    radio_channel,
                    file_channel,
                    str(bgm_id),
                    bgm_data,
                    entry,
                    episodes,
                )
        except Exception:
            logger.exception(f"重试回刷合集频道失败 | bgm_id={bgm_id}")

        try:
            os.remove(file_path)
            logger.info(f"本地文件已删除 | path={file_path}")
        except Exception:
            logger.exception(f"删除本地文件失败 | path={file_path}")
        return msg_id

    def _enqueue_retry(
        self, bgm_id: str, magnet: str, title: str, keepshare: str = ""
    ) -> None:
        """将失败任务加入重试队列。

        进度在下载前就已写入（sent_hashes / nowep），失败时必须回滚，
        否则下一轮会直接跳过这一集，进度虚高。
        """
        entry = self.bangumis.get(str(bgm_id))
        if not entry:
            return
        m = re.search(r"btih:([0-9a-fA-F]{40,64})", magnet or "", re.IGNORECASE)
        if m:
            h = m.group(1).upper()
            sent: list = entry.get("sent_hashes") or []
            if h in sent:
                sent.remove(h)
                entry["nowep"] = max(0, int(entry.get("nowep") or 1) - 1)
                if (entry.get("last_sent_hash") or "").upper() == h:
                    entry["last_sent_hash"] = sent[-1] if sent else ""
                logger.info(
                    f"下载失败，回滚进度 | bgm_id={bgm_id} hash={h[:8]}… nowep={entry['nowep']}"
                )
        queue: list = entry.setdefault("retry_queue", [])
        # 避免同一 magnet 重复入队
        for item in queue:
            if item.get("magnet") == magnet:
                logger.debug(
                    f"重试队列已有该 magnet，跳过 | bgm_id={bgm_id} title={title!r}"
                )
                return
        from datetime import datetime as _dt

        queue.append(
            {
                "magnet": magnet,
                "title": title,
                # keepshare 链接必须跟着入队：重试时 PikPak 走分享转存是秒级，
                # 走磁力离线下载跟第一次一样会卡死种。
                "keepshare": keepshare or "",
                "retries": 0,
                "next_retry_at": _dt.now().isoformat(),
            }
        )
        self._save_bangumis()
        logger.warning(f"下载失败，已加入重试队列 | bgm_id={bgm_id} title={title!r}")

    async def _process_retry_queue(
        self,
        bgm_id: str,
        entry: dict,
        qbittorrent_service,
        pikpak_service,
        bot,
        radio_channel,
        file_channel,
    ) -> None:
        """处理单个番剧的重试队列。"""
        queue: list = entry.get("retry_queue") or []
        if not queue:
            return
        from datetime import datetime as _dt

        now = _dt.now()
        keep = []
        for item in queue:
            retries = int(item.get("retries", 0))
            next_retry_str = item.get("next_retry_at") or ""
            try:
                next_retry = _dt.fromisoformat(next_retry_str)
            except Exception:
                next_retry = now
            if now < next_retry:
                keep.append(item)  # 还没到重试时间
                continue
            if retries >= self._RETRY_MAX:
                logger.error(
                    f"重试次数已达上限，放弃 | bgm_id={bgm_id} "
                    f"title={item.get('title')!r} retries={retries}"
                )
                if self._admin_id:
                    try:
                        await bot.send_message(
                            self._admin_id,
                            f"⚠️ 下载重试失败（已放弃）\n"
                            f"番剧：{entry.get('mainname', '?')}（bgm_id={bgm_id}）\n"
                            f"标题：{item.get('title', '')}\n"
                            f"已重试 {retries} 次，不再重试。",
                        )
                    except Exception:
                        logger.exception("发送放弃通知失败")
                continue  # 丢弃该任务
            # 执行重试
            magnet = item.get("magnet") or ""
            title = item.get("title") or ""
            if self.strict_subgroup:
                keys = [
                    x.strip().lower()
                    for x in (entry.get("subs") or [])
                    if str(x).strip()
                ]
                if keys and not any(k in title.lower() for k in keys):
                    logger.info(
                        f"严格字幕组模式：丢弃非指定字幕组的重试 | bgm_id={bgm_id} "
                        f"title={title!r}"
                    )
                    continue
            logger.info(
                f"开始重试下载 | bgm_id={bgm_id} title={title!r} attempt={retries + 1}"
            )
            ok = False
            file_path = ""
            filename = ""
            torrent_hash = ""
            try:
                match = re.search(r"btih:([0-9a-fA-F]{40,64})", magnet, re.IGNORECASE)
                if not match:
                    logger.error(f"重试队列磁力链接无效 | magnet={magnet[:60]}")
                    continue
                torrent_hash = match.group(1).upper()
                # 重试同样 qBT 优先，PikPak 只做兜底
                if qbittorrent_service:
                    await asyncio.to_thread(qbittorrent_service.add_torrent, magnet)
                    dl_ok, fp, fn = await self._wait_for_download(
                        torrent_hash, qbittorrent_service
                    )
                    if dl_ok and fp and os.path.exists(fp):
                        file_path, filename = fp, fn
                        ok = True
                        try:
                            await asyncio.to_thread(
                                qbittorrent_service.delete_torrent,
                                torrent_hash,
                                False,
                            )
                        except Exception:
                            logger.exception("重试成功后清理 qBT 种子任务异常")
                    else:
                        logger.warning(
                            f"重试 qBT 下载失败 | bgm_id={bgm_id} attempt={retries + 1}"
                        )
                        try:
                            await asyncio.to_thread(
                                qbittorrent_service.delete_torrent,
                                torrent_hash,
                                True,
                            )
                        except Exception:
                            logger.exception("重试清理失败种子异常")
                if not ok:
                    use_pikpak = self.pikpak_enabled and pikpak_service is not None
                    if use_pikpak:
                        file_path, filename = await self._fetch_via_pikpak(
                            pikpak_service,
                            None,
                            magnet,
                            title,
                            keepshare=item.get("keepshare") or "",
                        )
                        ok = bool(file_path and os.path.exists(file_path))
                        if not ok:
                            logger.warning(
                                f"重试 PikPak 也没取到文件 | bgm_id={bgm_id} "
                                f"attempt={retries + 1}"
                            )
            except Exception:
                logger.exception(
                    f"重试下载异常 | bgm_id={bgm_id} title={title!r} attempt={retries + 1}"
                )
            uploaded_msg_id = 0
            if ok and file_path:
                uploaded_msg_id = await self._upload_retried_episode(
                    bgm_id,
                    entry,
                    torrent_hash,
                    title,
                    file_path,
                    filename or os.path.basename(file_path),
                    bot,
                    radio_channel,
                    file_channel,
                )
            if uploaded_msg_id:
                bad_hashes = entry.get("bad_hashes")
                if isinstance(bad_hashes, list) and torrent_hash in bad_hashes:
                    bad_hashes.remove(torrent_hash)
                    self._save_bangumis()
                logger.info(
                    f"重试成功并已推送 | bgm_id={bgm_id} title={title!r} "
                    f"attempt={retries + 1}"
                )
                # 不 append keep，相当于从队列移除
            else:
                retries += 1
                delay = self._RETRY_DELAYS[min(retries, len(self._RETRY_DELAYS) - 1)]
                from datetime import datetime as _dt2, timedelta

                next_t = _dt2.now() + timedelta(seconds=delay)
                item["retries"] = retries
                item["next_retry_at"] = next_t.isoformat()
                keep.append(item)
        entry["retry_queue"] = keep
        self._save_bangumis()

    def _update_entry_from_torrent_info(self, entry: dict, title: str) -> None:
        """根据种子/文件标题，自动补全 entry 的格式和语言偏好。

        - 优先使用真实文件名（种子内部文件名），但也可接受网页标题。
        - 仅在现有配置为空或仍为默认值时更新，避免覆盖用户手动设置。
        """
        if not title:
            return
        try:
            ti = parse_torrent_title(title)
        except Exception:
            return

        updated = False

        # 格式偏好：若仍为默认值，则根据解析结果补全容器/视频编码/音频编码。
        fmt_list = entry.get("format") or []
        if not fmt_list or fmt_list == ["MP4", "H264", "AAC"]:
            new_fmt: set[str] = set(fmt_list)
            if ti.container:
                new_fmt.add(str(ti.container).upper())
            if ti.video_codec:
                vc = str(ti.video_codec).upper()
                if vc == "H265":
                    new_fmt.update(["HEVC", "H265"])
                elif vc == "H264":
                    new_fmt.update(["H264", "AVC"])
                else:
                    new_fmt.add(vc)
            if ti.audio_codec:
                new_fmt.add(str(ti.audio_codec).upper())
            if new_fmt:
                entry["format"] = list(new_fmt)
                updated = True

        # 语言偏好：若仍为默认值（空或 ["CHS"]），根据解析出的语言标签设置。
        cur_sublang = entry.get("sublang") or []
        if (not cur_sublang or cur_sublang == ["CHS"]) and ti.langs:
            langs = list(ti.langs)
            preferred_order = [
                "CHS+JP",
                "CHT+JP",
                "CHS+CHT",
                "CHS+ENG",
                "CHS",
                "CHT",
                "JP",
                "ENG",
            ]
            chosen = None
            for want in preferred_order:
                for lang in langs:
                    if want == lang or want in lang:
                        chosen = want
                        break
                if chosen:
                    break
            if not chosen:
                chosen = langs[0]

            sublang_out: list[str] = [chosen]
            # 若检测到多字幕内嵌标记，则附加 EMBED 标记。
            if any("EMBED" == lang or "EMBED" in lang for lang in langs):
                if "EMBED" not in sublang_out:
                    sublang_out.append("EMBED")

            entry["sublang"] = sublang_out
            updated = True

        if updated:
            self._save_bangumis()

    async def check_all_updates(
        self, qbittorrent_service, pikpak_service, bot, radio_channel, file_channel
    ) -> None:
        """并发检查所有番剧的更新（先处理重试队列，再检查新集）。"""
        lock = self._get_check_lock()
        if lock.locked():
            logger.info("上一轮检查尚未完成，跳过本次全量检查")
            return
        async with lock:
            await self._check_all_updates_impl(
                qbittorrent_service, pikpak_service, bot, radio_channel, file_channel
            )

    async def _check_all_updates_impl(
        self, qbittorrent_service, pikpak_service, bot, radio_channel, file_channel
    ) -> None:
        logger.info("开始检查所有番剧更新...")
        # 先处理重试队列
        for bgm_id, info in list(self.bangumis.items()):
            if info.get("retry_queue"):
                await self._process_retry_queue(
                    bgm_id,
                    info,
                    qbittorrent_service,
                    pikpak_service,
                    bot,
                    radio_channel,
                    file_channel,
                )
        async with aiohttp.ClientSession() as session:
            tasks = []
            for bgm_id, info in list(self.bangumis.items()):
                if not info.get("active", info.get("enabled", True)):
                    continue
                tasks.append(
                    self._check_single_bangumi(
                        session,
                        bgm_id,
                        info,
                        qbittorrent_service,
                        pikpak_service,
                        bot,
                        radio_channel,
                        file_channel,
                    )
                )
            if tasks:
                results = await asyncio.gather(*tasks, return_exceptions=True)
                for res in results:
                    if isinstance(res, Exception):
                        logger.error(f"单番检查异常: {res!r}")

    @staticmethod
    def _row_title(row) -> str:
        _, title = BangumiService._extract_magnet(row)
        if not title:
            tds = row.select("td")
            title = tds[1].get_text(strip=True) if len(tds) > 1 else ""
        return title

    def _pick_rows_for_episode(self, rows_all: list, info: dict, target_ep: int) -> list:
        """为指定集数挑选候选行。

        strict_subgroup=True 时只保留订阅里列出的字幕组，且不做跨组兜底；
        关闭时按「配置的字幕组优先、其他组排后」排序，作为默认行为。
        合集包一律排除：整季重推会破坏进度。
        """
        subs_raw = info.get("subs") or []
        if not subs_raw:
            old_sub = (info.get("sub") or "").strip()
            subs_raw = [old_sub] if old_sub else []
        subs_keys = [x.strip().lower() for x in subs_raw if x.strip()]

        pool = rows_all
        if self.strict_subgroup and subs_keys:
            pool = [
                r
                for r in rows_all
                if any(k in (self._row_title(r) or "").lower() for k in subs_keys)
            ]
            if not pool:
                logger.info(
                    f"严格字幕组模式：第 {target_ep} 集无指定字幕组种子 | subs={subs_keys}"
                )
                return []

        bad_hashes = set(info.get("bad_hashes") or [])
        picked: list[tuple[int, object]] = []
        for row in pool:
            mag, _ = self._extract_magnet(row)
            if mag and bad_hashes:
                hm = re.search(r"btih:([a-fA-F0-9]{40}|[a-zA-Z2-7]{32})", mag)
                if hm and hm.group(1).upper() in bad_hashes:
                    continue
            title = self._row_title(row)
            if not title:
                continue
            try:
                ti = parse_torrent_title(title)
            except Exception:
                continue
            if ti.is_batch:
                continue
            if not episode_matches(ti, target_ep):
                continue
            rank = 0 if any(k in title.lower() for k in subs_keys) else 1
            picked.append((rank, row))

        picked.sort(key=lambda x: x[0])
        return [r for _, r in picked]

    def _pick_first_episode_row_for_new_sub(self, rows: list, info: dict):
        """新订阅首次抓种：在完整行列表中按集数升序挑选首集。

        只应用字幕组过滤和“排除全集包”这两层约束，避免因为格式/语言偏好
        过窄而把第 1 集筛掉，导致直接从第 9、12 集开始。
        返回匹配的 row，若没有合适候选则返回 None。
        """
        # 多字幕组：subs 列表优先，兼容旧 sub 字段
        raw_subs = info.get("subs") or []
        if not raw_subs:
            old_sub = (info.get("sub") or "").strip()
            raw_subs = [old_sub] if old_sub else []
        subs = [s.strip().lower() for s in raw_subs if s.strip()]

        candidates: list[tuple[int, object]] = []  # (ep, row)
        for row in rows:
            title = self._row_title(row)
            if not title:
                continue
            title_lower = title.lower()
            if subs and not any(s in title_lower for s in subs):
                continue
            try:
                ti = parse_torrent_title(title)
            except Exception:
                continue
            # 排除全集包，只考虑单集
            if ti.is_batch:
                continue
            ep_val = ti.ep_start
            if 0 < ep_val < 1000:
                candidates.append((ep_val, row))

        if not candidates:
            return None

        candidates.sort(key=lambda x: x[0])
        first_ep = candidates[0][0]
        logger.info(
            f"新订阅首集选择 | bgm_id={info.get('bgmid', '?')} first_ep={first_ep} "
            f"candidates={len(candidates)}"
        )
        return candidates[0][1]

    def _filter_rows_by_sub(self, rows: list, info: dict) -> list:
        """
        多级软过滤（每级有匹配则应用，无匹配则回退）：
        1. 字幕组名称
        2. 全集包偏好（prefer_batch=True 优先全集，默认排除全集）
        3. 字幕语言（CHS/CHT/双语等）
        4. 封装格式（MP4/MKV等）
        5. 分辨率偏好
        """
        # 多字幕组：subs 列表优先，兼容旧 sub 字段
        raw_subs = info.get("subs") or []
        if not raw_subs:
            old_sub = (info.get("sub") or "").strip()
            raw_subs = [old_sub] if old_sub else []
        subs = [s.strip().lower() for s in raw_subs if s.strip()]
        sublang = [s.upper() for s in (info.get("sublang") or [])]
        fmt = [f.upper() for f in (info.get("format") or [])]
        prefer_res = (info.get("prefer_res") or "").upper()
        # 解析所有行
        parsed: list[tuple] = []  # (row, title, TorrentInfo)
        for row in rows:
            title = self._row_title(row)
            ti = parse_torrent_title(title)
            parsed.append((row, title, ti))

        def _apply_filter(items, fn, label="", strict=False):
            filtered = [x for x in items if fn(x)]
            if filtered:
                return filtered
            if strict:
                logger.info(f"严格模式：'{label}' 无匹配，不回退")
                return []
            if label:
                logger.debug(f"过滤 '{label}' 无匹配，回退")
            return items

        # 1. 字幕组（多字幕组任意一个匹配即通过）
        if subs:
            parsed = _apply_filter(
                parsed,
                lambda x: any(s in x[1].lower() for s in subs),
                f"字幕组={subs}",
                strict=self.strict_subgroup,
            )
            if not parsed:
                return []

        # 2. 优先单集（排除全集包），但若全是全集包则不过滤
        parsed = _apply_filter(parsed, lambda x: not x[2].is_batch, "排除全集包")

        # 3. 字幕语言（支持 CHS+CHT 双语匹配）
        if sublang:

            def _lang_match(x):
                ti: TorrentInfo = x[2]
                title_up = x[1].upper()
                # 用 parser 结果
                if ti.langs:
                    return any(
                        any(want in lang for lang in ti.langs) for want in sublang
                    )
                # 回退到原始标题匹配
                return any(lang in title_up for lang in sublang)

            parsed = _apply_filter(parsed, _lang_match, f"语言={sublang}")

        # 4. 格式
        if fmt:
            from utils.torrent_parser import _VCODEC_ALIASES  # type: ignore

            # 扩展视频编码别名（如 HEVC ↔ H265/x265，H264 ↔ AVC/x264）
            expanded_fmt: set[str] = set(fmt)
            for f in fmt:
                for norm, aliases in _VCODEC_ALIASES.items():
                    if f == norm or f in aliases:
                        expanded_fmt.update(aliases)
                        expanded_fmt.add(norm)

            def _fmt_match(x):
                ti: TorrentInfo = x[2]
                title_up = x[1].upper()
                # 容器匹配（MP4/MKV 等）
                if ti.container and ti.container.upper() in expanded_fmt:
                    return True
                # 解析出的编码匹配
                if ti.video_codec and ti.video_codec.upper() in expanded_fmt:
                    return True
                if ti.audio_codec and ti.audio_codec.upper() in expanded_fmt:
                    return True
                # 回退：在标题中直接查找关键字
                return any(f in title_up for f in expanded_fmt)

            parsed = _apply_filter(parsed, _fmt_match, f"格式={sorted(expanded_fmt)}")

        # 5. 分辨率
        if prefer_res:

            def _res_match(x):
                ti: TorrentInfo = x[2]
                return ti.resolution.upper() == prefer_res

            parsed = _apply_filter(parsed, _res_match, f"分辨率={prefer_res}")

        result = [x[0] for x in parsed]
        logger.debug(
            f"_filter_rows_by_sub: {len(rows)}行 → {len(result)}行 "
            f"| subs={subs} lang={sublang} fmt={fmt} res={prefer_res!r}"
        )
        return result

    async def _check_single_bangumi(
        self,
        session: aiohttp.ClientSession,
        bgm_id: str,
        info: dict,
        qbittorrent_service,
        pikpak_service,
        bot,
        radio_channel,
        file_channel,
    ) -> None:
        """检查单个番剧的更新（按 bgm_id 加锁避免并发竞态）。"""
        async with self._get_bgm_lock(bgm_id):
            await self._check_single_bangumi_locked(
                session,
                bgm_id,
                info,
                qbittorrent_service,
                pikpak_service,
                bot,
                radio_channel,
                file_channel,
            )

    async def _check_single_bangumi_locked(
        self,
        session: aiohttp.ClientSession,
        bgm_id: str,
        info: dict,
        qbittorrent_service,
        pikpak_service,
        bot,
        radio_channel,
        file_channel,
    ) -> None:
        try:
            mikan_id = info.get("mikanid", info.get("mikan_id"))
            html = await self._fetch_mikan_updates(session, mikan_id, info)
            if not html:
                return

            soup = BeautifulSoup(html, "html.parser")
            tables = soup.select("table.table")
            if not tables:
                return

            # Mikan 页面可能同时包含多个字幕组的表格（回退页面尤其如此），
            # 只取第一张表会拿到别的组，严格模式下一过滤就空。
            rows_all = []
            _seen_titles: set[str] = set()
            for _t in tables:
                for _tr in _t.select("tbody tr"):
                    _title = self._row_title(_tr)
                    if _title and _title in _seen_titles:
                        continue
                    if _title:
                        _seen_titles.add(_title)
                    rows_all.append(_tr)
            rows = self._filter_rows_by_sub(rows_all, info)

            # 新订阅（还未推送任何集数）时，优先选择“集数最小的一条”（优先单集），
            # 避免刚订阅就直接抓到第 12 集或全集包。
            try:
                nowep = int(info.get("nowep") or 0)
            except Exception:
                nowep = 0
            sent_hashes: list = info.get("sent_hashes") or []

            # 若已达到预计集数，则不再继续抓种
            try:
                ep_total = int(info.get("ep") or 0)
            except Exception:
                ep_total = 0
            if ep_total > 0 and nowep >= ep_total:
                return

            if nowep == 0 and not sent_hashes and rows_all:
                # 首次抓种：优先在完整行列表中，仅按字幕组+单集过滤，
                # 找到“集数最小”的一条（通常是第 1 集）。
                picked_row = self._pick_first_episode_row_for_new_sub(rows_all, info)
                if picked_row is not None:
                    rows = [picked_row]

            # 非首次抓种：只抓取“下一集”（nowep + 1），避免直接跳到第 12 集等。
            if nowep > 0:
                target_ep = nowep + 1
                # 若已知总集数且下一集超过总集数，则直接返回
                if ep_total > 0 and target_ep > ep_total:
                    return

                rows = self._pick_rows_for_episode(rows_all, info, target_ep)
                if not rows:
                    logger.info(
                        f"第 {target_ep} 集无可用单集种子，跳过本轮 | bgm_id={bgm_id} "
                        f"strict_subgroup={self.strict_subgroup}"
                    )
                    return

            single_ep_mode = nowep > 0
            before_nowep = int(self.bangumis.get(bgm_id, {}).get("nowep") or 0)
            use_defer = single_ep_mode and len(rows) > 1
            pushed = False
            for row in rows:
                # 返回 True 表示遇到已处理过的 hash，停止遍历
                stop = await self._process_torrent_row(
                    row,
                    bgm_id,
                    info,
                    qbittorrent_service,
                    pikpak_service,
                    bot,
                    radio_channel,
                    file_channel,
                    defer_retry=use_defer,
                )
                if stop:
                    break
                if single_ep_mode:
                    after_nowep = int(self.bangumis.get(bgm_id, {}).get("nowep") or 0)
                    if after_nowep > before_nowep:
                        pushed = True
                        break
            if use_defer and not pushed and rows:
                # 本集全部候选种子均下载/上传失败，将优先级最高的候选加入重试队列
                first_mag, first_title = self._extract_magnet(rows[0])
                if first_mag:
                    self._enqueue_retry(
                        bgm_id,
                        first_mag,
                        first_title or self._row_title(rows[0]) or "未知标题",
                        self._extract_keepshare_link(rows[0]),
                    )
        except Exception:
            name = self.bangumis.get(bgm_id, {}).get("mainname", "?")
            logger.exception(
                f"检查番剧更新异常 | bgm_id={bgm_id} name={name!r} mikan_id={self.bangumis.get(bgm_id, {}).get('mikanid', '?')}"
            )

    async def _fetch_mikan_updates(
        self,
        session: aiohttp.ClientSession,
        mikan_id: Any,
        info: dict | None = None,
    ) -> str | None:
        """获取 Mikan 番剧页面 HTML。

        - 优先使用 /Home/ExpandEpisodeTable 接口展开单个字幕组的全集列表，
          解决 Mikan 页面长列表被 "显示更多" 折叠导致只看得到最近几集的问题。
        - 若未配置 subgroup_id 或展开接口失败，则回退到普通 Bangumi 页面。
        """
        subgroup_id = ""
        if info:
            subgroup_id = str(info.get("subgroup_id") or "").strip()

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        timeout = aiohttp.ClientTimeout(total=20)

        # 先尝试调用 ExpandEpisodeTable：一次性拉取该字幕组尽可能多的集数
        if subgroup_id:
            expand_url = "https://mikanani.me/Home/ExpandEpisodeTable"
            params = {
                "bangumiId": mikan_id,
                "subtitleGroupId": subgroup_id,
                # 对于常规 1 季番，300 已足够覆盖全部集数；长篇番剧也能覆盖一大段历史。
                "take": 300,
            }
            try:
                async with session.get(
                    expand_url, headers=headers, params=params, timeout=timeout
                ) as resp:
                    if resp.status == 200:
                        html = await resp.text()
                        logger.info(
                            f"Mikan ExpandEpisodeTable 成功 | mikan_id={mikan_id} subgroup_id={subgroup_id} "
                            f"size={len(html)} bytes"
                        )
                        return html
                    logger.warning(
                        f"ExpandEpisodeTable 返回非 200，回退 Bangumi 页面 | "
                        f"mikan_id={mikan_id} subgroup_id={subgroup_id} status={resp.status}"
                    )
            except asyncio.TimeoutError:
                logger.error(
                    f"ExpandEpisodeTable 请求超时，回退 Bangumi 页面 | "
                    f"mikan_id={mikan_id} subgroup_id={subgroup_id} url={expand_url}"
                )
            except Exception:
                logger.exception(
                    f"ExpandEpisodeTable 请求异常，回退 Bangumi 页面 | "
                    f"mikan_id={mikan_id} subgroup_id={subgroup_id} url={expand_url}"
                )

        # 回退：直接访问番剧页面（包含所有字幕组的最新若干条）
        url = f"https://mikanani.me/Home/Bangumi/{mikan_id}"
        try:
            async with session.get(url, headers=headers, timeout=timeout) as resp:
                if resp.status != 200:
                    logger.warning(
                        f"Mikan 页面返回非 200 | mikan_id={mikan_id} status={resp.status} url={url}"
                    )
                    return None
                html = await resp.text()
                logger.debug(
                    f"Mikan 页面获取成功 | mikan_id={mikan_id} size={len(html)} bytes"
                )
                return html
        except asyncio.TimeoutError:
            logger.error(f"Mikan 请求超时（20s）| mikan_id={mikan_id} url={url}")
            return None
        except Exception:
            logger.exception(f"Mikan 请求异常 | mikan_id={mikan_id} url={url}")
            return None

    # ── bgm 剧集列表 ──────────────────────────────────────────────────────────

    # ── bgm.tv 搜索 ───────────────────────────────────────────────────────────

    async def search_bangumi(self, keyword: str, limit: int = 10) -> list[dict]:
        """
        搜索番剧，返回列表。
        每项：{id, name, name_cn, air_date, summary, image, eps}
        """
        url = f"{self._bgm_api_base}/v0/search/subjects"
        payload = {"keyword": keyword, "filter": {"type": [2]}}
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    url,
                    json=payload,
                    params={"limit": limit, "offset": 0},
                    headers=self._bangumi_api_headers(),
                ) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        logger.error(
                            f"bgm 搜索失败 | keyword={keyword!r} status={resp.status} body={body[:200]}"
                        )
                        return []
                    data = await resp.json()
            results = []
            for item in data.get("data") or []:
                images = item.get("images") or {}
                results.append(
                    {
                        "id": item.get("id"),
                        "name": item.get("name") or "",
                        "name_cn": item.get("name_cn") or "",
                        "air_date": item.get("date") or "",
                        "summary": (item.get("summary") or "")[:200],
                        "image": images.get("medium") or images.get("small") or "",
                        "eps": item.get("eps") or 0,
                    }
                )
            logger.info(f"bgm 搜索 | keyword={keyword!r} results={len(results)}")
            return results
        except Exception:
            logger.exception(f"bgm 搜索异常 | keyword={keyword!r}")
            return []

    async def fetch_episodes(
        self, bgm_id: str, force_refresh: bool = False
    ) -> list[dict]:
        """
        获取番剧全集列表（带本地缓存，当天内不重复请求）。
        返回列表，每项：{ep, sort, name, name_cn, duration, duration_seconds, airdate, id}
        """
        entry = self.bangumis.get(str(bgm_id), {})
        cache = entry.get("episodes_cache") or []
        cache_at = entry.get("episodes_cache_at") or ""
        today = datetime.now().strftime("%Y-%m-%d")

        if cache and cache_at == today and not force_refresh:
            return cache

        url = f"{self._bgm_api_base}/v0/episodes"
        all_eps: list[dict] = []
        limit = 100
        offset = 0
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                while True:
                    params = {
                        "subject_id": bgm_id,
                        "type": 0,
                        "limit": limit,
                        "offset": offset,
                    }
                    async with session.get(
                        url, headers=self._bangumi_api_headers(), params=params
                    ) as resp:
                        if resp.status != 200:
                            logger.error(
                                f"获取剧集列表失败 | bgm_id={bgm_id} status={resp.status}"
                            )
                            break
                        data = await resp.json()
                    eps = data.get("data") or []
                    all_eps.extend(eps)
                    total = data.get("total", 0)
                    offset += limit
                    if offset >= total or not eps:
                        break
        except Exception:
            logger.exception(f"获取剧集列表异常 | bgm_id={bgm_id}")
            return cache  # 失败时返回旧缓存

        if all_eps and str(bgm_id) in self.bangumis:
            self.bangumis[str(bgm_id)]["episodes_cache"] = all_eps
            self.bangumis[str(bgm_id)]["episodes_cache_at"] = today
            self._save_bangumis()
            logger.info(f"剧集缓存已更新 | bgm_id={bgm_id} count={len(all_eps)}")

        return all_eps

    # ── 频道推送 ──────────────────────────────────────────────────────────────

    async def _wait_for_download(
        self, torrent_hash: str, qbittorrent_service
    ) -> tuple[bool, str, str]:
        """
        轮询等待种子下载完成。
        返回 (成功, 文件绝对路径, 文件名)
        """
        elapsed = 0
        stalled = 0
        _DONE_STATES = {
            "uploading",
            "stalledUP",
            "pausedUP",
            "queuedUP",
            "checkingUP",
            "forcedUP",
        }
        while elapsed < self.qbt_poll_timeout:
            info = await asyncio.to_thread(qbittorrent_service.get_torrent_info, torrent_hash)
            if info:
                state = info.get("state", "")
                progress = info.get("progress", 0)
                logger.debug(
                    f"等待下载 | hash={torrent_hash[:8]}… state={state} progress={progress:.1%} "
                    f"elapsed={elapsed}s"
                )
                if state in {"error", "missingFiles", "unknown"}:
                    logger.warning(
                        f"qBT 种子状态异常，立即切换兜底 | hash={torrent_hash[:8]}… state={state}"
                    )
                    return False, "", ""
                dlspeed = int(info.get("dlspeed") or 0)
                # 死种/断种早退：0 进度停滞 180s 或中途 0 速停滞 300s 及时切 PikPak 兜底
                if progress <= 0 and state in {"metaDL", "stalledDL", "queuedDL"}:
                    stalled += self.qbt_poll_interval
                    if stalled >= 180:
                        logger.warning(
                            f"下载停滞超过 180s，判定为死种 | hash={torrent_hash[:8]}… state={state}"
                        )
                        return False, "", ""
                elif progress < 1.0 and state == "stalledDL" and dlspeed <= 0:
                    stalled += self.qbt_poll_interval
                    if stalled >= 300:
                        logger.warning(
                            f"下载中途停滞超过 300s（progress={progress:.1%}），切换兜底 | hash={torrent_hash[:8]}…"
                        )
                        return False, "", ""
                else:
                    stalled = 0
                if state in _DONE_STATES or progress >= 1.0:
                    # 获取文件路径
                    save_path = info.get("save_path") or self.download_path
                    files = await asyncio.to_thread(qbittorrent_service.get_torrent_files, torrent_hash)
                    if files:
                        # 找最大的视频文件
                        video_exts = {
                            ".mp4",
                            ".mkv",
                            ".avi",
                            ".mov",
                            ".wmv",
                            ".flv",
                            ".webm",
                        }
                        video_files = [
                            f
                            for f in files
                            if any(
                                f.get("name", "").lower().endswith(ext)
                                for ext in video_exts
                            )
                        ]
                        if not video_files:
                            video_files = files
                        # 按大小排序取最大
                        video_files.sort(key=lambda x: x.get("size", 0), reverse=True)
                        rel_path = video_files[0].get("name", "")
                        abs_path = os.path.join(save_path, rel_path)
                        filename = os.path.basename(abs_path)
                        logger.info(
                            f"下载完成 | hash={torrent_hash[:8]}… path={abs_path}"
                        )
                        return True, abs_path, filename
                    return False, "", ""
            await asyncio.sleep(self.qbt_poll_interval)
            elapsed += self.qbt_poll_interval

        logger.error(
            f"等待下载超时 | hash={torrent_hash[:8]}… timeout={self.qbt_poll_timeout}s"
        )
        return False, "", ""

    async def _build_radio_msg1(self, bgm_id: str, bgm_data: dict, entry: dict) -> str:
        """构建合集频道第一条消息文字（HTML格式）。"""

        year = (bgm_data.get("air_date") or "").split("-")[0]
        season = bgm_data.get("season") or ""
        season_text = f"#{year}年{season}季" if year and season else ""

        ep_count = entry.get("ep") or bgm_data.get("episodes") or 0
        nowep = entry.get("nowep", 0)
        air_date_raw = bgm_data.get("air_date") or ""
        # 转换为 YYYY年M月D日 格式
        try:
            from datetime import datetime as _dt

            _d = _dt.strptime(air_date_raw, "%Y-%m-%d")
            air_date_fmt = f"{_d.year}年{_d.month}月{_d.day}日"
        except Exception:
            air_date_fmt = air_date_raw

        weekday = bgm_data.get("weekday_cn") or ""
        end_date = bgm_data.get("end_date") or ""
        summary = (bgm_data.get("summary") or "").strip()
        _subs = entry.get("subs") or ([entry["sub"]] if entry.get("sub") else [])
        sub = "、".join(_subs) if _subs else ""  # radio msg1 显示所有字幕组
        fmt_list = entry.get("format") or []
        official_site = bgm_data.get("official_site") or ""

        # ep 显示（支持 sp）
        ep_display = str(ep_count) if ep_count else "?"

        # bgm_tags → hashtag 行
        bgm_tags = entry.get("bgm_tags") or []
        tag_tokens: list[str] = []
        for t in bgm_tags:
            tok = _make_hashtag_token(t)
            if tok:
                tag_tokens.append(f"#{tok}")
        tag_line = " ".join(tag_tokens)

        # 评分行（每次更新时同步）
        rating_line = self._calc_rating_line(bgm_data.get("rating"))

        lines = [
            self._build_radio_name_line(bgm_data, entry),
            f"季度： {season_text}",
        ]

        if tag_line:
            lines.append(f"标签： {tag_line}")
        if rating_line:
            lines.append(rating_line)
        if summary:
            # 折叠简介
            safe_summary = (
                summary.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            )
            lines.append(f"简介：<blockquote expandable>{safe_summary}</blockquote>")
        lines += [
            f"Bangumi：https://bgm.tv/subject/{bgm_id}",
            f"放送开始：{air_date_fmt}",
            f"放送日： #{weekday}" if weekday else "放送日： 未知",
            f"当前进度：{nowep}",
            f"预计集数：{ep_display}",
            f"放送结束：{end_date}",
        ]
        if official_site:
            lines.append(f"官方网站：{_html.escape(str(official_site), quote=False)}")
        lines.append(f"收录字幕组：{_html.escape(str(sub), quote=False)}")
        lines.append(f"收录格式：{_html.escape('、'.join(fmt_list), quote=False)}")

        return "\n".join(lines)

    async def _build_radio_msg2(
        self, bgm_id: str, entry: dict, episodes: list[dict], file_channel: str
    ) -> str:
        """构建合集频道第二条消息文字（HTML，集数超链接列表折叠）。"""
        ep_message_ids: dict = entry.get("ep_message_ids") or {}
        ep_count = entry.get("ep") or 0

        lines = [
            self._build_name_tags(await self.get_bangumi_info(str(bgm_id)) or {}, entry)
        ]

        # 构建集数列表
        ep_lines: list[str] = []
        display_count = max(ep_count, len(episodes), len(ep_message_ids))
        for i in range(1, display_count + 1):
            ep_info = next(
                (e for e in episodes if e.get("ep") == i or e.get("sort") == i), None
            )
            name_jp = ""
            name_cn = ""
            duration = ""
            if ep_info:
                name_jp = ep_info.get("name") or ""
                name_cn = ep_info.get("name_cn") or ""
                dur_sec = ep_info.get("duration_seconds") or 0
                if dur_sec:
                    m, s = divmod(dur_sec, 60)
                    h, m = divmod(m, 60)
                    duration = f"{h}h{m:02d}min{s:02d}s" if h else f"{m}min{s:02d}s"
                else:
                    duration = ep_info.get("duration") or ""

            ep_title = ""
            if name_jp and name_cn:
                ep_title = f"{name_jp} / {name_cn}"
            elif name_jp or name_cn:
                ep_title = name_jp or name_cn
            ep_title = _html.escape(ep_title, quote=False)

            msg_id = ep_message_ids.get(str(i))
            # channel 可能是 @username 或数字 id
            if msg_id:
                chan = str(file_channel).lstrip("-")
                # 尝试构建 t.me 链接
                try:
                    chan_int = int(chan)
                    # 去掉 100 前缀
                    if str(chan_int).startswith("100"):
                        chan = str(chan_int)[3:]
                    link = f"https://t.me/c/{chan}/{msg_id}"
                except ValueError:
                    link = f"https://t.me/{chan.lstrip('@')}/{msg_id}"
                line = f" {i}." + (
                    f"<a href='{link}'>{ep_title}</a>"
                    if ep_title
                    else f"<a href='{link}'>第{i}集</a>"
                )
            else:
                line = f" {i}.{ep_title}"
            if duration:
                line += f" {duration}"
            ep_lines.append(line)

        # 折叠集数列表
        ep_block = "\n".join(ep_lines)
        lines.append(
            f"目前已更新集的超链接：<blockquote expandable>{ep_block}</blockquote>"
        )

        return "\n".join(lines)

    async def _send_to_channels(self, bot, channel, text: str) -> None:
        try:
            await bot.send_message(channel, text, disable_web_page_preview=True)
            logger.debug(f"频道消息发送成功 | channel={channel} len={len(text)}")
        except Exception:
            logger.exception(
                f"发送到频道失败 | channel={channel} text_preview={text[:80]!r}"
            )

    async def _send_file_channel_text(
        self,
        bot,
        file_channel,
        bgm_id,
        bgm_data,
        entry,
        nowep,
        ep_count,
        mainname,
        nametag,
        sub,
        sublang,
        fmt_list,
        season_text,
        title,
    ) -> int:
        """仅发文字到文件频道（无视频时），返回消息 ID。"""
        name_tags = self._build_name_tags(bgm_data, entry)

        sub_token = _make_hashtag_token(sub) if sub else ""
        sub_tag = f"#{sub_token}" if sub_token else ""
        lang_tags = " ".join(
            f"#{_make_hashtag_token(lang)}"
            for lang in sublang
            if _make_hashtag_token(lang)
        )
        fmt_tags = " ".join(
            f"#{_make_hashtag_token(f)}" for f in fmt_list if _make_hashtag_token(f)
        )
        fin_tag = " #fin" if ep_count > 0 and nowep >= ep_count else ""
        bgm_tags = entry.get("bgm_tags") or []
        tag_tokens: list[str] = []
        for t in bgm_tags:
            tok = _make_hashtag_token(t)
            if tok:
                tag_tokens.append(f"#{tok}")
        tag_line = " ".join(tag_tokens)
        text = self._build_file_channel_body(
            bgm_id=str(bgm_id),
            name_tags=name_tags,
            ep=int(nowep),
            fin_tag=fin_tag,
            sub_tag=sub_tag,
            lang_tags=lang_tags,
            season_text=season_text,
            fmt_tags=fmt_tags,
            tag_line=tag_line,
            original_name=title,
        )
        try:
            msg = await bot.send_message(
                file_channel, text, disable_web_page_preview=True
            )
            ep_meta = entry.setdefault("ep_message_meta", {})
            ep_meta[str(nowep)] = {
                "message_id": msg.message_id,
                "kind": "text",
                "fin_tag": fin_tag,
                "sub_tag": sub_tag,
                "lang_tags": lang_tags,
                "season_text": season_text,
                "fmt_tags": fmt_tags,
                "tag_line": tag_line,
                "original_name": title,
            }
            return msg.message_id
        except Exception:
            logger.exception(f"发送文件频道文字失败 | channel={file_channel}")
            return 0

    async def _upload_video_to_file_channel(
        self,
        bot,
        file_channel,
        file_path,
        filename,
        bgm_id,
        bgm_data,
        entry,
        nowep,
        ep_count,
        mainname,
        nametag,
        sub,
        sublang,
        fmt_list,
        season_text,
        title,
    ) -> int:
        """上传视频文件到文件频道，附带描述文字，返回消息 ID。"""
        from aiogram.types import FSInputFile

        name_tags = self._build_name_tags(bgm_data, entry)

        sub_token = _make_hashtag_token(sub) if sub else ""
        sub_tag = f"#{sub_token}" if sub_token else ""
        lang_tags = " ".join(
            f"#{_make_hashtag_token(lang)}"
            for lang in sublang
            if _make_hashtag_token(lang)
        )
        fmt_tags = " ".join(
            f"#{_make_hashtag_token(f)}" for f in fmt_list if _make_hashtag_token(f)
        )
        fin_tag = " #fin" if ep_count > 0 and nowep >= ep_count else ""
        bgm_tags = entry.get("bgm_tags") or []
        tag_tokens: list[str] = []
        for t in bgm_tags:
            tok = _make_hashtag_token(t)
            if tok:
                tag_tokens.append(f"#{tok}")
        tag_line = " ".join(tag_tokens)
        caption = self._build_file_channel_body(
            bgm_id=str(bgm_id),
            name_tags=name_tags,
            ep=int(nowep),
            fin_tag=fin_tag,
            sub_tag=sub_tag,
            lang_tags=lang_tags,
            season_text=season_text,
            fmt_tags=fmt_tags,
            tag_line=tag_line,
            original_name=filename,
        )
        from aiogram.exceptions import TelegramRetryAfter

        meta = await asyncio.to_thread(_probe_video_meta, file_path)
        if meta:
            logger.info(f"视频元数据 | file={filename} meta={meta}")

        for attempt in range(2):
            try:
                video = FSInputFile(file_path, filename=filename)
                msg = await bot.send_video(
                    file_channel,
                    video=video,
                    caption=caption,
                    supports_streaming=True,
                    duration=meta.get("duration"),
                    width=meta.get("width"),
                    height=meta.get("height"),
                    request_timeout=self.upload_timeout,
                )
                logger.info(
                    f"视频上传成功 | channel={file_channel} msg_id={msg.message_id} file={filename}"
                )
                ep_meta = entry.setdefault("ep_message_meta", {})
                ep_meta[str(nowep)] = {
                    "message_id": msg.message_id,
                    "kind": "caption",
                    "fin_tag": fin_tag,
                    "sub_tag": sub_tag,
                    "lang_tags": lang_tags,
                    "season_text": season_text,
                    "fmt_tags": fmt_tags,
                    "tag_line": tag_line,
                    "original_name": filename,
                }
                return msg.message_id
            except TelegramRetryAfter as e:
                if attempt == 0:
                    wait_s = max(1, int(getattr(e, "retry_after", 5))) + 1
                    logger.warning(
                        f"上传视频触发限流，{wait_s}s 后重试 | channel={file_channel} file={filename}"
                    )
                    await asyncio.sleep(wait_s)
                    continue
                logger.exception(f"上传视频限流重试仍失败 | channel={file_channel} file={file_path}")
            except Exception:
                if attempt == 0:
                    logger.warning(
                        f"上传视频首次失败，3s 后重试 | channel={file_channel} file={filename}"
                    )
                    await asyncio.sleep(3)
                    continue
                logger.exception(f"上传视频失败 | channel={file_channel} file={file_path}")
        return 0

    async def _push_radio_channel(
        self,
        bot,
        radio_channel,
        file_channel,
        bgm_id: str,
        bgm_data: dict,
        entry: dict,
        episodes: list[dict],
    ) -> None:
        """发送或更新合集频道的两条消息。"""
        # ── 第一条：封面+信息（只发一次） ─────────────────────────────────────
        msg1_id = entry.get("radio_msg1_id") or 0
        if not msg1_id:
            text1 = await self._build_radio_msg1(bgm_id, bgm_data, entry)
            image_url = bgm_data.get("image_url") or ""
            try:
                if image_url:
                    msg1 = await bot.send_photo(
                        radio_channel,
                        photo=image_url,
                        caption=text1,
                        parse_mode="HTML",
                    )
                else:
                    msg1 = await bot.send_message(
                        radio_channel,
                        text1,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                    )
                msg1_id = msg1.message_id
                entry["radio_msg1_id"] = msg1_id
                entry["radio_msg1_has_photo"] = bool(image_url)
                self._save_bangumis()
                logger.info(f"合集频道第一条已发送 | bgm_id={bgm_id} msg_id={msg1_id}")
            except Exception:
                logger.exception(f"发送合集频道第一条失败 | bgm_id={bgm_id}")
        else:
            # 更新进度字段（当前进度、预计集数、放送结束）
            await self._update_radio_msg1(
                bot, radio_channel, bgm_id, bgm_data, entry, msg1_id
            )

        # ── 第二条：集数超链接列表（每集后更新） ──────────────────────────────
        text2 = await self._build_radio_msg2(bgm_id, entry, episodes, file_channel)
        msg2_id = entry.get("radio_msg2_id") or 0
        try:
            if msg2_id:
                await bot.edit_message_text(
                    text2,
                    chat_id=radio_channel,
                    message_id=msg2_id,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                logger.info(f"合集频道第二条已更新 | bgm_id={bgm_id} msg_id={msg2_id}")
            else:
                msg2 = await bot.send_message(
                    radio_channel,
                    text2,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                msg2_id = msg2.message_id
                entry["radio_msg2_id"] = msg2_id
                self._save_bangumis()
                logger.info(f"合集频道第二条已发送 | bgm_id={bgm_id} msg_id={msg2_id}")
        except Exception:
            logger.exception(f"更新合集频道第二条失败 | bgm_id={bgm_id}")

    async def _update_radio_msg1(
        self, bot, radio_channel, bgm_id: str, bgm_data: dict, entry: dict, msg1_id: int
    ) -> None:
        """编辑合集频道第一条消息，自动兼容图文/纯文本双向回退。"""
        text1 = await self._build_radio_msg1(bgm_id, bgm_data, entry)
        has_photo = entry.get("radio_msg1_has_photo")
        if has_photo is None:
            has_photo = bool(bgm_data.get("image_url"))
        try:
            if has_photo:
                try:
                    await bot.edit_message_caption(
                        chat_id=radio_channel,
                        message_id=msg1_id,
                        caption=text1,
                        parse_mode="HTML",
                    )
                except Exception as e:
                    if "there is no caption" in str(e).lower() or "not modified" not in str(e).lower():
                        await bot.edit_message_text(
                            text1,
                            chat_id=radio_channel,
                            message_id=msg1_id,
                            parse_mode="HTML",
                            disable_web_page_preview=True,
                        )
                        entry["radio_msg1_has_photo"] = False
                        self._save_bangumis()
                    else:
                        raise
            else:
                try:
                    await bot.edit_message_text(
                        text1,
                        chat_id=radio_channel,
                        message_id=msg1_id,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                    )
                except Exception as e:
                    if "there is no text" in str(e).lower():
                        await bot.edit_message_caption(
                            chat_id=radio_channel,
                            message_id=msg1_id,
                            caption=text1,
                            parse_mode="HTML",
                        )
                        entry["radio_msg1_has_photo"] = True
                        self._save_bangumis()
                    else:
                        raise
            logger.info(f"合集频道第一条已更新进度 | bgm_id={bgm_id} msg_id={msg1_id}")
        except Exception as e:
            if "message is not modified" in str(e).lower():
                return
            logger.exception(
                f"更新合集频道第一条失败 | bgm_id={bgm_id} msg_id={msg1_id}"
            )

    # ── Mikan 搜索 ────────────────────────────────────────────────────────────

    async def search_mikan(self, keyword: str, limit: int = 10) -> list[dict]:
        """
        在 Mikan 搜索番剧，返回候选列表。
        每项：{"mikan_id": int, "title": str, "image_url": str}
        """
        import urllib.parse

        url = f"https://mikanani.me/Home/Search?searchstr={urllib.parse.quote(keyword)}"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status != 200:
                        logger.warning(
                            f"Mikan 搜索失败 | keyword={keyword!r} status={resp.status}"
                        )
                        return []
                    html = await resp.text()
        except Exception:
            logger.exception(f"Mikan 搜索异常 | keyword={keyword!r}")
            return []

        soup = BeautifulSoup(html, "html.parser")
        results: list[dict] = []
        seen: set[int] = set()
        for a in soup.select("ul.an-ul li a[href*='/Home/Bangumi/']"):
            href = str(a.get("href") or "")
            m = re.search(r"/Home/Bangumi/(\d+)", href)
            if not m:
                continue
            mikan_id = int(m.group(1))
            if mikan_id in seen:
                continue
            seen.add(mikan_id)
            # title 优先取 div.an-text 的 title 属性，其次 text content
            title_div = a.select_one(".an-text")
            if title_div:
                _t_attr = title_div.get("title")
                _t_attr = str(_t_attr) if _t_attr else ""
                title = (_t_attr or title_div.get_text(strip=True) or "").strip()
            else:
                title = a.get_text(strip=True)
            # 封面图（data-src）
            img_tag = a.select_one("span[data-src]")
            image_url = str(img_tag.get("data-src") or "") if img_tag else ""
            if image_url and image_url.startswith("/"):
                image_url = "https://mikanani.me" + image_url
            results.append(
                {"mikan_id": mikan_id, "title": title, "image_url": image_url}
            )
            if len(results) >= limit:
                break
        logger.info(f"Mikan 搜索 | keyword={keyword!r} results={len(results)}")
        return results

    # ── 字幕组爬取 ────────────────────────────────────────────────────────────

    async def fetch_mikan_subgroups(self, mikan_id: Any) -> list[dict]:
        """
        爬取 Mikan 番剧页面，返回字幕组列表。
        每条格式：{"name": str, "subgroup_id": str}

        注意：这里的 subgroup_id 取自 Mikan 的「字幕组 ID」，
        即 /RSS/Bangumi?bangumiId=xxx&subgroupid=YYY 里的 YYY，
        以及页面上 <div class="subgroup-text" id="YYY"> 对应的 id。
        同一字幕组还会有一个 PublishGroupId（/Home/PublishGroup/ZZZ），
        但 ExpandEpisodeTable / RSS 等接口使用的都是 subgroupid=YYY，
        不能混用。
        """
        url = f"https://mikanani.me/Home/Bangumi/{mikan_id}"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        timeout = aiohttp.ClientTimeout(total=20)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers, timeout=timeout) as resp:
                    if resp.status != 200:
                        logger.warning(
                            f"无法访问 Mikan 页面 {mikan_id}，状态码: {resp.status}"
                        )
                        return []
                    html = await resp.text()
        except Exception as e:
            logger.error(f"爬取字幕组失败: {e}")
            return []

        soup = BeautifulSoup(html, "html.parser")

        # 首选：从字幕组区块 <div class="subgroup-text" id="{subgroup_id}"> 中提取。
        # 示例：
        #   <div class="subgroup-text" id="1236">
        #       <a href="/Home/PublishGroup/1009">绿茶字幕组</a>
        #       <a href="/RSS/Bangumi?bangumiId=3766&subgroupid=1236">RSS</a>
        #       ...
        #   </div>
        subgroups: list[dict] = []
        seen_ids: set[str] = set()

        for div in soup.select("div.subgroup-text"):
            sgid = str(div.get("id") or "").strip()
            if not sgid:
                continue
            name_a = div.select_one("a[href*='/Home/PublishGroup/']")
            name = name_a.get_text(strip=True) if name_a else ""
            if not name or sgid in seen_ids:
                continue
            seen_ids.add(sgid)
            subgroups.append({"name": name, "subgroup_id": sgid})

        # 若页面结构变动导致上述选择失败，则回退到旧实现（用 PublishGroupId 兜底），
        # 虽然这类 ID 无法直接用于 ExpandEpisodeTable/RSS，但仍可用于 /set_sub 展示列表。
        if not subgroups:
            seen_pub_ids: set[str] = set()
            for a in soup.select("a[href*='/Home/PublishGroup/']"):
                name = a.get_text(strip=True)
                href = str(a.get("href") or "")
                m = re.search(r"/Home/PublishGroup/(\d+)", href)
                pub_id = m.group(1) if m else ""
                if name and pub_id and pub_id not in seen_pub_ids:
                    seen_pub_ids.add(pub_id)
                    subgroups.append({"name": name, "subgroup_id": pub_id})

        # 去重兜底：同名只保留第一个
        name_seen: set[str] = set()
        result: list[dict] = []
        for sg in subgroups:
            if sg["name"] not in name_seen:
                name_seen.add(sg["name"])
                result.append(sg)
        return result

    # ── 强制下载指定集 ─────────────────────────────────────────────────────────

    async def force_download_episode(
        self,
        bgm_id: str,
        episode: int,
        qbittorrent_service,
        pikpak_service,
        bot,
        radio_channel,
        file_channel,
        subgroup_id: str = "",
    ) -> tuple[bool, str]:
        """
        在 Mikan 页面（可选过滤字幕组）搜索第 episode 集并强制下载。
        返回 (成功, 消息)。
        """
        info = self.bangumis.get(str(bgm_id))
        if not info:
            return False, f"未找到番剧 {bgm_id}"

        mikan_id = info.get("mikanid") or info.get("mikan_id")
        if not mikan_id:
            return False, "该番剧未配置 Mikan ID"

        url = f"https://mikanani.me/Home/Bangumi/{mikan_id}"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        timeout = aiohttp.ClientTimeout(total=20)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers, timeout=timeout) as resp:
                    if resp.status != 200:
                        return False, f"无法访问 Mikan 页面（状态码 {resp.status}）"
                    html = await resp.text()
        except Exception as e:
            return False, f"请求失败: {e}"

        soup = BeautifulSoup(html, "html.parser")

        # 若指定字幕组，按 Mikan 实际 DOM 结构定位 <div class="subgroup-text" id="{id}"> 后的同级表格
        rows_to_check = []
        if subgroup_id:
            from bs4 import Tag

            sg_div = soup.find("div", class_="subgroup-text", id=str(subgroup_id)) or soup.find(
                id=f"subgroup-{subgroup_id}"
            )
            if sg_div and isinstance(sg_div, Tag):
                tbl = sg_div.find_next_sibling("table")
                if tbl and isinstance(tbl, Tag):
                    rows_to_check = tbl.select("tbody tr")
                else:
                    rows_to_check = sg_div.select("table.table tbody tr")
        if not rows_to_check:
            for table in soup.select("table.table"):
                rows_to_check.extend(table.select("tbody tr"))

        if not rows_to_check:
            return False, "Mikan 页面未找到种子列表"

        # 搜索包含集数的行，常见格式如 "[字幕组] 番名 第XX话" 或 "EP.XX" 等
        # 注意：优先匹配“单集种子”，避免第 1 集误命中 "01-12" 这类全集/合集包。
        ep_patterns = [
            rf"\b{episode:02d}\b",  # 01 / 02 / 12
            rf"第\s*{episode}\s*[话集回]",  # 第1话
            rf"EP\.?\s*{episode}\b",  # EP1 / EP.1
            rf"E{episode:02d}\b",  # E01 / E12
            rf"\[{episode:02d}\]",  # [01]
            rf"\[{episode}\]",  # [1]
        ]
        compiled = [re.compile(p, re.IGNORECASE) for p in ep_patterns]

        # 三类候选：
        # 1) best_single_*  → 明确的单集种子（非 batch，起止集都等于 episode）
        # 2) regex_*        → 解析不出集数但正则匹配到的行
        # 3) fallback_*     → 全集/合集等 batch 行（仅在前两类都不存在时使用）
        best_single_row = None
        best_single_title = ""
        regex_row = None
        regex_title = ""
        fallback_row = None
        fallback_title = ""

        for row in rows_to_check:
            _, title = self._extract_magnet(row)
            if not title:
                tds = row.select("td")
                title = tds[1].get_text(strip=True) if len(tds) > 1 else ""
            if not title:
                continue

            ti = parse_torrent_title(title)

            # 1) 先尝试用 parser 精确匹配集数
            if ti.ep_start != -1 and episode_matches(ti, episode):
                # 非 batch 且起止集都等于目标集 → 最理想候选，直接返回
                if not ti.is_batch and ti.ep_start == ti.ep_end == episode:
                    best_single_row = row
                    best_single_title = title
                    break
                # batch（如 01-12 / 全集），仅在没有更好候选时兜底使用
                if fallback_row is None:
                    fallback_row = row
                    fallback_title = title
                continue

            # 2) parser 无法识别集数时，再用正则粗匹配一遍标题
            if ti.ep_start == -1 and any(pat.search(title) for pat in compiled):
                if regex_row is None:
                    regex_row = row
                    regex_title = title

        if best_single_row is not None:
            matched_row = best_single_row
            matched_title = best_single_title
        elif regex_row is not None:
            matched_row = regex_row
            matched_title = regex_title
        else:
            matched_row = fallback_row
            matched_title = fallback_title

        if not matched_row:
            # 调试：打印前5行标题帮助排查
            sample_titles = []
            for row in rows_to_check[:5]:
                _, t = self._extract_magnet(row)
                if t:
                    sample_titles.append(t)
            logger.warning(
                f"未找到第 {episode} 集 | bgm_id={bgm_id} sample_titles={sample_titles}"
            )
            return False, (
                f"未在 Mikan 找到第 {episode} 集的种子\n"
                f"页面前几条标题：\n" + "\n".join(f"  · {t}" for t in sample_titles)
                if sample_titles
                else f"未在 Mikan 找到第 {episode} 集的种子（可尝试更换字幕组）"
            )

        magnet, _ = self._extract_magnet(matched_row)
        if not magnet:
            return False, f"找到标题但无法提取磁力链接\n{matched_title}"

        async def _run_force():
            async with self._get_bgm_lock(bgm_id):
                await self._process_torrent_row(
                    matched_row,
                    bgm_id,
                    info,
                    qbittorrent_service,
                    pikpak_service,
                    bot,
                    radio_channel,
                    file_channel,
                )

        task = asyncio.create_task(_run_force())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        logger.info(f"强制下载任务已提交 | title={matched_title}")
        return True, f"已提交下载任务，完成后自动推送\n{matched_title}"

    @staticmethod
    def _sanitize_filename(name: str, fallback: str = "file") -> str:
        name = (name or "").strip()
        if not name:
            name = fallback
        name = re.sub(r"[\\/:*?\"<>|]", "_", name)
        name = name.strip().strip(".")
        if not name:
            name = fallback
        return name[:180]

    def _extract_keepshare_link(self, row) -> str:
        """取 Mikan 行里「在线观看」的 keepshare 链接。

        这个链接是别人（Mikan 侧的发布者）已经在 PikPak 建好的分享，
        服务器 302 到 mypikpak.com/s/<id>，转存即可，不需要磁力做种。
        """
        try:
            for a in row.select("a[href]"):
                href = a.get("href") or ""
                if "keepshare" in href:
                    return href
        except Exception:
            logger.debug("提取 keepshare 链接失败")
        return ""

    async def _fetch_via_pikpak(
        self,
        pikpak_service,
        row,
        magnet: str,
        title: str,
        keepshare: str = "",
    ) -> tuple[str, str]:
        """经 PikPak 取文件，返回本地路径与文件名。

        顺序：先试 Mikan 行里的 keepshare 分享转存（服务端拷贝，秒级、
        不吃离线配额），失败再退回磁力离线下载。
        """
        if pikpak_service is None:
            return "", ""
        if not pikpak_service.is_available:
            if not await pikpak_service.login():
                logger.warning("PikPak 登录失败")
                return "", ""

        # 1) keepshare 分享转存
        if not keepshare and row is not None:
            keepshare = self._extract_keepshare_link(row)
        if keepshare:
            share_link = await pikpak_service.resolve_share_link(keepshare)
            if share_link:
                folder_id = await pikpak_service.ensure_folder()
                file_id, name = await pikpak_service.save_share_to_drive(
                    share_link, folder_id
                )
                if file_id:
                    try:
                        url = await pikpak_service.get_download_url(file_id)
                        if url:
                            path = await self._download_url_to_file(
                                url, name or title
                            )
                            if path and os.path.exists(path):
                                real_name = self._resolve_real_filename(name, path, title)
                                logger.info(
                                    f"PikPak 分享转存取回成功 | name={real_name} path={path}"
                                )
                                return path, real_name
                    finally:
                        cleanup_id = getattr(pikpak_service, "last_root_id", "") or file_id
                        try:
                            await pikpak_service.delete_file(cleanup_id)
                        except Exception:
                            logger.debug("清理云端转存文件失败")

        # 2) 磁力离线下载兜底
        task_id, file_id = await pikpak_service.offline_download(magnet)
        if not task_id and not file_id:
            logger.warning("PikPak 离线下载提交失败")
            return "", ""
        ok, file_id = await pikpak_service.wait_for_completion(task_id, file_id)
        if not ok or not file_id:
            logger.warning(f"PikPak 离线下载未完成 | task_id={task_id}")
            return "", ""
        name = pikpak_service.last_name or title
        cleanup_id = getattr(pikpak_service, "last_root_id", "") or file_id
        path = ""
        try:
            url = await pikpak_service.get_download_url(file_id)
            if url:
                path = await self._download_url_to_file(url, name)
        finally:
            try:
                await pikpak_service.delete_file(cleanup_id)
            except Exception:
                logger.debug("清理云端离线文件失败")
        if path and os.path.exists(path):
            return path, self._resolve_real_filename(name, path, title)
        return "", ""

    async def _download_url_to_file(self, url: str, file_name: str) -> str:
        safe_name = self._sanitize_filename(file_name)
        dest_dir = os.path.join(self.download_path, "pikpak")
        os.makedirs(dest_dir, exist_ok=True)

        base, ext = os.path.splitext(safe_name)
        if not base:
            base = "file"
        dest_path = os.path.join(dest_dir, safe_name)
        if os.path.exists(dest_path):
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            dest_path = os.path.join(dest_dir, f"{base}_{ts}_{uuid.uuid4().hex[:6]}{ext}")

        timeout = aiohttp.ClientTimeout(total=None, sock_connect=20, sock_read=300)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        logger.error(
                            f"PikPak 直链下载失败 | status={resp.status} url={url[:80]}"
                        )
                        return ""
                    with open(dest_path, "wb") as f:
                        async for chunk in resp.content.iter_chunked(1024 * 1024):
                            if chunk:
                                f.write(chunk)
            logger.info(f"PikPak 文件已下载 | path={dest_path}")
            return dest_path
        except Exception:
            logger.exception(f"PikPak 直链下载异常 | url={url[:80]}")
            try:
                if os.path.exists(dest_path):
                    os.remove(dest_path)
            except Exception:
                logger.exception(f"清理失败的下载文件异常 | path={dest_path}")
            return ""
