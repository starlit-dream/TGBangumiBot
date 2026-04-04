# AGENTS.md — bot layer guide

This file applies to `D:\TGBangumiBot\bot`.

## Overview

`bot/` is the Telegram interaction layer: command registration in `commands.py`, message and callback behavior in `handlers.py`.

## Where to look

| Task | Location | Notes |
|------|----------|-------|
| Register or rename a command | `commands.py` | Keep command list, dispatcher registration, and `/start` help text aligned |
| Add or change a handler | `handlers.py` | Verify both message path and callback path |
| Change FSM flow | `handlers.py` + `models/bangumi.py` | New states require matching handler registration |
| Change command visibility | `commands.py` + `main.py` | Keep Telegram command scopes and actual permission checks consistent |

## Conventions

- Treat `commands.py` as the source of truth for command names, descriptions, and registration.
- Keep handler permissions enforced in `handlers.py` even if command panels hide restricted commands.
- Reuse existing helper methods such as `_is_admin`, `_is_admin_cb`, and `_cb_message` instead of open-coding permission or callback-message handling.
- Keep callback prefixes short and stable; Telegram callback data must stay within 64 bytes.
- When changing search, picker, or pagination callbacks, check both button text and the actual callback behavior.

## Anti-patterns

- Do not add a new FSM state without registering its message handler.
- Do not add a callback path without validating cancel and back-navigation behavior.
- Do not let command names drift across `PUBLIC_COMMAND_SPECS`, `ADMIN_COMMAND_SPECS`, dispatcher registration, and `/start` text.
- Do not move business logic from `services/` into handlers except for thin presentation or routing glue.

## Manual checks

- For command changes, test the exact command path you touched.
- For callback-heavy flows, verify at least one forward path and one cancel/back path.
- For permission-sensitive commands, verify both admin and non-admin behavior.
