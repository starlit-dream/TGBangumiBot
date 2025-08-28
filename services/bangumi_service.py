import json
import os
from datetime import datetime
from loguru import logger

import asyncio
import aiohttp
import json
import os
import re
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger

from functools import lru_cache

class BangumiService:
    def __init__(self, data_dir="data", bangumis_file="bangumis.json"):
        self.data_dir = data_dir
        self.bangumis_file = os.path.join(data_dir, bangumis_file)
        os.makedirs(data_dir, exist_ok=True)
        self.bangumis = self._load_bangumis()

    @lru_cache(maxsize=100)
    async def get_bangumi_info(self, bgm_id: int) -> dict:
        """获取 Bangumi 信息（带缓存）"""
        if not isinstance(bgm_id, int) or bgm_id <= 0:
            logger.error(f"无效的 Bangumi ID: {bgm_id}")
            return {}
        try:
            return await self._fetch_bangumi_data(bgm_id)
        except Exception as e:
            logger.error(f"获取 Bangumi 数据失败: {e}")
            return {}

    async def _fetch_bangumi_data(self, bgm_id: int) -> dict:
        """
        从 Bangumi API 获取番剧信息（自动选择最高清图片）
        
        :param bgm_id: Bangumi ID
        :return: 番剧信息字典
        """
        url = f"https://api.bgm.tv/v0/subjects/{bgm_id}"
        headers = {
            "User-Agent": "TGBangumiBot/1.0 (https://github.com/your-repo)",
            "Accept": "application/json",
            "Authorization": "Bearer "  # 如果需要认证，请在此处添加 API 密钥
        }
        
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers) as response:
                    if response.status == 200:
                        data = await response.json()
                        
                        # 选择最高清的图片 URL
                        images = data.get("images", {})
                        image_url = (
                            images.get("large") or
                            images.get("medium") or
                            images.get("common") or
                            images.get("small") or
                            ""
                        )
                        
                        # 获取图片数据
                        image_data = None
                        if image_url:
                            async with session.get(image_url, headers=headers) as image_response:
                                if image_response.status == 200:
                                    image_data = await image_response.read()
                        
                        # 提取更多信息，如类型、标签等
                        return {
                            "name": data.get("name"),
                            "name_cn": data.get("name_cn"),
                            "episodes": data.get("total_episodes"),
                            "status": data.get("air_status"),
                            "summary": data.get("summary"),
                            "image": image_data,
                            "rating": data.get("rating"),
                            "type": data.get("type"),
                            "tags": data.get("tags", [])
                        }
                    elif response.status == 404:
                        logger.error(f"番剧 {bgm_id} 不存在")
                        return {}
                    else:
                        logger.error(f"Bangumi API 请求失败: {response.status}")
                        return {}
        except Exception as e:
            logger.error(f"获取 Bangumi 数据异常: {e}")
            return {}
        
    def _load_bangumis(self):
        if not os.path.exists(self.bangumis_file):
            return {}
        try:
            with open(self.bangumis_file, "r", encoding="utf-8") as f:
                content = f.read()
                if not content.strip():
                    return {}
                data = json.loads(content)
                return {str(k): v for k, v in data.items()}
        except Exception as e:
            logger.error(f"读取 bangumis.json 失败：{e}")
            return {}

    def _save_bangumis(self):
        try:
            with open(self.bangumis_file, "w", encoding="utf-8") as f:
                json.dump(self.bangumis, f, ensure_ascii=False, indent=4)
            logger.info("bangumis.json 已保存")
        except Exception as e:
            logger.error(f"保存文件失败：{e}")

    def add_bangumi(self, bgm_id, mikan_id, mainname=None, nametag=None, sub=None, sublang=None, format=None, extinf=None):
        """添加番剧到列表
        :param bgm_id: Bangumi条目ID
        :param mikan_id: 蜜柑计划条目ID
        :param mainname: 番剧主名称（默认从BGM获取）
        :param nametag: 名称标签列表（别名）
        :param sub: 字幕组名称
        :param sublang: 字幕语言列表（如CHS, CHT, JP）
        :param format: 番剧格式标签列表
        :param extinf: 其他匹配信息
        """
        new_entry = {
            "bgmid": str(bgm_id),
            "mikanid": mikan_id,
            "mainname": mainname if mainname else f"番剧{bgm_id}",
            "nametag": nametag if nametag else [],
            "sub": sub if sub else "",
            "sublang": sublang if sublang else ["CHS"],
            "format": format if format else ["MP4", "H264", "AAC"],
            "extinf": extinf if extinf else [],
            "ep": 0,  # 初始为0，后续从BGM更新
            "epid": [],  # 初始为空数组
            "nowep": 0,  # 初始为0
            "active": True,  # 默认激活
            "last_sent_hash": "",
            "added_at": datetime.now().strftime("%Y-%m-%d %H:%M")
        }
        self.bangumis[str(bgm_id)] = new_entry
        self._save_bangumis()

    def remove_bangumi(self, bgm_id):
        if bgm_id not in self.bangumis:
            logger.warning(f"番剧 {bgm_id} 不存在")
            return None
        name = self.bangumis[bgm_id].get("name", bgm_id)
        del self.bangumis[bgm_id]
        self._save_bangumis()
        return name

    def get_all_bangumis(self):
        return self.bangumis

    async def _process_torrent_row(self, row, bgm_id, info, qbittorrent_service, bot, radio_channel, file_channel):
        """处理单行种子数据"""
        try:
            magnet_cell = row.select_one("a[href^='magnet']")
            if not magnet_cell:
                return False
            magnet = magnet_cell["href"]

            match = re.search(r"btih:([0-9a-fA-F]{40})", magnet)
            if not match:
                return False
            torrent_hash = match.group(1).upper()

            title = row.select("td")[1].get_text(strip=True) if len(row.select("td")) > 1 else "未知标题"

            if torrent_hash == info.get("last_sent_hash", ""):
                return True  # 已处理过，跳过

            if qbittorrent_service:
                qbittorrent_service.add_torrent(magnet)

            self.bangumis[bgm_id]["last_sent_hash"] = torrent_hash
            if not self.bangumis[bgm_id].get("mainname"):
                self.bangumis[bgm_id]["mainname"] = title.split(" ")[0]
            self._save_bangumis()

            bgm_data = await self.get_bangumi_info(bgm_id)
            if not bgm_data:
                logger.error(f"获取番剧 {bgm_id} 数据失败")
                return False

            # 获取番剧信息，优先使用自定义字段，其次使用BGM数据
            mainname = info.get("mainname", bgm_data.get('name_cn', title))
            ep_count = info.get("ep", bgm_data.get('episodes', 0))
            nowep = info.get("nowep", 0)
            
            # 检查是否完结
            fin_tag = " #fin" if nowep >= ep_count > 0 else ""
            
            # 构建字幕组标签
            sub_tags = f"#{info.get('sub', '').replace(' ', '_')}" if info.get('sub') else ""
            
            # 构建语言标签
            lang_tags = " ".join([f"#{lang}" for lang in info.get("sublang", ["CHS"])]) if info.get("sublang") else "#CHS"
            
            # 构建格式标签
            format_tags = " ".join([f"#{fmt}" for fmt in info.get("format", ["MP4", "H264", "AAC"])]) if info.get("format") else "#MP4 #H264 #AAC"
            
            radio_msg = (
                f"[图片]\n"
                f"名称： #{mainname.replace(' ', '_')}\n"
                f"季度： #{bgm_data.get('air_date', '').split('-')[0]}年{bgm_data.get('season', '')}季\n"
                f"Bangumi：https://bgm.tv/subject/{bgm_id}\n"
                f"放送开始：{bgm_data.get('air_date', '未知')}\n"
                f"放送日： #{bgm_data.get('weekday_cn', '未知')}\n"
                f"当前进度：{nowep}/{ep_count}{fin_tag}\n"
                f"放送结束：{bgm_data.get('end_date', '未知')}"
            )
            await self._send_to_channels(bot, radio_channel, radio_msg)

            file_msg = (
                f"名称： #{mainname.replace(' ', '_')}\n"
                f"集数：{ep_count}{fin_tag}\n"
                f"字幕组： {sub_tags}\n"
                f"语言： {lang_tags}\n"
                f"时间： #{bgm_data.get('air_date', '').split('-')[0]}年{bgm_data.get('season', '')}季\n"
                f"格式： {format_tags}\n"
                f"Bangumi：https://bgm.tv/subject/{bgm_id}"
            )
            await self._send_to_channels(bot, file_channel, file_msg)
            logger.info(f"推送: {title}")
            return True

        except Exception as e:
            logger.error(f"处理种子失败: {e}")
            return False

    async def check_all_updates(self, qbittorrent_service, bot, radio_channel, file_channel):
        """并发检查所有番剧的更新"""
        logger.info("开始检查所有番剧更新...")
        async with aiohttp.ClientSession() as session:
            tasks = []
            for bgm_id, info in self.bangumis.items():
                if not info.get("active", info.get("enabled", True)):
                    continue
                tasks.append(self._check_single_bangumi(session, bgm_id, info, qbittorrent_service, bot, radio_channel, file_channel))
            await asyncio.gather(*tasks)

    async def _check_single_bangumi(self, session, bgm_id, info, qbittorrent_service, bot, radio_channel, file_channel):
        """检查单个番剧的更新"""
        try:
            mikan_id = info.get("mikanid", info.get("mikan_id"))
            html = await self._fetch_mikan_updates(session, mikan_id)
            if not html:
                return

            soup = BeautifulSoup(html, "html.parser")
            table = soup.select_one("table.table")
            if not table:
                return

            rows = table.select("tbody tr")
            for row in rows[:3]:
                if await self._process_torrent_row(row, bgm_id, info, qbittorrent_service, bot, radio_channel, file_channel):
                    break  # 已处理过最新种子，跳过剩余检查
        except Exception as e:
            logger.error(f"检查番剧 {bgm_id} 更新失败: {e}")

    async def _fetch_mikan_updates(self, session, mikan_id):
        url = f"https://mikanani.me/Home/Bangumi/{mikan_id}"
        headers = {"User-Agent": "Mozilla/5.0"}
        try:
            async with session.get(url, headers=headers) as resp:
                if resp.status != 200:
                    logger.warning(f"无法访问 Mikan 页面 {mikan_id}")
                    return None
                return await resp.text()
        except Exception as e:
            logger.error(f"请求失败：{url} - {e}")
            return None

    async def _send_to_channels(self, bot, channel, text):
        try:
            await bot.send_message(channel, text, parse_mode="Markdown")
        except Exception as e:
            logger.error(f"发送到频道失败：{e}")