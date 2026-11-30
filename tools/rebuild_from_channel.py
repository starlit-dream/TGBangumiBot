"""CLI：从文件频道历史重建订阅库（先看差异，再决定是否写入）。

    .venv/bin/python tools/rebuild_from_channel.py          # 只报告
    .venv/bin/python tools/rebuild_from_channel.py --write  # 写回 data/bangumis.json
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.channel_rebuild import (  # noqa: E402
    build_entry,
    fetch_bgm,
    group_by_bgm,
    merge,
    scan_channel,
    search_mikan,
)
from telethon import TelegramClient  # noqa: E402

CONFIG = json.loads((ROOT / "config.local.json").read_text(encoding="utf-8"))
DB = ROOT / "data" / "bangumis.json"
SESSION = "/opt/data/state/tg-bot-mtproto"


async def main() -> None:
    write = "--write" in sys.argv
    chat = int(str(CONFIG["file_channel"]).strip())
    async with TelegramClient(SESSION, int(CONFIG["tg_api_id"]), CONFIG["tg_api_hash"]) as client:
        await client.start(bot_token=CONFIG["bot_token"])
        found = await scan_channel(client, chat)

    grouped = group_by_bgm(found)
    print(f"扫描：消息 {len(found)} 条，番剧 {len(grouped)} 部")

    rebuilt: dict[str, dict] = {}
    for bgmid, g in grouped.items():
        try:
            meta = fetch_bgm(bgmid)
        except Exception as exc:  # noqa: BLE001
            meta = None
            print(f"  [warn] Bangumi {bgmid} 元数据失败: {exc}")
        entry = build_entry(bgmid, g, meta)
        if entry["mainname"]:
            try:
                hits = search_mikan(entry["mainname"])
            except Exception:  # noqa: BLE001
                hits = []
            if hits:
                entry["mikanid"] = hits[0]["mikanid"]
                entry["mikan_title"] = hits[0]["title"]
            else:
                print(f"  [warn] Mikan 未匹配到 {entry['mainname']}")
        rebuilt[bgmid] = entry
        mark = "!" if not entry["mikanid"] else " "
        print(
            f" {mark} {bgmid} {entry['mainname'] or '(无标题)'}"
            f" 集={entry['nowep']}/{entry['ep']} mikan={entry['mikanid']}"
            f" 字幕组={entry['subs']}"
        )

    existing = json.loads(DB.read_text(encoding="utf-8")) if DB.exists() else {}
    merged, notes = merge(existing, rebuilt)
    print("\n合并结果：")
    for n in notes:
        print("  ·", n)
    print(f"\n条目数 {len(existing)} -> {len(merged)}")

    if write:
        DB.parent.mkdir(parents=True, exist_ok=True)
        if DB.exists():
            backup = DB.with_suffix(".json.bak")
            shutil.copy2(DB, backup)
            bak_note = f"（备份 {backup.name}）"
        else:
            bak_note = "（新建）"
        DB.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {DB}{bak_note}")


if __name__ == "__main__":
    asyncio.run(main())
