import asyncio

from aiogram import Bot

from database.captcha_table import CaptchaModel, delete_captcha, get_captcha
from database.captcha_verification import get_expired_captchas
from logs.logger import logger
from utils.captcha import captcha_lock, delete_captcha_message, retry_untracked_deletions
from utils.helpers import DeletionResult
from utils.securify_logs import filter_sensitive_data


async def cleanup_captcha(bot: Bot, captcha: CaptchaModel, *, notify: bool = True) -> None:
    retry = False
    for message_id in (captcha.captcha_message_id, captcha.captcha_user_message_id):
        if message_id:
            result = await delete_captcha_message(bot, captcha.captcha_chat_id, message_id, notify=notify)
            retry |= result is DeletionResult.RETRY

    if not retry:
        try:
            await delete_captcha(captcha_id=captcha.captcha_id)
        except Exception as e:
            error = filter_sensitive_data(str(e))
            logger.error(f"[Cleanup] Could not delete captcha record: captcha_id={captcha.captcha_id}, error={error}")


async def cleanup_expired_captchas(bot: Bot, stop_event: asyncio.Event) -> None:
    """Retry deletions for expired or retired CAPTCHA records until shutdown."""
    while not stop_event.is_set():
        try:
            await retry_untracked_deletions(bot)
            for captcha in await get_expired_captchas():
                if stop_event.is_set():
                    break
                async with captcha_lock(captcha.captcha_user_id):
                    # Verification can retire this row and preserve its triggering message.
                    current = await get_captcha(captcha_id=captcha.captcha_id)
                    if current is not None:
                        await cleanup_captcha(bot, current, notify=False)
        except Exception as e:
            logger.error(f"[Cleanup] Error in cleanup cycle: {filter_sensitive_data(str(e))}")

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=10)
        except asyncio.TimeoutError:
            pass
