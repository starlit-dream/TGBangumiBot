from aiogram.filters import Command
from models.bangumi import Bangumi

def register_commands(dp, handlers):
    dp.message.register(handlers.cmd_start,    Command("start"))
    dp.message.register(handlers.cmd_add,      Command("add"))
    dp.message.register(handlers.cmd_list,     Command("list"))
    dp.message.register(handlers.cmd_edit,     Command("edit"))
    dp.message.register(handlers.cmd_remove,   Command("remove"))
    dp.message.register(handlers.cmd_check,    Command("check"))
    dp.message.register(handlers.cmd_force_dl,      Command("force_dl"))
    dp.message.register(handlers.cmd_set_sub,         Command("set_sub"))
    dp.message.register(handlers.cmd_status,          Command("status"))
    dp.message.register(handlers.cmd_reset_progress,  Command("reset_progress"))
    dp.message.register(handlers.cmd_manage,          Command("manage"))
    dp.message.register(handlers.cmd_stats,           Command("stats"))
    dp.message.register(handlers.cmd_backup,          Command("backup"))
    dp.message.register(handlers.cmd_logs,            Command("logs"))
    # FSM 文字输入 handlers
    dp.message.register(handlers.receive_bangumi_id,  Bangumi.waiting_for_bangumi_id)
    dp.message.register(handlers.receive_mikan_id,    Bangumi.waiting_for_mikan_id)
    dp.message.register(handlers.receive_edit_value,  Bangumi.waiting_for_edit_value)
    dp.message.register(handlers.handle_remove_id,    Bangumi.waiting_for_remove_bangumi_id)
    dp.message.register(handlers.receive_force_dl_ep,     Bangumi.waiting_for_force_dl_ep)
    dp.message.register(handlers.receive_sub_input,         Bangumi.waiting_for_sub_input)
    dp.message.register(handlers.receive_search_keyword,    Bangumi.waiting_for_search_keyword)
    dp.message.register(handlers.receive_mikan_id_manual,    Bangumi.waiting_for_mikan_id_manual)
    # 搜索命令
    dp.message.register(handlers.cmd_search, Command("search"))
