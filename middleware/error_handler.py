from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import Chat, ErrorEvent

from logs.logger import logger
from utils.notifications import format_error_description, send_owner_error


async def handle_update_error(event: ErrorEvent, bot: Bot, event_chat: Chat | None = None) -> None:
    error = event.exception
    chat_id = event_chat.id if event_chat else None
    logger.opt(exception=error).error(
        "Error processing update {} (chat ID: {})",
        event.update.update_id,
        chat_id,
    )

    chat_info = f"Chat ID: {chat_id}\n" if chat_id is not None else ""
    description = format_error_description(f"{type(error).__name__}: {error}")
    if isinstance(error, TelegramForbiddenError):
        text = (
            "⚠️ <b>Bot Kicked</b>\n\n"
            "Bot was kicked from a chat or blocked by a user.\n"
            f"{chat_info}"
            f"Error: {description}\n\n"
            "ℹ️ Settings preserved in database."
        )
    else:
        text = f"🚨 <b>API Error</b>\n\n{chat_info}{description}"

    await send_owner_error(bot, text)
