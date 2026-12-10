import asyncio
import html
import re
import time
from aiogram import types, F
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from loguru import logger

try:
    import pangu as _pangu_mod

    _PANGU_AVAILABLE = True
except ImportError:
    _pangu_mod = None  # type: ignore
    _PANGU_AVAILABLE = False

from aiogram.types import Message as TgMessage
from bot.commands import render_start_text
from models.bangumi import Bangumi, EDITABLE_FIELDS
from services.bangumi_service import BangumiService, _make_hashtag_token


def _cb_message(cb: types.CallbackQuery) -> types.Message | None:
    """安全获取 callback 关联的可编辑消息，InaccessibleMessage 返回 None。"""
    if isinstance(cb.message, TgMessage):
        return cb.message
    return None


def _extract_command_arg(text: str) -> str:
    """提取斜杠命令后的参数文本，兼容 /cmd@botname arg 格式。"""
    raw = (text or "").strip()
    if not raw.startswith("/"):
        return ""
    parts = raw.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


def _extract_id_from_text(text: str, kind: str = "bgm") -> str:
    """从纯数字或 Bangumi/Mikan 链接中提取正整数 ID，无效返回空字符串。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    if raw.isdigit():
        return str(int(raw)) if int(raw) > 0 else ""
    if kind == "bgm":
        m = re.search(
            r"(?:bgm\.tv|bangumi\.tv|chii\.in)/subject/(\d+)",
            raw,
            re.IGNORECASE,
        )
        if m and int(m.group(1)) > 0:
            return str(int(m.group(1)))
    elif kind == "mikan":
        m = re.search(
            r"(?:mikanani\.me|mikanime\.tv)/Home/Bangumi/(\d+)",
            raw,
            re.IGNORECASE,
        )
        if m and int(m.group(1)) > 0:
            return str(int(m.group(1)))
    return ""


def _filter_bangumis(bangumis: dict, query: str) -> tuple[dict, str]:
    """按状态或关键词过滤订阅字典，返回 (过滤后字典, 筛选说明)。"""
    q = (query or "").strip()
    if not q:
        return bangumis, ""
    ql = q.lower()
    if ql in ("active", "running", "on", "运行", "运行中", "启用"):
        filtered = {k: v for k, v in bangumis.items() if v.get("active", True)}
        return filtered, "运行中"
    if ql in ("paused", "pause", "off", "frozen", "暂停", "已暂停", "冻结"):
        filtered = {k: v for k, v in bangumis.items() if not v.get("active", True)}
        return filtered, "已暂停"
    filtered = {}
    for bgm_id, info in bangumis.items():
        haystacks = [
            str(bgm_id),
            str(info.get("mainname") or ""),
            str(info.get("sub") or ""),
            " ".join(str(a) for a in (info.get("aliases") or [])),
        ]
        if any(ql in h.lower() for h in haystacks):
            filtered[bgm_id] = info
    return filtered, f"关键词: {q}"


def _format_summary(text: str) -> str:
    """对简介应用 pangu 间距，并去除空行。"""
    if not text:
        return text
    if _PANGU_AVAILABLE and _pangu_mod is not None:
        # pangu 5.x 叫 spacing_text，6.x 改成了 space_text，两个都认
        _space = getattr(_pangu_mod, "spacing_text", None) or getattr(
            _pangu_mod, "space_text", None
        )
        if _space is not None:
            text = _space(text)
    lines = [line for line in text.splitlines() if line.strip()]
    return "\n".join(lines)


def _normalize_ascii_token(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", str(text or "")).lower()


def _cleanup_ascii_display(text: str) -> str:
    s = re.sub(r"[_\.]+", " ", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip(" _-.")
    return s


def _strip_episode_and_format_suffix(text: str) -> str:
    return re.sub(
        r"(\d{2,3})(?:2160p|1080p|720p|576p|480p|4K|UHD).*$",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip(" _-.")


def _extract_ascii_release_parts(
    filename: str, aliases: list[dict[str, str]] | None = None
) -> tuple[str, str]:
    """从原始文件名中提取 ASCII 字幕组与标题。"""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    suffix_stripped = _strip_episode_and_format_suffix(stem)
    normalized_suffix = _normalize_ascii_token(suffix_stripped)

    if aliases:
        ranked_aliases = sorted(
            [item for item in aliases if isinstance(item, dict)],
            key=lambda item: len(_normalize_ascii_token(item.get("key") or "")),
            reverse=True,
        )
        for item in ranked_aliases:
            alias_key = str(item.get("key") or "").strip()
            normalized_alias = _normalize_ascii_token(alias_key)
            if not normalized_alias:
                continue
            idx = normalized_suffix.find(normalized_alias)
            if idx < 0:
                continue
            title = str(item.get("value") or alias_key).strip() or alias_key

            prefix_len = len(suffix_stripped)
            candidate_prefix = suffix_stripped[:prefix_len]
            while (
                _normalize_ascii_token(candidate_prefix) != normalized_suffix[:idx]
                and prefix_len > 0
            ):
                prefix_len -= 1
                candidate_prefix = suffix_stripped[:prefix_len]
            sub_group = _cleanup_ascii_display(candidate_prefix)
            return sub_group, title

    match = re.match(
        r"^(?P<sub>[A-Za-z0-9 '&+._-]+?)(?P<title>[A-Za-z0-9 '&+._-]+)$",
        suffix_stripped,
        re.IGNORECASE,
    )
    if not match:
        return "", ""
    sub_group = _cleanup_ascii_display(match.group("sub"))
    title = _cleanup_ascii_display(match.group("title"))
    return sub_group, title


def _parse_field_value(field: str, raw: str):
    """根据字段类型将用户输入字符串转换为对应 Python 类型。"""
    _, ftype, _ = EDITABLE_FIELDS[field]

    raw = raw.strip()

    if ftype == "int":
        if not raw.lstrip("-").isdigit():
            raise ValueError("请输入整数")
        return int(raw)
    if ftype == "bool":
        if raw.lower() in ("true", "1", "yes", "是", "启用"):
            return True
        if raw.lower() in ("false", "0", "no", "否", "禁用"):
            return False
        raise ValueError("请输入 true 或 false")
    if ftype == "list":
        if not raw:
            return []
        return [item.strip() for item in re.split(r"[,，]", raw) if item.strip()]
    return raw


async def _sorted_bangumi_items(
    bangumi_service: BangumiService, sort_code: str
) -> list[tuple[str, dict]]:
    """按指定排序模式返回 (bgm_id, entry) 列表。

    sort_code:
    - added_at: 默认从晚到早，再次点击切换为从早到晚
    - bgm_id: 默认升序，再次点击切换为降序
    - air_date: 默认升序（未知放最后），再次点击切换为降序
    """
    sort_field, descending = _parse_picker_sort(sort_code)

    bangumis = bangumi_service.get_all_bangumis()
    items: list[tuple[str, dict]] = list(bangumis.items())

    if sort_field == "bgmid":
        items.sort(key=lambda it: int(it[0]), reverse=descending)
        return items

    if sort_field == "air":
        enriched: list[tuple[str, dict, str]] = []
        for bgm_id, entry in items:
            try:
                info = await bangumi_service.get_bangumi_info(bgm_id)
                air = info.get("air_date") or ""
            except Exception:
                air = ""
            enriched.append((bgm_id, entry, air))

        known = [item for item in enriched if item[2]]
        unknown = [item for item in enriched if not item[2]]
        known.sort(key=lambda it: (it[2], int(it[0])), reverse=descending)
        return [(bgm_id, entry) for bgm_id, entry, _ in [*known, *unknown]]

    # 默认：按 added_at 从晚到早
    def _added_at(entry: dict) -> str:
        return entry.get("added_at") or ""

    items.sort(key=lambda it: (_added_at(it[1]), int(it[0])), reverse=descending)
    return items


def _parse_picker_sort(sort_code: str) -> tuple[str, bool]:
    """解析共享面板排序编码，返回 (字段, 是否倒序)。"""
    legacy_map = {
        "ad": ("added", True),
        "id": ("bgmid", False),
        "ar": ("air", False),
        "add": ("added", True),
        "ada": ("added", False),
        "idd": ("bgmid", True),
        "ida": ("bgmid", False),
        "ard": ("air", True),
        "ara": ("air", False),
    }
    return legacy_map.get(sort_code, ("added", True))


def _build_picker_sort_code(sort_field: str, descending: bool) -> str:
    code_map = {
        ("added", True): "add",
        ("added", False): "ada",
        ("bgmid", True): "idd",
        ("bgmid", False): "ida",
        ("air", True): "ard",
        ("air", False): "ara",
    }
    return code_map.get((sort_field, descending), "add")


def _resolve_picker_sort(sort_code: str, clicked_field_code: str) -> str:
    """根据当前排序与点击字段生成下一次排序编码。"""
    current_field, current_desc = _parse_picker_sort(sort_code)
    clicked_map = {
        "ad": "added",
        "id": "bgmid",
        "ar": "air",
    }
    next_field = clicked_map.get(clicked_field_code, "added")

    if next_field == current_field:
        return _build_picker_sort_code(next_field, not current_desc)

    default_desc = {
        "added": True,
        "bgmid": False,
        "air": False,
    }
    return _build_picker_sort_code(next_field, default_desc[next_field])


async def _build_bgm_picker(
    bangumi_service: BangumiService,
    feature: str,
    sort_code: str,
    page: int,
    page_size: int,
) -> InlineKeyboardBuilder:
    """构建统一番剧选择键盘（未加文案，由调用方决定提示文本）。"""
    items = await _sorted_bangumi_items(bangumi_service, sort_code)
    total = len(items)
    if total == 0:
        return InlineKeyboardBuilder()

    total_pages = max(1, (total + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))
    start = (page - 1) * page_size
    end = start + page_size
    page_items = items[start:end]

    builder = InlineKeyboardBuilder()

    # feature 前缀映射
    prefix_map = {
        "fdl": "fdl",
        "setsub": "setsub",
        "edit": "edit",
        "reset": "reset",
        "freeze": "frz",
        "revoke": "rev",
        "upload": "upl",
        "remove": "rem",
    }
    prefix = prefix_map.get(feature, feature)

    for bgm_id, entry in page_items:
        name = entry.get("mainname") or bgm_id
        text = f"《{name}》"
        if feature == "freeze":
            active = bool(entry.get("active", True))
            status = "✅启用" if active else "⏸冻结"
            text = f"《{name}》 {status}"
        cb_data = f"{prefix}_bgm:{sort_code}:{page}:{bgm_id}"
        builder.button(text=text, callback_data=cb_data)

    prev_page = total_pages if page <= 1 else page - 1
    next_page = 1 if page >= total_pages else page + 1

    # 翻页
    builder.button(
        text="上一页", callback_data=f"{prefix}_page:{sort_code}:{prev_page}"
    )
    builder.button(text=f"{page}/{total_pages}", callback_data="noop")
    builder.button(
        text="下一页", callback_data=f"{prefix}_page:{sort_code}:{next_page}"
    )

    cancel_cb = {
        "fdl": "fdl_cancel",
        "setsub": "setsub_cancel",
        "edit": "edit_cancel",
        "reset": "reset_cancel",
        "freeze": "freeze_cancel",
        "revoke": "rev_cancel",
        "upload": "upl_cancel",
        "remove": "rem_cancel",
    }.get(feature, "cancel")

    # 排序
    sort_labels = [("ad", "添加时间"), ("id", "bgmid"), ("ar", "开播时间")]
    for code, label in sort_labels:
        builder.button(
            text=label,
            callback_data=f"{prefix}_sort:{sort_code}:{code}",
        )

    builder.button(text="取消", callback_data=cancel_cb)

    builder.adjust(*([1] * len(page_items)), 3, 3, 1)
    return builder


# 这些字段改动后需要重绘频道里已有的文字
_CHANNEL_SYNC_FIELDS = {
    "mainname",
    "nametag",
    "sub",
    "subs",
    "sublang",
    "format",
    "ep",
    "nowep",
}


class Handlers:
    def __init__(
        self,
        dp,
        bangumi_service: BangumiService,
        admin_id: int = 0,
        qbittorrent_service=None,
        pikpak_service=None,
        radio_channel=None,
        file_channel=None,
        use_rss: bool = False,
    ):
        self.dp = dp
        self.bangumi_service = bangumi_service
        self.admin_id = admin_id
        self.qbittorrent_service = qbittorrent_service
        self.pikpak_service = pikpak_service
        self.radio_channel = radio_channel
        self.file_channel = file_channel
        self.use_rss = bool(use_rss)

        # 统一番剧选择翻页/排序用的固定页大小
        self._picker_page_size = 10

        # 注册 callback_query 处理器
        # Mikan 搜索结果选择
        dp.callback_query.register(self.cb_mikan_pick, F.data.startswith("mikan_pick:"))
        dp.callback_query.register(
            self.cb_mikan_manual, F.data.startswith("mikan_manual:")
        )
        dp.callback_query.register(self.cb_mikan_cancel, F.data == "mikan_cancel")
        dp.callback_query.register(self.cb_noop, F.data == "noop")
        dp.callback_query.register(
            self.cb_edit_select_bangumi, F.data.startswith("edit_bgm:")
        )
        dp.callback_query.register(self.cb_edit_page, F.data.startswith("edit_page:"))
        dp.callback_query.register(self.cb_edit_sort, F.data.startswith("edit_sort:"))
        dp.callback_query.register(
            self.cb_edit_set_bool, F.data.startswith("edit_bool:")
        )
        dp.callback_query.register(
            self.cb_edit_set_res, F.data.startswith("edit_res:")
        )
        dp.callback_query.register(
            self.cb_edit_multi_toggle, F.data.startswith("edit_mtog:")
        )
        dp.callback_query.register(
            self.cb_edit_multi_manual, F.data.startswith("edit_mman:")
        )
        dp.callback_query.register(
            self.cb_edit_multi_clear, F.data.startswith("edit_mclr:")
        )
        dp.callback_query.register(
            self.cb_edit_multi_confirm, F.data.startswith("edit_mcfm:")
        )
        dp.callback_query.register(
            self.cb_edit_select_field, F.data.startswith("edit_field:")
        )
        dp.callback_query.register(
            self.cb_alias_manage, F.data.startswith("alias_manage:")
        )
        dp.callback_query.register(self.cb_alias_pick, F.data.startswith("alias_pick:"))
        dp.callback_query.register(
            self.cb_alias_action, F.data.startswith("alias_action:")
        )
        dp.callback_query.register(
            self.cb_edit_back_list, F.data == "edit_back_list"
        )
        dp.callback_query.register(self.cb_edit_cancel, F.data == "edit_cancel")
        # 删除订阅选择器
        dp.callback_query.register(
            self.cb_remove_select_bgm, F.data.startswith("rem_bgm:")
        )
        dp.callback_query.register(self.cb_remove_page, F.data.startswith("rem_page:"))
        dp.callback_query.register(self.cb_remove_sort, F.data.startswith("rem_sort:"))
        dp.callback_query.register(
            self.cb_remove_confirm, F.data.startswith("rem_confirm:")
        )
        dp.callback_query.register(self.cb_remove_cancel, F.data == "rem_cancel")

        # 强制下载
        dp.callback_query.register(
            self.cb_force_dl_select_bgm, F.data.startswith("fdl_bgm:")
        )
        dp.callback_query.register(
            self.cb_force_dl_page, F.data.startswith("fdl_page:")
        )
        dp.callback_query.register(
            self.cb_force_dl_sort, F.data.startswith("fdl_sort:")
        )
        dp.callback_query.register(self.cb_force_dl_cancel, F.data == "fdl_cancel")
        dp.callback_query.register(
            self.cb_force_dl_with_sub, F.data.startswith("fdl_sub:")
        )
        dp.callback_query.register(
            self.cb_force_dl_no_sub, F.data.startswith("fdl_nosub:")
        )
        # 手动上传单集
        dp.callback_query.register(
            self.cb_upload_select_bgm, F.data.startswith("upl_bgm:")
        )
        dp.callback_query.register(self.cb_upload_page, F.data.startswith("upl_page:"))
        dp.callback_query.register(self.cb_upload_sort, F.data.startswith("upl_sort:"))
        dp.callback_query.register(self.cb_upload_cancel, F.data == "upl_cancel")
        # 撤回单集发布
        dp.callback_query.register(
            self.cb_revoke_select_bgm, F.data.startswith("rev_bgm:")
        )
        dp.callback_query.register(self.cb_revoke_page, F.data.startswith("rev_page:"))
        dp.callback_query.register(self.cb_revoke_sort, F.data.startswith("rev_sort:"))
        dp.callback_query.register(self.cb_revoke_cancel, F.data == "rev_cancel")
        # 字幕组爬取
        dp.callback_query.register(
            self.cb_setsub_select_bgm, F.data.startswith("setsub_bgm:")
        )
        dp.callback_query.register(
            self.cb_setsub_page, F.data.startswith("setsub_page:")
        )
        dp.callback_query.register(
            self.cb_setsub_sort, F.data.startswith("setsub_sort:")
        )
        dp.callback_query.register(
            self.cb_setsub_pick, F.data.startswith("setsub_pick:")
        )
        dp.callback_query.register(
            self.cb_setsub_manual, F.data.startswith("setsub_manual:")
        )
        dp.callback_query.register(self.cb_setsub_cancel, F.data == "setsub_cancel")
        # 下载状态
        dp.callback_query.register(self.cb_status_refresh, F.data == "status_refresh")
        # 管理面板
        dp.callback_query.register(
            self.cb_manage_toggle, F.data.startswith("manage_toggle:")
        )
        dp.callback_query.register(self.cb_manage_close, F.data == "manage_close")
        # 重置进度
        dp.callback_query.register(self.cb_reset_bgm, F.data.startswith("reset_bgm:"))
        dp.callback_query.register(self.cb_reset_page, F.data.startswith("reset_page:"))
        dp.callback_query.register(self.cb_reset_sort, F.data.startswith("reset_sort:"))
        dp.callback_query.register(self.cb_reset_cancel, F.data == "reset_cancel")
        dp.callback_query.register(
            self.cb_freeze_select_bgm, F.data.startswith("frz_bgm:")
        )
        dp.callback_query.register(self.cb_freeze_page, F.data.startswith("frz_page:"))
        dp.callback_query.register(self.cb_freeze_sort, F.data.startswith("frz_sort:"))
        dp.callback_query.register(self.cb_freeze_cancel, F.data == "freeze_cancel")
        # 日志过滤
        dp.callback_query.register(
            self.cb_logs_filter, F.data.startswith("logs_filter:")
        )
        # 番剧搜索
        dp.callback_query.register(
            self.cb_search_select, F.data.startswith("search_pick:")
        )
        dp.callback_query.register(self.cb_search_cancel, F.data == "search_cancel")
        dp.callback_query.register(
            self.cb_search_page, F.data.startswith("search_page:")
        )
        # /list 详情面板
        dp.callback_query.register(
            self.cb_list_detail, F.data.startswith("list_detail:")
        )
        dp.callback_query.register(self.cb_list_page, F.data.startswith("list_page:"))
        dp.callback_query.register(self.cb_list_close, F.data == "list_close")
        dp.callback_query.register(self.cb_list_action, F.data.startswith("list_act:"))
        # /s /bangumisearch 只读搜索
        dp.callback_query.register(
            self.cb_bsearch_pick, F.data.startswith("bsearch_pick:")
        )
        dp.callback_query.register(
            self.cb_bsearch_page, F.data.startswith("bsearch_page:")
        )
        dp.callback_query.register(self.cb_bsearch_cancel, F.data == "bsearch_cancel")
        dp.callback_query.register(
            self.cb_bsearch_back, F.data.startswith("bsearch_back:")
        )
        # 字幕组多选界面
        dp.callback_query.register(
            self.cb_subpick_toggle, F.data.startswith("subpick:")
        )
        dp.callback_query.register(
            self.cb_subpick_manual, F.data.startswith("subpick_manual:")
        )
        dp.callback_query.register(
            self.cb_subpick_confirm, F.data.startswith("subpick_confirm:")
        )
        dp.callback_query.register(
            self.cb_subpick_cancel, F.data.startswith("subpick_cancel:")
        )
        dp.callback_query.register(self.cb_upload_confirm, F.data.startswith("upc:"))

    def _is_admin(self, message: types.Message) -> bool:
        if not self.admin_id:
            return True
        return bool(message.from_user and message.from_user.id == self.admin_id)

    def _is_admin_cb(self, cb: types.CallbackQuery) -> bool:
        if not self.admin_id:
            return True
        return bool(cb.from_user and cb.from_user.id == self.admin_id)

    async def cb_noop(self, cb: types.CallbackQuery):
        await cb.answer()

    # ── /start ────────────────────────────────────────────────────────────────

    async def cmd_cancel(self, message: types.Message, state: FSMContext):
        """全局 /cancel：清除任意 FSM state，打断当前操作。"""
        uid = message.from_user.id if message.from_user else "?"
        current = await state.get_state()
        if current:
            logger.info(f"/cancel 打断操作 | state={current} user={uid}")
            await state.clear()
            await message.answer("已取消当前操作。")
        else:
            await message.answer("当前没有进行中的操作。")

    async def cmd_start(self, message: types.Message):
        uid = message.from_user.id if message.from_user else "?"
        is_admin = self._is_admin(message)
        logger.info(f"/start | user={uid}")
        await message.answer(
            render_start_text(is_admin=is_admin, admin_id=self.admin_id)
        )

    # ── /add ──────────────────────────────────────────────────────────────────

    async def cmd_add(self, message: types.Message, state: FSMContext):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/add | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/add 权限不足 | user={uid}")
            return
        arg = _extract_command_arg(message.text or "")
        if arg:
            parsed_id = _extract_id_from_text(arg, "bgm")
            if not parsed_id:
                await message.answer(
                    "错误：请输入有效的 Bangumi ID 或链接，例如：`/add 524707`",
                    parse_mode="Markdown",
                )
                return
            await self._start_add_by_id(message, state, int(parsed_id))
            return
        await message.answer("请输入 Bangumi 条目 ID（或直接发送 bgm.tv 链接），例如：524707")
        await state.set_state(Bangumi.waiting_for_bangumi_id)

    async def _start_add_by_id(
        self, message: types.Message, state: FSMContext, bgm_id: int
    ):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"查询 Bangumi 信息 | bgm_id={bgm_id} user={uid}")
        bangumi_data = await self.bangumi_service.get_bangumi_info(bgm_id)
        if not bangumi_data:
            await message.answer(
                f"未找到 ID 为 {bgm_id} 的番剧信息，请检查 ID 是否正确。"
            )
            logger.warning(f"Bangumi ID 未找到 | bgm_id={bgm_id} user={uid}")
            return

        name = (
            bangumi_data.get("name_cn") or bangumi_data.get("name") or f"番剧{bgm_id}"
        )
        episodes = bangumi_data.get("episodes") or 0
        raw_summary = bangumi_data.get("summary") or "无"
        summary = _format_summary(raw_summary)
        logger.info(
            f"Bangumi 信息获取成功 | bgm_id={bgm_id} name={name!r} episodes={episodes}"
        )

        await state.update_data(
            bgm_id=bgm_id, mainname=name, ep=episodes, bgm_data=bangumi_data
        )
        # 自动搜索 Mikan
        wait_msg = await message.answer(
            f"已找到：{name}\n"
            f"集数：{episodes or '未知'}\n"
            f"简介：{summary[:200]}\n\n"
            "正在自动搜索 Mikan 页面..."
        )
        await self._search_and_show_mikan(wait_msg, name, str(bgm_id), state, edit=True)

    async def receive_bangumi_id(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        uid = message.from_user.id if message.from_user else "?"
        logger.debug(f"收到 Bangumi ID 输入 | user={uid} text={text!r}")
        parsed_id = _extract_id_from_text(text, "bgm")
        if not parsed_id:
            await message.answer("错误：请输入有效的正整数 Bangumi ID 或 bgm.tv 条目链接。")
            logger.warning(f"无效 Bangumi ID 输入 | user={uid} text={text!r}")
            return
        await self._start_add_by_id(message, state, int(parsed_id))

    async def receive_mikan_id(self, message: types.Message, state: FSMContext):
        """兜底：手动输入 Mikan ID（waiting_for_mikan_id 触发，保留兼容性）。"""
        text = (message.text or "").strip()
        parsed_id = _extract_id_from_text(text, "mikan")
        if not parsed_id:
            await message.answer("错误：请输入有效的正整数 Mikan ID 或 Mikan 番剧链接。")
            return
        data = await state.get_data()
        bgm_id = data.get("bgm_id")
        if not bgm_id:
            await message.answer("状态丢失：请重新使用 /add 开始。")
            await state.clear()
            return
        await self._do_subscribe(message, state, int(bgm_id), int(parsed_id), data)

    async def receive_mikan_id_manual(self, message: types.Message, state: FSMContext):
        """手动输入 Mikan ID 兜底（waiting_for_mikan_id_manual state）。"""
        text = (message.text or "").strip()
        if text == "/cancel":
            await message.answer("已取消。")
            await state.clear()
            return
        parsed_id = _extract_id_from_text(text, "mikan")
        if not parsed_id:
            await message.answer(
                "请输入有效的正整数 Mikan ID（或 Mikan 链接），或发送 /cancel 取消："
            )
            return
        data = await state.get_data()
        bgm_id = data.get("bgm_id")
        if not bgm_id:
            await message.answer("状态丢失：请重新使用 /add 或 /search。")
            await state.clear()
            return
        await self._do_subscribe(message, state, int(bgm_id), int(parsed_id), data)

    async def _do_subscribe(
        self,
        target,
        state: FSMContext,
        bgm_id: int,
        mikan_id: int,
        data: dict,
        bot=None,
        subs: list[str] | None = None,
    ):
        """统一执行订阅动作（add_bangumi + 推送）。"""
        uid = "?"
        if hasattr(target, "from_user") and target.from_user:
            uid = target.from_user.id
        # 从 bgm_data 提取并过滤 tags
        bgm_data = data.get("bgm_data") or {}
        raw_tags = bgm_data.get("tags") or []
        bgm_tags = self.bangumi_service._filter_bgm_tags(
            raw_tags, top_n=8, min_count=50
        )
        # subs 参数优先，否则从 state data 取
        if subs is None:
            subs = list(data.get("selected_subs") or [])

        # 若只选择了一个字幕组，尝试从爬取到的 subgroups 中带出 subgroup_id，
        # 以便后续直接调用 Mikan 的 ExpandEpisodeTable 展开完整集数列表。
        subgroup_id: str | None = None
        if len(subs) == 1:
            subgroups = data.get("subgroups") or []
            for sg in subgroups:
                try:
                    name = str(sg.get("name") or "").strip()
                    sgid = str(sg.get("subgroup_id") or "").strip()
                except Exception:
                    continue
                if name and sgid and name == subs[0]:
                    subgroup_id = sgid
                    break

        logger.info(
            f"添加番剧订阅 | bgm_id={bgm_id} mikan_id={mikan_id} "
            f"name={data.get('mainname')!r} subs={subs} subgroup_id={subgroup_id!r} tags={bgm_tags} user={uid}"
        )
        self.bangumi_service.add_bangumi(
            bgm_id=bgm_id,
            mikan_id=mikan_id,
            mainname=data.get("mainname"),
            ep=data.get("ep"),
            bgm_tags=bgm_tags,
            subs=subs,
            subgroup_id=subgroup_id,
            bgm_data=bgm_data,
        )

        subs_text = "、".join(subs) if subs else "未设置"
        reply_text = (
            f"订阅成功。\n"
            f"Bangumi ID: {bgm_id}\n"
            f"Mikan ID: {mikan_id}\n"
            f"字幕组：{subs_text}\n"
            + (f"标签：{' '.join(bgm_tags)}\n" if bgm_tags else "")
            + "正在发送合集频道主图并检查最新更新..."
        )
        if hasattr(target, "answer"):
            await target.answer(reply_text)
        elif hasattr(target, "edit_text"):
            try:
                await target.edit_text(reply_text)
            except Exception:
                pass
        await state.clear()

        _bot = bot or getattr(target, "bot", None)
        if _bot and self.radio_channel and self.file_channel:
            async def _post_subscribe():
                await self._init_radio_channel(_bot, str(bgm_id), bgm_data)
                await self.bangumi_service._check_single_bangumi_by_id(
                    str(bgm_id),
                    self.qbittorrent_service,
                    self.pikpak_service,
                    _bot,
                    self.radio_channel,
                    self.file_channel,
                )

            bg_tasks = getattr(self, "_bg_tasks", None)
            if bg_tasks is None:
                bg_tasks = set()
                self._bg_tasks = bg_tasks
            task = asyncio.create_task(_post_subscribe())
            bg_tasks.add(task)
            task.add_done_callback(bg_tasks.discard)

    async def _search_and_show_mikan(
        self, target, name: str, bgm_id: str, state: FSMContext, edit: bool = False
    ):
        """用番名/J名多关键字搜 Mikan，展示候选列表按钮。

        - 先用中文名搜索
        - 再用日文名（bgm 原名）搜索
        - 合并去重，最多取 8 个
        这样像「恋人不行」这种场景，TV 本篇和剧场版都能一起列出来。
        """
        data = await state.get_data()
        bgm_data = data.get("bgm_data") or {}
        jp_name = bgm_data.get("name") or ""

        # 额外 keyword：仅使用 infobox "别名" 中的英文/罗马音别名
        alias_keywords: list[str] = []
        for alias in bgm_data.get("aliases") or []:
            alias = str(alias or "").strip()
            if not alias:
                continue
            # 别名字段里会有 "watanare" / "murimuri" 这样的简写
            if re.search(r"[A-Za-z]", alias):
                alias_keywords.append(alias)

        # 组合多种 keyword（去重保序）：中文名 + 日文名 + 英文/罗马音别名
        keywords: list[str] = []
        for kw in [name, jp_name, *alias_keywords]:
            kw = (kw or "").strip()
            if not kw or kw in keywords:
                continue
            keywords.append(kw)

        seen: set[int] = set()
        results: list[dict] = []
        for kw in keywords:
            more = await self.bangumi_service.search_mikan(kw, limit=8)
            for r in more:
                mid = int(r.get("mikan_id") or 0)
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                results.append(r)
            if len(results) >= 8:
                break

        builder = InlineKeyboardBuilder()
        text_lines = [f"请选择《{name}》对应的 Mikan 页面："]
        if results:
            for r in results:
                mid = r["mikan_id"]
                title = r["title"] or f"ID:{mid}"
                builder.button(
                    text=f"{title[:30]}（{mid}）",
                    callback_data=f"mikan_pick:{bgm_id}:{mid}",
                )
        else:
            text_lines.append("（未找到自动匹配结果）")
        builder.button(text="手动输入 Mikan ID", callback_data=f"mikan_manual:{bgm_id}")
        builder.button(text="取消", callback_data="mikan_cancel")
        builder.adjust(1)
        text = "\n".join(text_lines)
        if edit and hasattr(target, "edit_text"):
            await target.edit_text(text, reply_markup=builder.as_markup())
        else:
            await target.answer(text, reply_markup=builder.as_markup())

    async def cb_mikan_pick(self, cb: types.CallbackQuery, state: FSMContext):
        """用户点选 Mikan 搜索结果 → 弹出字幕组多选界面（强制至少选一个）。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        try:
            bgm_id = int(parts[1])
            mikan_id = int(parts[2])
        except ValueError:
            await cb.answer("数据错误。", show_alert=True)
            return
        await cb.answer()
        await state.update_data(bgm_id=bgm_id, mikan_id=mikan_id, selected_subs=[])
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "正在爬取 Mikan 字幕组列表，请稍候...", reply_markup=None
            )
        subgroups = await self.bangumi_service.fetch_mikan_subgroups(mikan_id)
        await state.update_data(subgroups=subgroups)
        if msg:
            await self._show_sub_picker(
                msg, subgroups, selected=[], mode="add", bgm_id=str(bgm_id)
            )

    async def cb_mikan_manual(self, cb: types.CallbackQuery, state: FSMContext):
        """用户点击手动输入 Mikan ID 按钮。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        bgm_id_str = (cb.data or "").split(":", 1)[1] if ":" in (cb.data or "") else ""
        await state.update_data(bgm_id=bgm_id_str)
        await state.set_state(Bangumi.waiting_for_mikan_id_manual)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请直接输入 Mikan ID（数字），或发送 /cancel 取消：", reply_markup=None
            )
        await cb.answer()

    # ── 字幕组多选界面（通用）─────────────────────────────────────────────────

    async def _show_sub_picker(
        self,
        target,
        subgroups: list,
        selected: list[str],
        mode: str,
        bgm_id: str,
        edit: bool = True,
    ):
        """
        显示字幕组多选界面。
        mode: "add"（添加番剧流程）或 "setsub"（/set_sub 流程）
        selected: 当前已勾选的字幕组名称列表
        """
        builder = InlineKeyboardBuilder()
        for idx, sg in enumerate(subgroups):
            name = sg["name"]
            checked = "✅ " if name in selected else "☐ "
            cb_data = f"subpick:{mode}:{bgm_id}:{idx}"
            builder.button(text=f"{checked}{name}", callback_data=cb_data)
        builder.button(
            text="✏️ 手动添加", callback_data=f"subpick_manual:{mode}:{bgm_id}"
        )
        confirm_text = (
            f"✅ 确认（已选 {len(selected)} 个）" if selected else "⚠️ 请至少选择一个"
        )
        builder.button(
            text=confirm_text, callback_data=f"subpick_confirm:{mode}:{bgm_id}"
        )
        builder.button(text="取消", callback_data=f"subpick_cancel:{mode}")
        builder.adjust(1)
        selected_text = "、".join(selected) if selected else "（未选）"
        text = f"请选择字幕组（可多选，至少一个）：\n当前已选：{selected_text}"
        if edit and hasattr(target, "edit_text"):
            await target.edit_text(text, reply_markup=builder.as_markup())
        else:
            await target.answer(text, reply_markup=builder.as_markup())

    async def cb_subpick_toggle(self, cb: types.CallbackQuery, state: FSMContext):
        """勾选/取消勾选字幕组。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 3)
        if len(parts) < 4:
            await cb.answer("数据错误。", show_alert=True)
            return
        mode, bgm_id, raw_key = parts[1], parts[2], parts[3]
        data = await state.get_data()
        selected: list[str] = list(data.get("selected_subs") or [])
        subgroups: list = data.get("subgroups") or []
        sub_name = raw_key
        if raw_key.isdigit():
            idx = int(raw_key)
            if 0 <= idx < len(subgroups) and isinstance(subgroups[idx], dict):
                sub_name = str(subgroups[idx].get("name") or "")
        if not sub_name:
            await cb.answer("字幕组选项已失效，请重新打开。", show_alert=True)
            return
        if sub_name in selected:
            selected.remove(sub_name)
        else:
            selected.append(sub_name)
        await state.update_data(selected_subs=selected)
        msg = _cb_message(cb)
        await cb.answer()
        if msg:
            await self._show_sub_picker(
                msg, subgroups, selected, mode=mode, bgm_id=bgm_id
            )

    async def cb_subpick_manual(self, cb: types.CallbackQuery, state: FSMContext):
        """手动输入字幕组名称。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 2)
        mode = parts[1] if len(parts) > 1 else "add"
        bgm_id = parts[2] if len(parts) > 2 else ""
        await state.update_data(subpick_mode=mode, subpick_bgm_id=bgm_id)
        await state.set_state(Bangumi.waiting_for_sub_manual_input)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请输入字幕组名称（发送 /cancel 取消）：", reply_markup=None
            )
        await cb.answer()

    async def receive_sub_manual_input(self, message: types.Message, state: FSMContext):
        """接收手动输入的字幕组名称，加入 selected_subs 后回到多选界面。"""
        text = (message.text or "").strip()
        if text == "/cancel":
            await message.answer("已取消。")
            await state.clear()
            return
        if not text:
            await message.answer("名称不能为空，请重新输入：")
            return
        data = await state.get_data()
        selected: list[str] = list(data.get("selected_subs") or [])
        subgroups: list = data.get("subgroups") or []
        mode = data.get("subpick_mode") or "add"
        bgm_id = data.get("subpick_bgm_id") or ""
        if text not in selected:
            selected.append(text)
        # 加入 subgroups 方便显示
        if not any(sg["name"] == text for sg in subgroups):
            subgroups.append({"name": text, "subgroup_id": ""})
        await state.update_data(selected_subs=selected, subgroups=subgroups)
        await state.set_state(None)  # 清除 FSM state，回到普通状态
        wait_msg = await message.answer("已添加，回到字幕组选择界面...")
        await self._show_sub_picker(
            wait_msg, subgroups, selected, mode=mode, bgm_id=bgm_id, edit=True
        )

    async def cb_subpick_confirm(self, cb: types.CallbackQuery, state: FSMContext):
        """确认字幕组选择。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 2)
        mode = parts[1] if len(parts) > 1 else "add"
        bgm_id_str = parts[2] if len(parts) > 2 else ""
        data = await state.get_data()
        selected: list[str] = list(data.get("selected_subs") or [])
        if not selected:
            await cb.answer("请至少选择一个字幕组！", show_alert=True)
            return
        await cb.answer()
        msg = _cb_message(cb)
        if mode == "add":
            # 添加番剧流程：继续执行订阅
            bgm_id = int(bgm_id_str) if bgm_id_str.isdigit() else 0
            mikan_id = int(data.get("mikan_id") or 0)
            if not bgm_id or not mikan_id:
                if msg:
                    await msg.edit_text("状态丢失，请重新使用 /add。")
                await state.clear()
                return
            await self._do_subscribe(
                msg, state, bgm_id, mikan_id, data, bot=cb.bot, subs=selected
            )
        elif mode in ("setsub", "edit"):
            # /set_sub 与 /edit 字幕组：subs / sub / subgroup_id 一起改，
            # 只改 sub 时 RSS 与过滤逻辑还在按旧 subgroup_id 拉取。
            subgroups = data.get("subgroups") or []
            subgroup_id = ""
            # 仅单字幕组时绑定 subgroup_id；多字幕组叠加时清空 subgroup_id 以便按完整 subs 列表抓取
            if len(selected) == 1:
                for sg in subgroups:
                    if not isinstance(sg, dict):
                        continue
                    if str(sg.get("name") or "") == selected[0]:
                        subgroup_id = str(sg.get("subgroup_id") or "").strip()
                        if subgroup_id:
                            break
            ok1 = self.bangumi_service.update_bangumi(bgm_id_str, "subs", selected)
            ok2 = self.bangumi_service.update_bangumi(bgm_id_str, "sub", selected[0])
            self.bangumi_service.update_bangumi(bgm_id_str, "subgroup_id", subgroup_id)
            name = (
                self.bangumi_service.get_all_bangumis()
                .get(bgm_id_str, {})
                .get("mainname", bgm_id_str)
            )
            if ok1 and ok2:
                await self._resync_entry_channels(cb.bot, bgm_id_str, {"sub", "subs"})
            if msg:
                if ok1 and ok2:
                    await msg.edit_text(
                        f"已将《{name}》的字幕组设为：{'、'.join(selected)}"
                        "（频道信息已同步）",
                        reply_markup=None,
                    )
                else:
                    await msg.edit_text("更新失败，请重试。", reply_markup=None)
            await state.clear()

    async def cb_subpick_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        """取消字幕组选择。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。", reply_markup=None)
        await cb.answer()

    async def cb_mikan_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        """取消 Mikan 搜索/选择。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消订阅。", reply_markup=None)
        await cb.answer()

    async def _init_radio_channel(self, bot, bgm_id: str, bgm_data: dict):
        """添加番剧后立即发合集频道第一条主图消息。"""
        if not self.radio_channel:
            return
        try:
            entry = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
            # 若 bgm_data 为空则重新获取
            if not bgm_data:
                logger.info(f"重新获取 Bangumi 信息 | bgm_id={bgm_id}")
                bgm_data = await self.bangumi_service.get_bangumi_info(bgm_id) or {}
            # 获取剧集缓存
            episodes = await self.bangumi_service.fetch_episodes(bgm_id)
            logger.info(
                f"初始化合集频道主图 | bgm_id={bgm_id} name={entry.get('mainname')!r} episodes={len(episodes)}"
            )
            await self.bangumi_service._push_radio_channel(
                bot,
                self.radio_channel,
                self.file_channel,
                bgm_id,
                bgm_data,
                entry,
                episodes,
            )

            logger.info(f"合集频道主图发送完成 | bgm_id={bgm_id}")
        except Exception:
            logger.exception(f"初始化合集频道主图失败 | bgm_id={bgm_id}")

    # ── /list ─────────────────────────────────────────────────────────────────

    # ── /edit ─────────────────────────────────────────────────────────────────

    async def _render_edit_field_menu(
        self,
        target,
        bgm_id: str,
        info: dict,
        state: FSMContext,
        reply: bool = False,
    ):
        await state.update_data(edit_bgm_id=bgm_id)

        builder = InlineKeyboardBuilder()
        field_count = 0
        for field, (desc, ftype, _) in EDITABLE_FIELDS.items():
            current = info.get(field, "")
            if isinstance(current, list):
                cur_str = ", ".join(str(v) for v in current) or "空"
            elif isinstance(current, bool):
                cur_str = "是" if current else "否"
            else:
                cur_str = str(current) if str(current) else "空"
            if len(cur_str) > 20:
                cur_str = cur_str[:18] + "…"
            builder.button(
                text=f"{desc}：{cur_str}", callback_data=f"edit_field:{bgm_id}:{field}"
            )
            field_count += 1
        alias_count = len(info.get("aliases") or [])
        builder.button(
            text=f"别名管理：{alias_count} 项", callback_data=f"alias_manage:{bgm_id}"
        )
        builder.button(text="◀ 返回番剧列表", callback_data="edit_back_list")
        builder.button(text="取消", callback_data="edit_cancel")

        builder.adjust(*([1] * (field_count + 1)), 2)

        name = info.get("mainname", bgm_id)
        text = f"《{name}》\n请选择要修改的字段："
        if reply and hasattr(target, "answer"):
            await target.answer(text, reply_markup=builder.as_markup())
        elif hasattr(target, "edit_text"):
            await target.edit_text(text, reply_markup=builder.as_markup())

    async def cmd_edit(self, message: types.Message, state: FSMContext):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/edit | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/edit 权限不足 | user={uid}")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return

        arg = _extract_command_arg(message.text or "")
        if arg:
            bgm_id = _extract_id_from_text(arg, "bgm")
            if bgm_id and bgm_id in bangumis:
                await self._render_edit_field_menu(
                    message, bgm_id, bangumis[bgm_id], state, reply=True
                )
                return
            await message.answer(f"未找到订阅 BGID: {arg}，请从列表选择：")

        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="edit",
            sort_code="ad",
            page=1,
            page_size=self._picker_page_size,
        )
        await message.answer("请选择要修改的番剧：", reply_markup=builder.as_markup())

    async def cb_edit_select_bangumi(self, cb: types.CallbackQuery, state: FSMContext):
        uid = cb.from_user.id if cb.from_user else "?"
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            logger.warning(f"edit_select_bangumi 权限不足 | user={uid}")
            return
        if not cb.data:
            await cb.answer()
            return

        parts = (cb.data or "").split(":")
        # edit_bgm:bgm_id 或 edit_bgm:sort:page:bgm_id
        if len(parts) == 2:
            bgm_id = parts[1]
        elif len(parts) >= 4:
            bgm_id = parts[3]
        else:
            await cb.answer("数据错误。", show_alert=True)
            return
        logger.debug(f"选择编辑番剧 | bgm_id={bgm_id} user={uid}")
        bangumis = self.bangumi_service.get_all_bangumis()
        info = bangumis.get(bgm_id)
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            logger.warning(f"编辑番剧不存在 | bgm_id={bgm_id} user={uid}")
            return

        msg = _cb_message(cb)
        if msg:
            await self._render_edit_field_menu(msg, bgm_id, info, state, reply=False)
        await cb.answer()

    async def cb_alias_manage(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        bgm_id = (cb.data or "").split(":", 1)[1] if ":" in (cb.data or "") else ""
        bangumis = self.bangumi_service.get_all_bangumis()
        info = bangumis.get(bgm_id, {})
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            return
        await state.update_data(edit_bgm_id=bgm_id)
        aliases = info.get("aliases") or []
        builder = InlineKeyboardBuilder()
        lines = ["请选择要管理的别名：", ""]
        for idx, item in enumerate(aliases):
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            value = str(item.get("value") or "").strip()
            label = value or "（仅匹配）"
            text = f"{idx + 1}. {label}"
            if len(text) > 40:
                text = text[:38] + "…"
            builder.button(text=text, callback_data=f"alias_pick:{bgm_id}:{idx}")
            lines.append(f"{idx + 1}. key={key}")
            lines.append(f"   value={value or '（空，表示仅匹配）'}")
        builder.button(text="➕ 新增别名", callback_data=f"alias_action:{bgm_id}:add")
        builder.button(text="返回", callback_data=f"edit_bgm:{bgm_id}")
        builder.button(text="取消", callback_data="edit_cancel")
        builder.adjust(1)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("\n".join(lines), reply_markup=builder.as_markup())
        await cb.answer()

    async def cb_alias_pick(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 2)
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, bgm_id, idx_str = parts
        try:
            idx = int(idx_str)
        except ValueError:
            await cb.answer("数据错误。", show_alert=True)
            return
        info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
        aliases = info.get("aliases") or []
        if idx < 0 or idx >= len(aliases):
            await cb.answer("别名不存在。", show_alert=True)
            return
        item = aliases[idx]
        await state.update_data(edit_bgm_id=bgm_id, alias_index=idx)
        key = str(item.get("key") or "").strip()
        value = str(item.get("value") or "").strip()
        builder = InlineKeyboardBuilder()
        builder.button(text="修改展示值", callback_data=f"alias_action:{bgm_id}:edit")
        builder.button(text="清空展示值", callback_data=f"alias_action:{bgm_id}:clear")
        builder.button(text="返回列表", callback_data=f"alias_manage:{bgm_id}")
        builder.adjust(1)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"别名键：{key}\n当前展示：{value or '（仅匹配，不展示）'}",
                reply_markup=builder.as_markup(),
            )
        await cb.answer()

    async def cb_alias_action(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 2)
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, bgm_id, action = parts
        if action == "add":
            await state.update_data(edit_bgm_id=bgm_id, alias_mode="add")
            await state.set_state(Bangumi.waiting_for_alias_manual)
            msg = _cb_message(cb)
            if msg:
                await msg.edit_text(
                    "请输入新别名，格式：key 或 key => value\nvalue 留空表示仅匹配不展示。"
                )
            await cb.answer()
            return
        data = await state.get_data()
        idx = data.get("alias_index")
        info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
        aliases = info.get("aliases") or []
        if not isinstance(idx, int) or idx < 0 or idx >= len(aliases):
            await cb.answer("别名不存在。", show_alert=True)
            return
        if action == "clear":
            aliases[idx]["value"] = ""
            self.bangumi_service.update_aliases(bgm_id, aliases)
            bgm_data = await self.bangumi_service.get_bangumi_info(str(bgm_id))
            if bgm_data:
                await self.bangumi_service.refresh_file_channel_titles(
                    cb.bot, self.file_channel, str(bgm_id), bgm_data, info
                )
                await self.bangumi_service.refresh_radio_titles(
                    cb.bot,
                    self.radio_channel,
                    self.file_channel,
                    str(bgm_id),
                    bgm_data,
                    info,
                )
            msg = _cb_message(cb)
            if msg:
                await msg.edit_text("已清空展示值，该别名仅参与匹配。")

            await state.clear()
            await cb.answer()
            return

        if action == "edit":
            await state.update_data(edit_bgm_id=bgm_id, alias_mode="edit")
            await state.set_state(Bangumi.waiting_for_alias_manual)
            msg = _cb_message(cb)
            if msg:
                await msg.edit_text("请输入新的展示值，留空表示仅匹配不展示。")
            await cb.answer()
            return
        await cb.answer("未知操作。", show_alert=True)

    async def cb_edit_page(self, cb: types.CallbackQuery, state: FSMContext):

        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, sort_code, page_str = parts
        try:
            page = int(page_str)
        except ValueError:
            await cb.answer("数据错误。", show_alert=True)
            return
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="edit",
            sort_code=sort_code,
            page=page,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要修改的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_edit_sort(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, current_sort_code, clicked_code = parts[:3]
        sort_code = _resolve_picker_sort(current_sort_code, clicked_code)
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="edit",
            sort_code=sort_code,
            page=1,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要修改的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_edit_select_field(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        if not cb.data:
            await cb.answer()
            return

        parts = cb.data.split(":", 2)
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, bgm_id, field = parts
        if field not in EDITABLE_FIELDS:
            await cb.answer("无效字段。", show_alert=True)
            return

        await state.update_data(edit_bgm_id=bgm_id, edit_field=field)

        desc, ftype, example = EDITABLE_FIELDS[field]
        type_hint = {
            "int": "整数",
            "bool": "true / false",
            "list": "逗号分隔的列表，留空表示清空",
            "str": "字符串",
        }.get(ftype, ftype)
        msg = _cb_message(cb)

        if field == "sub":
            info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
            mikan_id = info.get("mikanid") or info.get("mikan_id")
            subgroups: list = []
            if mikan_id:
                if msg:
                    await msg.edit_text(
                        f"《{info.get('mainname', bgm_id)}》\n"
                        "正在获取 Mikan 字幕组列表…",
                        reply_markup=None,
                    )
                try:
                    subgroups = list(
                        await self.bangumi_service.fetch_mikan_subgroups(mikan_id) or []
                    )
                except Exception:
                    logger.exception(f"获取 Mikan 字幕组失败 | bgm_id={bgm_id}")
                    subgroups = []
            current = [
                x
                for x in (
                    info.get("subs") or ([info["sub"]] if info.get("sub") else [])
                )
                if x
            ]
            # 合并已有字幕组到候选列表，确保可叠加/取消已配置项（即使 Mikan 列表为空）
            existing_names = {
                str(sg.get("name") or "") for sg in subgroups if isinstance(sg, dict)
            }
            for cur_name in current:
                if cur_name not in existing_names:
                    subgroups.append({"name": cur_name, "subgroup_id": ""})
                    existing_names.add(cur_name)
            await state.update_data(selected_subs=current, subgroups=subgroups)
            if msg:
                await self._show_sub_picker(
                    msg, subgroups, selected=current, mode="edit", bgm_id=bgm_id
                )
            await cb.answer()
            return

        if field in ("sublang", "format"):
            info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
            presets = (
                ["CHS", "CHT", "JPN", "ENG", "简日", "繁日", "简繁"]
                if field == "sublang"
                else ["MP4", "MKV", "H264", "H265", "AAC", "FLAC", "10bit", "WebRip", "BDRip"]
            )
            current = [str(x).strip() for x in (info.get(field) or []) if str(x).strip()]
            options = list(presets)
            for cur_val in current:
                if cur_val not in options:
                    options.append(cur_val)
            await state.update_data(
                edit_multi_bgm_id=bgm_id,
                edit_multi_field=field,
                edit_multi_options=options,
                edit_multi_selected=current,
            )
            if msg:
                await self._show_multi_field_picker(
                    msg, bgm_id, field, options, current, edit=True
                )
            await cb.answer()
            return

        if field == "prefer_res":
            info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
            cur_res = info.get("prefer_res") or "未设置"
            builder = InlineKeyboardBuilder()
            for res in ("2160P", "1080P", "720P"):
                mark = "✅ " if cur_res == res else ""
                builder.button(
                    text=f"{mark}{res}", callback_data=f"edit_res:{bgm_id}:{res}"
                )
            builder.button(text="不限（清空）", callback_data=f"edit_res:{bgm_id}:")
            builder.button(text="取消", callback_data="edit_cancel")
            builder.adjust(3, 1, 1)
            if msg:
                await msg.edit_text(
                    f"修改《{info.get('mainname', bgm_id)}》的 {desc}（当前：{cur_res}）：",
                    reply_markup=builder.as_markup(),
                )
            await cb.answer()
            return

        if ftype == "bool":
            builder = InlineKeyboardBuilder()
            builder.button(
                text="启用 (true)", callback_data=f"edit_bool:{bgm_id}:{field}:true"
            )
            builder.button(
                text="禁用 (false)", callback_data=f"edit_bool:{bgm_id}:{field}:false"
            )
            builder.button(text="取消", callback_data="edit_cancel")
            builder.adjust(2, 1)
            if msg:
                await msg.edit_text(f"修改 {desc}：", reply_markup=builder.as_markup())
            await cb.answer()
            return

        hint = f"\n示例：{example}" if example else ""
        name = (
            self.bangumi_service.get_all_bangumis()
            .get(bgm_id, {})
            .get("mainname", bgm_id)
        )
        if msg:
            await msg.edit_text(
                f"修改《{name}》的 {desc}\n"
                f"类型：{type_hint}{hint}\n\n"
                "请直接输入新值（发送 /cancel 取消）："
            )
        await state.set_state(Bangumi.waiting_for_edit_value)
        await cb.answer()

    async def cb_edit_set_bool(self, cb: types.CallbackQuery, state: FSMContext):
        """处理 bool 字段的直接按钮选择。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        if not cb.data:
            await cb.answer()
            return
        parts = cb.data.split(":", 3)
        if len(parts) < 4:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, bgm_id, field, val_str = parts
        if field not in EDITABLE_FIELDS or EDITABLE_FIELDS[field][1] != "bool":
            await cb.answer("无效布尔字段。", show_alert=True)
            return
        bool_val = val_str == "true"
        desc = EDITABLE_FIELDS[field][0]
        ok = self.bangumi_service.update_bangumi(bgm_id, field, bool_val)
        name = (
            self.bangumi_service.get_all_bangumis()
            .get(bgm_id, {})
            .get("mainname", bgm_id)
        )
        msg = _cb_message(cb)
        if msg:
            if ok:
                await msg.edit_text(
                    f"已更新《{name}》\n{desc} = {'启用' if bool_val else '禁用'}"
                )
            else:
                await msg.edit_text("更新失败。")
        await state.clear()
        await cb.answer()

    async def _show_multi_field_picker(
        self,
        target,
        bgm_id: str,
        field: str,
        options: list[str],
        selected: list[str],
        edit: bool = True,
    ):
        """展示可多选叠加的字段编辑面板（sublang / format）。"""
        desc = EDITABLE_FIELDS.get(field, (field, "", ""))[0]
        name = (
            self.bangumi_service.get_all_bangumis()
            .get(bgm_id, {})
            .get("mainname", bgm_id)
        )
        builder = InlineKeyboardBuilder()
        for idx, opt in enumerate(options):
            checked = "✅ " if opt in selected else "☐ "
            builder.button(
                text=f"{checked}{opt}",
                callback_data=f"edit_mtog:{bgm_id}:{field}:{idx}",
            )
        opt_rows = [3] * (len(options) // 3)
        if len(options) % 3:
            opt_rows.append(len(options) % 3)
        builder.button(
            text="✏️ 手动叠加", callback_data=f"edit_mman:{bgm_id}:{field}"
        )
        builder.button(
            text="🗑 清空", callback_data=f"edit_mclr:{bgm_id}:{field}"
        )
        builder.button(
            text=f"✅ 确认保存（已选 {len(selected)} 项）",
            callback_data=f"edit_mcfm:{bgm_id}:{field}",
        )
        builder.button(text="取消", callback_data="edit_cancel")
        builder.adjust(*opt_rows, 2, 1, 1)
        selected_text = "、".join(selected) if selected else "（未选）"
        text = (
            f"编辑《{name}》的 {desc}（点击可多选叠加）：\n"
            f"当前已选：{selected_text}"
        )
        if edit and hasattr(target, "edit_text"):
            await target.edit_text(text, reply_markup=builder.as_markup())
        else:
            await target.answer(text, reply_markup=builder.as_markup())

    async def cb_edit_multi_toggle(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 3)
        if len(parts) < 4 or not parts[3].isdigit():
            await cb.answer("数据错误。", show_alert=True)
            return
        _, bgm_id, field, idx_str = parts
        idx = int(idx_str)
        data = await state.get_data()
        options: list[str] = list(data.get("edit_multi_options") or [])
        selected: list[str] = list(data.get("edit_multi_selected") or [])
        if not (0 <= idx < len(options)):
            await cb.answer("选项已失效，请重新进入 /edit。", show_alert=True)
            return
        val = options[idx]
        if val in selected:
            selected.remove(val)
        else:
            selected.append(val)
        await state.update_data(edit_multi_selected=selected)
        msg = _cb_message(cb)
        await cb.answer()
        if msg:
            await self._show_multi_field_picker(
                msg, bgm_id, field, options, selected, edit=True
            )

    async def cb_edit_multi_clear(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 2)
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, bgm_id, field = parts
        data = await state.get_data()
        options: list[str] = list(data.get("edit_multi_options") or [])
        await state.update_data(edit_multi_selected=[])
        msg = _cb_message(cb)
        await cb.answer("已清空选择")
        if msg:
            await self._show_multi_field_picker(
                msg, bgm_id, field, options, [], edit=True
            )

    async def cb_edit_multi_manual(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 2)
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, bgm_id, field = parts
        desc = EDITABLE_FIELDS.get(field, (field, "", ""))[0]
        await state.update_data(edit_multi_bgm_id=bgm_id, edit_multi_field=field)
        await state.set_state(Bangumi.waiting_for_edit_multi_manual)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"请输入要叠加到 {desc} 的内容（支持逗号分隔多项，发送 /cancel 取消）：",
                reply_markup=None,
            )
        await cb.answer()

    async def receive_edit_multi_manual(self, message: types.Message, state: FSMContext):
        raw = (message.text or "").strip()
        if not raw:
            await message.answer("输入不能为空，请重新输入：")
            return
        items = [x.strip() for x in re.split(r"[,，]", raw) if x.strip()]
        if not items:
            await message.answer("未识别到有效内容，请重新输入：")
            return
        data = await state.get_data()
        bgm_id = data.get("edit_multi_bgm_id") or ""
        field = data.get("edit_multi_field") or ""
        options: list[str] = list(data.get("edit_multi_options") or [])
        selected: list[str] = list(data.get("edit_multi_selected") or [])
        for it in items:
            if it not in options:
                options.append(it)
            if it not in selected:
                selected.append(it)
        await state.update_data(
            edit_multi_options=options, edit_multi_selected=selected
        )
        await state.set_state(None)
        wait_msg = await message.answer("已叠加，返回选择界面…")
        await self._show_multi_field_picker(
            wait_msg, bgm_id, field, options, selected, edit=True
        )

    async def cb_edit_multi_confirm(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 2)
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, bgm_id, field = parts
        data = await state.get_data()
        selected: list[str] = list(data.get("edit_multi_selected") or [])
        ok = self.bangumi_service.update_bangumi(bgm_id, field, selected)
        if ok and field in _CHANNEL_SYNC_FIELDS:
            await self._resync_entry_channels(cb.bot, bgm_id, {field})
        name = (
            self.bangumi_service.get_all_bangumis()
            .get(bgm_id, {})
            .get("mainname", bgm_id)
        )
        desc = EDITABLE_FIELDS.get(field, (field, "", ""))[0]
        msg = _cb_message(cb)
        if msg:
            if ok:
                display = "、".join(selected) if selected else "（空）"
                suffix = "（频道信息已同步）" if field in _CHANNEL_SYNC_FIELDS else ""
                await msg.edit_text(
                    f"已更新《{name}》\n{desc} = {display}{suffix}",
                    reply_markup=None,
                )
            else:
                await msg.edit_text("更新失败。", reply_markup=None)
        await state.clear()
        await cb.answer()

    async def cb_edit_set_res(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 2)
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, bgm_id, res_val = parts
        ok = self.bangumi_service.update_bangumi(bgm_id, "prefer_res", res_val)
        name = (
            self.bangumi_service.get_all_bangumis()
            .get(bgm_id, {})
            .get("mainname", bgm_id)
        )
        msg = _cb_message(cb)
        if msg:
            if ok:
                await msg.edit_text(
                    f"已更新《{name}》\n偏好分辨率 = {res_val or '不限'}",
                    reply_markup=None,
                )
            else:
                await msg.edit_text("更新失败。", reply_markup=None)
        await state.clear()
        await cb.answer()

    async def cb_edit_back_list(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        msg = _cb_message(cb)
        if not bangumis:
            if msg:
                await msg.edit_text("当前没有订阅。")
            await cb.answer()
            return
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="edit",
            sort_code="ad",
            page=1,
            page_size=self._picker_page_size,
        )
        if msg:
            await msg.edit_text("请选择要修改的番剧：", reply_markup=builder.as_markup())
        await cb.answer()

    async def cb_edit_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()

    async def receive_alias_manual(self, message: types.Message, state: FSMContext):
        raw = (message.text or "").strip()
        if raw == "/cancel":
            await message.answer("已取消别名编辑。")
            await state.clear()
            return
        data = await state.get_data()
        bgm_id = data.get("edit_bgm_id")
        mode = data.get("alias_mode")
        idx = data.get("alias_index")
        if not bgm_id or not mode:
            await message.answer("状态丢失，请重新进入别名管理。")
            await state.clear()
            return
        info = self.bangumi_service.get_all_bangumis().get(str(bgm_id), {})
        aliases = [dict(a) for a in (info.get("aliases") or []) if isinstance(a, dict)]
        if mode == "add":
            key = raw
            value = raw
            if "=>" in raw:
                key, value = [part.strip() for part in raw.split("=>", 1)]
            if not key:
                await message.answer("key 不能为空，请重新输入。")
                return
            aliases.append({"key": key, "value": value})
        elif mode == "edit":
            if not isinstance(idx, int) or idx < 0 or idx >= len(aliases):
                await message.answer("别名不存在，请重新进入别名管理。")
                await state.clear()
                return
            aliases[idx]["value"] = raw
        else:
            await message.answer("未知操作。")
            await state.clear()
            return
        ok = self.bangumi_service.update_aliases(str(bgm_id), aliases)
        if not ok:
            await message.answer("别名更新失败。")
            await state.clear()
            return
        bgm_data = await self.bangumi_service.get_bangumi_info(str(bgm_id))
        if bgm_data:
            await self.bangumi_service.refresh_file_channel_titles(
                message.bot, self.file_channel, str(bgm_id), bgm_data, info
            )
            await self.bangumi_service.refresh_radio_titles(
                message.bot,
                self.radio_channel,
                self.file_channel,
                str(bgm_id),
                bgm_data,
                info,
            )
        await message.answer("别名已更新。")

        await state.clear()

    async def receive_edit_value(self, message: types.Message, state: FSMContext):

        raw = (message.text or "").strip()
        uid = message.from_user.id if message.from_user else "?"
        if raw == "/cancel":
            await message.answer("已取消修改。")
            logger.info(f"编辑取消 | user={uid}")
            await state.clear()
            return

        data = await state.get_data()
        bgm_id = data.get("edit_bgm_id")
        field = data.get("edit_field")
        if not bgm_id or not field:
            await message.answer("状态丢失，请重新使用 /edit。")
            await state.clear()
            return

        try:
            value = _parse_field_value(field, raw)
        except ValueError as e:
            await message.answer(f"输入格式错误：{e}，请重新输入。")
            logger.warning(
                f"编辑输入格式错误 | bgm_id={bgm_id} field={field} raw={raw!r} error={e}"
            )
            return

        logger.info(
            f"更新番剧字段 | bgm_id={bgm_id} field={field} value={value!r} user={uid}"
        )
        ok = self.bangumi_service.update_bangumi(bgm_id, field, value)
        if ok and field == "sub":
            # 手打的组名对应不到具体 subgroup_id，清空让 RSS 退化成整页抓取
            self.bangumi_service.update_bangumi(
                bgm_id, "subs", [value] if value else []
            )
            self.bangumi_service.update_bangumi(bgm_id, "subgroup_id", "")
        if ok and field in _CHANNEL_SYNC_FIELDS:
            await self._resync_entry_channels(message.bot, bgm_id, {field})
        if ok:
            bangumis = self.bangumi_service.get_all_bangumis()
            name = bangumis.get(bgm_id, {}).get("mainname", bgm_id)
            desc = EDITABLE_FIELDS.get(field, (field, "", ""))[0]
            display = (
                ", ".join(str(v) for v in value)
                if isinstance(value, list)
                else str(value)
            )
            await message.answer(f"已更新《{name}》\n{desc} = {display}")
            logger.info(
                f"字段更新成功 | bgm_id={bgm_id} name={name!r} field={field} value={value!r}"
            )
        else:
            await message.answer("更新失败，请重试。")
            logger.error(
                f"字段更新失败 | bgm_id={bgm_id} field={field} value={value!r}"
            )
        await state.clear()

    async def _resync_entry_channels(
        self, bot, bgm_id: str, updated_fields: set[str]
    ) -> None:
        """编辑落库后重绘合集与文件频道里受影响的文字，历史消息原地编辑。"""
        bgm_id = str(bgm_id)
        info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
        if not info:
            return
        try:
            bgm_data = await self.bangumi_service.get_bangumi_info(bgm_id) or {}
        except Exception:
            logger.exception(f"重绘频道：获取番剧信息失败 | bgm_id={bgm_id}")
            bgm_data = {}
        try:
            await self.bangumi_service.refresh_radio_titles(
                bot,
                self.radio_channel,
                self.file_channel,
                bgm_id,
                bgm_data,
                info,
            )
        except Exception:
            logger.exception(f"重绘合集频道失败 | bgm_id={bgm_id}")
        try:
            await self.bangumi_service.refresh_file_channel_titles(
                bot,
                self.file_channel,
                bgm_id,
                bgm_data,
                info,
                updated_fields=updated_fields,
            )
        except Exception:
            logger.exception(f"重绘文件频道标题失败 | bgm_id={bgm_id}")

    async def _delete_bangumi_channel_messages(
        self, bot, bgm_id: str, entry: dict
    ) -> None:
        """删除与番剧相关的频道消息（文件频道 + 合集频道）。"""
        if not entry:
            return

        # 文件频道：每集对应的消息
        ep_message_ids = entry.get("ep_message_ids") or {}
        if self.file_channel and isinstance(ep_message_ids, dict):
            for ep_str, msg_id in ep_message_ids.items():
                try:
                    mid = int(msg_id)
                except Exception:
                    continue
                if mid <= 0:
                    continue
                try:
                    await bot.delete_message(self.file_channel, mid)
                    logger.info(
                        f"删除文件频道消息成功 | bgm_id={bgm_id} ep={ep_str} msg_id={mid}"
                    )
                except Exception:
                    logger.warning(
                        f"删除文件频道消息失败 | bgm_id={bgm_id} ep={ep_str} msg_id={mid}"
                    )

        # 合集频道：主图 + 集数列表
        if self.radio_channel:
            for field in ("radio_msg1_id", "radio_msg2_id"):
                try:
                    mid = int(entry.get(field) or 0)
                except Exception:
                    continue
                if mid <= 0:
                    continue
                try:
                    await bot.delete_message(self.radio_channel, mid)
                    logger.info(
                        f"删除合集频道消息成功 | bgm_id={bgm_id} field={field} msg_id={mid}"
                    )
                except Exception:
                    logger.warning(
                        f"删除合集频道消息失败 | bgm_id={bgm_id} field={field} msg_id={mid}"
                    )

    # ── /remove ───────────────────────────────────────────────────────────────

    async def _send_remove_confirm(
        self, target, bgm_id: str, entry: dict, reply: bool = False
    ):
        name = entry.get("mainname") or entry.get("name") or bgm_id
        builder = InlineKeyboardBuilder()
        builder.button(text="🗑 确认删除", callback_data=f"rem_confirm:{bgm_id}")
        builder.button(text="取消", callback_data="rem_cancel")
        builder.adjust(2)
        text = f"⚠️ 确认删除订阅《{name}》（ID: {bgm_id}）？\n将同时尝试清理文件频道和合集频道中的相关历史消息。"
        if reply and hasattr(target, "answer"):
            await target.answer(text, reply_markup=builder.as_markup())
        elif hasattr(target, "edit_text"):
            await target.edit_text(text, reply_markup=builder.as_markup())

    async def cmd_remove(self, message: types.Message, state: FSMContext):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/remove | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/remove 权限不足 | user={uid}")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("无订阅可删除。")
            return

        arg = _extract_command_arg(message.text or "")
        if arg:
            bgm_id = _extract_id_from_text(arg, "bgm")
            if bgm_id and bgm_id in bangumis:
                await self._send_remove_confirm(
                    message, bgm_id, bangumis[bgm_id], reply=True
                )
                return
            await message.answer(f"未找到订阅 BGID: {arg}，请从列表选择：")

        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="remove",
            sort_code="ad",
            page=1,
            page_size=self._picker_page_size,
        )
        await message.answer("请选择要删除的番剧：", reply_markup=builder.as_markup())

    async def cb_remove_select_bgm(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        bgm_id = parts[3] if len(parts) >= 4 else (parts[1] if len(parts) == 2 else "")
        entry = self.bangumi_service.get_all_bangumis().get(bgm_id)
        if not entry:
            await cb.answer("番剧不存在。", show_alert=True)
            return
        msg = _cb_message(cb)
        if msg:
            await self._send_remove_confirm(msg, bgm_id, entry, reply=False)
        await cb.answer()

    async def cb_remove_page(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        sort_code = parts[1] if len(parts) > 1 else "ad"
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="remove",
            sort_code=sort_code,
            page=page,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_reply_markup(reply_markup=builder.as_markup())
        await cb.answer()

    async def cb_remove_sort(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        sort_code = parts[1] if len(parts) > 1 else "ad"
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="remove",
            sort_code=sort_code,
            page=1,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_reply_markup(reply_markup=builder.as_markup())
        await cb.answer()

    async def cb_remove_confirm(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        uid = cb.from_user.id if cb.from_user else "?"
        bgm_id = (cb.data or "").split(":", 1)[1] if ":" in (cb.data or "") else ""
        entry = self.bangumi_service.get_all_bangumis().get(bgm_id)
        msg = _cb_message(cb)
        if not entry:
            await cb.answer("订阅不存在或已删除。", show_alert=True)
            if msg:
                await msg.edit_text("订阅不存在或已删除。")
            return
        name = entry.get("mainname") or entry.get("name") or bgm_id
        logger.info(f"删除番剧订阅（含频道消息）| bgm_id={bgm_id} name={name!r} user={uid}")
        await self._delete_bangumi_channel_messages(cb.bot, bgm_id, entry)
        removed_name = self.bangumi_service.remove_bangumi(bgm_id)
        if msg:
            await msg.edit_text(
                f"已删除订阅：《{removed_name or name}》\n"
                f"已尝试清理文件频道和合集频道中的相关历史消息。"
            )
        await cb.answer("已删除")

    async def cb_remove_cancel(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消删除。")
        await cb.answer()

    async def handle_remove_id(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        uid = message.from_user.id if message.from_user else "?"
        if not text.isdigit() or int(text) <= 0:
            await message.answer("错误：请输入有效的正整数 Bangumi ID。")
            logger.warning(f"无效删除 ID | user={uid} text={text!r}")
            return

        bgm_id = str(int(text))
        bangumis = self.bangumi_service.get_all_bangumis()
        entry = bangumis.get(bgm_id)
        if not entry:
            await message.answer(f"未找到订阅 BGID: {bgm_id}")
            logger.warning(f"删除失败：未找到 | bgm_id={bgm_id} user={uid}")
            return

        name = entry.get("mainname") or entry.get("name") or bgm_id
        logger.info(
            f"删除番剧订阅（含频道消息）| bgm_id={bgm_id} name={name!r} user={uid}"
        )

        # 先尝试删除频道中的相关消息
        await self._delete_bangumi_channel_messages(message.bot, bgm_id, entry)

        removed_name = self.bangumi_service.remove_bangumi(bgm_id)
        if not removed_name:
            await message.answer(f"未找到订阅 BGID: {bgm_id}")
            logger.warning(f"删除失败（数据不一致）| bgm_id={bgm_id} user={uid}")
        else:
            await message.answer(
                f"已删除订阅：《{removed_name}》\n"
                f"已尝试清理文件频道和合集频道中的相关历史消息。"
            )
            logger.info(
                f"删除成功（含频道消息）| bgm_id={bgm_id} name={removed_name!r} user={uid}"
            )
        await state.clear()

    # ── /check ────────────────────────────────────────────────────────────────

    async def cmd_check(self, message: types.Message):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/check | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/check 权限不足 | user={uid}")
            return
        if not self.radio_channel or not self.file_channel:
            await message.answer("频道未配置，无法检查更新。")
            logger.warning(
                f"/check 频道未配置 | radio={self.radio_channel} file={self.file_channel}"
            )
            return
        if self.bangumi_service.is_checking():
            await message.answer("当前已有检查任务正在执行，请稍后再试。")
            return
        arg = _extract_command_arg(message.text or "")
        if arg:
            bgm_id = _extract_id_from_text(arg, "bgm")
            bangumis = self.bangumi_service.get_all_bangumis()
            if not bgm_id or bgm_id not in bangumis:
                await message.answer(f"未找到订阅 BGID: {arg}")
                return
            name = bangumis[bgm_id].get("mainname") or bgm_id
            await message.answer(f"开始检查《{name}》更新...")
            logger.info(f"手动触发单番检查 | bgm_id={bgm_id} user={uid}")
            try:
                await self.bangumi_service._check_single_bangumi_by_id(
                    bgm_id,
                    self.qbittorrent_service,
                    self.pikpak_service,
                    message.bot,
                    self.radio_channel,
                    self.file_channel,
                )
                await message.answer(f"《{name}》更新检查完成。")
            except Exception as e:
                logger.exception(f"单番检查异常: {e}")
                await message.answer(f"《{name}》检查出错：{e}")
            return
        mode_label = "RSS" if self.use_rss else "轮询"
        await message.answer(f"开始检查所有番剧更新（{mode_label}模式）...")
        logger.info(f"手动触发全量检查 | mode={mode_label} user={uid}")
        try:
            if self.use_rss:
                await self.bangumi_service.check_all_rss_updates(
                    self.qbittorrent_service,
                    self.pikpak_service,
                    message.bot,
                    self.radio_channel,
                    self.file_channel,
                )
            else:
                await self.bangumi_service.check_all_updates(
                    self.qbittorrent_service,
                    self.pikpak_service,
                    message.bot,
                    self.radio_channel,
                    self.file_channel,
                )
            await message.answer("检查完成。")
            logger.info(f"手动全量检查完成 | user={uid}")
        except Exception:
            logger.exception(f"手动全量检查异常 | user={uid}")
            await message.answer("检查出错，详情请查看日志。")

    # ── /freeze 冻结/解冻番剧自动更新 ────────────────────────────────────────

    async def cmd_freeze(self, message: types.Message, state: FSMContext):
        """切换某部番的 active 状态，冻结后不再自动检查更新。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/freeze | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/freeze 权限不足 | user={uid}")
            return

        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return

        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="freeze",
            sort_code="ad",
            page=1,
            page_size=self._picker_page_size,
        )
        await message.answer(
            "请选择要冻结/解冻的番剧：", reply_markup=builder.as_markup()
        )

    async def cb_freeze_select_bgm(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        # frz_bgm:bgm_id 或 frz_bgm:sort:page:bgm_id
        sort_code = "ad"
        page = 1
        if len(parts) == 2:
            bgm_id = parts[1]
        elif len(parts) >= 4:
            sort_code = parts[1]
            page = int(parts[2]) if parts[2].isdigit() else 1
            bgm_id = parts[3]
        else:
            await cb.answer("数据错误。", show_alert=True)
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        entry = bangumis.get(bgm_id)
        if not entry:
            await cb.answer("番剧不存在。", show_alert=True)
            return

        active = bool(entry.get("active", True))
        entry["active"] = not active
        self.bangumi_service._save_bangumis()

        name = entry.get("mainname") or bgm_id
        logger.info(
            f"freeze 状态切换 | bgm_id={bgm_id} name={name!r} active={not active}"
        )

        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="freeze",
            sort_code=sort_code,
            page=page,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"已切换《{name}》状态，请继续选择要冻结/解冻的番剧：",
                reply_markup=builder.as_markup(),
            )
        await cb.answer("状态已切换")

    async def cb_freeze_page(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, sort_code, page_str = parts
        try:
            page = int(page_str)
        except ValueError:
            await cb.answer("数据错误。", show_alert=True)
            return
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="freeze",
            sort_code=sort_code,
            page=page,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要冻结/解冻的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_freeze_sort(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, current_sort_code, clicked_code = parts[:3]
        sort_code = _resolve_picker_sort(current_sort_code, clicked_code)
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="freeze",
            sort_code=sort_code,
            page=1,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要冻结/解冻的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_freeze_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()

    # ── /revoke_ep 撤回单条番剧发布 ─────────────────────────────────────────

    async def cmd_revoke_ep(self, message: types.Message, state: FSMContext):
        """选择番剧→输入集数→撤回该集在文件频道的消息，并更新合集频道。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/revoke_ep | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/revoke_ep 权限不足 | user={uid}")
            return

        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return

        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="revoke",
            sort_code="ad",
            page=1,
            page_size=self._picker_page_size,
        )
        await message.answer(
            "请选择要撤回集数的番剧：", reply_markup=builder.as_markup()
        )

    async def cb_revoke_select_bgm(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        # rev_bgm:bgm_id 或 rev_bgm:sort:page:bgm_id
        if len(parts) == 2:
            bgm_id = parts[1]
        elif len(parts) >= 4:
            bgm_id = parts[3]
        else:
            await cb.answer("数据错误。", show_alert=True)
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        entry = bangumis.get(bgm_id)
        if not entry:
            await cb.answer("番剧不存在。", show_alert=True)
            return

        await state.update_data(revoke_bgm_id=bgm_id)
        name = entry.get("mainname") or bgm_id
        await state.set_state(Bangumi.waiting_for_revoke_ep)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"已选择：《{name}》\n请输入要撤回的集数（数字）：", reply_markup=None
            )
        await cb.answer()

    async def cb_revoke_page(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, sort_code, page_str = parts
        try:
            page = int(page_str)
        except ValueError:
            await cb.answer("数据错误。", show_alert=True)
            return
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="revoke",
            sort_code=sort_code,
            page=page,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要撤回集数的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_revoke_sort(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, current_sort_code, clicked_code = parts[:3]
        sort_code = _resolve_picker_sort(current_sort_code, clicked_code)
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="revoke",
            sort_code=sort_code,
            page=1,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要撤回集数的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_revoke_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()

    async def receive_revoke_ep(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        uid = message.from_user.id if message.from_user else "?"
        if text == "/cancel":
            await message.answer("已取消。")
            await state.clear()
            return
        if not text.isdigit() or int(text) <= 0:
            await message.answer("请输入有效的正整数集数，或发送 /cancel 取消：")
            logger.warning(f"revoke_ep 无效集数输入 | user={uid} text={text!r}")
            return

        ep = int(text)
        data = await state.get_data()
        bgm_id = data.get("revoke_bgm_id")
        if not bgm_id:
            await message.answer("状态丢失，请重新使用 /revoke_ep。")
            await state.clear()
            return

        bangumis = self.bangumi_service.get_all_bangumis()
        entry = bangumis.get(bgm_id)
        if not entry:
            await message.answer("番剧不存在，请重新使用 /revoke_ep。")
            await state.clear()
            return

        ep_message_ids = entry.get("ep_message_ids") or {}
        msg_id = ep_message_ids.get(str(ep))
        if not msg_id:
            await message.answer("该集没有记录的频道消息，可以直接在频道里手动删除。")
            await state.clear()
            return

        # 尝试撤回文件频道中的消息
        bot = message.bot
        if bot is None or not self.file_channel:
            await message.answer("Bot 或文件频道未配置，无法删除频道消息。")
            await state.clear()
            return
        try:
            await bot.delete_message(self.file_channel, msg_id)
            logger.info(
                f"revoke_ep 删除文件频道消息成功 | bgm_id={bgm_id} ep={ep} msg_id={msg_id}"
            )
        except Exception:
            logger.exception(
                f"revoke_ep 删除文件频道消息失败 | bgm_id={bgm_id} ep={ep} msg_id={msg_id}"
            )
            await message.answer("删除频道消息失败，请检查 bot 权限或手动删除。")

        # 从 ep_message_ids 中移除该集
        ep_message_ids.pop(str(ep), None)
        self.bangumi_service._save_bangumis()

        # 如果 nowep 恰好是这一集，则把 nowep 回退到最后一个仍有 ep_message_ids 的集数
        try:
            nowep = int(entry.get("nowep") or 0)
        except Exception:
            nowep = 0
        if nowep == ep:
            remaining_eps = sorted(int(k) for k in ep_message_ids.keys() if k.isdigit())
            entry["nowep"] = remaining_eps[-1] if remaining_eps else 0
            self.bangumi_service._save_bangumis()

        # 更新合集频道第二条（去掉该集超链接）
        try:
            bgm_data = await self.bangumi_service.get_bangumi_info(str(bgm_id))
            episodes = await self.bangumi_service.fetch_episodes(str(bgm_id))
            await self.bangumi_service._push_radio_channel(
                message.bot,
                self.radio_channel,
                self.file_channel,
                str(bgm_id),
                bgm_data,
                entry,
                episodes,
            )

        except Exception:
            logger.exception(f"revoke_ep 更新合集频道失败 | bgm_id={bgm_id} ep={ep}")

        await message.answer("已撤回该集在文件频道的消息（若删除失败请手动检查）。")
        logger.info(
            f"revoke_ep 完成 | bgm_id={bgm_id} ep={ep} msg_id={msg_id} user={uid}"
        )
        await state.clear()

    # ── /upload_ep 手动上传单集 ──────────────────────────────────────────────

    async def cmd_upload_ep(self, message: types.Message, state: FSMContext):
        """管理员指定番剧 + 集数，然后手动上传文件，由 bot 发布到频道。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/upload_ep | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/upload_ep 权限不足 | user={uid}")
            return

        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return

        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="upload",
            sort_code="ad",
            page=1,
            page_size=self._picker_page_size,
        )
        await message.answer(
            "请选择要手动上传的番剧：", reply_markup=builder.as_markup()
        )

    async def cb_upload_select_bgm(self, cb: types.CallbackQuery, state: FSMContext):
        """按钮选择要手动上传的番剧。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        # upl_bgm:bgm_id 或 upl_bgm:sort:page:bgm_id
        if len(parts) == 2:
            bgm_id = parts[1]
        elif len(parts) >= 4:
            bgm_id = parts[3]
        else:
            await cb.answer("数据错误。", show_alert=True)
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        entry = bangumis.get(bgm_id)
        if not entry:
            await cb.answer("番剧不存在。", show_alert=True)
            return

        await state.update_data(upload_bgm_id=bgm_id)
        name = entry.get("mainname") or bgm_id
        await state.set_state(Bangumi.waiting_for_upload_file_ep)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"已选择：《{name}》\n请输入要发布的集数（数字）：", reply_markup=None
            )
        await cb.answer()

    async def cb_upload_page(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, sort_code, page_str = parts
        try:
            page = int(page_str)
        except ValueError:
            await cb.answer("数据错误。", show_alert=True)
            return
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="upload",
            sort_code=sort_code,
            page=page,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要手动上传的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_upload_sort(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, current_sort_code, clicked_code = parts[:3]
        sort_code = _resolve_picker_sort(current_sort_code, clicked_code)
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="upload",
            sort_code=sort_code,
            page=1,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要手动上传的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_upload_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()

    async def receive_upload_ep(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        uid = message.from_user.id if message.from_user else "?"
        if text == "/cancel":
            await message.answer("已取消。")
            await state.clear()
            return
        if not text.isdigit() or int(text) <= 0:
            await message.answer("请输入有效的正整数集数，或发送 /cancel 取消：")
            logger.warning(f"upload_ep 无效集数输入 | user={uid} text={text!r}")
            return

        ep = int(text)
        data = await state.get_data()
        bgm_id = data.get("upload_bgm_id")
        if not bgm_id:
            await message.answer("状态丢失，请重新使用 /upload_ep。")
            await state.clear()
            return

        await state.update_data(upload_ep=ep)
        await state.set_state(Bangumi.waiting_for_upload_file)
        await message.answer(
            "请发送要发布的文件消息（视频/文件），不需要附加 caption。\n"
            "如果发错了，可以再次使用 /upload_ep 重新指定。"
        )
        logger.info(f"/upload_ep 等待文件 | bgm_id={bgm_id} ep={ep} user={uid}")

    # ── /upload_ep 文件名解析与格式确认 ────────────────────────────────────────

    @staticmethod
    def _parse_anime_filename(filename: str) -> dict:
        """从番剧文件名解析字幕组、语言、编码、分辨率、格式等信息。

        支持格式如：
          [Sakurato] Soredemo Ayumu wa Yosetekuru [04][AVC-8bit 1080p AAC][CHS].mp4
          [字幕组][番名][集数][分辨率][编码][语言].mkv
        """
        from utils.torrent_parser import parse_torrent_title

        info = parse_torrent_title(filename)

        # 封装格式优先从扩展名判断
        ext = filename.rsplit(".", 1)[-1].upper() if "." in filename else ""
        container = (
            ext if ext in ("MP4", "MKV", "AVI", "TS") else (info.container or "")
        )

        # 构建格式标签列表（与订阅数据 format 字段相同语义）
        fmt: list[str] = []
        if container:
            fmt.append(container)
        if info.video_codec:
            fmt.append(info.video_codec)
        if info.audio_codec:
            fmt.append(info.audio_codec)
        if info.resolution:
            fmt.append(info.resolution)

        # 字幕语言
        langs = info.langs or []

        # 字幕组
        sub_group = info.sub_group or ""

        return {
            "sub_group": sub_group,
            "langs": langs,
            "fmt": fmt,
            "container": container,
        }

    @staticmethod
    def _build_canonical_filename(
        sub_group: str,
        mainname: str,
        ep: int,
        fmt_list: list[str],
        langs: list[str],
        original_filename: str,
    ) -> str:
        """按 ASCII 字幕组常见命名重建标准文件名。

        输出格式：[SubGroup][Title][EP][Resolution][Codec_Audio][Lang].ext
        例：[Nekomoe kissaten&Airota][Yagate Kimi ni Naru][01][1080p][x264_AAC][CHS].mp4
        """

        def _normalize_video_codec(codec: str) -> str:
            val = (codec or "").strip().upper().replace(".", "")
            if val in {"H264", "AVC", "X264"}:
                return "x264"
            if val in {"H265", "HEVC", "X265"}:
                return "x265"
            return codec.strip() if codec else ""

        def _normalize_audio_codec(codec: str) -> str:
            return codec.strip().upper() if codec else ""

        def _normalize_resolution(resolution: str) -> str:
            return resolution.strip() if resolution else ""

        # 扩展名：从原始文件名取，fallback mp4
        ext = (
            original_filename.rsplit(".", 1)[-1].lower()
            if "." in original_filename
            else "mp4"
        )

        container = ext.upper()
        resolution_tag = ""
        tech_parts: list[str] = []
        seen: set[str] = set()

        for raw in fmt_list:
            item = (raw or "").strip()
            if not item:
                continue
            upper = item.upper()
            if upper == container:
                continue
            if upper in {"1080P", "720P", "480P", "576P", "4K", "2160P", "UHD"}:
                if not resolution_tag:
                    resolution_tag = _normalize_resolution(item.replace("2160p", "4K"))
                continue

            normalized = _normalize_video_codec(item)
            if normalized == item or not normalized:
                normalized = _normalize_audio_codec(item)
            key = normalized.upper()
            if key and key not in seen:
                seen.add(key)
                tech_parts.append(normalized)

        tech_tag = "_".join(tech_parts) if tech_parts else ""

        # 集数：零填充到两位
        ep_str = f"{ep:02d}"

        # 语言标签
        lang_tag = "+".join(langs) if langs else ""

        parts: list[str] = []
        if sub_group:
            parts.append(f"[{sub_group}]")
        if mainname:
            parts.append(f"[{mainname}]")
        parts.append(f"[{ep_str}]")
        if resolution_tag:
            parts.append(f"[{resolution_tag}]")
        if tech_tag:
            parts.append(f"[{tech_tag}]")
        if lang_tag:
            parts.append(f"[{lang_tag}]")

        return "".join(parts) + f".{ext}"

    @staticmethod
    def _build_canonical_from_tg_filename(
        tg_filename: str,
        known_title: str,
        ep: int,
        aliases: list[dict[str, str]] | None = None,
    ) -> str:
        """以 Telegram 侧文件名为最高优先级重建标准文件名。

        Telegram 会把原始 [字幕组][标题][集数][tag...].ext 中的括号去掉、
        空格和特殊字符替换为 _，得到类似：
            Sakurato_Soredemo_Ayumu_wa_Yosetekuru_12AVC_8bit_1080p_AACCHS1.mp4

        解析规则：
        1. 去掉扩展名，把 _ 换成空格
        2. 若有 [...] 括号结构（原始名未被 TG 改动），走括号解析路径
        3. 无括号时：在平铺字符串中定位标题（known_title / aliases casefold 子串匹配）
           - 标题前的部分（空格分隔最后一个词）= 字幕组
           - 标题后紧接的第一段连续字符（到下一个空格）= 集数串
             * 集数串前缀为纯数字（含可选 v 后缀），如 12、07v3
             * 集数串剩余部分 = 第一个 tag 的开头
           - 其余空格分隔的词 = 后续 tag
        4. 拼装：[字幕组][标题][ep_str][tag1][tag2]...ext

        若无法定位标题，返回空字符串，由调用方 fallback。
        """
        if not tg_filename:
            return ""

        # ── 提取扩展名 ────────────────────────────────────────────────────────
        if "." in tg_filename:
            stem, ext = tg_filename.rsplit(".", 1)
            ext = ext.lower()
        else:
            stem, ext = tg_filename, "mp4"

        # _ → 空格
        stem = stem.replace("_", " ")

        def _norm(s: str) -> str:
            return re.sub(r"\s+", " ", s.replace("_", " ")).strip().casefold()

        # 收集候选标题及其 display 名（known_title 优先，再 aliases 降序长度）
        candidates: list[tuple[str, str]] = []  # (norm_key, display)
        if known_title:
            candidates.append((_norm(known_title), known_title.strip()))
        if aliases:
            ranked = sorted(
                [a for a in aliases if isinstance(a, dict)],
                key=lambda a: len(str(a.get("key") or "")),
                reverse=True,
            )
            for item in ranked:
                k = str(item.get("key") or "").strip()
                v = str(item.get("value") or "").strip()
                if k:
                    candidates.append((_norm(k), v if v else k))

        # ── 路径 A：有方括号结构 ──────────────────────────────────────────────
        bracket_tokens: list[str] = re.findall(r"\[([^\]]+)\]", stem)
        if len(bracket_tokens) >= 3:
            title_idx = -1
            display_title = ""
            for norm_key, display in candidates:
                for i, tok in enumerate(bracket_tokens):
                    if _norm(tok) == norm_key:
                        title_idx = i
                        display_title = display
                        break
                if title_idx >= 0:
                    break
            if title_idx >= 0:
                sub_group = (
                    bracket_tokens[title_idx - 1].strip() if title_idx > 0 else ""
                )
                ep_str = (
                    bracket_tokens[title_idx + 1].strip()
                    if title_idx + 1 < len(bracket_tokens)
                    else f"{ep:02d}"
                )
                tag_tokens = [
                    t.strip() for t in bracket_tokens[title_idx + 2 :] if t.strip()
                ]
                parts: list[str] = []
                if sub_group:
                    parts.append(f"[{sub_group}]")
                parts.append(f"[{display_title}]")
                parts.append(f"[{ep_str}]")
                for tag in tag_tokens:
                    parts.append(f"[{tag}]")
                return "".join(parts) + f".{ext}"

        # ── 路径 B：无括号平铺格式（TG 已剥离括号）────────────────────────────
        stem_norm = _norm(stem)
        title_start = -1
        title_end = -1
        display_title = ""

        for norm_key, display in candidates:
            if not norm_key:
                continue
            idx = stem_norm.find(norm_key)
            if idx < 0:
                continue
            title_start = idx
            title_end = idx + len(norm_key)
            display_title = display
            break

        if title_start < 0:
            return ""

        # 字幕组：标题前的部分，取最后一个空格分隔的连续词
        pre = stem[:title_start].strip()
        # pre 里最后一个词即字幕组（通常只有一个词）
        sub_group = pre.split()[-1] if pre.split() else pre

        # 标题后的部分
        post = stem[title_end:].strip()

        # post 以空格切分成词序列
        post_words = post.split()

        # 第一个词包含 ep 数字和可能的第一个 tag 前缀
        # 格式示例："12AVC" "07v3" "12"
        ep_str = f"{ep:02d}"
        first_tag_prefix = ""
        remaining_words = post_words

        if post_words:
            first_word = post_words[0]
            remaining_words = post_words[1:]
            # 提取前缀数字（含可选 v+数字）
            m = re.match(r"^(\d+(?:v\d+)?)(.*)", first_word, re.IGNORECASE)
            if m:
                ep_str = m.group(1)  # 如 "12" 或 "07v3"
                first_tag_prefix = m.group(2).strip()  # 如 "AVC"
            else:
                # 第一个词不是数字开头，当作额外 tag
                first_tag_prefix = first_word

        # 把剩余词组合成 tag 列表
        # 尝试按已知格式关键词拆分（简单空格分隔，每个词一个 tag）
        raw_tags: list[str] = []
        if first_tag_prefix:
            raw_tags.append(first_tag_prefix)
        raw_tags.extend(remaining_words)

        # 合并成最终 tag 列表（每个非空词一个括号）
        tag_tokens_b = [t.strip() for t in raw_tags if t.strip()]

        parts_b: list[str] = []
        if sub_group:
            parts_b.append(f"[{sub_group}]")
        parts_b.append(f"[{display_title}]")
        parts_b.append(f"[{ep_str}]")
        for tag in tag_tokens_b:
            parts_b.append(f"[{tag}]")

        return "".join(parts_b) + f".{ext}"

    async def receive_upload_file(self, message: types.Message, state: FSMContext):
        """接收管理员手动上传的文件，解析文件名并展示格式确认界面。"""
        uid = message.from_user.id if message.from_user else "?"
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"upload_ep 文件阶段权限不足 | user={uid}")
            await state.clear()
            return

        data = await state.get_data()
        bgm_id = data.get("upload_bgm_id")
        ep = data.get("upload_ep")
        if not bgm_id or not ep:
            await message.answer("状态丢失，请重新使用 /upload_ep。")
            logger.warning(f"upload_ep 状态丢失 | user={uid}")
            await state.clear()
            return

        entry = self.bangumi_service.get_all_bangumis().get(str(bgm_id), {})
        if not entry:
            await message.answer("番剧不存在，请重新使用 /upload_ep。")
            logger.warning(f"upload_ep 番剧不存在 | bgm_id={bgm_id} user={uid}")
            await state.clear()
            return

        # 从消息中获取文件信息
        file_id = None
        filename = ""
        upload_as_document = False
        if message.video:
            file_id = message.video.file_id
            filename = message.video.file_name or f"ep{ep}.mp4"
        elif message.document:
            file_id = message.document.file_id
            filename = message.document.file_name or f"ep{ep}"
            upload_as_document = True
        else:
            await message.answer("请发送视频或文件消息。")
            logger.warning(f"upload_ep 收到非文件类型消息 | user={uid}")
            return

        # 解析文件名，生成格式候选
        parsed = self._parse_anime_filename(filename)
        entry_subs = entry.get("subs") or ([entry["sub"]] if entry.get("sub") else [])
        entry_sub = entry_subs[0] if entry_subs else ""
        entry_langs = entry.get("sublang") or ["CHS"]
        entry_fmt = entry.get("format") or ["MP4", "H264", "AAC"]

        # 候选方案：解析自文件名 vs 订阅记录默认值
        parsed_sub = parsed["sub_group"] or entry_sub
        parsed_langs = parsed["langs"] if parsed["langs"] else entry_langs
        parsed_fmt = parsed["fmt"] if parsed["fmt"] else entry_fmt

        # 将解析结果与订阅默认值作为两个候选；若完全相同则只展示一个
        opt_parsed_langs = "/".join(parsed_langs)
        opt_entry_langs = "/".join(entry_langs)
        opt_parsed_fmt = "/".join(parsed_fmt)
        opt_entry_fmt = "/".join(entry_fmt)

        # 保存到 FSM state 供后续确认 handler 使用
        await state.update_data(
            upload_file_id=file_id,
            upload_filename=filename,
            upload_as_document=upload_as_document,
            upload_parsed_sub=parsed_sub,
            upload_parsed_langs=parsed_langs,
            upload_parsed_fmt=parsed_fmt,
            upload_entry_sub=entry_sub,
            upload_entry_langs=entry_langs,
            upload_entry_fmt=entry_fmt,
        )
        await state.set_state(Bangumi.waiting_for_upload_confirm)

        # 构造确认键盘
        builder = InlineKeyboardBuilder()

        # 选项 A：使用文件名解析结果
        label_a_parts = []
        if parsed_sub and parsed_sub != entry_sub:
            label_a_parts.append(f"字幕组:{parsed_sub}")
        if opt_parsed_langs != opt_entry_langs:
            label_a_parts.append(f"语言:{opt_parsed_langs}")
        if opt_parsed_fmt != opt_entry_fmt:
            label_a_parts.append(f"格式:{opt_parsed_fmt}")

        if label_a_parts:
            label_a = "📄 用解析结果（" + "、".join(label_a_parts) + "）"
        else:
            label_a = "📄 用解析结果（与订阅设置相同）"

        label_b = f"📋 用订阅设置（语言:{opt_entry_langs} 格式:{opt_entry_fmt}）"

        # callback_data 长度限制 64 字节；选项编码为 "upc:a" / "upc:b"
        builder.button(text=label_a[:60], callback_data="upc:a")
        if (
            opt_parsed_langs != opt_entry_langs
            or opt_parsed_fmt != opt_entry_fmt
            or parsed_sub != entry_sub
        ):
            builder.button(text=label_b[:60], callback_data="upc:b")
        builder.button(text="取消", callback_data="upc:cancel")
        builder.adjust(1)

        preview_lines = [
            f"文件名：<code>{html.escape(str(filename), quote=False)}</code>",
            "",
            "解析结果：",
            f"  字幕组：{html.escape(str(parsed_sub or '（未识别）'), quote=False)}",
            f"  语言：{html.escape(str(opt_parsed_langs or '（未识别）'), quote=False)}",
            f"  格式：{html.escape(str(opt_parsed_fmt or '（未识别）'), quote=False)}",
            "",
            "订阅默认值：",
            f"  字幕组：{html.escape(str(entry_sub or '（未设置）'), quote=False)}",
            f"  语言：{html.escape(str(opt_entry_langs), quote=False)}",
            f"  格式：{html.escape(str(opt_entry_fmt), quote=False)}",
            "",
            "请选择发布时使用哪套信息：",
        ]
        await message.answer(
            "\n".join(preview_lines),
            parse_mode="HTML",
            reply_markup=builder.as_markup(),
        )
        logger.info(
            f"upload_ep 等待格式确认 | bgm_id={bgm_id} ep={ep} filename={filename!r} user={uid}"
        )

    async def _do_upload_to_channel(
        self,
        bot,
        bgm_id: str,
        ep: int,
        file_id: str,
        filename: str,
        upload_as_document: bool,
        sub: str,
        sublang: list[str],
        fmt_list: list[str],
        entry: dict,
        bgm_data: dict,
        uid,
    ) -> None:
        """执行实际上传到文件频道并更新合集频道。"""
        aliases_raw = entry.get("aliases") or bgm_data.get("aliases") or []
        aliases = aliases_raw if isinstance(aliases_raw, list) else []
        parsed_sub_group, parsed_name = _extract_ascii_release_parts(filename, aliases)

        mainname = parsed_name or bgm_data.get("name") or entry.get("mainname") or ""

        year = (bgm_data.get("air_date") or "").split("-")[0]

        season = bgm_data.get("season") or ""
        season_text = f"#{year}年{season}季" if year and season else ""
        ep_count = entry.get("ep") or bgm_data.get("episodes") or 0

        name_tags = self.bangumi_service._build_name_tags(bgm_data, entry)

        sub_token = _make_hashtag_token(sub) if sub else ""
        sub_tag = f"#{sub_token}" if sub_token else ""
        lang_tags = " ".join(
            f"#{_make_hashtag_token(lang)}"
            for lang in sublang
            if _make_hashtag_token(lang)
        )

        fmt_tags = " ".join(
            f"#{_make_hashtag_token(f)}" for f in fmt_list if _make_hashtag_token(f)
        )
        fin_tag = " #fin" if ep_count > 0 and int(ep) >= ep_count else ""
        bgm_tags = entry.get("bgm_tags") or []
        tag_tokens: list[str] = []
        for t in bgm_tags:
            tok = _make_hashtag_token(t)
            if tok:
                tag_tokens.append(f"#{tok}")
        tag_line = " ".join(tag_tokens)

        if not self.file_channel:
            logger.warning(f"upload_ep 文件频道未配置 | bgm_id={bgm_id} user={uid}")
            return False

        # 优先保留上传文件自带的真实原始文件名，仅在无有效文件名时回退重建
        raw_fn = (filename or "").strip()
        _GENERIC_NAMES = {"video.mp4", "video.mkv", "file", "document", "unknown"}
        if raw_fn and raw_fn.lower() not in _GENERIC_NAMES:
            display_original_name = raw_fn
        else:
            display_original_name = self._build_canonical_from_tg_filename(
                tg_filename=filename,
                known_title=mainname,
                ep=int(ep),
                aliases=aliases,
            ) or self._build_canonical_filename(
                sub_group=parsed_sub_group or sub,
                mainname=mainname,
                ep=int(ep),
                fmt_list=fmt_list,
                langs=sublang,
                original_filename=filename,
            )

        caption = (
            f"名称： {name_tags}\n"
            f"集数：{ep}{fin_tag}\n"
            f"字幕组： {sub_tag}\n"
            f"语言： {lang_tags}\n"
            f"时间： {season_text}\n"
            f"格式： {fmt_tags}\n"
            + (f"标签： {tag_line}\n" if tag_line else "")
            + f"Bangumi：https://bgm.tv/subject/{bgm_id}\n"
            f"原始名称：{display_original_name}"
        )

        logger.info(
            f"upload_ep 原始名称 | original={filename!r} display={display_original_name!r}"
        )

        try:
            if upload_as_document:
                # 文档类型直接复用 Telegram file_id，标准名仅展示在 caption 中
                sent = await bot.send_document(
                    self.file_channel,
                    document=file_id,
                    caption=caption,
                )
            else:
                # 视频类型也直接复用 Telegram file_id，避免重复下载和上传
                sent = await bot.send_video(
                    self.file_channel,
                    video=file_id,
                    caption=caption,
                    supports_streaming=True,
                )
        except Exception:
            logger.exception(f"upload_ep 发布到文件频道失败 | bgm_id={bgm_id} ep={ep}")
            return False

        ep_message_ids = entry.setdefault("ep_message_ids", {})
        ep_message_ids[str(ep)] = sent.message_id
        ep_meta = entry.setdefault("ep_message_meta", {})
        ep_meta[str(ep)] = {
            "message_id": sent.message_id,
            "kind": "caption",
            "fin_tag": fin_tag,
            "sub_tag": sub_tag,
            "lang_tags": lang_tags,
            "season_text": season_text,
            "fmt_tags": fmt_tags,
            "tag_line": tag_line,
            "original_name": display_original_name,
        }
        self.bangumi_service._save_bangumis()

        try:
            nowep = int(entry.get("nowep") or 0)
        except Exception:
            nowep = 0
        if int(ep) > nowep:
            entry["nowep"] = int(ep)
            self.bangumi_service._save_bangumis()

        try:
            episodes = await self.bangumi_service.fetch_episodes(str(bgm_id))
            await self.bangumi_service._push_radio_channel(
                bot,
                self.radio_channel,
                self.file_channel,
                str(bgm_id),
                bgm_data,
                entry,
                episodes,
            )
        except Exception:
            logger.exception(f"upload_ep 更新合集频道失败 | bgm_id={bgm_id} ep={ep}")

        logger.info(
            f"upload_ep 完成 | bgm_id={bgm_id} ep={ep} file_id={file_id} "
            f"msg_id={sent.message_id} user={uid}"
        )

    async def cb_upload_confirm(self, cb: types.CallbackQuery, state: FSMContext):
        """处理格式确认键盘的选择（upc:a / upc:b / upc:cancel）。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return

        choice = (cb.data or "").split(":", 1)[1] if ":" in (cb.data or "") else ""
        uid = cb.from_user.id if cb.from_user else "?"

        if choice == "cancel":
            await state.clear()
            msg = _cb_message(cb)
            if msg:
                await msg.edit_text("已取消上传。", reply_markup=None)
            await cb.answer()
            return

        data = await state.get_data()
        bgm_id = data.get("upload_bgm_id")
        ep = data.get("upload_ep")
        file_id = data.get("upload_file_id")
        filename = data.get("upload_filename", "")
        upload_as_document = data.get("upload_as_document", False)

        if not bgm_id or not ep or not file_id:
            await cb.answer("状态丢失，请重新使用 /upload_ep。", show_alert=True)
            await state.clear()
            return

        entry = self.bangumi_service.get_all_bangumis().get(str(bgm_id), {})
        if not entry:
            await cb.answer("番剧不存在。", show_alert=True)
            await state.clear()
            return

        bgm_data = await self.bangumi_service.get_bangumi_info(str(bgm_id))
        if not bgm_data:
            await cb.answer("获取番剧信息失败。", show_alert=True)
            await state.clear()
            return
        aliases_changed = self.bangumi_service.sync_aliases_from_bgm(entry, bgm_data)
        if aliases_changed:
            self.bangumi_service._save_bangumis()
            try:
                await self.bangumi_service.refresh_file_channel_titles(
                    cb.bot, self.file_channel, str(bgm_id), bgm_data, entry
                )
            except Exception:
                logger.exception(f"upload_ep 回刷文件频道标题失败 | bgm_id={bgm_id}")

        if choice == "a":
            # 使用文件名解析结果
            sub = data.get("upload_parsed_sub") or ""
            sublang = data.get("upload_parsed_langs") or ["CHS"]
            fmt_list = data.get("upload_parsed_fmt") or ["MP4", "H264", "AAC"]
        else:
            # 使用订阅默认值
            sub = data.get("upload_entry_sub") or ""
            sublang = data.get("upload_entry_langs") or ["CHS"]
            fmt_list = data.get("upload_entry_fmt") or ["MP4", "H264", "AAC"]

        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("正在上传到文件频道，请稍候...", reply_markup=None)
        await cb.answer()

        bot = cb.bot
        if bot is None:
            logger.error(
                f"upload_ep cb Bot 实例不可用 | bgm_id={bgm_id} ep={ep} user={uid}"
            )
            return

        ok = await self._do_upload_to_channel(
            bot,
            str(bgm_id),
            int(ep),
            file_id,
            filename,
            upload_as_document,
            sub,
            sublang,
            fmt_list,
            entry,
            bgm_data,
            uid,
        )

        if msg:
            try:
                await msg.edit_text(
                    "已发布到文件频道。" if ok is not False else "发布到文件频道失败，请检查配置或查看日志。"
                )
            except Exception:
                pass

    # ── /force_dl 强制下载指定集 ───────────────────────────────────────────────

    async def cmd_force_dl(self, message: types.Message, state: FSMContext):
        """选择番剧 → 输入集数 → 可选择字幕组 → 下载。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/force_dl | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/force_dl 权限不足 | user={uid}")
            return
        items = self.bangumi_service.get_all_bangumis()
        if not items:
            await message.answer("当前没有订阅。")
            return

        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="fdl",
            sort_code="ad",
            page=1,
            page_size=self._picker_page_size,
        )
        await message.answer(
            "请选择要强制下载的番剧：", reply_markup=builder.as_markup()
        )

    async def cb_force_dl_select_bgm(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        # 支持新旧两种格式：fdl_bgm:bgm_id 或 fdl_bgm:sort:page:bgm_id
        bgm_id = ""
        if len(parts) == 2:
            bgm_id = parts[1]
        elif len(parts) >= 4:
            bgm_id = parts[3]
        else:
            await cb.answer("数据错误。", show_alert=True)
            return

        info = self.bangumi_service.get_all_bangumis().get(bgm_id)
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            return
        mikan_id = info.get("mikanid") or info.get("mikan_id")
        await state.update_data(fdl_bgm_id=bgm_id, fdl_mikan_id=mikan_id)
        await state.set_state(Bangumi.waiting_for_force_dl_ep)
        name = info.get("mainname", bgm_id)
        ep = info.get("ep", 0)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"《{name}》共 {ep or '?'} 集\n\n请输入要下载的集数（数字）：",
                reply_markup=None,
            )
        await cb.answer()

    async def cb_force_dl_page(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, sort_code, page_str = parts
        try:
            page = int(page_str)
        except ValueError:
            await cb.answer("数据错误。", show_alert=True)
            return
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="fdl",
            sort_code=sort_code,
            page=page,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要强制下载的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_force_dl_sort(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, current_sort_code, clicked_code = parts[:3]
        sort_code = _resolve_picker_sort(current_sort_code, clicked_code)
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="fdl",
            sort_code=sort_code,
            page=1,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要强制下载的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def receive_force_dl_ep(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        uid = message.from_user.id if message.from_user else "?"
        if text == "/cancel":
            await message.answer("已取消。")
            logger.info(f"force_dl 取消 | user={uid}")
            await state.clear()
            return
        if not text.isdigit() or int(text) <= 0:
            await message.answer("请输入有效的正整数集数：")
            logger.warning(f"force_dl 无效集数输入 | user={uid} text={text!r}")
            return

        ep = int(text)
        data = await state.get_data()
        bgm_id = data.get("fdl_bgm_id")
        if not bgm_id:
            await message.answer("状态丢失，请重新使用 /force_dl。")
            await state.clear()
            return

        await state.update_data(fdl_ep=ep)
        mikan_id = data.get("fdl_mikan_id")
        if not mikan_id:
            info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
            mikan_id = info.get("mikanid") or info.get("mikan_id")
        if not mikan_id:
            await message.answer("该番剧缺少 Mikan ID，请先检查订阅数据。")
            await state.clear()
            return
        info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})

        name = info.get("mainname", bgm_id)
        logger.info(
            f"force_dl 爬取字幕组 | bgm_id={bgm_id} name={name!r} ep={ep} mikan_id={mikan_id} user={uid}"
        )

        wait_msg = await message.answer("正在爬取字幕组列表，请稍候...")
        subgroups = await self.bangumi_service.fetch_mikan_subgroups(mikan_id)

        builder = InlineKeyboardBuilder()
        if subgroups:
            for sg in subgroups:
                builder.button(
                    text=sg["name"],
                    callback_data=f"fdl_sub:{bgm_id}:{ep}:{sg['subgroup_id']}",
                )
        builder.button(
            text="不限字幕组（全部）", callback_data=f"fdl_nosub:{bgm_id}:{ep}"
        )
        builder.button(text="取消", callback_data="fdl_cancel")
        builder.adjust(1)

        try:
            await wait_msg.delete()
        except Exception:
            pass

        if subgroups:
            await message.answer(
                f"《{name}》第 {ep} 集\n请选择字幕组（或不限）：",
                reply_markup=builder.as_markup(),
            )
        else:
            await message.answer(
                f"未找到字幕组信息，将直接搜索第 {ep} 集：",
                reply_markup=builder.as_markup(),
            )

    async def cb_force_dl_with_sub(self, cb: types.CallbackQuery, state: FSMContext):
        """选择了特定字幕组后执行下载。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        # fdl_sub:{bgm_id}:{ep}:{subgroup_id}
        if len(parts) < 4:
            await cb.answer("数据错误。", show_alert=True)
            return
        bgm_id, ep_str, subgroup_id = parts[1], parts[2], parts[3]
        if not ep_str.isdigit():
            await cb.answer("集数参数无效。", show_alert=True)
            return
        await state.clear()
        await self._do_force_download(cb, bgm_id, int(ep_str), subgroup_id)

    async def cb_force_dl_no_sub(self, cb: types.CallbackQuery, state: FSMContext):
        """不限字幕组执行下载。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        # fdl_nosub:{bgm_id}:{ep}
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        bgm_id, ep_str = parts[1], parts[2]
        if not ep_str.isdigit():
            await cb.answer("集数参数无效。", show_alert=True)
            return
        await state.clear()
        await self._do_force_download(cb, bgm_id, int(ep_str), "")

    async def _do_force_download(
        self, cb: types.CallbackQuery, bgm_id: str, ep: int, subgroup_id: str
    ):
        uid = cb.from_user.id if cb.from_user else "?"
        info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
        name = info.get("mainname", bgm_id)
        logger.info(
            f"强制下载开始 | bgm_id={bgm_id} name={name!r} ep={ep} subgroup={subgroup_id!r} user={uid}"
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("正在搜索种子，请稍候...", reply_markup=None)
        await cb.answer()

        ok, result_msg = await self.bangumi_service.force_download_episode(
            bgm_id=bgm_id,
            episode=ep,
            qbittorrent_service=self.qbittorrent_service,
            pikpak_service=self.pikpak_service,
            bot=cb.bot,
            radio_channel=self.radio_channel,
            file_channel=self.file_channel,
            subgroup_id=subgroup_id,
        )
        prefix = f"《{name}》第 {ep} 集\n"
        if ok:
            logger.info(f"强制下载成功 | bgm_id={bgm_id} name={name!r} ep={ep}")
        else:
            logger.warning(
                f"强制下载失败 | bgm_id={bgm_id} name={name!r} ep={ep} reason={result_msg[:100]!r}"
            )
        if msg:
            await msg.edit_text(prefix + ("✅ " if ok else "❌ ") + result_msg)

    async def cb_force_dl_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()

    # ── /set_sub 字幕组爬取与选择 ─────────────────────────────────────────────

    async def cmd_set_sub(self, message: types.Message, state: FSMContext):
        """选择番剧 → 爬取字幕组列表 → 按钮选择或手动输入。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/set_sub | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/set_sub 权限不足 | user={uid}")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return

        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="setsub",
            sort_code="ad",
            page=1,
            page_size=self._picker_page_size,
        )
        await message.answer(
            "请选择要设置字幕组的番剧：", reply_markup=builder.as_markup()
        )

    async def cb_setsub_select_bgm(self, cb: types.CallbackQuery, state: FSMContext):
        """选择要修改字幕组的番剧，弹出多选界面。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        # setsub_bgm:bgm_id 或 setsub_bgm:sort:page:bgm_id
        if len(parts) == 2:
            bgm_id = parts[1]
        elif len(parts) >= 4:
            bgm_id = parts[3]
        else:
            await cb.answer("数据错误。", show_alert=True)
            return
        info = self.bangumi_service.get_all_bangumis().get(bgm_id)
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            return
        await self._open_setsub_picker(cb, state, bgm_id)

    async def cb_setsub_page(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, sort_code, page_str = parts
        try:
            page = int(page_str)
        except ValueError:
            await cb.answer("数据错误。", show_alert=True)
            return
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="setsub",
            sort_code=sort_code,
            page=page,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要设置字幕组的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_setsub_sort(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, current_sort_code, clicked_code = parts[:3]
        sort_code = _resolve_picker_sort(current_sort_code, clicked_code)
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="setsub",
            sort_code=sort_code,
            page=1,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "请选择要设置字幕组的番剧：", reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def _open_setsub_picker(
        self, cb: types.CallbackQuery, state: FSMContext, bgm_id: str
    ):
        info = self.bangumi_service.get_all_bangumis().get(bgm_id)
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            return
        name = info.get("mainname", bgm_id)
        mikan_id = info.get("mikanid") or info.get("mikan_id")
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"《{name}》\n正在爬取 Mikan 字幕组列表，请稍候...", reply_markup=None
            )
        await cb.answer()
        subgroups = list(await self.bangumi_service.fetch_mikan_subgroups(mikan_id) or [])
        current_subs = [
            x for x in (info.get("subs") or ([info["sub"]] if info.get("sub") else [])) if x
        ]
        existing_names = {str(sg.get("name") or "") for sg in subgroups if isinstance(sg, dict)}
        for cur_name in current_subs:
            if cur_name not in existing_names:
                subgroups.append({"name": cur_name, "subgroup_id": ""})
                existing_names.add(cur_name)
        await state.update_data(
            selected_subs=current_subs,
            subgroups=subgroups,
            subpick_mode="setsub",
            subpick_bgm_id=bgm_id,
        )
        if msg:
            await self._show_sub_picker(
                msg, subgroups, selected=current_subs, mode="setsub", bgm_id=bgm_id
            )

    async def cb_setsub_pick(self, cb: types.CallbackQuery, state: FSMContext):
        """保留兼容性（旧 callback），转发到新多选确认流程。"""
        await cb.answer("请使用新的多选界面。", show_alert=True)

    async def cb_setsub_manual(self, cb: types.CallbackQuery, state: FSMContext):
        """保留兼容性（旧 callback）。"""
        await cb.answer("请使用新的多选界面。", show_alert=True)

    async def receive_sub_input(self, message: types.Message, state: FSMContext):
        """保留兼容性（旧 FSM state waiting_for_sub_input）。"""
        await message.answer("请使用 /set_sub 命令重新操作。")
        await state.clear()

    async def cb_setsub_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()

    # ── /status 下载进度查询 ───────────────────────────────────────────────────

    async def cmd_status(self, message: types.Message):
        """查询 qBittorrent 当前下载队列。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(
            f"/status | user={uid} qbt={'连接' if self.qbittorrent_service else '未连接'}"
        )
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/status 权限不足 | user={uid}")
            return
        await self._send_qbt_status(message, reply=True)

    async def _send_qbt_status(self, target, reply: bool = False):
        """生成并发送 qBittorrent 状态消息，附带刷新按钮。"""
        if not self.qbittorrent_service:
            text = "qBittorrent 未连接。"
        else:
            try:
                torrents = await asyncio.to_thread(self.qbittorrent_service.get_torrents)
                logger.debug(
                    f"qBittorrent 状态查询 | count={len(torrents) if torrents else 0}"
                )
            except Exception:
                logger.exception("qBittorrent 状态查询异常")
                text = "获取下载列表失败，详情请查看日志。"
                torrents = None

            if torrents is None:
                text = "获取下载列表失败。"
            elif not torrents:
                text = "当前下载队列为空。"
            else:
                _state_map = {
                    "downloading": "下载中",
                    "uploading": "做种",
                    "stalledDL": "等待",
                    "stalledUP": "做种等待",
                    "pausedDL": "已暂停",
                    "pausedUP": "已暂停",
                    "queuedDL": "排队",
                    "queuedUP": "排队",
                    "checkingDL": "校验",
                    "checkingUP": "校验",
                    "error": "错误",
                    "missingFiles": "文件缺失",
                    "allocating": "分配空间",
                    "metaDL": "获取元数据",
                }
                lines = [f"📥 下载队列（共 {len(torrents)} 项）", ""]
                for t in torrents[:20]:  # 最多显示20条
                    name = (t.get("name") or "未知")[:40]
                    state = _state_map.get(t.get("state", ""), t.get("state", "未知"))
                    progress = int((t.get("progress") or 0) * 100)
                    size_mb = int((t.get("size") or 0) / 1024 / 1024)
                    lines.append(f"▸ {name}")
                    lines.append(f"  {state} | {progress}% | {size_mb} MB")
                if len(torrents) > 20:
                    lines.append(f"\n...还有 {len(torrents) - 20} 项未显示")
                text = "\n".join(lines)

        builder = InlineKeyboardBuilder()
        builder.button(text="🔄 刷新", callback_data="status_refresh")
        markup = builder.as_markup()

        if reply and hasattr(target, "answer"):
            await target.answer(text, reply_markup=markup)
        elif hasattr(target, "edit_text"):
            try:
                await target.edit_text(text, reply_markup=markup)
            except Exception:
                pass

    # ── /reset_progress 重置订阅进度 ─────────────────────────────────────────

    async def cmd_reset_progress(self, message: types.Message):
        """选择番剧后一键清空 last_sent_hash / sent_hashes。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/reset_progress | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/reset_progress 权限不足 | user={uid}")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="reset",
            sort_code="ad",
            page=1,
            page_size=self._picker_page_size,
        )
        await message.answer(
            "选择要重置进度的番剧（将清空已推送记录，下次检查会重新推送）：",
            reply_markup=builder.as_markup(),
        )

    async def cb_reset_page(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, sort_code, page_str = parts
        try:
            page = int(page_str)
        except ValueError:
            await cb.answer("数据错误。", show_alert=True)
            return
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="reset",
            sort_code=sort_code,
            page=page,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "选择要重置进度的番剧（将清空已推送记录，下次检查会重新推送）：",
                reply_markup=builder.as_markup(),
            )
        await cb.answer()

    async def cb_reset_sort(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        _, current_sort_code, clicked_code = parts[:3]
        sort_code = _resolve_picker_sort(current_sort_code, clicked_code)
        builder = await _build_bgm_picker(
            self.bangumi_service,
            feature="reset",
            sort_code=sort_code,
            page=1,
            page_size=self._picker_page_size,
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                "选择要重置进度的番剧（将清空已推送记录，下次检查会重新推送）：",
                reply_markup=builder.as_markup(),
            )
        await cb.answer()

    # ── /manage 暂停/恢复订阅 ─────────────────────────────────────────────────

    async def cmd_manage(self, message: types.Message):
        """展示所有番剧的启用状态，可直接切换。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/manage | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/manage 权限不足 | user={uid}")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return
        await self._send_manage_keyboard(message, bangumis, reply=True)

    async def _send_manage_keyboard(self, target, bangumis: dict, reply: bool = False):
        builder = InlineKeyboardBuilder()
        for bgm_id, info in bangumis.items():
            name = info.get("mainname") or bgm_id
            active = info.get("active", info.get("enabled", True))
            icon = "✅" if active else "⏸"
            builder.button(
                text=f"{icon} 《{name}》", callback_data=f"manage_toggle:{bgm_id}"
            )
        builder.button(text="关闭", callback_data="manage_close")
        builder.adjust(1)
        text = "番剧管理\n✅ = 已启用  ⏸ = 已暂停\n点击切换状态："
        if reply and hasattr(target, "answer"):
            await target.answer(text, reply_markup=builder.as_markup())
        elif hasattr(target, "edit_text"):
            try:
                await target.edit_text(text, reply_markup=builder.as_markup())
            except Exception:
                pass

    # ── /stats 统计信息 ───────────────────────────────────────────────────────

    async def cmd_stats(self, message: types.Message):
        """显示订阅统计与 qBittorrent 状态汇总。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/stats | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/stats 权限不足 | user={uid}")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        active_count = sum(1 for v in bangumis.values() if v.get("active", True))
        paused_count = len(bangumis) - active_count
        total_ep_pushed = sum(v.get("nowep", 0) for v in bangumis.values())

        lines = [
            "📊 统计信息",
            "",
            f"订阅番剧：{len(bangumis)} 部（启用 {active_count} / 暂停 {paused_count}）",
            f"累计推送：{total_ep_pushed} 集",
            "",
        ]

        if self.qbittorrent_service:
            try:
                torrents = await asyncio.to_thread(self.qbittorrent_service.get_torrents)
                downloading = sum(
                    1
                    for t in torrents
                    if "DL" in t.get("state", "").upper()
                    or t.get("state") == "downloading"
                )
                total_size_gb = sum(t.get("size", 0) for t in torrents) / 1024**3
                lines.append(
                    f"qBittorrent：{len(torrents)} 个种子，下载中 {downloading} 个"
                )
                lines.append(f"总占用：{total_size_gb:.1f} GB")
            except Exception as e:
                lines.append(f"qBittorrent：获取失败（{e}）")
        else:
            lines.append("qBittorrent：未连接")

        await message.answer("\n".join(lines))

    # ── 自我管理：/health /reboot /shutdown /refresh_tags ───────────────────

    async def cmd_health(self, message: types.Message):
        """显示 Bot / qBittorrent / PikPak / 频道 的简单健康状态。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/health | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return

        lines: list[str] = []
        lines.append("Bot 状态：在线")
        lines.append(f"Admin ID：{self.admin_id or '未限制'}")

        # qBittorrent
        if self.qbittorrent_service:
            try:
                torrents = await asyncio.to_thread(self.qbittorrent_service.get_torrents)
                count = len(torrents) if torrents is not None else 0
                lines.append(f"qBittorrent：已连接（种子数 {count}）")
            except Exception as e:
                logger.exception("/health qBittorrent 检查异常")
                lines.append(f"qBittorrent：检查失败（{e}）")
        else:
            lines.append("qBittorrent：未连接或初始化失败")

        # PikPak
        if self.pikpak_service:
            if self.pikpak_service.is_available:
                lines.append("PikPak：已登录")
            else:
                lines.append("PikPak：未登录 / 登录失败")
        else:
            lines.append("PikPak：未配置")

        # 频道
        lines.append(f"合集频道：{self.radio_channel or '未配置'}")
        lines.append(f"文件频道：{self.file_channel or '未配置'}")

        await message.answer("\n".join(lines))

    async def cmd_reboot(self, message: types.Message):
        """重启 Bot 进程（仅管理员）。"""
        import os
        import sys

        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/reboot | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        await message.answer("⚠️ 即将重启 Bot，本次操作可能中断当前下载/上传。")
        self.bangumi_service.save_bangumis()
        # 给消息一点时间发出去
        await asyncio.sleep(1.5)
        os.execl(sys.executable, sys.executable, *sys.argv)

    async def cmd_shutdown(self, message: types.Message):
        """优雅关闭 Bot（仅管理员）。"""
        import sys

        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/shutdown | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        await message.answer("🛑 Bot 即将优雅关闭，请稍后手动重新启动。")
        self.bangumi_service.save_bangumis()
        await asyncio.sleep(0.8)
        if self.dp and hasattr(self.dp, "stop_polling"):
            await self.dp.stop_polling()
        else:
            sys.exit(0)

    async def cmd_refresh_tags(self, message: types.Message):
        """重新从 bgm.tv 为所有番剧刷新 tags。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/refresh_tags | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        wait_msg = await message.answer("正在刷新所有番剧的标签（可能需要一段时间）...")
        try:
            ok, fail = await self.bangumi_service.refresh_bgm_tags_for_all(
                delay_seconds=0.7
            )
            await wait_msg.edit_text(f"刷新完成：成功 {ok} 条，失败 {fail} 条。")
        except Exception as e:
            logger.exception("/refresh_tags 执行失败")
            await wait_msg.edit_text(f"刷新过程中出错：{e}")

    async def cmd_refresh_titles(self, message: types.Message):
        """主动刷新所有番剧的文件频道和合集频道标题。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/refresh_titles | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        wait_msg = await message.answer("正在刷新所有番剧标题和本地名称，请稍候...")
        try:
            (
                ok,
                fail,
            ) = await self.bangumi_service.refresh_all_name_tags_and_localization(
                bot=message.bot,
                file_channel=self.file_channel,
                radio_channel=self.radio_channel,
                delay_seconds=0.7,
            )
            await wait_msg.edit_text(f"标题刷新完成：成功 {ok} 条，失败 {fail} 条。")
        except Exception as e:
            logger.exception("/refresh_titles 执行失败")
            await wait_msg.edit_text(f"刷新过程中出错：{e}")

    async def cmd_edit_title(self, message: types.Message, state: FSMContext):
        """手动编辑指定频道消息标题。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/edit_title | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        await message.answer(
            "请输入要编辑的标题，格式如下：\n"
            "file <bgm_id> <ep>\n"
            "radio1 <bgm_id>\n"
            "radio2 <bgm_id>\n"
            "---\n"
            "新标题内容\n\n"
            "示例：\n"
            "file 12345 1\n"
            "---\n"
            "名称： #测试标题"
        )
        await state.set_state(Bangumi.waiting_for_edit_title_input)

    async def receive_edit_title_input(
        self, message: types.Message, state: FSMContext
    ) -> None:
        """FSM：接收并执行手动标题编辑。"""
        uid = message.from_user.id if message.from_user else "?"
        if not self._is_admin(message):
            await message.answer("权限不足。")
            await state.clear()
            return

        text = (message.text or "").strip()
        if not text:
            await message.answer("输入不能为空。")
            return

        parts = text.split("\n---\n", 1)
        if len(parts) != 2:
            await message.answer("格式错误，必须包含分隔线 --- 。")
            return

        header = parts[0].strip()
        body = parts[1].strip()
        if not body:
            await message.answer("新标题内容不能为空。")
            return

        tokens = header.split()
        if not tokens:
            await message.answer("格式错误。")
            return

        mode = tokens[0].lower()
        try:
            if mode == "file" and len(tokens) == 3:
                bgm_id = str(int(tokens[1]))
                ep = str(int(tokens[2]))
                entry = self.bangumi_service.get_all_bangumis().get(bgm_id)
                if not entry:
                    await message.answer(f"未找到番剧 {bgm_id}。")
                    return
                meta = (entry.get("ep_message_meta") or {}).get(ep) or {}
                message_id = meta.get("message_id") or (
                    entry.get("ep_message_ids") or {}
                ).get(ep)
                kind = meta.get("kind") or "caption"
                if not message_id:
                    await message.answer(
                        f"未找到 bgm_id={bgm_id} 第 {ep} 集的文件频道消息。"
                    )
                    return
                await self.bangumi_service.edit_file_channel_title(
                    message.bot,
                    self.file_channel,
                    message_id=int(message_id),
                    kind=kind,
                    body=body,
                    bgm_id=bgm_id,
                    ep=ep,
                )
                await message.answer(
                    f"已编辑文件频道标题 | bgm_id={bgm_id} ep={ep} msg_id={message_id}"
                )
            elif mode in {"radio1", "radio2"} and len(tokens) == 2:
                bgm_id = str(int(tokens[1]))
                entry = self.bangumi_service.get_all_bangumis().get(bgm_id)
                if not entry:
                    await message.answer(f"未找到番剧 {bgm_id}。")
                    return
                field = "radio_msg1_id" if mode == "radio1" else "radio_msg2_id"
                message_id = entry.get(field) or 0
                if not message_id:
                    await message.answer(f"未找到 bgm_id={bgm_id} 的 {mode} 消息。")
                    return
                bgm_data = await self.bangumi_service.get_bangumi_info(bgm_id)
                has_image = (
                    bool((bgm_data or {}).get("image_url"))
                    if mode == "radio1"
                    else False
                )
                await self.bangumi_service.edit_radio_title(
                    message.bot,
                    self.radio_channel,
                    message_type=field,
                    message_id=int(message_id),
                    body=body,
                    has_image=has_image,
                    bgm_id=bgm_id,
                )
                await message.answer(
                    f"已编辑合集频道标题 | bgm_id={bgm_id} type={mode} msg_id={message_id}"
                )
            else:
                await message.answer(
                    "格式错误。支持：file <bgm_id> <ep> / radio1 <bgm_id> / radio2 <bgm_id>"
                )
                return
        except ValueError:
            await message.answer("bgm_id / ep 必须是整数。")
            return
        except Exception as e:
            logger.exception(f"/edit_title 执行失败 | user={uid}")
            await message.answer(f"编辑失败：{e}")
            return

        await state.clear()

    # ── PikPak 管理 ──────────────────────────────────────────────────────────

    async def cmd_pikpak_status(self, message: types.Message):
        """查看 PikPak 当前登录状态（仅管理员）。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/pikpak_status | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        svc = self.pikpak_service
        if not svc:
            await message.answer(
                "PikPak：未配置（缺少 pikpak_username / pikpak_password）。"
            )
            return
        if not svc.is_available:
            await message.answer(
                "PikPak：当前未登录或登录失败，可尝试 /pikpak_relogin 或 /pikpak_set_token。"
            )
            return
        await message.answer("PikPak：已登录（token 有效）。")

    async def cmd_pikpak_relogin(self, message: types.Message):
        """强制重新登录 PikPak（仅管理员）。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/pikpak_relogin | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        svc = self.pikpak_service
        if not svc:
            await message.answer("PikPak：未配置。")
            return
        await message.answer("正在重新登录 PikPak...")
        ok = await svc.login()
        if ok:
            await message.answer("PikPak 重新登录成功。")
        else:
            await message.answer(
                "PikPak 重新登录失败，请检查账号密码或 encoded_token。"
            )

    async def cmd_pikpak_login(self, message: types.Message):
        """用账号密码登录 PikPak（仅管理员）。密码只在这条消息里，用完即删。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/pikpak_login | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        svc = self.pikpak_service
        if not svc:
            await message.answer("PikPak：服务未初始化。")
            return
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) < 3:
            await message.answer(
                "用法：/pikpak_login 账号 密码\n"
                "账号可以是邮箱或手机号；这条消息会被立刻删除。"
            )
            return
        username, password = parts[1], parts[2]
        try:
            await message.delete()
        except Exception:
            logger.debug("删除 /pikpak_login 消息失败（可能没有删除权限）")
        notice = await message.answer("正在登录 PikPak...")
        ok = await svc.login_with_password(username, password)
        if not ok:
            await notice.edit_text(
                "PikPak 登录失败。常见原因：账号密码错、账号被要求人机验证、或 IP 被风控。"
            )
            return
        quota = await svc.quota_text()
        await notice.edit_text(
            "PikPak 登录成功，token 已保存。" + (f"\n配额：{quota}" if quota else "")
        )

    async def cmd_pikpak_set_token(self, message: types.Message, state: FSMContext):
        """手动粘贴 PikPak encoded_token 或浏览器 Cookie（仅管理员）。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/pikpak_set_token | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        if not self.pikpak_service:
            await message.answer(
                "PikPak：服务未初始化，无法设置 token。"
            )
            return
        await message.answer(
            "请粘贴 PikPak encoded_token（或包含该字段的 Cookie 字符串），\n"
            "通常为很长的一串 Base64 文本。\n\n"
            "获取方式示例：\n"
            "1. 在浏览器中登录 https://mypikpak.com 或 PikPak Web。\n"
            "2. 打开开发者工具 → Application / 存储 / Cookies。\n"
            "3. 找到与 PikPak 账户相关的 token/encoded_token 项，复制其完整值。\n"
            "4. 粘贴到这里发送，或发送 /cancel 取消。"
        )
        await state.set_state(Bangumi.waiting_for_pikpak_token)

    async def receive_pikpak_token(self, message: types.Message, state: FSMContext):
        """FSM：接收 encoded_token 并写入 PikPakService。"""
        text = (message.text or "").strip()
        if not self._is_admin(message):
            await message.answer("权限不足。")
            await state.clear()
            return
        if text == "/cancel":
            await message.answer("已取消。")
            await state.clear()
            return
        if not text:
            await message.answer(
                "encoded_token 不能为空，请重新输入，或发送 /cancel 取消。"
            )
            return
        svc = self.pikpak_service
        if not svc:
            await message.answer("PikPak：未配置。")
            await state.clear()
            return
        await message.answer("正在验证 encoded_token ...")
        ok = await svc.set_encoded_token(text)
        if ok:
            await message.answer("PikPak encoded_token 已保存，将优先使用 token 登录。")
        else:
            await message.answer("encoded_token 无效或登录失败，请检查后重试。")
        await state.clear()

    async def cmd_pikpak_help(self, message: types.Message):
        """显示 PikPak 相关说明（仅管理员）。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/pikpak_help | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        lines = [
            "PikPak 使用说明：",
            "1. 在 config.local.json 中配置 pikpak_username / pikpak_password（可选）。",
            "2. 启动 Bot 后，会优先尝试用上次保存的 encoded_token 登录；失败时再用账密登录。",
            "3. 在 config.local.json 里把 pikpak_enabled 设为 true 后，qBT 拿不到文件时会自动用 PikPak 兜底。",
            "4. 下载完成后，Bot 会通过 PikPak 直链拉文件到本地再上传到 Telegram。",
            "5. /pikpak_status 查看当前 PikPak 状态。",
            "6. /pikpak_relogin 强制重新登录（重试 token/账密）。",
            "7. /pikpak_set_token 可从浏览器 Cookie/其它客户端中粘贴 encoded_token，避免在配置中保存明文密码。",
        ]
        await message.answer("\n".join(lines))

    # ── /backup 数据备份 ──────────────────────────────────────────────────────

    async def cmd_backup(self, message: types.Message):
        """将 bangumis.json 作为文件发送给管理员。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/backup | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/backup 权限不足 | user={uid}")
            return
        import os

        path = self.bangumi_service.bangumis_file
        if not os.path.exists(path):
            await message.answer("数据文件不存在。")
            logger.warning(f"/backup 数据文件不存在 | path={path}")
            return
        try:
            from aiogram.types import FSInputFile

            doc = FSInputFile(path, filename="bangumis_backup.json")
            await message.answer_document(doc, caption="bangumis.json 备份")
            logger.info(f"/backup 发送成功 | path={path} user={uid}")
        except Exception:
            logger.exception(f"/backup 发送失败 | path={path} user={uid}")
            await message.answer("备份失败，详情请查看日志。")

    # ── /logs 日志查询 ────────────────────────────────────────────────────────

    async def cmd_logs(self, message: types.Message):
        """发送最近日志，附级别过滤按钮。"""
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/logs | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            logger.warning(f"/logs 权限不足 | user={uid}")
            return
        await self._send_logs(message, level_filter="", reply=True)

    async def _send_logs(self, target, level_filter: str = "", reply: bool = False):
        from utils.logger import read_recent_logs

        lines = await asyncio.to_thread(read_recent_logs, 30, level_filter)
        if not lines:
            text = "暂无日志记录。"
        else:
            # Telegram 消息最大 4096 字符，转义后再截断超长内容
            content = html.escape("\n".join(lines), quote=False)
            if len(content) > 3800:
                content = "...（已截断）\n" + content[-3700:]
            label = f"【{html.escape(level_filter, quote=False)}】" if level_filter else "【全部】"
            text = f"📋 最近日志 {label}\n\n<pre>{content}</pre>"

        builder = InlineKeyboardBuilder()
        builder.button(text="全部", callback_data="logs_filter:")
        builder.button(text="INFO", callback_data="logs_filter:INFO")
        builder.button(text="WARNING", callback_data="logs_filter:WARNING")
        builder.button(text="ERROR", callback_data="logs_filter:ERROR")
        builder.button(text="DEBUG", callback_data="logs_filter:DEBUG")
        builder.adjust(5)
        markup = builder.as_markup()

        if reply and hasattr(target, "answer"):
            await target.answer(text, parse_mode="HTML", reply_markup=markup)
        elif hasattr(target, "edit_text"):
            try:
                await target.edit_text(text, parse_mode="HTML", reply_markup=markup)
            except Exception:
                pass

    # ── Callback handlers for status / manage / reset / logs ─────────────────

    async def cb_status_refresh(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        msg = _cb_message(cb)
        if msg:
            await self._send_qbt_status(msg, reply=False)
        await cb.answer("已刷新")

    async def cb_manage_toggle(self, cb: types.CallbackQuery):
        uid = cb.from_user.id if cb.from_user else "?"
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        bgm_id = (cb.data or "").split(":", 1)[1]
        info = self.bangumi_service.get_all_bangumis().get(bgm_id)
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            return
        current = info.get("active", info.get("enabled", True))
        new_state = not current
        self.bangumi_service.update_bangumi(bgm_id, "active", new_state)
        name = info.get("mainname", bgm_id)
        action = "暂停" if current else "恢复"
        logger.info(f"切换订阅状态 | bgm_id={bgm_id} name={name!r} {action} user={uid}")
        await cb.answer(f"已{action}《{name}》")
        msg = _cb_message(cb)
        if msg:
            await self._send_manage_keyboard(
                msg, self.bangumi_service.get_all_bangumis(), reply=False
            )

    async def cb_manage_close(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已关闭管理面板。")
        await cb.answer()

    async def cb_reset_bgm(self, cb: types.CallbackQuery):
        uid = cb.from_user.id if cb.from_user else "?"
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        if len(parts) == 2:
            bgm_id = parts[1]
        elif len(parts) >= 4:
            bgm_id = parts[3]
        else:
            await cb.answer("数据错误。", show_alert=True)
            return
        info = self.bangumi_service.get_all_bangumis().get(bgm_id)
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            return
        name = info.get("mainname", bgm_id)
        old_nowep = info.get("nowep", 0)
        self.bangumi_service.update_bangumi(bgm_id, "last_sent_hash", "")
        self.bangumi_service.update_bangumi(bgm_id, "sent_hashes", [])
        self.bangumi_service.update_bangumi(bgm_id, "nowep", 0)
        self.bangumi_service.update_bangumi(bgm_id, "ep_message_ids", {})
        self.bangumi_service.update_bangumi(bgm_id, "radio_msg1_id", 0)
        self.bangumi_service.update_bangumi(bgm_id, "radio_msg2_id", 0)
        logger.info(
            f"重置推送进度 | bgm_id={bgm_id} name={name!r} old_nowep={old_nowep} user={uid}"
        )
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"✅ 已重置《{name}》的推送进度。\n下次检查时将重新推送所有集数。"
            )
        await cb.answer()

    async def cb_reset_cancel(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()

    async def cb_logs_filter(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        level = (cb.data or "").split(":", 1)[1]  # 可能为空字符串
        msg = _cb_message(cb)
        if msg:
            await self._send_logs(msg, level_filter=level, reply=False)
        await cb.answer()

    def _find_local_subscription(self, bgm_id: int | str) -> dict | None:
        bangumis = self.bangumi_service.get_all_bangumis()
        return bangumis.get(str(bgm_id).strip())

    def _build_local_match_suffix(self, bgm_id: int | str) -> str:
        entry = self._find_local_subscription(bgm_id)
        if not entry:
            return ""
        active = bool(entry.get("active", True))
        nowep = entry.get("nowep", 0)
        ep = entry.get("ep", 0)
        status = "运行中" if active else "已暂停"
        return f" | 已订阅 [{status} {nowep}/{ep or '?'}]"

    def _build_local_match_detail(self, bgm_id: int | str) -> str:
        entry = self._find_local_subscription(bgm_id)
        if not entry:
            return ""
        local_name = entry.get("mainname") or str(bgm_id)
        local_status = "运行中" if entry.get("active", True) else "已暂停"
        local_progress = f"{entry.get('nowep', 0)}/{entry.get('ep', 0) or '?'}"
        return (
            f"\n\n本地订阅：已存在"
            f"\n名称：{local_name}"
            f"\n状态：{local_status}"
            f"\n进度：{local_progress}"
        )

    # ── /search2add 番剧搜索并订阅 ───────────────────────────────────────────

    async def _run_search2add(
        self, message: types.Message, state: FSMContext, keyword: str
    ):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"订阅搜索 | keyword={keyword!r} user={uid}")
        await state.clear()
        wait_msg = await message.answer(f"正在搜索「{keyword}」...")
        results = await self.bangumi_service.search_bangumi(keyword, limit=10)
        if not results:
            await wait_msg.edit_text(f"未找到「{keyword}」相关番剧，请尝试其他关键词。")
            return
        await self._send_search_results(wait_msg, results, keyword, page=0, edit=True)

    async def cmd_search2add(self, message: types.Message, state: FSMContext):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/search2add | user={uid}")
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        keyword = _extract_command_arg(message.text or "")
        if keyword:
            await self._run_search2add(message, state, keyword)
            return
        await message.answer("请输入番剧名称关键词：")
        await state.set_state(Bangumi.waiting_for_search_keyword)

    async def receive_search2add_keyword(
        self, message: types.Message, state: FSMContext
    ):
        keyword = (message.text or "").strip()
        if not keyword:
            await message.answer("关键词不能为空，请重新输入：")
            return
        await self._run_search2add(message, state, keyword)

    async def _send_search_results(
        self, target, results: list, keyword: str, page: int = 0, edit: bool = False
    ):
        PAGE_SIZE = 5
        total = len(results)
        start = page * PAGE_SIZE
        end = min(start + PAGE_SIZE, total)
        page_results = results[start:end]

        lines = [f"搜索「{keyword}」结果（{start + 1}-{end}/{total}）：\n"]
        builder = InlineKeyboardBuilder()
        for i, r in enumerate(page_results):
            idx = start + i
            name = r.get("name_cn") or r.get("name") or "未知"
            year = (r.get("air_date") or "")[:4]
            eps = r.get("eps") or r.get("total_episodes") or "?"
            lines.append(
                f"{idx + 1}. {name}（{year}，{eps}集）{self._build_local_match_suffix(r['id'])}"
            )
            builder.button(
                text=f"{idx + 1}. {name[:20]}", callback_data=f"search_pick:{r['id']}"
            )
        builder.adjust(1)
        if total > PAGE_SIZE:
            nav = []
            if page > 0:
                target_page = page - 1
                prefix = f"search_page:{target_page}:"
                # 避免 callback_data 超过 64 字节：对 keyword 按字节截断
                max_bytes = max(0, 64 - len(prefix.encode()))
                safe_kw = keyword.encode()[:max_bytes].decode(errors="ignore")
                nav.append(("◀ 上一页", f"{prefix}{safe_kw}"))
            if end < total:
                target_page = page + 1
                prefix = f"search_page:{target_page}:"
                max_bytes = max(0, 64 - len(prefix.encode()))
                safe_kw = keyword.encode()[:max_bytes].decode(errors="ignore")
                nav.append(("下一页 ▶", f"{prefix}{safe_kw}"))
            for text, data in nav:
                builder.button(text=text, callback_data=data)
        builder.button(text="取消", callback_data="search_cancel")
        builder.adjust(1)
        text = "\n".join(lines)
        if edit and hasattr(target, "edit_text"):
            await target.edit_text(text, reply_markup=builder.as_markup())
        else:
            await target.answer(text, reply_markup=builder.as_markup())

    async def cb_search_select(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        bgm_id = (cb.data or "").split(":", 1)[1]
        uid = cb.from_user.id if cb.from_user else "?"
        logger.info(f"订阅搜索选择番剧 | bgm_id={bgm_id} user={uid}")
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("正在获取番剧信息...")
        await cb.answer()
        bangumi_data = await self.bangumi_service.get_bangumi_info(int(bgm_id))
        if not bangumi_data:
            if msg:
                await msg.edit_text("获取番剧信息失败，请重试。")
            return
        name = (
            bangumi_data.get("name_cn") or bangumi_data.get("name") or f"番剧{bgm_id}"
        )
        episodes = bangumi_data.get("episodes") or 0
        raw_summary = bangumi_data.get("summary") or "无"
        summary = _format_summary(raw_summary)
        if msg:
            await msg.edit_text(
                f"已选择：{name}\n"
                f"集数：{episodes or '未知'}\n"
                f"简介：{summary[:200]}\n\n"
                "正在自动搜索 Mikan 页面..."
            )
        await state.update_data(
            bgm_id=int(bgm_id), mainname=name, ep=episodes, bgm_data=bangumi_data
        )
        await self._search_and_show_mikan(msg, name, bgm_id, state, edit=True)

    async def cb_search_page(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":", 2)
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        keyword = parts[2] if len(parts) > 2 else ""
        if not keyword:
            await cb.answer()
            return
        results = await self.bangumi_service.search_bangumi(keyword, limit=10)
        msg = _cb_message(cb)
        if msg and results:
            await self._send_search_results(msg, results, keyword, page=page, edit=True)
        await cb.answer()

    async def cb_search_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消搜索。")
        await cb.answer()

    # ── /list 重做 ────────────────────────────────────────────────────────────

    async def cmd_list(self, message: types.Message):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/list | user={uid}")
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return
        arg = _extract_command_arg(message.text or "")
        filtered, filter_label = _filter_bangumis(bangumis, arg)
        if not filtered:
            await message.answer(f"未找到符合「{filter_label}」的订阅。")
            return
        await self._send_list_page(
            message, filtered, page=0, reply=True, filter_label=filter_label
        )

    async def _send_list_page(
        self,
        target,
        bangumis: dict,
        page: int = 0,
        reply: bool = False,
        filter_label: str = "",
    ):
        PAGE_SIZE = 8
        items = list(bangumis.items())
        total = len(items)
        total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(0, min(page, total_pages - 1))
        start = page * PAGE_SIZE
        end = min(start + PAGE_SIZE, total)
        page_items = items[start:end]

        builder = InlineKeyboardBuilder()
        for bgm_id, info in page_items:
            name = info.get("mainname") or bgm_id
            active = info.get("active", True)
            nowep = info.get("nowep", 0)
            ep = info.get("ep", 0)
            status = "▶" if active else "⏸"
            ep_str = f"{nowep}/{ep}" if ep else str(nowep)
            builder.button(
                text=f"{status} {name[:18]} [{ep_str}]",
                callback_data=f"list_detail:{bgm_id}:{page}",
            )
        nav = []
        if page > 0:
            nav.append(("◀", f"list_page:{page - 1}"))
        nav.append((f"{page + 1}/{total_pages}", "noop"))
        if end < total:
            nav.append(("▶", f"list_page:{page + 1}"))
        for text, data in nav:
            builder.button(text=text, callback_data=data)
        builder.button(text="关闭", callback_data="list_close")
        builder.adjust(*([1] * len(page_items)), len(nav), 1)
        prefix = f"📋 番剧订阅列表[{filter_label}]" if filter_label else "📋 番剧订阅列表"
        text = f"{prefix}（{total} 部，第 {page + 1}/{total_pages} 页）"
        markup = builder.as_markup()
        if reply and hasattr(target, "answer"):
            await target.answer(text, reply_markup=markup)
        elif hasattr(target, "edit_text"):
            try:
                await target.edit_text(text, reply_markup=markup)
            except Exception:
                pass

    async def cb_list_page(self, cb: types.CallbackQuery):
        page_raw = (cb.data or "list_page:0").split(":", 1)[1]
        page = int(page_raw) if page_raw.isdigit() else 0
        bangumis = self.bangumi_service.get_all_bangumis()
        msg = _cb_message(cb)
        if msg:
            await self._send_list_page(msg, bangumis, page=page)
        await cb.answer()

    async def cb_list_close(self, cb: types.CallbackQuery):
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已关闭列表。", reply_markup=None)
        await cb.answer()

    async def _render_list_detail(
        self, msg, bgm_id: str, back_page: int, is_admin: bool = True
    ) -> bool:
        info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
        if not info:
            return False
        name = info.get("mainname") or bgm_id
        active = info.get("active", True)
        nowep = info.get("nowep", 0)
        ep = info.get("ep", 0)
        sub = info.get("sub") or "未设置"
        sublang = ", ".join(info.get("sublang") or []) or "未设置"
        fmt = ", ".join(info.get("format") or []) or "未设置"
        prefer_res = info.get("prefer_res") or "未设置"
        pikpak = "启用" if self.bangumi_service.pikpak_enabled else "禁用"
        mikan_id = info.get("mikanid") or "未设置"
        aliases = info.get("aliases") or []
        alias_line = f"别名：{len(aliases)} 个\n" if aliases else ""
        text = (
            f"📺 {name}\n"
            f"状态：{'▶ 运行中' if active else '⏸ 已暂停'}\n"
            f"进度：{nowep}/{ep or '?'}\n"
            f"Mikan ID：{mikan_id}\n"
            f"字幕组：{sub}\n"
            f"语言：{sublang}\n"
            f"格式：{fmt}\n"
            f"分辨率偏好：{prefer_res}\n"
            f"{alias_line}"
            f"PikPak：{pikpak}\n"
            f"Bangumi：https://bgm.tv/subject/{bgm_id}"
        )
        builder = InlineKeyboardBuilder()
        if is_admin:
            builder.button(
                text="⏸ 暂停" if active else "▶ 恢复",
                callback_data=f"list_act:toggle:{bgm_id}:{back_page}",
            )
            builder.button(
                text="⚡ 立即检查", callback_data=f"list_act:check:{bgm_id}:{back_page}"
            )
            builder.button(text="✏️ 编辑字段", callback_data=f"edit_bgm:{bgm_id}")
            builder.button(text="🔧 字幕组", callback_data=f"setsub_bgm:{bgm_id}")
            builder.button(text="🎬 强制下载", callback_data=f"fdl_bgm:{bgm_id}")
            builder.button(
                text="🔄 重置进度",
                callback_data=f"list_act:reset_ask:{bgm_id}:{back_page}",
            )
            builder.button(
                text="🗑 删除订阅",
                callback_data=f"list_act:remove_ask:{bgm_id}:{back_page}",
            )
            builder.button(text="◀ 返回列表", callback_data=f"list_page:{back_page}")
            builder.adjust(2, 3, 2, 1)
        else:
            builder.button(text="◀ 返回列表", callback_data=f"list_page:{back_page}")
            builder.adjust(1)
        if msg:
            await msg.edit_text(
                text, reply_markup=builder.as_markup(), disable_web_page_preview=True
            )
        return True

    async def cb_list_detail(self, cb: types.CallbackQuery):
        parts = (cb.data or "").split(":")
        bgm_id = parts[1] if len(parts) > 1 else ""
        back_page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        if not bgm_id:
            await cb.answer()
            return
        msg = _cb_message(cb)
        ok = await self._render_list_detail(
            msg, bgm_id, back_page, is_admin=self._is_admin_cb(cb)
        )
        if not ok:
            await cb.answer("番剧不存在", show_alert=True)
            return
        await cb.answer()

    async def cb_list_action(self, cb: types.CallbackQuery):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        parts = (cb.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        bgm_id = parts[2] if len(parts) > 2 else ""
        back_page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        uid = cb.from_user.id if cb.from_user else "?"
        info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
        if not info:
            await cb.answer("番剧不存在", show_alert=True)
            return
        name = info.get("mainname", bgm_id)
        msg = _cb_message(cb)

        if action == "toggle":
            current = info.get("active", True)
            self.bangumi_service.update_bangumi(bgm_id, "active", not current)
            logger.info(
                f"列表切换状态 | bgm_id={bgm_id} name={name!r} active={not current} user={uid}"
            )
            await cb.answer(f"{'已暂停' if current else '已恢复'}《{name}》")
            await self._render_list_detail(msg, bgm_id, back_page, is_admin=True)

        elif action == "check":
            if not self.radio_channel or not self.file_channel:
                await cb.answer("频道未配置，无法检查更新。", show_alert=True)
                return
            if self.bangumi_service.is_checking():
                await cb.answer("当前已有检查任务正在执行，请稍后再试。", show_alert=True)
                return
            await cb.answer(f"开始检查《{name}》更新...")
            logger.info(f"列表触发单番检查 | bgm_id={bgm_id} name={name!r} user={uid}")
            try:
                await self.bangumi_service._check_single_bangumi_by_id(
                    bgm_id,
                    self.qbittorrent_service,
                    self.pikpak_service,
                    cb.bot,
                    self.radio_channel,
                    self.file_channel,
                )
            except Exception as e:
                logger.exception(f"列表单番检查异常 | bgm_id={bgm_id} err={e}")
            await self._render_list_detail(msg, bgm_id, back_page, is_admin=True)

        elif action == "reset_ask":
            builder = InlineKeyboardBuilder()
            builder.button(
                text="✅ 确认重置",
                callback_data=f"list_act:reset:{bgm_id}:{back_page}",
            )
            builder.button(
                text="◀ 取消", callback_data=f"list_detail:{bgm_id}:{back_page}"
            )
            builder.adjust(2)
            if msg:
                await msg.edit_text(
                    f"⚠️ 确认重置《{name}》的推送进度？\n（将清空已记录的集数、hash 和频道消息绑定）",
                    reply_markup=builder.as_markup(),
                )
            await cb.answer()

        elif action == "reset":
            self.bangumi_service.update_bangumi(bgm_id, "last_sent_hash", "")
            self.bangumi_service.update_bangumi(bgm_id, "sent_hashes", [])
            self.bangumi_service.update_bangumi(bgm_id, "nowep", 0)
            self.bangumi_service.update_bangumi(bgm_id, "ep_message_ids", {})
            self.bangumi_service.update_bangumi(bgm_id, "radio_msg1_id", 0)
            self.bangumi_service.update_bangumi(bgm_id, "radio_msg2_id", 0)
            logger.info(f"列表重置进度 | bgm_id={bgm_id} name={name!r} user={uid}")
            await cb.answer(f"已重置《{name}》进度")
            await self._render_list_detail(msg, bgm_id, back_page, is_admin=True)

        elif action == "remove_ask":
            builder = InlineKeyboardBuilder()
            builder.button(
                text="🗑 确认删除",
                callback_data=f"list_act:remove:{bgm_id}:{back_page}",
            )
            builder.button(
                text="◀ 取消", callback_data=f"list_detail:{bgm_id}:{back_page}"
            )
            builder.adjust(2)
            if msg:
                await msg.edit_text(
                    f"⚠️ 确认删除订阅《{name}》？\n将同时尝试清理文件频道和合集频道中的相关历史消息。",
                    reply_markup=builder.as_markup(),
                )
            await cb.answer()

        elif action == "remove":
            await self._delete_bangumi_channel_messages(cb.bot, bgm_id, info)
            removed = self.bangumi_service.remove_bangumi(bgm_id)
            logger.info(f"列表删除番剧 | bgm_id={bgm_id} name={removed!r} user={uid}")
            await cb.answer(f"已删除《{removed}》")
            bangumis = self.bangumi_service.get_all_bangumis()
            if msg:
                if bangumis:
                    await self._send_list_page(msg, bangumis, page=back_page)
                else:
                    await msg.edit_text("订阅列表已清空。", reply_markup=None)

    # ── /search /s /searchbangumi 只读番剧检索 ────────────────────────────────

    async def _run_bsearch(
        self, message: types.Message, state: FSMContext, keyword: str
    ):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"番剧匹配搜索 | keyword={keyword!r} user={uid}")
        await state.clear()
        wait_msg = await message.answer(f"正在搜索「{keyword}」...")
        results = await self.bangumi_service.search_bangumi(keyword, limit=10)
        if not results:
            await wait_msg.edit_text(f"未找到「{keyword}」相关番剧，请尝试其他关键词。")
            return
        await self._send_bsearch_results(wait_msg, results, keyword, page=0, edit=True)

    async def cmd_search(self, message: types.Message, state: FSMContext):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/search | user={uid}")
        keyword = _extract_command_arg(message.text or "")
        if keyword:
            await self._run_bsearch(message, state, keyword)
            return
        await message.answer("请输入番剧名称关键词进行搜索：")
        await state.set_state(Bangumi.waiting_for_bangumisearch_keyword)

    async def cmd_s(self, message: types.Message, state: FSMContext):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/s | user={uid}")
        keyword = _extract_command_arg(message.text or "")
        if keyword:
            await self._run_bsearch(message, state, keyword)
            return
        await message.answer("请输入番剧名称关键词进行搜索：")
        await state.set_state(Bangumi.waiting_for_bangumisearch_keyword)

    async def cmd_searchbangumi(self, message: types.Message, state: FSMContext):
        uid = message.from_user.id if message.from_user else "?"
        logger.info(f"/searchbangumi | user={uid}")
        keyword = _extract_command_arg(message.text or "")
        if keyword:
            await self._run_bsearch(message, state, keyword)
            return
        await message.answer("请输入番剧名称关键词进行搜索：")
        await state.set_state(Bangumi.waiting_for_bangumisearch_keyword)

    async def receive_bangumisearch_keyword(
        self, message: types.Message, state: FSMContext
    ):
        keyword = (message.text or "").strip()
        if not keyword:
            await message.answer("关键词不能为空，请重新输入：")
            return
        await self._run_bsearch(message, state, keyword)

    async def _send_bsearch_results(
        self, target, results: list, keyword: str, page: int = 0, edit: bool = False
    ):
        """只读搜索结果列表，并显示本地订阅匹配。"""
        PAGE_SIZE = 5
        total = len(results)
        start = page * PAGE_SIZE
        end = min(start + PAGE_SIZE, total)
        page_results = results[start:end]

        lines = [f"搜索「{keyword}」结果（{start + 1}-{end}/{total}）：\n"]
        builder = InlineKeyboardBuilder()
        for i, r in enumerate(page_results):
            idx = start + i
            name = r.get("name_cn") or r.get("name") or "未知"
            year = (r.get("air_date") or "")[:4]
            eps = r.get("eps") or "?"
            lines.append(
                f"{idx + 1}. {name}（{year}，{eps}集）{self._build_local_match_suffix(r['id'])}"
            )
            builder.button(
                text=f"{idx + 1}. {name[:20]}", callback_data=f"bsearch_pick:{r['id']}"
            )
        builder.adjust(1)
        if total > PAGE_SIZE:
            nav = []
            if page > 0:
                target_page = page - 1
                prefix = f"bsearch_page:{target_page}:"
                max_bytes = max(0, 64 - len(prefix.encode()))
                safe_kw = keyword.encode()[:max_bytes].decode(errors="ignore")
                nav.append(("◀ 上一页", f"{prefix}{safe_kw}"))
            if end < total:
                target_page = page + 1
                prefix = f"bsearch_page:{target_page}:"
                max_bytes = max(0, 64 - len(prefix.encode()))
                safe_kw = keyword.encode()[:max_bytes].decode(errors="ignore")
                nav.append(("下一页 ▶", f"{prefix}{safe_kw}"))
            for btn_text, data in nav:
                builder.button(text=btn_text, callback_data=data)
        builder.button(text="关闭", callback_data="bsearch_cancel")
        builder.adjust(1)
        text = "\n".join(lines)
        is_media = bool(getattr(target, "photo", None)) or (
            hasattr(target, "text") and not getattr(target, "text", None)
        )
        if edit and hasattr(target, "edit_text") and not is_media:
            await target.edit_text(text, reply_markup=builder.as_markup())
        else:
            await target.answer(text, reply_markup=builder.as_markup())
            if edit and is_media and hasattr(target, "delete"):
                try:
                    await target.delete()
                except Exception:
                    pass

    async def cb_bsearch_pick(self, cb: types.CallbackQuery):
        """显示番剧详情（只读，不订阅）。"""
        bgm_id_str = (cb.data or "").split(":", 1)[1]
        uid = cb.from_user.id if cb.from_user else "?"
        logger.info(f"只读搜索详情 | bgm_id={bgm_id_str} user={uid}")
        msg = _cb_message(cb)
        try:
            if msg:
                await msg.edit_text("正在获取番剧详情...")
            await cb.answer()
            logger.info(f"[detail] 已回执 callback | bgm_id={bgm_id_str}")
        except Exception:
            logger.exception(f"[detail] 预处理失败 | bgm_id={bgm_id_str}")
        try:
            bgm_id = int(bgm_id_str)
        except Exception:
            if msg:
                await msg.edit_text("无效的番剧 ID。")
            return
        _t0 = time.monotonic()
        logger.info(f"[detail] 拉取 Bangumi 信息 | bgm_id={bgm_id}")
        data = await self.bangumi_service.get_bangumi_info(bgm_id)
        logger.info(
            f"[detail] 信息返回 | bgm_id={bgm_id} elapsed={time.monotonic() - _t0:.2f}s ok={bool(data)}"
        )
        if not data:
            if msg:
                await msg.edit_text("获取番剧信息失败，请重试。")
            return
        try:
            name = data.get("name_cn") or data.get("name") or f"番剧{bgm_id}"
            name_jp = data.get("name") or ""
            episodes = data.get("episodes") or 0
            air_date = data.get("air_date") or "未知"
            weekday = data.get("weekday_cn") or ""
            summary = _format_summary(data.get("summary") or "")
            rating_line = self.bangumi_service._calc_rating_line(data.get("rating"))
            image_url = data.get("image_url") or ""

            safe_name = html.escape(str(name), quote=False)
            safe_name_jp = html.escape(str(name_jp), quote=False)
            safe_air_date = html.escape(str(air_date), quote=False)
            safe_weekday = html.escape(str(weekday), quote=False)
            safe_rating = html.escape(str(rating_line), quote=False)
            safe_summary = html.escape(str(summary[:300]), quote=False)
            safe_local = html.escape(str(self._build_local_match_detail(bgm_id)), quote=False)
            text = (
                f"<b>{safe_name}</b>"
                + (f"\n{safe_name_jp}" if name_jp and name_jp != name else "")
                + f"\n放送：{safe_air_date}"
                + (f"（{safe_weekday}）" if weekday else "")
                + f"\n集数：{episodes or '未知'}"
                + (f"\n{safe_rating}" if rating_line else "")
                + (f"\n\n简介：{safe_summary}" if summary else "")
                + safe_local
                + f"\n\nBangumi：https://bgm.tv/subject/{bgm_id}"
            )
        except Exception:
            logger.exception(f"[detail] 构建详情文本失败 | bgm_id={bgm_id}")
            if msg:
                await msg.edit_text("获取番剧详情失败，请重试。", reply_markup=None)
            return

        builder = InlineKeyboardBuilder()
        builder.button(text="◀ 返回结果", callback_data=f"bsearch_back:0:{bgm_id}")
        builder.button(text="关闭", callback_data="bsearch_cancel")
        builder.adjust(2)
        try:
            if image_url and msg:
                _t1 = time.monotonic()
                logger.info(f"[detail] 发送封面图 | bgm_id={bgm_id} url={image_url}")
                await asyncio.wait_for(
                    msg.answer_photo(
                        photo=image_url,
                        caption=text,
                        parse_mode="HTML",
                        reply_markup=builder.as_markup(),
                    ),
                    timeout=45,
                )
                logger.info(
                    f"[detail] 封面图已发 | bgm_id={bgm_id} elapsed={time.monotonic() - _t1:.2f}s"
                )
                await msg.delete()
            elif msg:
                await msg.edit_text(
                    text,
                    parse_mode="HTML",
                    reply_markup=builder.as_markup(),
                    disable_web_page_preview=True,
                )
        except Exception:
            logger.exception(f"显示番剧详情失败 | bgm_id={bgm_id}")

    async def cb_bsearch_page(self, cb: types.CallbackQuery):
        parts = (cb.data or "").split(":", 2)
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        keyword = parts[2] if len(parts) > 2 else ""
        if not keyword:
            await cb.answer()
            return
        uid = cb.from_user.id if cb.from_user else "?"
        logger.info(f"只读搜索翻页 | keyword={keyword!r} page={page} user={uid}")
        results = await self.bangumi_service.search_bangumi(keyword, limit=10)
        msg = _cb_message(cb)
        await cb.answer()
        if msg:
            await self._send_bsearch_results(
                msg, results, keyword, page=page, edit=True
            )

    async def cb_bsearch_cancel(self, cb: types.CallbackQuery):
        await cb.answer()
        msg = _cb_message(cb)
        if msg:
            try:
                await msg.delete()
            except Exception:
                try:
                    if msg.photo or not msg.text:
                        await msg.edit_caption(caption="已关闭。", reply_markup=None)
                    else:
                        await msg.edit_text("已关闭。", reply_markup=None)
                except Exception:
                    pass

    async def cb_bsearch_back(self, cb: types.CallbackQuery):
        """从详情返回到当前条目所在的搜索结果页。"""
        await cb.answer()
        parts = (cb.data or "").split(":", 2)
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        bgm_id = parts[2] if len(parts) > 2 else ""
        msg = _cb_message(cb)
        if not msg or not bgm_id:
            return
        try:
            bgm_data = await self.bangumi_service.get_bangumi_info(int(bgm_id))
        except Exception:
            bgm_data = {}
        async def _fallback_reprompt():
            tip = "请使用 /search、/s 或 /searchbangumi 重新搜索。"
            if msg.photo or not msg.text:
                await msg.answer(tip)
                try:
                    await msg.delete()
                except Exception:
                    pass
            else:
                await msg.edit_text(tip, reply_markup=None)

        keyword = (bgm_data.get("name_cn") or bgm_data.get("name") or "").strip()
        if not keyword:
            await _fallback_reprompt()
            return
        results = await self.bangumi_service.search_bangumi(keyword, limit=10)
        if not results:
            await _fallback_reprompt()
            return
        target_page = 0
        for idx, item in enumerate(results):
            if str(item.get("id") or "") == str(bgm_id):
                target_page = idx // 5
                break
        await self._send_bsearch_results(
            msg, results, keyword, page=max(page, target_page), edit=True
        )
