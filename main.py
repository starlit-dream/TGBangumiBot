import asyncio
import json
import os
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.utils.token import TokenValidationError

from bot.handlers import Handlers
from bot.commands import register_commands
from services.bangumi_service import BangumiService
from services.qbittorrent_service import QBittorrentService
from utils.logger import logger

def load_config() -> dict:
    """加载配置文件（优先 config.local.json，其次 config.json）"""
    for path in ("config.local.json", "config.json"):
        if not os.path.exists(path):
            continue
        try:
            # Some Windows editors write UTF-8 BOM; use utf-8-sig for robustness.
            with open(path, "r", encoding="utf-8-sig") as f:
                return json.load(f)
        except Exception as e:
            logger.critical(f"读取配置文件失败: {path} - {e}")
            raise SystemExit(1)
    logger.critical("未找到配置文件：请创建 config.local.json 或 config.json")
    raise SystemExit(1)

# ==================== 加载配置 ====================
config = load_config()
BOT_TOKEN = config["bot_token"]
RADIO_CHANNEL = config["radio_channel"]
FILE_CHANNEL = config["file_channel"]
BGM_ACCESS_TOKEN = (config.get("bgm_access_token") or os.environ.get("BGM_ACCESS_TOKEN") or "").strip()
CHECK_INTERVAL_SECONDS = int(config.get("check_interval_seconds", 600))
ADMIN_ID = int(config.get("admin_id") or 0)
QBITTORRENT_HOST = config["qbt_host"]
QBITTORRENT_USERNAME = config["qbt_username"]
QBITTORRENT_PASSWORD = config["qbt_password"]

# ==================== 初始化服务 ====================
bangumi_service = BangumiService(bgm_access_token=BGM_ACCESS_TOKEN)

qbittorrent_service = None
try:
    qbittorrent_service = QBittorrentService(QBITTORRENT_HOST, QBITTORRENT_USERNAME, QBITTORRENT_PASSWORD)
    logger.info("QBittorrent 已连接")
except Exception as e:
    # 允许在没有 qBittorrent 的情况下运行（仅推送更新，不自动加种）。
    qbittorrent_service = None
    logger.warning(f"QBittorrent 不可用，将跳过自动加种: {e}")

# ==================== 初始化 Bot ====================
try:
    bot = Bot(token=BOT_TOKEN)
except TokenValidationError:
    logger.critical("bot_token 无效：请在 config.local.json 里填写真实的 Telegram Bot Token。")
    raise SystemExit(1)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

# ==================== 注册处理器 ====================
handlers = Handlers(
    dp,
    bangumi_service,
    admin_id=ADMIN_ID,
    qbittorrent_service=qbittorrent_service,
    radio_channel=RADIO_CHANNEL,
    file_channel=FILE_CHANNEL,
)
register_commands(dp, handlers)

async def periodic_check():
    """周期性检查更新（asyncio 方式，避免 schedule 与事件循环混用导致不执行）"""
    while True:
        try:
            await bangumi_service.check_all_updates(qbittorrent_service, bot, RADIO_CHANNEL, FILE_CHANNEL)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"检查更新异常: {e}")
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)

async def main():
    logger.info("Bangumi 自动追番 Bot 启动！")
    asyncio.create_task(periodic_check())

    # 向管理员发送上线通知
    if ADMIN_ID:
        import datetime
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        qbt_status = "已连接" if qbittorrent_service else "不可用"
        try:
            await bot.send_message(
                ADMIN_ID,
                f"✅ Bot 已上线\n"
                f"时间：{now}\n"
                f"检查间隔：{CHECK_INTERVAL_SECONDS} 秒\n"
                f"qBittorrent：{qbt_status}"
            )
        except Exception as e:
            logger.warning(f"发送上线通知失败: {e}")

    # 启动 Bot 轮询
    await dp.start_polling(bot, skip_updates=True)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot 已停止")
    finally:
        bangumi_service.save_bangumis()
