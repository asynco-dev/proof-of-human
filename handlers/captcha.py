from aiogram import F, Router
from aiogram.types import CallbackQuery

from database.captcha_verification import apply_captcha_answer
from logs.logger import logger
from tasks.cleanup import cleanup_captcha
from utils.captcha import captcha_lock
from utils.helpers import safe_callback_answer
from utils.securify_logs import filter_sensitive_data


captcha_router = Router()

ALERTS = {
    "missing": "❌ Капча не найдена или истекла",
    "expired": "❌ Время капчи истекло",
    "chat_missing": "❌ Чат не найден",
    "disabled": "❌ Капча отключена в этом чате",
    "exhausted": "❌ Превышен лимит попыток",
}


@captcha_router.callback_query(F.data.startswith("captcha:verify:"))
async def captcha_callback(callback: CallbackQuery) -> None:
    message = callback.message
    if message is None:
        await safe_callback_answer(callback, ALERTS["missing"], show_alert=True)
        return

    try:
        prefix, action, token, target_user, target_chat = (callback.data or "").split(":")
        if (prefix, action) != ("captcha", "verify") or not token:
            raise ValueError
        target_user, target_chat = int(target_user), int(target_chat)
    except ValueError:
        await safe_callback_answer(callback, "❌ Неверный формат данных", show_alert=True)
        return

    user_id = callback.from_user.id
    chat_id = message.chat.id
    if target_user != user_id or target_chat != chat_id:
        await safe_callback_answer(callback, "❌ Эта капча не для вас", show_alert=True)
        return

    try:
        async with captcha_lock(user_id):
            answer = await apply_captcha_answer(user_id, chat_id, message.message_id, token)
    except Exception as e:
        error = filter_sensitive_data(str(e))
        logger.error(f"[Captcha] Could not save answer: user_id={user_id}, chat_id={chat_id}, error={error}")
        await safe_callback_answer(callback, "❌ Ошибка капчи. Попробуйте ещё раз.", show_alert=True)
        return

    try:
        if answer.status == "verified":
            logger.info(f"[Captcha] User verified: user_id={user_id}, chat_id={chat_id}")
            await safe_callback_answer(callback, "✅ Верификация пройдена!")
        elif answer.status == "incorrect":
            await safe_callback_answer(callback, f"❌ Неправильно! Осталось попыток: {answer.remaining}")
        else:
            await safe_callback_answer(callback, ALERTS[answer.status], show_alert=True)
    finally:
        if callback.bot is not None:
            for captcha in answer.cleanup:
                await cleanup_captcha(callback.bot, captcha)
