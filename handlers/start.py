from aiogram import Router
from aiogram.types import Message
from aiogram.filters import CommandStart
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiosqlite import Error, IntegrityError
from config import settings
from database.user_table import get_user, add_user
from handlers.owner import show_owner_panel
from utils.time_helpers import get_timestamp
from logs.logger import logger


# ~~~~ ROUTER ~~~~
start_router = Router()


# ~~~~ START COMMAND HANDLER ~~~~
@start_router.message(CommandStart())
async def start_command(message: Message) -> None:
    """Обработка команды /start (только в личных сообщениях)"""
    bot = message.bot
    if message.chat.type != "private" or message.from_user is None or bot is None:
        return

    user = message.from_user
    user_id = user.id
    if message.chat.id != user_id:
        return

    if user_id == settings.owner_id:
        await show_owner_panel(message=message)
        return

    try:
        if await get_user(user_id=user_id) is None:
            await add_user(
                user_id=user_id,
                user_username=user.username or "",
                user_name=user.full_name,
                user_first_seen_at=get_timestamp(),
                user_language=user.language_code or ""
            )
    except IntegrityError:
        # A concurrent start or join may have registered this user first.
        pass
    except (Error, RuntimeError) as e:
        logger.error(f"[Start] Failed to register user {user_id}: {e}")

    text = (
        "🤖 <b>Chat Defender Bot</b>\n\n"
        "Этот бот защищает чаты от спама с помощью глобальной верификации пользователей.\n\n"
        "🔹 <b>Возможности:</b>\n"
        "• Inline-капча для верификации\n"
        "• Глобальная база пользователей\n"
        "• Настройки для каждого чата\n\n"
        "🔸 Поддержка\n"
        "•  Писать: @asynco\n"
        "•  Код: https://github.com/Asyncod/proof-of-human\n\n"
        "Добавь бота в чат с правами на удаление сообщений 👇"
    )

    keyboard = None
    try:
        bot_info = await bot.get_me()
    except Exception as e:
        logger.error(f"[Start] Error looking up bot username: {e}")
    else:
        if bot_info.username:
            builder = InlineKeyboardBuilder()
            builder.button(
                text="➕ Добавить в группу",
                url=f"https://t.me/{bot_info.username}?startgroup=true"
            )
            keyboard = builder.as_markup()

    await message.answer(text=text, reply_markup=keyboard)
