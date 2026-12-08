from asyncio import Lock
from dataclasses import replace
from html import escape
from weakref import WeakValueDictionary

from aiogram import F, Router
from aiogram.exceptions import TelegramForbiddenError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import settings
from database.chat_table import ChatModel, get_chat, update_chat
from logs.logger import logger
from utils.helpers import is_admin, is_bot_admin, safe_callback_answer


settings_router = Router()
GROUP_TYPES = {"group", "supergroup"}
settings_locks: WeakValueDictionary[int, Lock] = WeakValueDictionary()


def render_settings(chat: ChatModel) -> str:
    title = escape(chat.chat_title or f"Chat {chat.chat_id}", quote=False)
    return (
        f"⚙️ <b>Настройки чата: {title}</b>\n\n"
        f"🔹 <b>Капча:</b> {'✅ Включена' if chat.chat_captcha_enabled else '❌ Выключена'}\n"
        f"🔹 <b>Таймаут:</b> {chat.chat_captcha_timeout} сек\n"
        f"🔹 <b>Попыток:</b> {chat.chat_max_attempts}"
    )


@settings_router.message(Command("settings"))
async def settings_command(message: Message) -> None:
    """Команда /settings (только для администраторов чата)."""
    chat = message.chat
    bot = message.bot
    if bot is None:
        return

    try:
        if chat.type not in GROUP_TYPES:
            await message.answer("Эта команда работает только в группах и супергруппах.")
            return

        if not await is_bot_admin(bot=bot, chat_id=chat.id):
            await message.answer(settings.bot_not_admin_message)
            return

        if message.sender_chat is not None:
            # Telegram uses the group's identity for commands sent by its anonymous admins.
            user_is_admin = message.sender_chat.id == chat.id
        else:
            user_is_admin = message.from_user is not None and await is_admin(
                user_id=message.from_user.id, chat_id=chat.id, bot=bot
            )

        if not user_is_admin:
            await message.answer("Эта команда доступна только администраторам чата.")
            return

        chat_data = await get_chat(chat_id=chat.id)
        if chat_data is None:
            await message.answer("Чат не найден в базе данных.")
            return

        await message.answer(render_settings(chat_data), reply_markup=get_settings_keyboard(chat.id))
    except TelegramForbiddenError:
        pass
    except Exception as e:
        logger.error(f"[Settings] Error opening settings for chat {chat.id}: {e}")


def get_settings_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔔 Вкл/Выкл капчу", callback_data=f"settings:toggle_captcha:{chat_id}")
    builder.button(text="⏱️ Таймаут", callback_data=f"settings:timeout:{chat_id}")
    builder.button(text="🔢 Попытки", callback_data=f"settings:attempts:{chat_id}")
    builder.button(text="🗑️ Удалить", callback_data=f"settings:delete:{chat_id}")
    builder.adjust(1)
    return builder.as_markup()


def get_timeout_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    for timeout in settings.captcha_timeout_options:
        builder.button(
            text=f"{timeout // 60} мин" if timeout >= 60 and timeout % 60 == 0 else f"{timeout} сек",
            callback_data=f"settings:set_timeout:{chat_id}:{timeout}"
        )

    builder.adjust(2)
    builder.row(InlineKeyboardButton(text="🔙 Назад", callback_data=f"settings:main:{chat_id}"))
    return builder.as_markup()


def get_attempts_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    for attempts in settings.max_attempts_options:
        attempt_word = "попытка" if attempts == 1 else "попытки" if attempts <= 4 else "попыток"
        builder.button(
            text=f"{attempts} {attempt_word}",
            callback_data=f"settings:set_attempts:{chat_id}:{attempts}"
        )

    builder.adjust(2)
    builder.row(InlineKeyboardButton(text="🔙 Назад", callback_data=f"settings:main:{chat_id}"))
    return builder.as_markup()


def parse_settings_action(data: str, chat_id: int) -> tuple[str, int | None] | None:
    parts = data.split(":")
    if len(parts) < 3:
        return None
    prefix, action, target_chat, *values = parts
    if prefix != "settings" or target_chat != str(chat_id):
        return None

    if action in {"toggle_captcha", "timeout", "attempts", "main", "delete"}:
        return (action, None) if not values else None

    if action == "set_timeout":
        options = settings.captcha_timeout_options
    elif action == "set_attempts":
        options = settings.max_attempts_options
    else:
        return None

    if len(values) == 1:
        for option in options:
            if values[0] == str(option):
                return action, option
    return None


@settings_router.callback_query(F.data.startswith("settings:"))
async def settings_callback(callback: CallbackQuery) -> None:
    message = callback.message
    bot = callback.bot
    data = callback.data
    if (
        bot is None
        or not isinstance(message, Message)
        or message.chat.type not in GROUP_TYPES
        or message.message_id <= 0
        or message.from_user is None
        or message.from_user.id != bot.id
        or data is None
    ):
        await safe_callback_answer(callback, "❌ Кнопка настроек недоступна", show_alert=True)
        return

    chat_id = message.chat.id
    selection = parse_settings_action(data, chat_id)
    if selection is None or message.reply_markup is None or not any(
        button.callback_data == data
        for row in message.reply_markup.inline_keyboard
        for button in row
    ):
        await safe_callback_answer(callback, "❌ Кнопка настроек недоступна", show_alert=True)
        return

    if not await is_bot_admin(bot=bot, chat_id=chat_id):
        await safe_callback_answer(callback, "❌ Бот не является администратором этого чата", show_alert=True)
        return
    if not await is_admin(user_id=callback.from_user.id, chat_id=chat_id, bot=bot):
        await safe_callback_answer(callback, "❌ Только для администраторов", show_alert=True)
        return

    # Keep each chat's read, write and menu refresh in order.
    async with settings_locks.setdefault(chat_id, Lock()):
        await apply_settings_action(callback, message, *selection)


async def apply_settings_action(
    callback: CallbackQuery, message: Message, action: str, value: int | None
) -> None:
    chat_id = message.chat.id
    notice = ""
    try:
        chat = await get_chat(chat_id=chat_id)
        if chat is not None:
            if action == "toggle_captcha":
                enabled = 0 if chat.chat_captcha_enabled else 1
                await update_chat(field="chat_captcha_enabled", data=enabled, chat_id=chat_id)
                chat = replace(chat, chat_captcha_enabled=enabled)
                notice = f"✅ Капча {'включена' if enabled else 'выключена'}"
            elif action == "set_timeout" and value is not None:
                await update_chat(field="chat_captcha_timeout", data=value, chat_id=chat_id)
                chat = replace(chat, chat_captcha_timeout=value)
                notice = f"✅ Таймаут: {value} сек"
            elif action == "set_attempts" and value is not None:
                await update_chat(field="chat_max_attempts", data=value, chat_id=chat_id)
                chat = replace(chat, chat_max_attempts=value)
                notice = f"✅ Макс. попыток: {value}"
    except Exception as e:
        logger.error(f"[Settings] Database error for {action} in chat {chat_id}: {e}")
        await safe_callback_answer(callback, "❌ Не удалось загрузить или сохранить настройки", show_alert=True)
        return

    if chat is None:
        await safe_callback_answer(callback, "❌ Чат не найден", show_alert=True)
        return

    try:
        if action == "delete":
            await message.delete()
        elif action == "timeout":
            await message.edit_reply_markup(reply_markup=get_timeout_keyboard(chat_id))
        elif action == "attempts":
            await message.edit_reply_markup(reply_markup=get_attempts_keyboard(chat_id))
        elif action == "main":
            await message.edit_reply_markup(reply_markup=get_settings_keyboard(chat_id))
        else:
            await message.edit_text(render_settings(chat), reply_markup=get_settings_keyboard(chat_id))
    except Exception as e:
        logger.error(f"[Settings] Error updating menu for {action} in chat {chat_id}: {e}")
        error = "⚠️ Настройки сохранены, но меню не обновилось" if notice else "❌ Не удалось обновить меню"
        await safe_callback_answer(callback, error, show_alert=True)
        return

    await safe_callback_answer(callback, notice)
