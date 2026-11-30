"""从频道历史重建订阅库。

Bot API 没有「读历史」的接口，MTProto 的 messages.getHistory 对 bot 账号同样禁用
（BotMethodInvalidError）。可行的办法是 channels.getMessages：按已知 message_id 批量取，
不存在的 ID 返回空。于是按 100 个 ID 一批向上穷举，就能把频道扫一遍。
"""
from __future__ import annotations

import asyncio
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime

from telethon import TelegramClient

UA = "TGBangumiBot/rebuild (+https://github.com/starlit-dream/TGBangumiBot)"

CAPTION_RE = re.compile(
    r"名称：\s*(?P<name>[^\n]*)\n"
    r"集数：(?P<ep>-?\d+)(?P<fin>\s*#fin)?\n"
    r"字幕组：\s*(?P<sub>[^\n]*)\n"
    r"语言：\s*(?P<lang>[^\n]*)\n"
    r"时间：\s*(?P<season>[^\n]*)\n"
    r"格式：\s*(?P<fmt>[^\n]*)\n"
    r"(?:标签：\s*(?P<tags>[^\n]*)\n)?"
    r"Bangumi：(?P<url>https://bgm\.tv/subject/(?P<bgmid>\d+))\n"
    r"原始名称：(?P<orig>[^\n]*)"
)


def _tags(s: str | None) -> list[str]:
    return [t.lstrip("#") for t in (s or "").split() if t.startswith("#")]


def parse_caption(text: str) -> dict | None:
    m = CAPTION_RE.search(text or "")
    if not m:
        return None
    return {
        "bgmid": m.group("bgmid"),
        "ep": int(m.group("ep")),
        "fin": bool(m.group("fin")),
        "name_tags": _tags(m.group("name")),
        "sub_tags": _tags(m.group("sub")),
        "lang_tags": _tags(m.group("lang")),
        "season": m.group("season").strip(),
        "fmt_tags": _tags(m.group("fmt")),
        "bgm_tags": _tags(m.group("tags")),
        "original_name": m.group("orig").strip(),
    }


async def scan_channel(
    client: TelegramClient,
    chat: int,
    step: int = 100,
    max_id: int = 30000,
    max_retries: int = 3,
):
    from telethon.errors import FloodWaitError

    found: dict[int, object] = {}
    empty_streak = 0
    start = 1
    retries = 0
    while start <= max_id:
        ids = list(range(start, min(start + step, max_id + 1)))
        try:
            msgs = await client.get_messages(chat, ids=ids)
            retries = 0
        except FloodWaitError as e:
            await asyncio.sleep(e.seconds + 1)
            continue
        except Exception:  # noqa: BLE001
            retries += 1
            if retries >= max_retries:
                break
            await asyncio.sleep(2 * retries)
            continue
        hit = sum(1 for m in msgs if m is not None)
        for m in msgs:
            if m is not None:
                found[m.id] = m
        empty_streak = empty_streak + 1 if hit == 0 else 0
        if empty_streak >= 3:
            break
        start += step
        await asyncio.sleep(0.4)
    return found


def group_by_bgm(found: dict[int, object]) -> dict[str, dict]:
    """把文件频道的集数消息按 bgmid 归组。"""
    out: dict[str, dict] = {}
    for mid in sorted(found):
        msg = found[mid]
        data = parse_caption(msg.message or "")
        if not data:
            continue
        g = out.setdefault(
            data["bgmid"],
            {
                "bgmid": data["bgmid"],
                "eps": {},
                "first_seen": None,
                "sub_tags": set(),
                "lang_tags": set(),
                "fmt_tags": set(),
                "bgm_tags": set(),
                "season": "",
            },
        )
        iso = msg.date.strftime("%Y-%m-%d %H:%M") if msg.date else ""
        if iso and (g["first_seen"] is None or iso < g["first_seen"]):
            g["first_seen"] = iso
        ep_key = str(data["ep"])
        # 同一集多次出现时保留最早的 message_id（首次推送）
        if ep_key not in g["eps"]:
            g["eps"][ep_key] = {
                "msg_id": mid,
                "original_name": data["original_name"],
                "sub_tags": data["sub_tags"],
                "lang_tags": data["lang_tags"],
                "fmt_tags": data["fmt_tags"],
                "bgm_tags": data["bgm_tags"],
                "season": data["season"],
                "fin": data["fin"],
            }
        g["sub_tags"].update(data["sub_tags"])
        g["lang_tags"].update(data["lang_tags"])
        g["fmt_tags"].update(data["fmt_tags"])
        g["bgm_tags"].update(data["bgm_tags"])
        if not g["season"]:
            g["season"] = data["season"]
    return out


def fetch_bgm(bgmid: str) -> dict:
    req = urllib.request.Request(f"https://api.bgm.tv/v0/subjects/{bgmid}", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def search_mikan(keyword: str, limit: int = 5) -> list[dict]:
    url = f"https://mikanani.me/Home/Search?searchstr={urllib.parse.quote(keyword)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        html = resp.read().decode("utf-8", "ignore")
    hits = []
    for m in re.finditer(r'href="/Home/Bangumi/(\d+)"[^>]*>(.*?)</a>', html, re.S):
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if title:
            hits.append({"mikanid": int(m.group(1)), "title": title})
        if len(hits) >= limit:
            break
    return hits


def build_entry(bgmid: str, g: dict, bgm_meta: dict | None) -> dict:
    eps = sorted(int(k) for k in g["eps"])
    nowep = eps[-1] if eps else 0
    mainname = ""
    nametag: list[str] = []
    total_ep = 0
    if bgm_meta:
        mainname = bgm_meta.get("name_cn") or bgm_meta.get("name") or ""
        for key in ("name_cn", "name"):
            if bgm_meta.get(key):
                nametag.append(bgm_meta[key])
        total_ep = int(bgm_meta.get("eps") or bgm_meta.get("total_episodes") or 0)
    entry = {
        "bgmid": bgmid,
        "mikanid": 0,
        "mainname": mainname,
        "nametag": nametag,
        "bgm_tags": sorted(g["bgm_tags"]),
        "subs": sorted(g["sub_tags"]),
        "sub": sorted(g["sub_tags"])[0] if g["sub_tags"] else "",
        "sublang": sorted(g["lang_tags"]),
        "format": sorted(g["fmt_tags"]),
        "extinf": [],
        "ep": total_ep,
        "epid": [],
        "nowep": nowep,
        "active": True,
        "last_sent_hash": "",
        "added_at": g["first_seen"] or datetime.now().strftime("%Y-%m-%d %H:%M"),
        "subgroup_id": 0,
        "sent_hashes": [f"REBUILT-{bgmid}-{e}" for e in eps],
        "radio_msg1_id": 0,
        "radio_msg2_id": 0,
        "ep_message_ids": {k: v["msg_id"] for k, v in sorted(g["eps"].items(), key=lambda kv: int(kv[0]))},
        "episodes_cache": [],
        "episodes_cache_at": "",
        "finished_notified": any(v["fin"] for v in g["eps"].values()),
        "retry_queue": [],
        "aliases": [],
        "ep_message_meta": {
            k: {
                "message_id": v["msg_id"],
                "kind": "caption",
                "fin_tag": " #fin" if v["fin"] else "",
                "sub_tag": " ".join(f"#{t}" for t in v["sub_tags"]),
                "lang_tags": " ".join(f"#{t}" for t in v["lang_tags"]),
                "season_text": v["season"],
                "fmt_tags": " ".join(f"#{t}" for t in v["fmt_tags"]),
                "tag_line": " ".join(f"#{t}" for t in v["bgm_tags"]),
                "original_name": v["original_name"],
            }
            for k, v in sorted(g["eps"].items(), key=lambda kv: int(kv[0]))
        },
        "alias_count": 0,
    }
    return entry


def _pad_hashes(entry: dict) -> None:
    """服务用 len(sent_hashes) 当进度指针；缺 hash 会触发「首次抓种」并重推第 1 集。"""
    try:
        nowep = int(entry.get("nowep") or 0)
    except Exception:
        nowep = 0
    hashes = list(entry.get("sent_hashes") or [])
    if len(hashes) >= nowep:
        entry["sent_hashes"] = hashes
        return
    hashes.extend(f"REBUILT-{entry.get('bgmid')}-{i}" for i in range(len(hashes) + 1, nowep + 1))
    entry["sent_hashes"] = hashes
    if not entry.get("last_sent_hash"):
        entry["last_sent_hash"] = hashes[-1]


def merge(existing: dict, rebuilt: dict) -> tuple[dict, list[str]]:
    """用重建结果补全现有库；现有条目已有的富字段（mikanid/sent_hashes 等）保留。"""
    import copy

    notes: list[str] = []
    merged = copy.deepcopy(existing)
    for bgmid, new in rebuilt.items():
        old = merged.get(bgmid)
        if not old:
            merged[bgmid] = new
            notes.append(f"新增 {bgmid} {new['mainname']}（{len(new['ep_message_ids'])} 集）")
            continue
        old_eps = {int(k) for k in (old.get("ep_message_ids") or {})}
        new_eps = {int(k) for k in new["ep_message_ids"]}
        extra = sorted(new_eps - old_eps)
        if extra:
            old.setdefault("ep_message_ids", {}).update(
                {str(e): new["ep_message_ids"][str(e)] for e in extra}
            )
            notes.append(f"补消息映射 {bgmid} {old.get('mainname')}: {extra}")
        if new["nowep"] > int(old.get("nowep") or 0):
            notes.append(f"推进进度 {bgmid} {old.get('mainname')}: {old.get('nowep')} -> {new['nowep']}")
            old["nowep"] = new["nowep"]
        for field in ("subs", "sublang", "format", "bgm_tags", "nametag"):
            cur = set(old.get(field) or [])
            add = [x for x in (new.get(field) or []) if x not in cur]
            if add:
                old[field] = sorted(cur | set(add))
        if extra:
            new_meta = new.get("ep_message_meta") or {}
            old_meta = old.setdefault("ep_message_meta", {})
            for e in extra:
                if str(e) in new_meta and str(e) not in old_meta:
                    old_meta[str(e)] = new_meta[str(e)]
    for entry in merged.values():
        _pad_hashes(entry)
    return merged, notes
