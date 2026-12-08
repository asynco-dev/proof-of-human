import asyncio
from datetime import datetime, timedelta
from html import escape
import random
import secrets
from weakref import WeakValueDictionary

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import Message, ReplyParameters
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiosqlite import IntegrityError

from config import settings
from database.captcha_table import CaptchaModel, add_captcha
from database.chat_table import ChatModel, add_chat, get_chat
from logs.logger import logger
from utils.emoji_descriptions import EMOJI_DESCRIPTIONS
from utils.helpers import DeletionResult, delete_message_safe, get_chat_title
from utils.notifications import notify_owner_about_error
from utils.securify_logs import filter_sensitive_data
from utils.time_helpers import get_timestamp


CAPTCHA_PROMPTS = [
    "Выберите эмодзи:",
    "Найдите эмодзи:",
    "Укажите эмодзи:",
    "Выберите кнопку с эмодзи:",
    "Нажмите на эмодзи:",
    "Покажите эмодзи:",
]

_captcha_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
_pending_deletions: set[tuple[int, int]] = set()


def captcha_lock(user_id: int) -> asyncio.Lock:
    lock = _captcha_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _captcha_locks[user_id] = lock
    return lock


async def delete_captcha_message(
    bot: Bot, chat_id: int, message_id: int, *, notify: bool = True
) -> DeletionResult:
    context = f"chat_id={chat_id}, message_id={message_id}"
    try:
        return await delete_message_safe(bot, chat_id, message_id, log_context=context)
    except Exception as e:
        error = filter_sensitive_data(str(e))
        logger.error(f"[Captcha] Unexpected deletion error: {context}, error={error}")
        if notify:
            await notify_owner_about_error(bot, "captcha_delete_message_failed", chat_id, message_id, escape(error))
        return DeletionResult.RETRY


def queue_message_deletion(chat_id: int, message_id: int) -> None:
    _pending_deletions.add((chat_id, message_id))


async def retry_untracked_deletions(bot: Bot) -> None:
    for chat_id, message_id in tuple(_pending_deletions):
        if await delete_captcha_message(bot, chat_id, message_id, notify=False) is not DeletionResult.RETRY:
            _pending_deletions.discard((chat_id, message_id))


async def get_captcha_chat(message: Message) -> ChatModel | None:
    chat_id = message.chat.id
    chat = await get_chat(chat_id=chat_id)
    if chat is None:
        try:
            return await add_chat(chat_id=chat_id, chat_title=get_chat_title(message.chat))
        except IntegrityError:
            # Another user in the same chat may have registered it concurrently.
            chat = await get_chat(chat_id=chat_id)
            if chat is None:
                raise
    return chat


async def send_captcha(message: Message, bot: Bot, *, chat: ChatModel | None = None) -> CaptchaModel | None:
    if chat is None:
        chat = await get_captcha_chat(message)
    if chat is None or not chat.chat_captcha_enabled:
        return None

    chat_id = message.chat.id
    user_id = message.from_user.id
    rng = secrets.SystemRandom()
    emojis = rng.sample(settings.captcha_emojis, k=6)
    correct_emoji = rng.choice(emojis)

    builder = InlineKeyboardBuilder()
    for emoji in emojis:
        # Keep the existing payload shape within 64 bytes for 52-bit Telegram IDs.
        token = secrets.token_urlsafe(10)
        if emoji == correct_emoji:
            correct_token = token
        builder.button(text=emoji, callback_data=f"captcha:verify:{token}:{user_id}:{chat_id}")
    builder.adjust(3)

    prompt = random.choice(CAPTCHA_PROMPTS)
    description = EMOJI_DESCRIPTIONS.get(correct_emoji, correct_emoji)
    text = (
        "🔒 <b>Верификация</b>\n\n"
        f"{prompt} {description}\n"
        f"У вас есть {chat.chat_captcha_timeout} секунд."
    )

    try:
        captcha_message = await message.answer(
            text=text,
            reply_markup=builder.as_markup(),
            reply_parameters=ReplyParameters(message_id=message.message_id, allow_sending_without_reply=True),
        )
    except TelegramForbiddenError:
        return None

    expires_at = get_timestamp(datetime.now() + timedelta(seconds=chat.chat_captcha_timeout))
    try:
        return await add_captcha(
            captcha_user_id=user_id,
            captcha_chat_id=chat_id,
            captcha_expires_at=expires_at,
            captcha_payload=correct_token,
            captcha_message_id=captcha_message.message_id,
            captcha_correct_emoji=correct_emoji,
            captcha_user_message_id=message.message_id,
        )
    except Exception:
        result = await delete_captcha_message(bot, chat_id, captcha_message.message_id)
        if result is DeletionResult.RETRY:
            queue_message_deletion(chat_id, captcha_message.message_id)
        raise
