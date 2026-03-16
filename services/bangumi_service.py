import asyncio
import json
import os
import re
from datetime import datetime
from typing import Any

import aiohttp
from bs4 import BeautifulSoup
from loguru import logger

_WEEKDAY_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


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


class BangumiService:
    def __init__(
        self,
        data_dir: str = "data",
        bangumis_file: str = "bangumis.json",
        bgm_access_token: str = "",
        bgm_api_base: str = "https://api.bgm.tv",
    ):
        self.data_dir = data_dir
        self.bangumis_file = os.path.join(data_dir, bangumis_file)
        os.makedirs(data_dir, exist_ok=True)

        self._bgm_access_token = (bgm_access_token or os.environ.get("BGM_ACCESS_TOKEN") or "").strip()
        self._bgm_api_base = (bgm_api_base or "https://api.bgm.tv").rstrip("/")

        self.bangumis = self._load_bangumis()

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
            async with session.get(url, headers=self._bangumi_api_headers()) as response:
                if response.status == 200:
                    data = await response.json()
                elif response.status == 404:
                    logger.warning(f"Bangumi API: 番剧不存在 | subject_id={subject_id} url={url}")
                    return {}
                else:
                    body = await response.text()
                    logger.error(
                        f"Bangumi API 返回异常状态码 | subject_id={subject_id} "
                        f"status={response.status} url={url} body={body[:300]!r}"
                    )
                    return {}

        infobox = _infobox_to_map(data.get("infobox"))

        raw_air_date = (
            data.get("date")
            or data.get("air_date")
            or infobox.get("放送开始")
            or infobox.get("首播")
            or ""
        )
        air_date = _extract_date_iso(raw_air_date) or _extract_date_iso(infobox.get("放送开始") or "")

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
        entry.setdefault("sub", "")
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
                    return {}
                migrated: dict[str, dict] = {}
                for k, v in data.items():
                    migrated[str(k)] = self._migrate_entry(v)
                return migrated
        except Exception:
            logger.exception(f"读取 bangumis.json 失败 | path={self.bangumis_file}")
            return {}

    def _save_bangumis(self) -> None:
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            with open(self.bangumis_file, "w", encoding="utf-8") as f:
                json.dump(self.bangumis, f, ensure_ascii=False, indent=4)
            logger.debug(f"bangumis.json 已保存 | path={self.bangumis_file} entries={len(self.bangumis)}")
        except Exception:
            logger.exception(f"保存 bangumis.json 失败 | path={self.bangumis_file}")

    def add_bangumi(
        self,
        bgm_id: int | str,
        mikan_id: int | str,
        mainname: str | None = None,
        nametag: list[str] | None = None,
        sub: str | None = None,
        sublang: list[str] | None = None,
        format: list[str] | None = None,
        extinf: list[str] | None = None,
        ep: int | None = None,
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

        new_entry = {
            "bgmid": bgm_id_str,
            "mikanid": mikan_id_int,
            "mainname": (mainname or f"番剧{bgm_id_str}").strip(),
            "nametag": nametag or [],
            "sub": (sub or "").strip(),
            "sublang": sublang or ["CHS"],
            "format": format or ["MP4", "H264", "AAC"],
            "extinf": extinf or [],
            "ep": ep_int,
            "epid": [],
            "nowep": 0,
            "active": True,
            "last_sent_hash": "",
            "added_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        self.bangumis[bgm_id_str] = self._migrate_entry(new_entry)
        self._save_bangumis()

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

    def remove_bangumi(self, bgm_id: str) -> str | None:
        key = str(bgm_id).strip()
        if key not in self.bangumis:
            logger.warning(f"番剧 {key} 不存在")
            return None
        name = self.bangumis[key].get("mainname") or self.bangumis[key].get("name") or key
        del self.bangumis[key]
        self._save_bangumis()
        return name

    def get_all_bangumis(self) -> dict[str, dict]:
        return self.bangumis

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
            title = title_a.get_text(strip=True) if title_a else tds[1].get_text(strip=True)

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
        bot,
        radio_channel,
        file_channel,
    ) -> bool:
        """处理单行种子数据。返回 True 表示已处理过该 hash（停止继续遍历）；False 表示是新条目已推送。"""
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

            if not title:
                title = "未知标题"

            if torrent_hash == (info.get("last_sent_hash") or ""):
                return True  # 已处理过，停止遍历

            if qbittorrent_service:
                qbittorrent_service.add_torrent(magnet)

            # 更新 entry：last_sent_hash + nowep 去重计数
            entry = self.bangumis[bgm_id]
            sent_hashes: list = entry.setdefault("sent_hashes", [])
            if torrent_hash not in sent_hashes:
                sent_hashes.append(torrent_hash)
                entry["nowep"] = len(sent_hashes)
            entry["last_sent_hash"] = torrent_hash
            if not entry.get("mainname"):
                entry["mainname"] = title.split(" ")[0]
            self._save_bangumis()

            bgm_data = await self.get_bangumi_info(bgm_id)
            if not bgm_data:
                logger.error(
                    f"获取番剧信息失败，跳过推送 | bgm_id={bgm_id} name={entry.get('mainname','?')} "
                    f"title={title!r}"
                )
                return False

            # 统一从 entry 读最新 mainname
            mainname = entry.get("mainname") or bgm_data.get("name_cn") or bgm_data.get("name") or title
            ep_count = entry.get("ep") or bgm_data.get("episodes") or 0
            nowep = entry["nowep"]

            fin_tag = " #fin" if ep_count > 0 and nowep >= ep_count else ""

            sub_tags = f"#{info.get('sub', '').replace(' ', '_')}" if info.get("sub") else ""
            lang_tags = " ".join([f"#{lang}" for lang in (info.get("sublang") or ["CHS"])])
            format_tags = " ".join([f"#{fmt}" for fmt in (info.get("format") or ["MP4", "H264", "AAC"])])

            year = (bgm_data.get("air_date") or "").split("-")[0]
            season = bgm_data.get("season") or ""
            season_text = f"#{year}年{season}季" if year and season else ""

            radio_msg = (
                f"名称： #{mainname.replace(' ', '_')}\n"
                f"季度： {season_text}\n"
                f"Bangumi：https://bgm.tv/subject/{bgm_id}\n"
                f"放送开始：{bgm_data.get('air_date') or '未知'}\n"
                f"放送日： #{bgm_data.get('weekday_cn') or '未知'}\n"
                f"当前进度：{nowep}/{ep_count}{fin_tag}\n"
                f"放送结束：{bgm_data.get('end_date') or '未知'}"
            )
            await self._send_to_channels(bot, radio_channel, radio_msg)

            file_msg = (
                f"名称： #{mainname.replace(' ', '_')}\n"
                f"集数：{ep_count}{fin_tag}\n"
                f"字幕组： {sub_tags}\n"
                f"语言： {lang_tags}\n"
                f"时间： {season_text}\n"
                f"格式： {format_tags}\n"
                f"Bangumi：https://bgm.tv/subject/{bgm_id}"
            )
            await self._send_to_channels(bot, file_channel, file_msg)
            logger.info(
                f"推送成功 | bgm_id={bgm_id} name={mainname!r} ep={nowep}/{ep_count} "
                f"hash={torrent_hash[:8]}… title={title!r}"
            )
            return False  # 新条目已推送，继续遍历剩余行

        except Exception:
            title_safe = ""
            try:
                tds = row.select("td")
                title_safe = tds[1].get_text(strip=True) if len(tds) > 1 else "(无法获取标题)"
            except Exception:
                pass
            logger.exception(
                f"处理种子行失败 | bgm_id={bgm_id} name={info.get('mainname','?')} title={title_safe!r}"
            )
            return False

    async def _check_single_bangumi_by_id(
        self,
        bgm_id: str,
        qbittorrent_service,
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
                session, str(bgm_id), info, qbittorrent_service, bot, radio_channel, file_channel
            )

    async def check_all_updates(self, qbittorrent_service, bot, radio_channel, file_channel) -> None:
        """并发检查所有番剧的更新。"""
        logger.info("开始检查所有番剧更新...")
        async with aiohttp.ClientSession() as session:
            tasks = []
            for bgm_id, info in self.bangumis.items():
                if not info.get("active", info.get("enabled", True)):
                    continue
                tasks.append(
                    self._check_single_bangumi(
                        session, bgm_id, info, qbittorrent_service, bot, radio_channel, file_channel
                    )
                )
            if tasks:
                await asyncio.gather(*tasks)

    def _filter_rows_by_sub(self, rows: list, info: dict) -> list:
        """
        若番剧配置了字幕组（sub 字段），优先返回标题包含该字幕组名的行；
        若过滤后为空则回退到全部行，避免漏推。
        同时按 sublang / format 做软过滤（有匹配则优先，无匹配不丢弃）。
        """
        sub = (info.get("sub") or "").strip()
        sublang = [s.upper() for s in (info.get("sublang") or [])]
        fmt = [f.upper() for f in (info.get("format") or [])]

        def _title(row) -> str:
            tds = row.select("td")
            return tds[1].get_text(strip=True) if len(tds) > 1 else ""

        # 字幕组过滤
        if sub:
            sub_rows = [r for r in rows if sub.lower() in _title(r).lower()]
            if sub_rows:
                rows = sub_rows
            else:
                logger.debug(f"字幕组 '{sub}' 未匹配任何行，使用全部行")

        # 语言软过滤
        if sublang:
            lang_rows = [r for r in rows if any(l in _title(r).upper() for l in sublang)]
            if lang_rows:
                rows = lang_rows

        # 格式软过滤
        if fmt:
            fmt_rows = [r for r in rows if any(f in _title(r).upper() for f in fmt)]
            if fmt_rows:
                rows = fmt_rows

        return rows

    async def _check_single_bangumi(
        self,
        session: aiohttp.ClientSession,
        bgm_id: str,
        info: dict,
        qbittorrent_service,
        bot,
        radio_channel,
        file_channel,
    ) -> None:
        """检查单个番剧的更新。"""
        try:
            mikan_id = info.get("mikanid", info.get("mikan_id"))
            html = await self._fetch_mikan_updates(session, mikan_id)
            if not html:
                return

            soup = BeautifulSoup(html, "html.parser")
            table = soup.select_one("table.table")
            if not table:
                return

            rows = table.select("tbody tr")
            rows = self._filter_rows_by_sub(rows, info)

            for row in rows:
                # 返回 True 表示遇到已处理过的 hash，停止遍历
                if await self._process_torrent_row(
                    row, bgm_id, info, qbittorrent_service, bot, radio_channel, file_channel
                ):
                    break
        except Exception:
            name = self.bangumis.get(bgm_id, {}).get("mainname", "?")
            logger.exception(f"检查番剧更新异常 | bgm_id={bgm_id} name={name!r} mikan_id={self.bangumis.get(bgm_id,{}).get('mikanid','?')}")

    async def _fetch_mikan_updates(self, session: aiohttp.ClientSession, mikan_id: Any) -> str | None:
        url = f"https://mikanani.me/Home/Bangumi/{mikan_id}"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        timeout = aiohttp.ClientTimeout(total=20)
        try:
            async with session.get(url, headers=headers, timeout=timeout) as resp:
                if resp.status != 200:
                    logger.warning(
                        f"Mikan 页面返回非 200 | mikan_id={mikan_id} status={resp.status} url={url}"
                    )
                    return None
                html = await resp.text()
                logger.debug(f"Mikan 页面获取成功 | mikan_id={mikan_id} size={len(html)} bytes")
                return html
        except asyncio.TimeoutError:
            logger.error(f"Mikan 请求超时（20s）| mikan_id={mikan_id} url={url}")
            return None
        except Exception:
            logger.exception(f"Mikan 请求异常 | mikan_id={mikan_id} url={url}")
            return None

    async def _send_to_channels(self, bot, channel, text: str) -> None:
        try:
            await bot.send_message(channel, text, disable_web_page_preview=True)
            logger.debug(f"频道消息发送成功 | channel={channel} len={len(text)}")
        except Exception:
            logger.exception(f"发送到频道失败 | channel={channel} text_preview={text[:80]!r}")

    # ── 字幕组爬取 ────────────────────────────────────────────────────────────

    async def fetch_mikan_subgroups(self, mikan_id: Any) -> list[dict]:
        """
        爬取 Mikan 番剧页面，返回字幕组列表。
        每条格式：{"name": str, "subgroup_id": str}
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
                        logger.warning(f"无法访问 Mikan 页面 {mikan_id}，状态码: {resp.status}")
                        return []
                    html = await resp.text()
        except Exception as e:
            logger.error(f"爬取字幕组失败: {e}")
            return []

        soup = BeautifulSoup(html, "html.parser")
        subgroups: list[dict] = []
        seen: set[str] = set()

        # Mikan 页面：字幕组链接形如 /Home/PublishGroup/{id}
        for a in soup.select("a[href*='/Home/PublishGroup/']"):
            name = a.get_text(strip=True)
            href = str(a.get("href") or "")
            m = re.search(r"/Home/PublishGroup/(\d+)", href)
            subgroup_id = m.group(1) if m else ""
            if name and subgroup_id and subgroup_id not in seen:
                seen.add(subgroup_id)
                subgroups.append({"name": name, "subgroup_id": subgroup_id})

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

        # 构建 URL：若指定字幕组则访问字幕组子页面
        if subgroup_id:
            url = f"https://mikanani.me/Home/Bangumi/{mikan_id}#subgroup-{subgroup_id}"
            # Mikan 字幕组过滤实际上是同一页，通过 anchor 区分；直接用番剧页面爬全表再过滤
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

        # 若指定字幕组，找到对应的 subgroup 区块内的行
        rows_to_check = []
        if subgroup_id:
            # Mikan 使用 <div id="subgroup-{id}"> 包裹各字幕组区块
            sg_div = soup.find(id=f"subgroup-{subgroup_id}")
            from bs4 import Tag
            if sg_div and isinstance(sg_div, Tag):
                rows_to_check = sg_div.select("table.table tbody tr")
        if not rows_to_check:
            table = soup.select_one("table.table")
            if table:
                rows_to_check = table.select("tbody tr")

        if not rows_to_check:
            return False, "Mikan 页面未找到种子列表"

        # 搜索包含集数的行，常见格式如 "[字幕组] 番名 第XX话" 或 "EP.XX" 等
        ep_patterns = [
            rf"\b{episode:02d}\b",
            rf"第\s*{episode}\s*[话集回]",
            rf"EP\.?\s*{episode}\b",
            rf"E{episode:02d}\b",
            rf"\[{episode:02d}\]",
            rf"\[{episode}\]",
        ]
        compiled = [re.compile(p, re.IGNORECASE) for p in ep_patterns]

        matched_row = None
        matched_title = ""
        for row in rows_to_check:
            _, title = self._extract_magnet(row)
            if not title:
                tds = row.select("td")
                title = tds[1].get_text(strip=True) if len(tds) > 1 else ""
            if not title:
                continue
            if any(pat.search(title) for pat in compiled):
                matched_row = row
                matched_title = title
                break

        if not matched_row:
            # 调试：打印前5行标题帮助排查
            sample_titles = []
            for row in rows_to_check[:5]:
                _, t = self._extract_magnet(row)
                if t:
                    sample_titles.append(t)
            logger.warning(
                f"未找到第 {episode} 集 | bgm_id={bgm_id} "
                f"sample_titles={sample_titles}"
            )
            return False, (
                f"未在 Mikan 找到第 {episode} 集的种子\n"
                f"页面前几条标题：\n" + "\n".join(f"  · {t}" for t in sample_titles)
                if sample_titles else f"未在 Mikan 找到第 {episode} 集的种子（可尝试更换字幕组）"
            )

        magnet, _ = self._extract_magnet(matched_row)
        if not magnet:
            return False, f"找到标题但无法提取磁力链接\n{matched_title}"

        if qbittorrent_service:
            try:
                qbittorrent_service.add_torrent(magnet)
            except Exception as e:
                return False, f"加入 qBittorrent 失败: {e}"

        logger.info(f"强制下载: {matched_title}")
        return True, f"已加入下载队列\n{matched_title}"
