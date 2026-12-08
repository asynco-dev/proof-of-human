from pathlib import Path
from tempfile import TemporaryDirectory

from aiogram import F, Router
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiosqlite import connect

from logs.logger import logger
from config import settings, BASE_PATH
from database.user_table import get_users_count, get_verified_count
from database.chat_table import get_chats_count
from database.captcha_table import get_captchas_count
from utils.helpers import safe_callback_answer


# ~~~~ ROUTER ~~~~
owner_router = Router()
OWNER_PANEL_TEXT = (
    "👑 <b>Панель владельца</b>\n\n"
    "Добро пожаловать! Выберите действие:"
)


# ~~~~ OWNER PANEL KEYBOARD ~~~~
def get_owner_keyboard() -> InlineKeyboardMarkup:
    """Создание клавиатуры панели владельца"""
    builder = InlineKeyboardBuilder()
    builder.button(text="📊 Статистика", callback_data="owner:stats")
    builder.button(text="📁 Экспорт БД", callback_data="owner:export_db")
    builder.adjust(1)
    return builder.as_markup()


# ~~~~ STATS KEYBOARD ~~~~
def get_stats_keyboard() -> InlineKeyboardMarkup:
    """Создание клавиатуры для статистики с кнопкой Назад"""
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 Назад", callback_data="owner:main")
    builder.adjust(1)
    return builder.as_markup()


# ~~~~ OWNER PANEL ~~~~
async def show_owner_panel(message: Message) -> None:
    """Показать панель владельца с inline keyboard"""
    if (
        message.chat.type == "private"
        and message.chat.id == settings.owner_id
        and message.from_user is not None
        and message.from_user.id == settings.owner_id
    ):
        await message.answer(text=OWNER_PANEL_TEXT, reply_markup=get_owner_keyboard())


async def export_database(message: Message) -> None:
    source_uri = Path(BASE_PATH).resolve().as_uri() + "?mode=ro"
    with TemporaryDirectory(prefix="proof-of-human-export-") as directory:
        snapshot = Path(directory) / "data.db"
        async with connect(source_uri, uri=True) as source, connect(snapshot) as target:
            await source.backup(target)

        await message.answer_document(
            document=FSInputFile(snapshot, filename="data.db"),
            caption="📁 Экспорт базы данных"
        )


# ~~~~ OWNER CALLBACK HANDLER ~~~~
@owner_router.callback_query(F.data.startswith("owner:"))
async def owner_callback(callback: CallbackQuery) -> None:
    """Обработка нажатий на кнопки панели владельца"""
    if callback.from_user.id != settings.owner_id:
        await safe_callback_answer(callback, "❌ Доступ запрещен", show_alert=True)
        return

    message = callback.message
    if (
        not isinstance(message, Message)
        or message.chat.type != "private"
        or message.chat.id != settings.owner_id
        or message.message_id <= 0
        or callback.bot is None
        or message.from_user is None
        or message.from_user.id != callback.bot.id
    ):
        await safe_callback_answer(callback, "❌ Откройте панель в личном чате с ботом", show_alert=True)
        return

    data = callback.data
    if data not in {"owner:stats", "owner:export_db", "owner:main"} or message.reply_markup is None or not any(
        button.callback_data == data
        for row in message.reply_markup.inline_keyboard
        for button in row
    ):
        await safe_callback_answer(callback, "❌ Кнопка панели недоступна", show_alert=True)
        return

    if data == "owner:export_db":
        try:
            await export_database(message)
        except Exception as e:
            logger.error(f"[Owner] Error exporting database: {e}")
            await safe_callback_answer(callback, "❌ Не удалось экспортировать базу данных", show_alert=True)
            return
        await safe_callback_answer(callback, "✅ База данных экспортирована")
        return

    try:
        if data == "owner:stats":
            total_users = await get_users_count()
            verified_users = await get_verified_count()
            total_chats = await get_chats_count()
            active_captchas = await get_captchas_count()
            text = (
                "📊 <b>Статистика бота</b>\n\n"
                f"👥 <b>Пользователей:</b> {total_users}\n"
                f"✅ <b>Верифицировано:</b> {verified_users}\n"
                f"💬 <b>Чатов:</b> {total_chats}\n"
                f"🔒 <b>Активных капч:</b> {active_captchas}"
            )
            await message.edit_text(text=text, reply_markup=get_stats_keyboard())
        else:
            await message.edit_text(text=OWNER_PANEL_TEXT, reply_markup=get_owner_keyboard())
    except Exception as e:
        logger.error(f"[Owner] Error updating panel: {e}")
        await safe_callback_answer(callback, "❌ Не удалось обновить панель", show_alert=True)
        return
    await safe_callback_answer(callback)
