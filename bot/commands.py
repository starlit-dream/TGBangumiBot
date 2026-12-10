from aiogram.filters import Command, StateFilter
from aiogram.types import BotCommand

from models.bangumi import Bangumi


PUBLIC_COMMAND_SPECS: list[tuple[str, str]] = [
    ("start", "查看使用说明"),
    ("help", "查看使用说明"),
    ("list", "查看订阅列表"),
    ("search", "搜索番剧并匹配订阅"),
    ("s", "搜索番剧并匹配订阅"),
    ("searchbangumi", "搜索番剧并匹配订阅"),
    ("cancel", "取消当前操作"),
]

ADMIN_COMMAND_SPECS: list[tuple[str, str]] = [
    ("add", "添加番剧订阅"),
    ("edit", "修改订阅信息"),
    ("remove", "删除番剧订阅"),
    ("check", "立即检查更新"),
    ("search2add", "搜索并订阅番剧"),
    ("force_dl", "强制下载指定集数"),
    ("set_sub", "设置或更换字幕组"),
    ("status", "查看 qBittorrent 状态"),
    ("reset_progress", "重置推送进度"),
    ("manage", "暂停或恢复订阅"),
    ("stats", "查看统计信息"),
    ("backup", "备份订阅数据"),
    ("logs", "查看最近日志"),
    ("health", "查看服务健康状态"),
    ("reboot", "重启 Bot 进程"),
    ("shutdown", "关闭 Bot 进程"),
    ("refresh_tags", "刷新标签信息"),
    ("refresh_titles", "刷新频道标题"),
    ("edit_title", "手动修改频道标题"),
    ("pikpak_status", "查看 PikPak 状态"),
    ("pikpak_relogin", "重新登录 PikPak"),
    ("pikpak_login", "PikPak 账密登录"),
    ("pikpak_set_token", "设置 PikPak Token"),
    ("pikpak_help", "查看 PikPak 帮助"),
    ("upload_ep", "手动上传单集"),
    ("freeze", "冻结或解冻番剧"),
    ("revoke_ep", "撤回已发布单集"),
]

_ADMIN_COMMAND_GROUPS: list[tuple[str, list[str]]] = [
    ("🔍 常用查询", ["start", "help", "list", "search", "s", "searchbangumi", "cancel"]),
    ("📺 订阅管理", ["add", "search2add", "edit", "remove", "set_sub", "manage", "freeze"]),
    (
        "⬇️ 下载与发布",
        [
            "check",
            "force_dl",
            "upload_ep",
            "revoke_ep",
            "reset_progress",
            "refresh_tags",
            "refresh_titles",
            "edit_title",
        ],
    ),
    (
        "⚙️ 状态与运维",
        [
            "status",
            "stats",
            "health",
            "logs",
            "backup",
            "pikpak_status",
            "pikpak_relogin",
            "pikpak_login",
            "pikpak_set_token",
            "pikpak_help",
            "reboot",
            "shutdown",
        ],
    ),
]


def _build_bot_commands(command_specs: list[tuple[str, str]]) -> list[BotCommand]:
    return [
        BotCommand(command=command, description=description)
        for command, description in command_specs
    ]


def get_public_bot_commands() -> list[BotCommand]:
    return _build_bot_commands(PUBLIC_COMMAND_SPECS)


def get_admin_bot_commands() -> list[BotCommand]:
    return _build_bot_commands(PUBLIC_COMMAND_SPECS + ADMIN_COMMAND_SPECS)


def get_default_bot_commands(admin_id: int) -> list[BotCommand]:
    if admin_id:
        return get_public_bot_commands()
    return get_admin_bot_commands()


def render_start_text(is_admin: bool, admin_id: int) -> str:
    if not (is_admin or not admin_id):
        lines = ["Bangumi 自动追番 Bot 已启动。", "", "可用命令："]
        lines.extend(
            f"/{command} - {description}" for command, description in PUBLIC_COMMAND_SPECS
        )
        lines.extend(
            [
                "",
                "快捷用法：/list 关键词、/search 关键词（或 /s 关键词）。",
                "提示：如需新增或维护订阅，请联系管理员操作。",
            ]
        )
        return "\n".join(lines)

    desc_map = dict(PUBLIC_COMMAND_SPECS + ADMIN_COMMAND_SPECS)
    lines = ["Bangumi 自动追番 Bot 已启动。"]
    for group_title, cmds in _ADMIN_COMMAND_GROUPS:
        lines.append("")
        lines.append(group_title)
        for cmd in cmds:
            if cmd in desc_map:
                lines.append(f"/{cmd} - {desc_map[cmd]}")

    lines.extend(
        [
            "",
            "快捷用法：",
            "• /add 524707 或 /add https://bgm.tv/subject/524707",
            "• /search 关键词 | /search2add 关键词 | /list 关键词(或 active/paused)",
            "• /edit <ID> | /remove <ID> | /check <ID>",
        ]
    )
    return "\n".join(lines)


def register_commands(dp, handlers):
    # 全局 /cancel：在任意 FSM state 下均可打断操作（必须最先注册）
    dp.message.register(handlers.cmd_cancel, Command("cancel"), StateFilter("*"))
    dp.message.register(handlers.cmd_start, Command("start"))
    dp.message.register(handlers.cmd_start, Command("help"))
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
    dp.message.register(handlers.cmd_refresh_titles, Command("refresh_titles"))
    dp.message.register(handlers.cmd_edit_title, Command("edit_title"))
    dp.message.register(handlers.cmd_pikpak_status, Command("pikpak_status"))
    dp.message.register(handlers.cmd_pikpak_relogin, Command("pikpak_relogin"))
    dp.message.register(handlers.cmd_pikpak_login, Command("pikpak_login"))
    dp.message.register(handlers.cmd_pikpak_set_token, Command("pikpak_set_token"))
    dp.message.register(handlers.cmd_pikpak_help, Command("pikpak_help"))
    dp.message.register(handlers.cmd_upload_ep, Command("upload_ep"))
    dp.message.register(handlers.cmd_freeze, Command("freeze"))
    dp.message.register(handlers.cmd_revoke_ep, Command("revoke_ep"))
    # 搜索命令（放在 FSM 处理器之前，避免在输入状态下被 FSM 当普通文本吞掉）
    dp.message.register(handlers.cmd_search, Command("search"))
    dp.message.register(handlers.cmd_search2add, Command("search2add"))
    dp.message.register(handlers.cmd_s, Command("s"))
    dp.message.register(handlers.cmd_searchbangumi, Command("searchbangumi"))
    # FSM 文字输入 handlers
    dp.message.register(handlers.receive_bangumi_id, Bangumi.waiting_for_bangumi_id)
    dp.message.register(handlers.receive_mikan_id, Bangumi.waiting_for_mikan_id)
    dp.message.register(handlers.receive_edit_value, Bangumi.waiting_for_edit_value)
    dp.message.register(
        handlers.receive_edit_multi_manual, Bangumi.waiting_for_edit_multi_manual
    )
    dp.message.register(handlers.receive_alias_manual, Bangumi.waiting_for_alias_manual)
    dp.message.register(
        handlers.handle_remove_id, Bangumi.waiting_for_remove_bangumi_id
    )
    dp.message.register(handlers.receive_force_dl_ep, Bangumi.waiting_for_force_dl_ep)
    dp.message.register(handlers.receive_sub_input, Bangumi.waiting_for_sub_input)
    dp.message.register(
        handlers.receive_search2add_keyword, Bangumi.waiting_for_search_keyword
    )
    dp.message.register(
        handlers.receive_mikan_id_manual, Bangumi.waiting_for_mikan_id_manual
    )
    dp.message.register(handlers.receive_pikpak_token, Bangumi.waiting_for_pikpak_token)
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
    dp.message.register(
        handlers.receive_edit_title_input, Bangumi.waiting_for_edit_title_input
    )
