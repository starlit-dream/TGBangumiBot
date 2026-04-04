# AGENTS.md — services layer guide

This file applies to `D:\TGBangumiBot\services`.

## Overview

`services/` contains the main domain logic, persistent subscription state handling, and external integrations such as Bangumi, Mikan, qBittorrent, and PikPak.

## Where to look

| Task | Location | Notes |
|------|----------|-------|
| Subscription data rules | `bangumi_service.py` | Includes load/save, migration, alias sync, and update flow |
| Bangumi API search/info | `bangumi_service.py` | Keep returned field shape stable for handlers |
| qBittorrent integration | `qbittorrent_service.py` | Keep network failures logged and recoverable |
| PikPak integration | `pikpak_service.py` | Preserve fallback behavior when service is unavailable |
| Web scraping helpers | `web/` | Keep extraction concerns separate from Telegram presentation |

## Conventions

- Preserve backward compatibility for `data/bangumis.json`; add new fields through `_migrate_entry()`.
- Prefer exact IDs over name guessing when matching local subscriptions to remote Bangumi data.
- Keep API-facing result shapes stable once handlers consume them.
- Put external I/O behind clear logging and defensive error handling.
- Keep persistence writes focused; avoid unrelated mutations to stored runtime state during narrow fixes.

## Anti-patterns

- Do not change the bangumi entry schema without migration logic.
- Do not silently swallow integration failures; log them with enough context to debug.
- Do not mix Telegram formatting or UI text generation into service methods unless the file already owns that exact channel-output responsibility.
- Do not guess canonical names when existing Bangumi data, aliases, or parsed filename data already provide a stronger signal.

## Validation

- Run `ruff check` and `py_compile` on touched service files.
- If search or metadata fields change, verify the handler-facing output still matches existing consumers.
- If persistence or migration logic changes, inspect the affected entry defaults before finishing.
