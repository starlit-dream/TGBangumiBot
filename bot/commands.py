from aiogram.filters import Command, StateFilter
from models.bangumi import Bangumi


def register_commands(dp, handlers):
    # 全局 /cancel：在任意 FSM state 下均可打断操作（必须最先注册）
    dp.message.register(handlers.cmd_cancel, Command("cancel"), StateFilter("*"))
    dp.message.register(handlers.cmd_start, Command("start"))
    dp.message.register(handlers.cmd_add, Command("add"))
    dp.message.register(handlers.cmd_list, Command("list"))
    dp.message.register(handlers.cmd_edit, Command("edit"))
    dp.message.register(handlers.cmd_remove, Command("remove"))
    dp.message.register(handlers.cmd_check, Command("check"))
    dp.message.register(handlers.cmd_force_dl, Command("force_dl"))
    dp.message.register(handlers.cmd_set_sub, Command("set_sub"))
    dp.message.register(handlers.cmd_status, Command("status"))
    dp.message.register(handlers.cmd_reset_progress, Command("reset_progress"))
    dp.message.register(handlers.cmd_manage, Command("manage"))
    dp.message.register(handlers.cmd_stats, Command("stats"))
    dp.message.register(handlers.cmd_backup, Command("backup"))
    dp.message.register(handlers.cmd_logs, Command("logs"))
    dp.message.register(handlers.cmd_health, Command("health"))
    dp.message.register(handlers.cmd_reboot, Command("reboot"))
    dp.message.register(handlers.cmd_shutdown, Command("shutdown"))
    dp.message.register(handlers.cmd_refresh_tags, Command("refresh_tags"))
    dp.message.register(handlers.cmd_pikpak_status, Command("pikpak_status"))
    dp.message.register(handlers.cmd_pikpak_relogin, Command("pikpak_relogin"))
    dp.message.register(handlers.cmd_pikpak_set_token, Command("pikpak_set_token"))
    dp.message.register(handlers.cmd_pikpak_help, Command("pikpak_help"))
    dp.message.register(handlers.cmd_upload_ep, Command("upload_ep"))
    dp.message.register(handlers.cmd_freeze, Command("freeze"))
    dp.message.register(handlers.cmd_revoke_ep, Command("revoke_ep"))
    # FSM 文字输入 handlers
    dp.message.register(handlers.receive_bangumi_id, Bangumi.waiting_for_bangumi_id)
    dp.message.register(handlers.receive_mikan_id, Bangumi.waiting_for_mikan_id)
    dp.message.register(handlers.receive_edit_value, Bangumi.waiting_for_edit_value)
    dp.message.register(handlers.receive_alias_manual, Bangumi.waiting_for_alias_manual)
    dp.message.register(
        handlers.handle_remove_id, Bangumi.waiting_for_remove_bangumi_id
    )
    dp.message.register(handlers.receive_force_dl_ep, Bangumi.waiting_for_force_dl_ep)
    dp.message.register(handlers.receive_sub_input, Bangumi.waiting_for_sub_input)
    dp.message.register(
        handlers.receive_search_keyword, Bangumi.waiting_for_search_keyword
    )
    dp.message.register(
        handlers.receive_mikan_id_manual, Bangumi.waiting_for_mikan_id_manual
    )
    dp.message.register(handlers.receive_pikpak_token, Bangumi.waiting_for_pikpak_token)
    # 搜索命令
    dp.message.register(handlers.cmd_search, Command("search"))
    # 只读番剧检索
    dp.message.register(handlers.cmd_s, Command("s"))
    dp.message.register(handlers.cmd_bangumisearch, Command("bangumisearch"))
    dp.message.register(
        handlers.receive_bangumisearch_keyword,
        Bangumi.waiting_for_bangumisearch_keyword,
    )
    dp.message.register(
        handlers.receive_sub_manual_input, Bangumi.waiting_for_sub_manual_input
    )
    # /upload_ep 使用按钮选择番剧，之后仍需输入集数，再进入文件阶段
    dp.message.register(handlers.receive_upload_ep, Bangumi.waiting_for_upload_file_ep)
    dp.message.register(handlers.receive_upload_file, Bangumi.waiting_for_upload_file)
    dp.message.register(handlers.receive_revoke_ep, Bangumi.waiting_for_revoke_ep)
