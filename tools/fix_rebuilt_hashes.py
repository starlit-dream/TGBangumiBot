"""一次性修复：重建后 sent_hashes 为空导致重复推送。

服务用 len(sent_hashes) 作为进度指针，重建的条目没有种子 hash，
于是「首次抓种」逻辑把第 1 集重推了一遍，并把 nowep 重置为 1。
这里按 nowep 补齐占位 hash，并删除刚产生的重复消息。
"""
from __future__ import annotations

import asyncio
import json

from telethon import TelegramClient

CFG = json.load(open("config.local.json", encoding="utf-8"))
DB = "data/bangumis.json"


def pad_hashes(entry: dict) -> int:
    try:
        nowep = int(entry.get("nowep") or 0)
    except Exception:
        nowep = 0
    hashes = list(entry.get("sent_hashes") or [])
    if len(hashes) >= nowep:
        return 0
    need = nowep - len(hashes)
    hashes.extend(f"REBUILT-{entry.get('bgmid')}-{i}" for i in range(len(hashes) + 1, nowep + 1))
    entry["sent_hashes"] = hashes
    if not entry.get("last_sent_hash"):
        entry["last_sent_hash"] = hashes[-1]
    return need


async def main() -> None:
    db = json.load(open(DB, encoding="utf-8"))

    # 1) 还原被重推破坏的条目
    e = db["514358"]
    e["nowep"] = 5
    e["ep_message_ids"]["1"] = 37
    e["sent_hashes"] = []
    e["last_sent_hash"] = ""
    print("514358 还原为 nowep=5, ep1 -> msg 37")

    # 2) 所有条目补齐占位 hash
    for bgmid, entry in db.items():
        added = pad_hashes(entry)
        if added:
            print(f"  {bgmid} 补 {added} 个占位 hash（nowep={entry['nowep']}）")

    json.dump(db, open(DB, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    # 3) 删除重复推送的文字消息
    async with TelegramClient("/opt/data/state/tg-bot-mtproto", int(CFG["tg_api_id"]), CFG["tg_api_hash"]) as c:
        await c.start(bot_token=CFG["bot_token"])
        await c.delete_messages(int(CFG["file_channel"]), [149])
        print("已删除重复消息 149")


asyncio.run(main())
