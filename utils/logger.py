import os

from loguru import logger

# 可以在这里配置日志格式和输出方式
os.makedirs("logs", exist_ok=True)
logger.add("logs/bot.log", rotation="500 MB", retention="10 days")
