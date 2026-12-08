from loguru import logger
from config import settings

# Удаляем дефолтный handler
logger.remove()

# Добавляем handler для консоли
logger.add(
    sink=lambda msg: print(msg, end=""),
    format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
    level="DEBUG" if settings.debug else "INFO",
    colorize=True,
    backtrace=True,
    diagnose=True,
)

# Добавляем handler для файла логов (опционально)
# logger.add(
#     "logs/app_{time:YYYY-MM-DD}.log",
#     format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}",
#     level="DEBUG",
#     rotation="1 day",
#     retention="7 days",
#     encoding="utf-8",
# )
