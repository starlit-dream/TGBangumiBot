import asyncio
import json
import os
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommandScopeChat, BotCommandScopeDefault
from aiogram.utils.token import TokenValidationError

from bot.commands import (
    get_admin_bot_commands,
    get_default_bot_commands,
    register_commands,
)
from bot.handlers import Handlers
from services.bangumi_service import BangumiService
from services.qbittorrent_service import QBittorrentService
from services.pikpak_service import PikPakService
from utils.logger import logger


def load_config() -> dict:
    """加载配置文件（优先 config.local.json，其次 config.json）"""
    for path in ("config.local.json", "config.json"):
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                cfg = json.load(f)
            logger.info(f"已加载配置文件 | path={path}")
            return cfg
        except json.JSONDecodeError as e:
            logger.critical(f"配置文件 JSON 解析失败 | path={path} error={e}")
            raise SystemExit(1)
        except Exception:
            logger.exception(f"读取配置文件失败 | path={path}")
            raise SystemExit(1)
    logger.critical("未找到配置文件：请创建 config.local.json 或 config.json")
    raise SystemExit(1)


# ==================== 加载配置 ====================
config = load_config()
BOT_TOKEN = config["bot_token"]
RADIO_CHANNEL = config["radio_channel"]
FILE_CHANNEL = config["file_channel"]
BGM_ACCESS_TOKEN = (
    config.get("bgm_access_token") or os.environ.get("BGM_ACCESS_TOKEN") or ""
).strip()
CHECK_INTERVAL_SECONDS = int(config.get("check_interval_seconds", 600))
USE_RSS = bool(config.get("use_rss", False))
RSS_INTERVAL_SECONDS = int(config.get("rss_interval_seconds", 300))
ADMIN_ID = int(config.get("admin_id") or 0)
QBITTORRENT_HOST = config["qbt_host"]
QBITTORRENT_USERNAME = config["qbt_username"]
QBITTORRENT_PASSWORD = config["qbt_password"]
DOWNLOAD_PATH = config.get("download_path", "downloads/cache")
UPLOAD_TIMEOUT = int(config.get("upload_timeout_seconds", 300))
QBT_POLL_INTERVAL = int(config.get("qbt_poll_interval_seconds", 30))
QBT_POLL_TIMEOUT = int(config.get("qbt_poll_timeout_seconds", 7200))
BOT_API_SERVER = (config.get("bot_api_server") or "").strip()
PIKPAK_ENABLED = bool(config.get("pikpak_enabled", True))
PIKPAK_USERNAME = (config.get("pikpak_username") or "").strip()
PIKPAK_PASSWORD = (config.get("pikpak_password") or "").strip()
STRICT_SUBGROUP = bool(config.get("strict_subgroup", False))
logger.info(f"字幕组过滤模式 | strict_subgroup={STRICT_SUBGROUP}")

# ==================== 初始化服务 ====================
bangumi_service = BangumiService(
    bgm_access_token=BGM_ACCESS_TOKEN,
    download_path=DOWNLOAD_PATH,
    upload_timeout=UPLOAD_TIMEOUT,
    qbt_poll_interval=QBT_POLL_INTERVAL,
    qbt_poll_timeout=QBT_POLL_TIMEOUT,
    admin_id=ADMIN_ID,
    strict_subgroup=STRICT_SUBGROUP,
    pikpak_enabled=PIKPAK_ENABLED,
)

qbittorrent_service = None
if QBITTORRENT_HOST:
    try:
        qbittorrent_service = QBittorrentService(
            QBITTORRENT_HOST, QBITTORRENT_USERNAME, QBITTORRENT_PASSWORD
        )
    except Exception:
        qbittorrent_service = None
        logger.exception(
            f"QBittorrent 初始化失败，将跳过自动加种 | host={QBITTORRENT_HOST}"
        )

pikpak_service = None
try:
    # 即使未配置用户名/密码也初始化服务，方便通过 /pikpak_set_token 使用 Cookie/token 登录
    pikpak_service = PikPakService(PIKPAK_USERNAME, PIKPAK_PASSWORD)
    if PIKPAK_USERNAME and PIKPAK_PASSWORD:
        logger.info(f"PikPak 服务已初始化 | user={PIKPAK_USERNAME}")
    else:
        logger.info("PikPak 服务已初始化（仅 token 模式，无账密）")
except Exception:
    pikpak_service = None
    logger.exception("PikPak 初始化失败，将跳过 PikPak 下载")

# ==================== 初始化 Bot ====================
try:
    if BOT_API_SERVER:
        from aiogram.client.session.aiohttp import AiohttpSession
        from aiogram.client.telegram import TelegramAPIServer

        session = AiohttpSession(
            api=TelegramAPIServer.from_base(BOT_API_SERVER, is_local=True)
        )
        bot = Bot(token=BOT_TOKEN, session=session)
        logger.info(f"使用本地 Bot API Server | url={BOT_API_SERVER}")
    else:
        bot = Bot(token=BOT_TOKEN)
        logger.info("使用官方 Telegram Bot API")
except TokenValidationError:
    logger.critical(
        "bot_token 无效：请在 config.local.json 里填写真实的 Telegram Bot Token。"
    )
    raise SystemExit(1)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

# ==================== 注册处理器 ====================
handlers = Handlers(
    dp,
    bangumi_service,
    admin_id=ADMIN_ID,
    qbittorrent_service=qbittorrent_service,
    pikpak_service=pikpak_service,
    radio_channel=RADIO_CHANNEL,
    file_channel=FILE_CHANNEL,
    use_rss=USE_RSS,
)
register_commands(dp, handlers)

STARTUP_COMMAND_FILE = Path("startup_command.json")


async def _sync_bot_commands(bot: Bot):
    """根据权限同步 Telegram 命令面板。"""
    try:
        default_commands = get_default_bot_commands(ADMIN_ID)
        await bot.set_my_commands(
            default_commands,
            scope=BotCommandScopeDefault(),
        )
        logger.info(
            "已同步默认命令面板 | scope=default count={} admin_mode={}",
            len(default_commands),
            bool(ADMIN_ID),
        )
    except Exception:
        logger.exception("同步默认命令面板失败 | scope=default")

    if not ADMIN_ID:
        return

    try:
        admin_commands = get_admin_bot_commands()
        await bot.set_my_commands(
            admin_commands,
            scope=BotCommandScopeChat(chat_id=ADMIN_ID),
        )
        logger.info(
            "已同步管理员命令面板 | scope=chat chat_id={} count={}",
            ADMIN_ID,
            len(admin_commands),
        )
    except Exception:
        logger.exception(f"同步管理员命令面板失败 | chat_id={ADMIN_ID}")


async def _execute_startup_command_file():
    """启动后执行一次根目录命令文件，然后删除文件。"""
    if not STARTUP_COMMAND_FILE.exists():
        return

    try:
        try:
            with STARTUP_COMMAND_FILE.open("r", encoding="utf-8-sig") as f:
                command_data = json.load(f)
        except json.JSONDecodeError as e:
            logger.error(
                f"启动命令文件 JSON 解析失败 | path={STARTUP_COMMAND_FILE} error={e}"
            )
            return
        except Exception:
            logger.exception(f"读取启动命令文件失败 | path={STARTUP_COMMAND_FILE}")
            return

        if not isinstance(command_data, dict):
            logger.error(
                f"启动命令文件顶层必须为 JSON 对象 | path={STARTUP_COMMAND_FILE}"
            )
            return

        raw_method = command_data.get("method")
        method_name = raw_method.strip() if isinstance(raw_method, str) else ""
        args = command_data.get("args", [])
        kwargs = command_data.get("kwargs", {})

        if not method_name:
            logger.error(f"启动命令文件缺少有效的 method 字段 | path={STARTUP_COMMAND_FILE}")
        elif not isinstance(args, list):
            logger.error(f"启动命令文件 args 必须为数组 | path={STARTUP_COMMAND_FILE}")
        elif not isinstance(kwargs, dict):
            logger.error(
                f"启动命令文件 kwargs 必须为对象 | path={STARTUP_COMMAND_FILE}"
            )
        else:
            target = getattr(handlers, method_name, None)
            if target is None:
                target = getattr(bangumi_service, method_name, None)

            if target is None:
                logger.error(f"启动命令方法不存在 | method={method_name}")
            elif not callable(target):
                logger.error(f"启动命令目标不可调用 | method={method_name}")
            else:
                try:
                    logger.info(f"执行启动命令 | method={method_name}")
                    if method_name == "refresh_all_name_tags_and_localization":
                        kwargs.setdefault("bot", bot)
                        kwargs.setdefault("file_channel", FILE_CHANNEL)
                        kwargs.setdefault("radio_channel", RADIO_CHANNEL)
                    result = target(*args, **kwargs)
                    if asyncio.iscoroutine(result):
                        await result
                    logger.info(f"启动命令执行完成 | method={method_name}")
                except Exception:
                    logger.exception(f"执行启动命令失败 | method={method_name}")
    finally:
        try:
            STARTUP_COMMAND_FILE.unlink()
            logger.info(f"启动命令文件已删除 | path={STARTUP_COMMAND_FILE}")
        except FileNotFoundError:
            pass
        except Exception:
            logger.exception(f"删除启动命令文件失败 | path={STARTUP_COMMAND_FILE}")


async def periodic_check():
    """周期性检查更新（轮询模式，use_rss=false 时使用）"""
    while True:
        try:
            logger.info(
                f"开始周期检查（轮询）| interval={CHECK_INTERVAL_SECONDS}s qbt={'连接' if qbittorrent_service else '未连接'}"
            )
            await bangumi_service.check_all_updates(
                qbittorrent_service, pikpak_service, bot, RADIO_CHANNEL, FILE_CHANNEL
            )
            logger.info("周期检查完成")
        except asyncio.CancelledError:
            logger.info("周期检查任务已取消")
            raise
        except Exception:
            logger.exception("周期检查异常，等待下次重试")
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)


async def rss_check_loop():
    """RSS 模式周期检查（use_rss=true 时使用，默认 5 分钟间隔）"""
    while True:
        try:
            logger.info(f"开始 RSS 检查 | interval={RSS_INTERVAL_SECONDS}s")
            await bangumi_service.check_all_rss_updates(
                qbittorrent_service, pikpak_service, bot, RADIO_CHANNEL, FILE_CHANNEL
            )
        except asyncio.CancelledError:
            logger.info("RSS 检查任务已取消")
            raise
        except Exception:
            logger.exception("RSS 检查异常，等待下次重试")
        await asyncio.sleep(RSS_INTERVAL_SECONDS)


async def main():
    logger.info("Bangumi 自动追番 Bot 启动！")
    await _sync_bot_commands(bot)
    await _execute_startup_command_file()
    if USE_RSS:
        logger.info(f"使用 RSS 模式 | 间隔={RSS_INTERVAL_SECONDS}s")
        bg_task = asyncio.create_task(rss_check_loop())
        active_interval = RSS_INTERVAL_SECONDS
    else:
        logger.info(f"使用轮询模式 | 间隔={CHECK_INTERVAL_SECONDS}s")
        bg_task = asyncio.create_task(periodic_check())
        active_interval = CHECK_INTERVAL_SECONDS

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
                f"检查间隔：{active_interval} 秒\n"
                f"qBittorrent：{qbt_status}",
            )
        except Exception:
            logger.exception("发送上线通知失败")

    # 启动 Bot 轮询
    logger.info("开始轮询 Telegram 更新...")
    try:
        await dp.start_polling(bot, skip_updates=True)
    finally:
        bg_task.cancel()
        try:
            await bg_task
        except asyncio.CancelledError:
            pass
        if pikpak_service:
            try:
                await pikpak_service.close()
            except Exception:
                logger.debug("关闭 PikPak 客户端异常")
        if qbittorrent_service:
            try:
                qbittorrent_service.close()
            except Exception:
                logger.debug("关闭 qBittorrent 客户端异常")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot 收到中断信号，正在停止...")
    except Exception:
        logger.exception("Bot 主循环异常退出")
    finally:
        bangumi_service.save_bangumis()
        logger.info("Bot 已停止，数据已保存")
