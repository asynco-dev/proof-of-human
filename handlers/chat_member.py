from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramForbiddenError
from aiogram.filters import ChatMemberUpdatedFilter, IS_MEMBER, IS_NOT_MEMBER
from aiogram.handlers import ChatMemberHandler
from aiogram.types import ChatMemberUpdated
from aiosqlite import Error, IntegrityError

from config import settings
from database.chat_table import add_chat, get_chat
from database.user_table import add_user, get_user
from logs.logger import logger
from utils.helpers import get_chat_title
from utils.time_helpers import get_timestamp


chat_member_router = Router()
group_chat = F.chat.type.in_({"group", "supergroup"})


@chat_member_router.my_chat_member(group_chat, ChatMemberUpdatedFilter(IS_NOT_MEMBER >> IS_MEMBER))
class BotAddedHandler(ChatMemberHandler):
    """Обработчик добавления или возвращения бота в чат."""

    async def handle(self) -> None:
        event: ChatMemberUpdated = self.event
        bot = event.bot
        chat_id = event.chat.id
        chat_title = get_chat_title(event.chat)

        try:
            existing_chat = await get_chat(chat_id=chat_id)
            if existing_chat is None:
                await add_chat(chat_id=chat_id, chat_title=chat_title)
        except IntegrityError as e:
            # Another join update may have registered the same chat.
            existing_chat = await get_chat(chat_id=chat_id)
            if existing_chat is None:
                logger.error(f"[ChatMember] Failed to register chat {chat_id}: {e}")
                return
        except (Error, RuntimeError) as e:
            logger.error(f"[ChatMember] Failed to register chat {chat_id}: {e}")
            return

        title = escape(chat_title, quote=False)
        timestamp = get_timestamp(event.date)
        if existing_chat is not None:
            notification = (
                "🔄 <b>Бот возвращен в чат</b>\n"
                f"📌 <b>Chat ID:</b> {chat_id}\n"
                f"📝 <b>Название:</b> {title}\n"
                f"🕐 <b>Дата:</b> {timestamp}\n"
                "✅ Настройки сохранены"
            )
            welcome = "👋 Бот вернулся! Все настройки сохранены."
        else:
            username = event.chat.username
            chat_link = f"https://t.me/{escape(username, quote=False)}" if username else "Нет ссылки"
            notification = (
                "🔔 <b>Бот добавлен в чат</b>\n"
                f"📌 <b>Chat ID:</b> {chat_id}\n"
                f"📝 <b>Название:</b> {title}\n"
                f"👥 <b>Тип:</b> {event.chat.type}\n"
                f"🔗 <b>Ссылка:</b> {chat_link}\n"
                f"🕐 <b>Дата:</b> {timestamp}"
            )
            welcome = settings.welcome_message

        try:
            await bot.send_message(chat_id=settings.owner_id, text=notification)
        except Exception as e:
            logger.error(f"[ChatMember] Error sending notification to owner: {e}")

        try:
            await bot.send_message(chat_id=chat_id, text=welcome)
        except TelegramForbiddenError:
            pass
        except Exception as e:
            logger.error(f"[ChatMember] Error sending welcome message: {e}")


@chat_member_router.chat_member(group_chat, ChatMemberUpdatedFilter(IS_NOT_MEMBER >> IS_MEMBER))
class UserAddedHandler(ChatMemberHandler):
    """Обработчик добавления пользователя в чат."""

    async def handle(self) -> None:
        event: ChatMemberUpdated = self.event
        user = event.new_chat_member.user
        if user.is_bot:
            return

        try:
            if await get_user(user_id=user.id) is None:
                await add_user(
                    user_id=user.id,
                    user_username=user.username or "",
                    user_name=user.full_name,
                    user_first_seen_at=get_timestamp(),
                    user_language=user.language_code or ""
                )
        except IntegrityError:
            # The same user may have been registered in another chat or via /start.
            pass
        except (Error, RuntimeError) as e:
            logger.error(f"[ChatMember] Failed to register user {user.id}: {e}")


@chat_member_router.my_chat_member(group_chat, ChatMemberUpdatedFilter(IS_MEMBER >> IS_NOT_MEMBER))
class BotKickedHandler(ChatMemberHandler):
    """Обработчик удаления бота из чата."""

    async def handle(self) -> None:
        event: ChatMemberUpdated = self.event
        chat_title = escape(get_chat_title(event.chat), quote=False)
        timestamp = get_timestamp(event.date)
        notification = (
            "👋 <b>Бот удален из чата</b>\n"
            f"📌 <b>Chat ID:</b> {event.chat.id}\n"
            f"📝 <b>Название:</b> {chat_title}\n"
            f"🕐 <b>Дата:</b> {timestamp}\n"
            "ℹ️ Настройки сохранены в базе данных"
        )

        try:
            await event.bot.send_message(chat_id=settings.owner_id, text=notification)
        except Exception as e:
            logger.error(f"[ChatMember] Error sending notification to owner: {e}")
