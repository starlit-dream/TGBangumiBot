from aiogram import types
from aiogram.fsm.context import FSMContext
from models.bangumi import Bangumi
from services.bangumi_service import BangumiService

class Handlers:
    def __init__(self, dp, bangumi_service: BangumiService):
        self.dp = dp
        self.bangumi_service = bangumi_service

    async def cmd_start(self, message: types.Message):
        """欢迎信息"""
        await message.answer(
            "🎉 Bangumi 追番机器人已启动！\n\n"
            "📌 可用命令：\n"
            "• /add - 添加新番剧\n"
            "• /list - 查看所有订阅\n"
            "• /remove - 删除订阅\n\n"
            "📢 提示：使用 /add 命令时，请确保番剧的 Bangumi ID 和 Mikan ID 正确。"
        )

    async def cmd_add(self, message: types.Message, state: FSMContext):
        """引导用户输入 Bangumi ID"""
        await message.answer(
            "请输入该番剧在 **Bangumi 番组计划** 的 ID（数字）：\n"
        )
        await state.set_state(Bangumi.waiting_for_bangumi_id)

    async def receive_bangumi_id(self, message: types.Message, state: FSMContext):
        """处理用户输入的 Bangumi ID"""
        try:
            bgm_id = int(message.text.strip())
            if bgm_id <= 0:
                raise ValueError
        except ValueError:
            await message.answer("错误：请输入有效的正整数 ID")
            return

        # 更新状态数据
        await state.update_data(bgm_id=bgm_id)

        # 获取 Bangumi 信息并返回给用户
        bangumi_data = await self.bangumi_service.get_bangumi_info(bgm_id)
        if not bangumi_data:
            await message.answer(f"未找到 ID 为 {bgm_id} 的番剧信息，请检查 ID 是否正确。")
            return

        # 格式化返回信息
        response = (
            f"已找到番剧信息：\n"
            f"名称: {bangumi_data.get('name', '未知')}\n"
            f"集数: {bangumi_data.get('episodes', '未知')}\n"
            f"状态: {bangumi_data.get('status', '未知')}\n"
            f"简介: {bangumi_data.get('summary', '无')}"
        )

        # 提示用户输入 Mikan ID
        await message.answer(
            f"{response}\n\n"
            "请输入该番剧在 **Mikanani.me** 的页面 ID（用于爬取）：\n"
            "例如：https://mikanani.me/Home/Bangumi/`12345`"
        )
        await state.set_state(Bangumi.waiting_for_mikan_id)

    async def receive_mikan_id(self, message: types.Message, state: FSMContext):
        try:
            mikan_id = int(message.text.strip())
        except:
            await message.answer("错误：请输入有效的 Mikan ID")
            return
        await state.update_data(mikan_id=mikan_id)
        await message.answer("请输入番剧的主名称（中文）：")
        await state.set_state(Bangumi.waiting_for_main_name)

    async def receive_main_name(self, message: types.Message, state: FSMContext):
        main_name = message.text.strip()
        await state.update_data(main_name=main_name)
        await message.answer("请输入番剧的别名标签（多个别名用逗号分隔）：")
        await state.set_state(Bangumi.waiting_for_name_tags)

    async def receive_name_tags(self, message: types.Message, state: FSMContext):
        name_tags = message.text.strip().split(",")
        await state.update_data(name_tags=name_tags)
        await message.answer("请输入字幕组名称：")
        await state.set_state(Bangumi.waiting_for_sub_group)

    async def receive_sub_group(self, message: types.Message, state: FSMContext):
        sub_group = message.text.strip()
        await state.update_data(sub_group=sub_group)
        await message.answer("请输入番剧的格式标签（多个标签用逗号分隔）：")
        await state.set_state(Bangumi.waiting_for_format)

    async def receive_format(self, message: types.Message, state: FSMContext):
        format_tags = message.text.strip().split(",")
        await state.update_data(format_tags=format_tags)
        await message.answer("请输入额外的匹配信息（多个信息用逗号分隔）：")
        await state.set_state(Bangumi.waiting_for_ext_info)

    async def receive_ext_info(self, message: types.Message, state: FSMContext):
        ext_info = message.text.strip().split(",")
        data = await state.get_data()
        
        # 构建番剧数据
        bangumi_data = {
            "bgmid": data["bgm_id"],
            "mikanid": data["mikan_id"],
            "mainname": data["main_name"],
            "nametag": data["name_tags"],
            "sub": data["sub_group"],
            "format": data["format_tags"],
            "extinf": ext_info,
            "ep": 0,
            "epid": [],
            "nowep": 0,
            "active": True
        }
        
        # 将番剧数据添加到任务列表
        self.bangumi_service.add_bangumi(bangumi_data)
        
        await message.answer(f"番剧 {data['main_name']} 已添加到任务列表！")
        await state.clear()

    async def receive_bangumi_id(self, message: types.Message, state: FSMContext):
        """处理用户输入的 Bangumi ID"""
        try:
            bgm_id = int(message.text.strip())
            if bgm_id <= 0:
                raise ValueError
        except ValueError:
            await message.answer("错误：请输入有效的正整数 ID")
            return

        # 更新状态数据
        await state.update_data(bgm_id=bgm_id)

        # 获取 Bangumi 信息并返回给用户
        bangumi_data = await self.bangumi_service.get_bangumi_info(bgm_id)
        if not bangumi_data:
            await message.answer(f"未找到 ID 为 {bgm_id} 的番剧信息，请检查 ID 是否正确。")
            return

        # 格式化返回信息
        response = (
            f"✅ 已找到番剧信息：\n"
            f"名称: {bangumi_data.get('name', '未知')}\n"
            f"集数: {bangumi_data.get('episodes', '未知')}\n"
            f"状态: {bangumi_data.get('status', '未知')}\n"
            f"简介: {bangumi_data.get('summary', '无')}"
        )

        # 提示用户输入 Mikan ID
        await message.answer(
            f"{response}\n\n"
            "请输入该番剧在 **Mikanani.me** 的页面 ID（用于爬取）：\n"
            "例如：https://mikanani.me/Home/Bangumi/`12345`"
        )
        await state.set_state(Bangumi.waiting_for_mikan_id)

    async def receive_mikan_id(self, message: types.Message, state: FSMContext):
        try:
            mikan_id = int(message.text.strip())
        except:
            await message.answer("错误：请输入有效的 Mikan ID")
            return
        data = await state.get_data()
        bgm_id = data["bgm_id"]
        await self.bangumi_service.add_bangumi(bgm_id, mikan_id)
        await message.answer(f"成功订阅番剧！\n"
                         f"Bangumi ID: {bgm_id}\n"
                         f"Mikan ID: {mikan_id}\n"
                         f"将自动检查更新。")
        await state.clear()

    async def cmd_list(self, message: types.Message):
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("你还没有订阅任何番剧。")
            return

        text = "当前订阅的番剧：\n\n"
        for bgm_id, info in bangumis.items():
            if not info["enabled"]:
                continue
            name = info.get("name", "未知")
            mikan_id = info["mikan_id"]
            last_hash = "已更新" if info["last_sent_hash"] else "未更新"
            text += f"《{name}》 (BGID: {bgm_id})\n"
            text += f"Mikan: [链接](https://mikanani.me/Home/Bangumi/{mikan_id}) | 状态: {last_hash}\n\n"

        await message.answer(text, parse_mode="Markdown")

    async def cmd_remove(self, message: types.Message):
        bangumis = self.bangumi_service.get_all_bangumis()
        if not bangumis:
            await message.answer("无订阅可删除。")
            return

        text = "发送你要删除的 Bangumi ID：\n可用 ID：`" + "`, `".join(bangumis.keys()) + "`"
        await message.answer(text)

    async def handle_remove_id(self, message: types.Message):
        bgm_id = message.text.strip()
        name = self.bangumi_service.remove_bangumi(bgm_id)
        await message.answer(f"已删除订阅：《{name}》")