import os
import re
from datetime import datetime
from typing import Any

import requests
from loguru import logger

_WEEKDAY_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def _extract_date_iso(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""

    for pat in (
        r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})",
        r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日",
    ):
        m = re.search(pat, s)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                datetime(y, mo, d)
                return f"{y:04d}-{mo:02d}-{d:02d}"
            except ValueError:
                return ""

    return ""


def _weekday_cn(date_iso: str) -> str:
    try:
        dt = datetime.strptime(date_iso, "%Y-%m-%d")
    except Exception:
        return ""
    return _WEEKDAY_CN[dt.weekday()]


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


class BangumiInfoExtractor:
    @staticmethod
    def extract_bangumi_info(bgmid, status):
        """
        通过 Bangumi API v0 获取条目信息（替代 bgm.tv 网页爬虫）。

        :param bgmid: Bangumi subject id（数字）
        :param status: 当前进度（用于上层格式化）
        :return: 信息 dict（兼容旧 web_process.py 的字段）
        """
        try:
            raw = str(bgmid).strip()
            if raw.isdigit():
                subject_id = int(raw)
            else:
                m = re.search(r"(\d+)", raw)
                if not m:
                    raise ValueError
                subject_id = int(m.group(1))
            if subject_id <= 0:
                raise ValueError
        except Exception:
            logger.error(f"无效的 Bangumi ID: {bgmid}")
            return None

        url = f"https://api.bgm.tv/v0/subjects/{subject_id}"
        headers = {
            "User-Agent": "TGBangumiBot/1.0",
            "Accept": "application/json",
        }
        token = (os.environ.get("BGM_ACCESS_TOKEN") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            resp = requests.get(url, headers=headers, timeout=10)
            if resp.status_code != 200:
                logger.error(f"Bangumi API 请求失败: {resp.status_code} - {resp.text[:200]}")
                return None
            data = resp.json()
            if not isinstance(data, dict):
                logger.error(f"Bangumi API 返回非对象 JSON: {type(data).__name__}")
                return None
        except Exception as e:
            logger.error(f"Bangumi API 请求异常: {e}")
            return None

        infobox = _infobox_to_map(data.get("infobox"))

        raw_air_date = data.get("date") or data.get("air_date") or infobox.get("放送开始") or ""
        air_date_iso = _extract_date_iso(raw_air_date) or _extract_date_iso(infobox.get("放送开始") or "")
        air_end_iso = _extract_date_iso(infobox.get("放送结束") or "")

        # 季度标签（保持旧格式：#202401冬 / #202404春 / #202407夏 / #202410秋）
        season = "未知"
        if air_date_iso:
            try:
                dt = datetime.strptime(air_date_iso, "%Y-%m-%d")
                y, m = dt.year, dt.month
                if 1 <= m <= 3:
                    season = f"#{y}01冬"
                elif 4 <= m <= 6:
                    season = f"#{y}04春"
                elif 7 <= m <= 9:
                    season = f"#{y}07夏"
                else:
                    season = f"#{y}10秋"
            except Exception:
                season = "未知"

        air_day = (infobox.get("放送星期") or infobox.get("放送日") or "").strip()
        if not air_day and air_date_iso:
            air_day = _weekday_cn(air_date_iso)
        if not air_day:
            air_day = "未知"

        episode_count = (
            infobox.get("话数")
            or infobox.get("集数")
            or data.get("total_episodes")
            or data.get("eps")
            or "暂无"
        )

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

        website = (
            infobox.get("官方网站")
            or infobox.get("官网")
            or infobox.get("website")
            or ""
        )

        summary = (data.get("summary") or "").strip() or "无简介"

        return {
            "summary": summary,
            "bgmid": str(subject_id),
            "air_date": air_date_iso or "未知",
            "air_day": air_day,
            "air_end": air_end_iso or "未知",
            "website": website,
            "episode_count": str(episode_count),
            "image_url": image_url,
            "season": season,
            "status": status,
        }
