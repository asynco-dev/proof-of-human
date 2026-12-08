from enum import Enum
from time import monotonic
from aiogram import Bot
from aiogram.types import Chat, CallbackQuery
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from logs.logger import logger


# ~~~~ ADMIN CHECK ~~~~
async def is_admin(user_id: int, chat_id: int, bot: Bot) -> bool:
    """
    Проверка прав администратора.

    Параметры:
        user_id (int): Telegram ID пользователя
        chat_id (int): Telegram ID чата
        bot (Bot): экземпляр бота

    Возвращает:
        bool: True если пользователь админ, иначе False
    """
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        return member.status in (ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR)
    except Exception as e:
        logger.error(f"Error checking admin status for user {user_id} in chat {chat_id}: {e}")
        return False


# ~~~~ BOT ADMIN CHECK ~~~~
async def is_bot_admin(bot: Bot, chat_id: int) -> bool:
    """
    Проверка, является ли бот администратором чата.

    Параметры:
        bot (Bot): экземпляр бота
        chat_id (int): Telegram ID чата

    Возвращает:
        bool: True если бот админ, иначе False
    """
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=bot.id)
        return member.status in (ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR)
    except Exception as e:
        logger.error(f"Error checking bot admin status in chat {chat_id}: {e}")
        return False


# ~~~~ CHAT TITLE HELPER ~~~~
def get_chat_title(chat: Chat) -> str:
    """
    Получение безопасного названия чата.

    Параметры:
        chat (Chat): объект чата из aiogram

    Возвращает:
        str: название чата или безопасное значение по умолчанию
    """
    if chat.type == "private":
        return f"Private Chat {chat.id}"
    elif chat.title:
        return chat.title
    else:
        return f"Chat {chat.id}"


# ~~~~ SAFE CALLBACK ANSWER ~~~~
async def safe_callback_answer(callback: CallbackQuery, text: str = "", show_alert: bool = False) -> None:
    """
    Безопасный ответ на callback query (игнорирует ошибку 'query is too old').

    Параметры:
        callback (CallbackQuery): объект callback query
        text (str): текст ответа (пустая строка по умолчанию)
        show_alert (bool): показать как alert (False по умолчанию)

    Возвращает:
        None
    """
    try:
        await callback.answer(text=text, show_alert=show_alert)
    except TelegramBadRequest as e:
        if "query is too old" in str(e).lower():
            pass
        else:
            raise


class DeletionResult(Enum):
    DELETED = "deleted"
    MISSING = "missing"
    UNAVAILABLE = "unavailable"
    RETRY = "retry"


_delete_after = 0.0


async def delete_message_safe(bot: Bot, chat_id: int, message_id: int, log_context: str = "") -> DeletionResult:
    """Distinguish deleted, already absent, and unavailable messages from retries."""
    global _delete_after
    if monotonic() < _delete_after:
        return DeletionResult.RETRY

    try:
        if await bot.delete_message(chat_id=chat_id, message_id=message_id):
            return DeletionResult.DELETED
        logger.warning(f"[Delete] Telegram returned False: {log_context}")
        return DeletionResult.RETRY
    except TelegramBadRequest as e:
        error_msg = str(e).lower()
        if "message to delete not found" in error_msg or "message_id_invalid" in error_msg:
            return DeletionResult.MISSING
        if any(reason in error_msg for reason in (
            "message can't be deleted", "not enough rights", "chat not found",
        )):
            return DeletionResult.UNAVAILABLE
        raise
    except TelegramForbiddenError:
        return DeletionResult.UNAVAILABLE
    except TelegramRetryAfter as e:
        _delete_after = max(_delete_after, monotonic() + e.retry_after)
        logger.warning(f"[Delete] Telegram rate limit, retry after {e.retry_after}s: {log_context}")
        return DeletionResult.RETRY
    except (TelegramNetworkError, TelegramServerError) as e:
        logger.warning(f"[Delete] Telegram deletion deferred ({type(e).__name__}): {log_context}")
        return DeletionResult.RETRY


__all__ = ["is_admin", "is_bot_admin", "get_chat_title", "safe_callback_answer", "delete_message_safe", "DeletionResult"]
