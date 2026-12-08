from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError

from config import settings
from logs.logger import logger
from utils.securify_logs import filter_sensitive_data
from utils.time_helpers import get_timestamp


def format_error_description(description: str) -> str:
    description = filter_sensitive_data(description)
    # Reserve room for the rest of the message and for Unicode surrogate pairs.
    if len(description) > 1800:
        description = description[:1800] + "…"
    return escape(description)


async def send_owner_error(bot: Bot, text: str) -> None:
    """Deliver formatted HTML and log any delivery failure."""
    try:
        await bot.send_message(chat_id=settings.owner_id, text=text, parse_mode="HTML")
    except TelegramForbiddenError:
        logger.error("[Notify] Cannot send notification - owner blocked bot")
    except Exception as error:
        logger.error("[Notify] Failed to send notification: {}: {}", type(error).__name__, error)


async def notify_owner_about_error(
    bot: Bot,
    error_type: str,
    chat_id: int,
    message_id: int | None,
    error_description: str,
) -> None:
    """
    Отправить уведомление владельцу об ошибке бота.

    Args:
        bot: Экземпляр бота
        error_type: Тип ошибки (например, "delete_message_failed")
        chat_id: ID чата где произошла ошибка
        message_id: ID сообщения (если применимо)
        error_description: Описание ошибки
    """
    chat_title = f"Chat {chat_id}"
    chat_type = "unknown"
    try:
        chat_info = await bot.get_chat(chat_id)
        chat_title = chat_info.title or f"Private {chat_id}"
        chat_type = chat_info.type
    except Exception as error:
        logger.warning("[Notify] Could not retrieve chat {}: {}", chat_id, error)

    text = (
        f"⚠️ <b>Ошибка</b>\n\n"
        f"<code>{escape(filter_sensitive_data(error_type))}</code>\n\n"
        f"<b>Chat Title:</b> <code>{escape(filter_sensitive_data(chat_title))}</code>\n"
        f"<b>Chat ID:</b> <code>{chat_id}</code>\n"
        f"<b>Chat Type:</b> <code>{escape(chat_type)}</code>\n"
    )
    if message_id is not None:
        text += f"<b>Message ID:</b> <code>{message_id}</code>\n"

    safe_description = format_error_description(error_description)
    text += (
        f"\n<b>Error Description:</b>\n<pre>{safe_description}</pre>\n\n"
        f"<code>{get_timestamp()}</code>"
    )
    await send_owner_error(bot, text)
