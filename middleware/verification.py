from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot
from aiogram.enums import ChatMemberStatus, ContentType
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import Message, TelegramObject
from aiosqlite import IntegrityError

from database.captcha_table import get_captchas_for_user
from database.user_table import add_user, get_user
from logs.logger import logger
from tasks.cleanup import cleanup_captcha
from utils.captcha import captcha_lock, delete_captcha_message, get_captcha_chat, queue_message_deletion, send_captcha
from utils.helpers import DeletionResult
from utils.securify_logs import filter_sensitive_data
from utils.time_helpers import get_timestamp, is_expired

SERVICE_CONTENT_TYPES = {
    ContentType.NEW_CHAT_MEMBERS,
    ContentType.LEFT_CHAT_MEMBER,
    ContentType.PINNED_MESSAGE,
    ContentType.NEW_CHAT_TITLE,
    ContentType.NEW_CHAT_PHOTO,
    ContentType.DELETE_CHAT_PHOTO,
    ContentType.GROUP_CHAT_CREATED,
    ContentType.SUPERGROUP_CHAT_CREATED,
    ContentType.CHANNEL_CHAT_CREATED,
    ContentType.MIGRATE_TO_CHAT_ID,
    ContentType.MIGRATE_FROM_CHAT_ID,
    ContentType.VIDEO_CHAT_SCHEDULED,
    ContentType.VIDEO_CHAT_STARTED,
    ContentType.VIDEO_CHAT_ENDED,
    ContentType.VIDEO_CHAT_PARTICIPANTS_INVITED,
    ContentType.FORUM_TOPIC_CREATED,
    ContentType.FORUM_TOPIC_EDITED,
    ContentType.FORUM_TOPIC_CLOSED,
    ContentType.FORUM_TOPIC_REOPENED,
    ContentType.GENERAL_FORUM_TOPIC_HIDDEN,
    ContentType.GENERAL_FORUM_TOPIC_UNHIDDEN,
}


ADMIN_STATUSES = {ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR}


class VerificationMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Message) or event.content_type in SERVICE_CONTENT_TYPES:
            return await handler(event, data)

        chat = event.chat
        user = event.from_user
        bot = data.get("bot")
        if bot is None or chat.type == "private" or user is None or user.is_bot:
            return await handler(event, data)
        if event.is_automatic_forward or (event.sender_chat and (
            event.sender_chat.type == "channel" or event.sender_chat.id == chat.id
        )):
            return await handler(event, data)

        try:
            bot_member = await bot.get_chat_member(chat_id=chat.id, user_id=bot.id)
            bot_is_admin = bot_member.status in ADMIN_STATUSES
            lacks_delete_rights = (
                chat.type == "supergroup"
                and bot_member.status == ChatMemberStatus.ADMINISTRATOR
                and not bot_member.can_delete_messages
            )
            member = None
            if bot_is_admin and not lacks_delete_rights:
                member = await bot.get_chat_member(chat_id=chat.id, user_id=user.id)
        except TelegramForbiddenError:
            return
        except Exception as e:
            logger.error(f"[Verification] Could not check chat membership: chat_id={chat.id}, "
                         f"error={filter_sensitive_data(str(e))}")
            return await handler(event, data)

        if not bot_is_admin and not (event.text and event.text.startswith(("/start", "/settings"))):
            return
        if member is None or member.status in ADMIN_STATUSES:
            return await handler(event, data)

        async with captcha_lock(user.id):
            should_handle = await self._verify_message(event, bot)
        if should_handle:
            return await handler(event, data)

    async def _verify_message(self, message: Message, bot: Bot) -> bool:
        chat = message.chat
        user = message.from_user
        db_user = await get_user(user_id=user.id)
        if db_user is None:
            try:
                db_user = await add_user(
                    user_id=user.id,
                    user_username=user.username or "",
                    user_name=user.full_name,
                    user_first_seen_at=get_timestamp(),
                    user_language=user.language_code or "",
                    user_is_premium=int(bool(user.is_premium)),
                )
            except IntegrityError:
                db_user = await get_user(user_id=user.id)
                if db_user is None:
                    raise

        if db_user.user_status == 1:
            return True

        db_chat = await get_captcha_chat(message)
        if db_chat is None or not db_chat.chat_captcha_enabled:
            return True

        captchas = await get_captchas_for_user(captcha_user_id=user.id, captcha_chat_id=chat.id)
        expired = [captcha for captcha in captchas if is_expired(captcha.captcha_expires_at)]
        has_active = len(expired) < len(captchas)
        if has_active:
            result = await delete_captcha_message(bot, chat.id, message.message_id)
            if result is DeletionResult.RETRY:
                queue_message_deletion(chat.id, message.message_id)
        else:
            try:
                await send_captcha(message, bot, chat=db_chat)
            except Exception as e:
                error = filter_sensitive_data(str(e))
                logger.error(f"[Verification] Could not issue captcha: user_id={user.id}, chat_id={chat.id}, error={error}")

        for captcha in expired:
            await cleanup_captcha(bot, captcha)
        return False
