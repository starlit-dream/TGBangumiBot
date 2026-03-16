import asyncio
import re
from aiogram import types, F
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

try:
    import pangu as _pangu_mod
    _PANGU_AVAILABLE = True
except ImportError:
    _pangu_mod = None  # type: ignore
    _PANGU_AVAILABLE = False

from aiogram.types import Message as TgMessage
from models.bangumi import Bangumi, EDITABLE_FIELDS
from services.bangumi_service import BangumiService


def _cb_message(cb: types.CallbackQuery) -> types.Message | None:
    """安全获取 callback 关联的可编辑消息，InaccessibleMessage 返回 None。"""
    if isinstance(cb.message, TgMessage):
        return cb.message
    return None


def _format_summary(text: str) -> str:
    """对简介应用 pangu 间距，并去除空行。"""
    if not text:
        return text
    if _PANGU_AVAILABLE and _pangu_mod is not None:
        text = _pangu_mod.spacing_text(text)
    lines = [line for line in text.splitlines() if line.strip()]
    return "\n".join(lines)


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


class Handlers:
    def __init__(self, dp, bangumi_service: BangumiService, admin_id: int = 0,
                 qbittorrent_service=None, radio_channel=None, file_channel=None):
        self.dp = dp
        self.bangumi_service = bangumi_service
        self.admin_id = admin_id
        self.qbittorrent_service = qbittorrent_service
        self.radio_channel = radio_channel
        self.file_channel = file_channel

        # 注册 callback_query 处理器
        dp.callback_query.register(self.cb_edit_select_bangumi, F.data.startswith("edit_bgm:"))
        dp.callback_query.register(self.cb_edit_set_bool,       F.data.startswith("edit_bool:"))
        dp.callback_query.register(self.cb_edit_select_field,   F.data.startswith("edit_field:"))
        dp.callback_query.register(self.cb_edit_cancel,         F.data == "edit_cancel")
        # 强制下载
        dp.callback_query.register(self.cb_force_dl_select_bgm,  F.data.startswith("fdl_bgm:"))
        dp.callback_query.register(self.cb_force_dl_cancel,      F.data == "fdl_cancel")
        dp.callback_query.register(self.cb_force_dl_with_sub,    F.data.startswith("fdl_sub:"))
        dp.callback_query.register(self.cb_force_dl_no_sub,      F.data.startswith("fdl_nosub:"))
        # 字幕组爬取
        dp.callback_query.register(self.cb_setsub_select_bgm,    F.data.startswith("setsub_bgm:"))
        dp.callback_query.register(self.cb_setsub_pick,          F.data.startswith("setsub_pick:"))
        dp.callback_query.register(self.cb_setsub_manual,        F.data.startswith("setsub_manual:"))
        dp.callback_query.register(self.cb_setsub_cancel,        F.data == "setsub_cancel")

    def _is_admin(self, message: types.Message) -> bool:
        if not self.admin_id:
            return True
        return bool(message.from_user and message.from_user.id == self.admin_id)

    def _is_admin_cb(self, cb: types.CallbackQuery) -> bool:
        if not self.admin_id:
            return True
        return bool(cb.from_user and cb.from_user.id == self.admin_id)

    # ── /start ────────────────────────────────────────────────────────────────

    async def cmd_start(self, message: types.Message):
        await message.answer(
            "Bangumi 自动追番 Bot 已启动。\n\n"
            "可用命令：\n"
            "/add - 添加订阅\n"
            "/list - 查看订阅\n"
            "/edit - 修改订阅信息\n"
            "/remove - 删除订阅\n"
            "/check - 立即检查更新\n"
            "/force_dl - 强制下载指定集数\n"
            "/set_sub - 设置/更换字幕组\n\n"
            "提示：/add 需要 Bangumi ID 和 Mikan ID。"
        )

    # ── /add ──────────────────────────────────────────────────────────────────

    async def cmd_add(self, message: types.Message, state: FSMContext):
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        await message.answer("请输入 Bangumi 条目 ID（数字），例如：524707")
        await state.set_state(Bangumi.waiting_for_bangumi_id)

    async def receive_bangumi_id(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        if not text.isdigit() or int(text) <= 0:
            await message.answer("错误：请输入有效的正整数 Bangumi ID。")
            return

        bgm_id = int(text)
        bangumi_data = await self.bangumi_service.get_bangumi_info(bgm_id)
        if not bangumi_data:
            await message.answer(f"未找到 ID 为 {bgm_id} 的番剧信息，请检查 ID 是否正确。")
            return

        name = bangumi_data.get("name_cn") or bangumi_data.get("name") or f"番剧{bgm_id}"
        episodes = bangumi_data.get("episodes") or 0
        raw_summary = bangumi_data.get("summary") or "无"
        summary = _format_summary(raw_summary)

        await state.update_data(bgm_id=bgm_id, mainname=name, ep=episodes)
        await message.answer(
            f"已找到：{name}\n"
            f"集数：{episodes or '未知'}\n"
            f"简介：{summary[:300]}\n\n"
            "请输入该番剧在 Mikanani.me 的页面 ID（数字），例如：12345"
        )
        await state.set_state(Bangumi.waiting_for_mikan_id)

    async def receive_mikan_id(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        if not text.isdigit() or int(text) <= 0:
            await message.answer("错误：请输入有效的正整数 Mikan ID。")
            return

        mikan_id = int(text)
        data = await state.get_data()
        bgm_id = data.get("bgm_id")
        if not bgm_id:
            await message.answer("状态丢失：请重新使用 /add 开始。")
            await state.clear()
            return

        self.bangumi_service.add_bangumi(
            bgm_id=bgm_id,
            mikan_id=mikan_id,
            mainname=data.get("mainname"),
            ep=data.get("ep"),
        )
        await message.answer(
            f"订阅成功。\n"
            f"Bangumi ID: {bgm_id}\n"
            f"Mikan ID: {mikan_id}\n"
            "正在检查最新更新..."
        )
        await state.clear()

        if self.radio_channel and self.file_channel:
            asyncio.create_task(
                self.bangumi_service._check_single_bangumi_by_id(
                    str(bgm_id), self.qbittorrent_service,
                    message.bot, self.radio_channel, self.file_channel
                )
            )

    # ── /list ─────────────────────────────────────────────────────────────────

    async def cmd_list(self, message: types.Message):
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return

        lines = ["当前订阅的番剧：", ""]
        for bgm_id, info in bangumis.items():
            if not info.get("active", info.get("enabled", True)):
                continue
            name = info.get("mainname") or info.get("name") or "未知"
            mikan_id = info.get("mikanid", info.get("mikan_id", ""))
            nowep = info.get("nowep", 0)
            ep = info.get("ep", 0)
            last_hash = "已更新" if info.get("last_sent_hash") else "未更新"
            lines.append(f"《{name}》 (BGID: {bgm_id})")
            lines.append(f"进度：{nowep}/{ep or '?'} | 状态: {last_hash}")
            if mikan_id:
                lines.append(f"Mikan: https://mikanani.me/Home/Bangumi/{mikan_id}")
            lines.append("")

        await message.answer("\n".join(lines), disable_web_page_preview=True)

    # ── /edit ─────────────────────────────────────────────────────────────────

    async def cmd_edit(self, message: types.Message, state: FSMContext):
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return

        builder = InlineKeyboardBuilder()
        for bgm_id, info in bangumis.items():
            name = info.get("mainname") or bgm_id
            builder.button(text=f"《{name}》", callback_data=f"edit_bgm:{bgm_id}")
        builder.button(text="取消", callback_data="edit_cancel")
        builder.adjust(1)
        await message.answer("请选择要修改的番剧：", reply_markup=builder.as_markup())

    async def cb_edit_select_bangumi(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        if not cb.data:
            await cb.answer()
            return

        bgm_id = cb.data.split(":", 1)[1]
        bangumis = self.bangumi_service.get_all_bangumis()
        info = bangumis.get(bgm_id)
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            return

        await state.update_data(edit_bgm_id=bgm_id)

        builder = InlineKeyboardBuilder()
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
                text=f"{desc}：{cur_str}",
                callback_data=f"edit_field:{bgm_id}:{field}"
            )
        builder.button(text="取消", callback_data="edit_cancel")
        builder.adjust(1)

        name = info.get("mainname", bgm_id)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"《{name}》\n请选择要修改的字段：",
                reply_markup=builder.as_markup()
            )
        await cb.answer()

    async def cb_edit_select_field(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        if not cb.data:
            await cb.answer()
            return

        _, bgm_id, field = cb.data.split(":", 2)
        if field not in EDITABLE_FIELDS:
            await cb.answer("无效字段。", show_alert=True)
            return

        await state.update_data(edit_bgm_id=bgm_id, edit_field=field)

        desc, ftype, example = EDITABLE_FIELDS[field]
        type_hint = {
            "int":  "整数",
            "bool": "true / false",
            "list": "逗号分隔的列表，留空表示清空",
            "str":  "字符串",
        }.get(ftype, ftype)
        msg = _cb_message(cb)

        if ftype == "bool":
            builder = InlineKeyboardBuilder()
            builder.button(text="启用 (true)",  callback_data=f"edit_bool:{bgm_id}:{field}:true")
            builder.button(text="禁用 (false)", callback_data=f"edit_bool:{bgm_id}:{field}:false")
            builder.button(text="取消", callback_data="edit_cancel")
            builder.adjust(2, 1)
            if msg:
                await msg.edit_text(f"修改 {desc}：", reply_markup=builder.as_markup())
            await cb.answer()
            return

        hint = f"\n示例：{example}" if example else ""
        name = self.bangumi_service.get_all_bangumis().get(bgm_id, {}).get("mainname", bgm_id)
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
        _, bgm_id, field, val_str = cb.data.split(":", 3)
        bool_val = val_str == "true"
        desc = EDITABLE_FIELDS.get(field, (field, "", ""))[0]
        ok = self.bangumi_service.update_bangumi(bgm_id, field, bool_val)
        name = self.bangumi_service.get_all_bangumis().get(bgm_id, {}).get("mainname", bgm_id)
        msg = _cb_message(cb)
        if msg:
            if ok:
                await msg.edit_text(f"已更新《{name}》\n{desc} = {'启用' if bool_val else '禁用'}")
            else:
                await msg.edit_text("更新失败。")
        await state.clear()
        await cb.answer()

    async def cb_edit_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()

    async def receive_edit_value(self, message: types.Message, state: FSMContext):
        raw = (message.text or "").strip()
        if raw == "/cancel":
            await message.answer("已取消修改。")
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
            return

        ok = self.bangumi_service.update_bangumi(bgm_id, field, value)
        if ok:
            bangumis = self.bangumi_service.get_all_bangumis()
            name = bangumis.get(bgm_id, {}).get("mainname", bgm_id)
            desc = EDITABLE_FIELDS.get(field, (field, "", ""))[0]
            display = ", ".join(str(v) for v in value) if isinstance(value, list) else str(value)
            await message.answer(f"已更新《{name}》\n{desc} = {display}")
        else:
            await message.answer("更新失败，请重试。")
        await state.clear()

    # ── /remove ───────────────────────────────────────────────────────────────

    async def cmd_remove(self, message: types.Message, state: FSMContext):
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("无订阅可删除。")
            return

        ids = ", ".join(bangumis.keys())
        await message.answer(f"请输入要删除的 Bangumi ID（数字）：\n可用 ID：{ids}")
        await state.set_state(Bangumi.waiting_for_remove_bangumi_id)

    async def handle_remove_id(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        if not text.isdigit() or int(text) <= 0:
            await message.answer("错误：请输入有效的正整数 Bangumi ID。")
            return

        bgm_id = str(int(text))
        name = self.bangumi_service.remove_bangumi(bgm_id)
        if not name:
            await message.answer(f"未找到订阅 BGID: {bgm_id}")
        else:
            await message.answer(f"已删除订阅：《{name}》")
        await state.clear()

    # ── /check ────────────────────────────────────────────────────────────────

    async def cmd_check(self, message: types.Message):
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        if not self.radio_channel or not self.file_channel:
            await message.answer("频道未配置，无法检查更新。")
            return
        await message.answer("开始检查所有番剧更新...")
        try:
            await self.bangumi_service.check_all_updates(
                self.qbittorrent_service, message.bot,
                self.radio_channel, self.file_channel
            )
            await message.answer("检查完成。")
        except Exception as e:
            await message.answer(f"检查出错：{e}")

    # ── /force_dl 强制下载指定集 ───────────────────────────────────────────────

    async def cmd_force_dl(self, message: types.Message, state: FSMContext):
        """选择番剧 → 输入集数 → 可选择字幕组 → 下载。"""
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return

        builder = InlineKeyboardBuilder()
        for bgm_id, info in bangumis.items():
            name = info.get("mainname") or bgm_id
            builder.button(text=f"《{name}》", callback_data=f"fdl_bgm:{bgm_id}")
        builder.button(text="取消", callback_data="fdl_cancel")
        builder.adjust(1)
        await message.answer("请选择要强制下载的番剧：", reply_markup=builder.as_markup())

    async def cb_force_dl_select_bgm(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        bgm_id = (cb.data or "").split(":", 1)[1]
        info = self.bangumi_service.get_all_bangumis().get(bgm_id)
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            return
        await state.update_data(fdl_bgm_id=bgm_id)
        await state.set_state(Bangumi.waiting_for_force_dl_ep)
        name = info.get("mainname", bgm_id)
        ep = info.get("ep", 0)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"《{name}》共 {ep or '?'} 集\n\n请输入要下载的集数（数字）：",
                reply_markup=None
            )
        await cb.answer()

    async def receive_force_dl_ep(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        if text == "/cancel":
            await message.answer("已取消。")
            await state.clear()
            return
        if not text.isdigit() or int(text) <= 0:
            await message.answer("请输入有效的正整数集数：")
            return

        ep = int(text)
        data = await state.get_data()
        bgm_id = data.get("fdl_bgm_id")
        if not bgm_id:
            await message.answer("状态丢失，请重新使用 /force_dl。")
            await state.clear()
            return

        await state.update_data(fdl_ep=ep)
        await state.clear()  # 暂时清空 FSM，后续通过 callback 继续

        # 爬取字幕组列表
        info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
        mikan_id = info.get("mikanid") or info.get("mikan_id")
        name = info.get("mainname", bgm_id)

        wait_msg = await message.answer("正在爬取字幕组列表，请稍候...")
        subgroups = await self.bangumi_service.fetch_mikan_subgroups(mikan_id)

        builder = InlineKeyboardBuilder()
        if subgroups:
            for sg in subgroups:
                builder.button(
                    text=sg["name"],
                    callback_data=f"fdl_sub:{bgm_id}:{ep}:{sg['subgroup_id']}"
                )
        builder.button(text="不限字幕组（全部）", callback_data=f"fdl_nosub:{bgm_id}:{ep}")
        builder.button(text="取消", callback_data="fdl_cancel")
        builder.adjust(1)

        try:
            await wait_msg.delete()
        except Exception:
            pass

        if subgroups:
            await message.answer(
                f"《{name}》第 {ep} 集\n请选择字幕组（或不限）：",
                reply_markup=builder.as_markup()
            )
        else:
            await message.answer(
                f"未找到字幕组信息，将直接搜索第 {ep} 集：",
                reply_markup=builder.as_markup()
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
        await self._do_force_download(cb, bgm_id, int(ep_str), "")

    async def _do_force_download(self, cb: types.CallbackQuery, bgm_id: str, ep: int, subgroup_id: str):
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("正在搜索种子，请稍候...", reply_markup=None)
        await cb.answer()

        ok, result_msg = await self.bangumi_service.force_download_episode(
            bgm_id=bgm_id,
            episode=ep,
            qbittorrent_service=self.qbittorrent_service,
            bot=cb.bot,
            radio_channel=self.radio_channel,
            file_channel=self.file_channel,
            subgroup_id=subgroup_id,
        )
        info = self.bangumi_service.get_all_bangumis().get(bgm_id, {})
        name = info.get("mainname", bgm_id)
        prefix = f"《{name}》第 {ep} 集\n"
        if msg:
            await msg.edit_text(prefix + ("✅ " if ok else "❌ ") + result_msg)

    async def cb_force_dl_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()

    # ── /set_sub 字幕组爬取与选择 ─────────────────────────────────────────────

    async def cmd_set_sub(self, message: types.Message, state: FSMContext):
        """选择番剧 → 爬取字幕组列表 → 按钮选择或手动输入。"""
        if not self._is_admin(message):
            await message.answer("权限不足。")
            return
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("当前没有订阅。")
            return

        builder = InlineKeyboardBuilder()
        for bgm_id, info in bangumis.items():
            name = info.get("mainname") or bgm_id
            builder.button(text=f"《{name}》", callback_data=f"setsub_bgm:{bgm_id}")
        builder.button(text="取消", callback_data="setsub_cancel")
        builder.adjust(1)
        await message.answer("请选择要设置字幕组的番剧：", reply_markup=builder.as_markup())

    async def cb_setsub_select_bgm(self, cb: types.CallbackQuery, state: FSMContext):
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        bgm_id = (cb.data or "").split(":", 1)[1]
        info = self.bangumi_service.get_all_bangumis().get(bgm_id)
        if not info:
            await cb.answer("番剧不存在。", show_alert=True)
            return

        name = info.get("mainname", bgm_id)
        mikan_id = info.get("mikanid") or info.get("mikan_id")
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(f"《{name}》\n正在爬取 Mikan 字幕组列表，请稍候...", reply_markup=None)
        await cb.answer()

        subgroups = await self.bangumi_service.fetch_mikan_subgroups(mikan_id)

        builder = InlineKeyboardBuilder()
        if subgroups:
            for sg in subgroups:
                builder.button(
                    text=sg["name"],
                    callback_data=f"setsub_pick:{bgm_id}:{sg['name']}"
                )
        builder.button(text="手动输入", callback_data=f"setsub_manual:{bgm_id}")
        builder.button(text="取消", callback_data="setsub_cancel")
        builder.adjust(1)

        current_sub = info.get("sub") or "未设置"
        text = f"《{name}》\n当前字幕组：{current_sub}\n\n"
        text += "从 Mikan 找到以下字幕组，请选择：" if subgroups else "未找到字幕组，请手动输入："
        if msg:
            await msg.edit_text(text, reply_markup=builder.as_markup())

    async def cb_setsub_pick(self, cb: types.CallbackQuery, state: FSMContext):
        """直接选择爬取到的字幕组名称。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        # setsub_pick:{bgm_id}:{sub_name}  — sub_name 可能含冒号，用 maxsplit=2
        parts = (cb.data or "").split(":", 2)
        if len(parts) < 3:
            await cb.answer("数据错误。", show_alert=True)
            return
        bgm_id, sub_name = parts[1], parts[2]
        ok = self.bangumi_service.update_bangumi(bgm_id, "sub", sub_name)
        name = self.bangumi_service.get_all_bangumis().get(bgm_id, {}).get("mainname", bgm_id)
        msg = _cb_message(cb)
        if msg:
            if ok:
                await msg.edit_text(f"已将《{name}》的字幕组设为：{sub_name}")
            else:
                await msg.edit_text("更新失败。")
        await cb.answer()

    async def cb_setsub_manual(self, cb: types.CallbackQuery, state: FSMContext):
        """切换到手动输入字幕组名称。"""
        if not self._is_admin_cb(cb):
            await cb.answer("权限不足。", show_alert=True)
            return
        bgm_id = (cb.data or "").split(":", 1)[1]
        await state.update_data(setsub_bgm_id=bgm_id)
        await state.set_state(Bangumi.waiting_for_sub_input)
        name = self.bangumi_service.get_all_bangumis().get(bgm_id, {}).get("mainname", bgm_id)
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text(
                f"修改《{name}》的字幕组\n\n请直接输入字幕组名称（发送 /cancel 取消）：",
                reply_markup=None
            )
        await cb.answer()

    async def receive_sub_input(self, message: types.Message, state: FSMContext):
        text = (message.text or "").strip()
        if text == "/cancel":
            await message.answer("已取消。")
            await state.clear()
            return
        if not text:
            await message.answer("字幕组名称不能为空，请重新输入：")
            return
        data = await state.get_data()
        bgm_id = data.get("setsub_bgm_id")
        if not bgm_id:
            await message.answer("状态丢失，请重新使用 /set_sub。")
            await state.clear()
            return
        ok = self.bangumi_service.update_bangumi(bgm_id, "sub", text)
        name = self.bangumi_service.get_all_bangumis().get(bgm_id, {}).get("mainname", bgm_id)
        if ok:
            await message.answer(f"已将《{name}》的字幕组设为：{text}")
        else:
            await message.answer("更新失败，请重试。")
        await state.clear()

    async def cb_setsub_cancel(self, cb: types.CallbackQuery, state: FSMContext):
        await state.clear()
        msg = _cb_message(cb)
        if msg:
            await msg.edit_text("已取消。")
        await cb.answer()
