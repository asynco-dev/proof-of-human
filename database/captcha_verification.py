from dataclasses import dataclass
from typing import Literal

from aiosqlite import connect

from config import BASE_PATH
from database.captcha_table import CaptchaModel
from utils.time_helpers import get_timestamp, is_expired


CAPTCHA_COLUMNS = (
    "captcha_id, captcha_user_id, captcha_chat_id, captcha_expires_at, captcha_payload, "
    "captcha_message_id, captcha_correct_emoji, captcha_user_message_id, captcha_attempts"
)


@dataclass
class CaptchaAnswer:
    status: Literal["missing", "expired", "chat_missing", "disabled", "verified", "exhausted", "incorrect"]
    cleanup: tuple[CaptchaModel, ...] = ()
    remaining: int = 0


async def apply_captcha_answer(user_id: int, chat_id: int, message_id: int, token: str) -> CaptchaAnswer:
    """Resolve one callback and commit its effects before any Telegram requests."""
    async with connect(BASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            f"SELECT {CAPTCHA_COLUMNS} FROM captcha_table "
            "WHERE captcha_user_id = ? AND captcha_chat_id = ? AND captcha_message_id = ?",
            (user_id, chat_id, message_id),
        )
        row = await cursor.fetchone()
        if row is None:
            return CaptchaAnswer("missing")

        captcha = CaptchaModel(*row)
        if is_expired(captcha.captcha_expires_at):
            return CaptchaAnswer("expired", (captcha,))

        cursor = await db.execute(
            "SELECT chat_captcha_enabled, chat_max_attempts FROM chat_table WHERE chat_id = ?", (chat_id,)
        )
        chat = await cursor.fetchone()
        if chat is None:
            return CaptchaAnswer("chat_missing")
        enabled, max_attempts = chat
        if not enabled:
            return CaptchaAnswer("disabled")

        attempts = captcha.captcha_attempts or 0
        if attempts < max_attempts and token == captcha.captcha_payload:
            cursor = await db.execute("UPDATE user_table SET user_status = 1 WHERE user_id = ?", (user_id,))
            if cursor.rowcount != 1:
                raise RuntimeError("Captcha user is missing")

            # An empty expiry retires the challenge while keeping its message IDs for retries.
            await db.execute("UPDATE captcha_table SET captcha_expires_at = '' WHERE captcha_user_id = ?", (user_id,))
            # The message associated with the solved challenge can stay in the chat.
            await db.execute(
                "UPDATE captcha_table SET captcha_user_message_id = 0 WHERE captcha_id = ?", (captcha.captcha_id,)
            )
            cursor = await db.execute(
                f"SELECT {CAPTCHA_COLUMNS} FROM captcha_table WHERE captcha_user_id = ?", (user_id,)
            )
            cleanup = tuple(CaptchaModel(*row) for row in await cursor.fetchall())
            await db.commit()
            return CaptchaAnswer("verified", cleanup)

        if attempts < max_attempts:
            attempts += 1
        if attempts >= max_attempts:
            await db.execute(
                "UPDATE captcha_table SET captcha_attempts = ?, captcha_expires_at = '' WHERE captcha_id = ?",
                (attempts, captcha.captcha_id),
            )
            await db.commit()
            return CaptchaAnswer("exhausted", (captcha,))

        await db.execute(
            "UPDATE captcha_table SET captcha_attempts = ? WHERE captcha_id = ?",
            (attempts, captcha.captcha_id),
        )
        await db.commit()
        return CaptchaAnswer("incorrect", remaining=max_attempts - attempts)


async def get_expired_captchas() -> list[CaptchaModel]:
    async with connect(BASE_PATH) as db:
        cursor = await db.execute(
            f"SELECT {CAPTCHA_COLUMNS} FROM captcha_table "
            "WHERE captcha_expires_at IS NULL OR captcha_expires_at <= ?",
            (get_timestamp(),),
        )
        return [CaptchaModel(*row) for row in await cursor.fetchall()]
