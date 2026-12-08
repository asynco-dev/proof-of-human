import logging

from loguru import logger

from logs.redaction import filter_sensitive_data


def write_to_console(message: str) -> None:
    # This includes rendered traceback text and chained exception messages.
    print(filter_sensitive_data(message), end="")


class StandardLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        logger.opt(exception=record.exc_info).log(level, "{}: {}", record.name, record.getMessage())


def configure_standard_logging() -> None:
    # aiogram and asyncio report polling and background failures through logging.
    logging.basicConfig(handlers=[StandardLogHandler()], level=logging.WARNING, force=True)


logger.remove()

logger.add(
    sink=write_to_console,
    format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
    level="INFO",
    colorize=False,
    backtrace=False,
    diagnose=False,
    catch=False,
)
