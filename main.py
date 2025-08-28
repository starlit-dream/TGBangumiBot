import asyncio
import json
import os
import schedule
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from loguru import logger

from bot.handlers import Handlers
from bot.commands import register_commands
from services.bangumi_service import BangumiService
from services.qbittorrent_service import QBittorrentService
from utils.logger import logger

def load_config() -> dict:
    """加载配置文件"""
    try:
        with open("config.json", "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        logger.critical("config.json 未找到，请创建配置文件。")
        exit(1)

# ==================== 加载配置 ====================
config = load_config()
BOT_TOKEN = config["bot_token"]
RADIO_CHANNEL = config["radio_channel"]
FILE_CHANNEL = config["file_channel"]
QBITTORRENT_HOST = config["qbt_host"]
QBITTORRENT_USERNAME = config["qbt_username"]
QBITTORRENT_PASSWORD = config["qbt_password"]

# ==================== 初始化服务 ====================
bangumi_service = BangumiService()
qbittorrent_service = QBittorrentService(QBITTORRENT_HOST, QBITTORRENT_USERNAME, QBITTORRENT_PASSWORD)

# 测试 QBittorrent 连接
if not qbittorrent_service._login():
    logger.error("QBittorrent 服务初始化失败，请检查配置！")
    exit(1)

# ==================== 初始化 Bot ====================
bot = Bot(token=BOT_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

# ==================== 注册处理器 ====================
handlers = Handlers(dp, bangumi_service)
register_commands(dp, handlers)

# ==================== 定时任务 ====================
def run_check():
    asyncio.create_task(bangumi_service.check_all_updates(qbittorrent_service, bot, RADIO_CHANNEL, FILE_CHANNEL))

async def main():
    logger.info("Bangumi 自动追番 Bot 启动！")

    # 先运行一次
    await bangumi_service.check_all_updates(qbittorrent_service, bot, RADIO_CHANNEL, FILE_CHANNEL)

    # 每 10 分钟检查一次
    schedule.every(10).minutes.do(run_check)

    # 启动 Bot 轮询
    await dp.start_polling(bot, skip_updates=True)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot 已停止")
    finally:
        bangumi_service.save_bangumis()