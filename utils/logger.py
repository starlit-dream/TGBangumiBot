import glob
import gzip
import os
import sys

from loguru import logger

os.makedirs("logs", exist_ok=True)

# 移除默认 handler
logger.remove()

# ── 控制台：INFO 及以上，彩色简洁格式 ─────────────────────────────────────
logger.add(
    sys.stderr,
    level="INFO",
    colorize=True,
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | "
           "<cyan>{name}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
)

# ── 主日志文件：DEBUG 及以上，每天午夜轮转，保留 30 天 ──────────────────
logger.add(
    "logs/bot.log",
    level="DEBUG",
    rotation="00:00",
    retention="30 days",
    compression="gz",
    encoding="utf-8",
    enqueue=True,
    format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{line} | {message}",
)

# ── 错误专用文件：WARNING 及以上，保留 60 天 ────────────────────────────
logger.add(
    "logs/error.log",
    level="WARNING",
    rotation="50 MB",
    retention="60 days",
    compression="gz",
    encoding="utf-8",
    enqueue=True,
    backtrace=True,
    diagnose=False,
    format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{line} | {message}",
)


def read_recent_logs(n: int = 50, level_filter: str = "") -> list[str]:
    """
    读取最新 bot.log 最后 n 行。
    level_filter: 若非空，只返回包含该级别关键字的行（大小写不敏感）。
    返回字符串列表，最旧在前最新在后。
    """
    active_log = "logs/bot.log"
    if os.path.exists(active_log):
        target = active_log
    else:
        candidates = sorted(glob.glob("logs/bot.log*"), reverse=True)
        if not candidates:
            return []
        target = candidates[0]
    try:
        if target.endswith(".gz"):
            with gzip.open(target, "rt", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        else:
            with open(target, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
    except Exception:
        return []

    if level_filter:
        lf = level_filter.upper()
        lines = [line for line in lines if lf in line.upper()]

    return [line.rstrip("\n") for line in lines[-n:]]
