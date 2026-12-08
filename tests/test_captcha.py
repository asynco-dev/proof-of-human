import asyncio
from datetime import datetime, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import DeleteMessage
from aiogram.types import CallbackQuery, Chat, Message, User
from aiosqlite import connect

with patch.dict(os.environ, {
    "BOT_TOKEN": "123456:test-token",
    "BOT_USERNAME": "captcha_test_bot",
    "OWNER_ID": "123456",
}):
    from database import captcha_table, captcha_verification, chat_table, user_table
    from handlers.captcha import captcha_callback
    from middleware.verification import VerificationMiddleware
    from tasks.cleanup import cleanup_captcha, cleanup_expired_captchas
    from utils import captcha, helpers
    from utils.time_helpers import get_timestamp


USER = User(id=2**52 - 1, is_bot=False, first_name="<новый>")
CHAT = Chat(id=-(2**52 - 1), type="supergroup")
OTHER_CHAT = Chat(id=-202, type="supergroup")
BOT_ID = 123456


class CaptchaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = str(Path(temp.name) / "test.db")
        for module in (captcha_table, captcha_verification, chat_table, user_table):
            self.enterContext(patch.object(module, "BASE_PATH", self.database))
        self.enterContext(patch.object(captcha, "_pending_deletions", set()))
        self.enterContext(patch.object(helpers, "_delete_after", 0.0))
        for module in (captcha_table, chat_table, user_table):
            await module.create_db()
        await chat_table.add_chat(CHAT.id, "Test chat")
        self.bot = AsyncMock(spec=Bot)
        self.bot.id = BOT_ID
        self.bot.get_chat_member.side_effect = self.member
        self.bot.delete_message.return_value = True
        self.reply = self.enterContext(patch.object(Message, "answer", new_callable=AsyncMock))
        self.reply.return_value = self.message(100)
        self.answer = self.enterContext(patch.object(CallbackQuery, "answer", new_callable=AsyncMock))
        self.notify = self.enterContext(patch.object(captcha, "notify_owner_about_error", new_callable=AsyncMock))
        self.handler = AsyncMock()
        self.middleware = VerificationMiddleware()

    async def member(self, chat_id, user_id):
        if user_id == self.bot.id:
            return SimpleNamespace(status=ChatMemberStatus.ADMINISTRATOR, can_delete_messages=True)
        return SimpleNamespace(status=ChatMemberStatus.MEMBER)

    def message(self, message_id, chat=CHAT):
        return Message(message_id=message_id, date=datetime.now(), from_user=USER, chat=chat, text="Hi")

    def callback(self, message_id, token="right", *, message_chat=CHAT, target_chat=CHAT, user=USER):
        return CallbackQuery(
            id="query",
            from_user=user,
            chat_instance="test",
            message=self.message(message_id, message_chat),
            data=f"captcha:verify:{token}:{USER.id}:{target_chat.id}",
        ).as_(self.bot)

    async def add_user(self):
        await user_table.add_user(USER.id, "", USER.full_name, get_timestamp(), "")

    async def add_challenge(self, message_id=100, trigger_id=10, *, chat=CHAT, token="right", expired=False):
        expiry = datetime.now() + timedelta(minutes=-1 if expired else 1)
        return await captcha_table.add_captcha(
            USER.id, chat.id, get_timestamp(expiry), token, message_id, "🍎", trigger_id
        )

    async def send_message(self, message_id, chat=CHAT):
        return await self.middleware(self.handler, self.message(message_id, chat), {"bot": self.bot})

    def deleted(self):
        return [
            (call.kwargs["chat_id"], call.kwargs["message_id"])
            for call in self.bot.delete_message.await_args_list
        ]

    async def test_callback_matches_exact_message_and_preserves_its_trigger(self):
        await self.add_user()
        first = await self.add_challenge(100, 10, token="first")
        second = await self.add_challenge(101, 11, token="second")
        third = await self.add_challenge(102, 12, chat=OTHER_CHAT, token="third")

        await captcha_callback(self.callback(101, "second"))

        self.assertEqual((await user_table.get_user(USER.id)).user_status, 1)
        self.answer.assert_awaited_once_with(text="✅ Верификация пройдена!", show_alert=False)
        self.assertCountEqual(self.deleted(), [(CHAT.id, 100), (CHAT.id, 10), (CHAT.id, 101),
                                               (OTHER_CHAT.id, 102), (OTHER_CHAT.id, 12)])
        for challenge in (first, second, third):
            self.assertIsNone(await captcha_table.get_captcha(challenge.captcha_id))
        await self.send_message(13, OTHER_CHAT)
        self.handler.assert_awaited_once()

    async def test_rejects_wrong_chat_user_and_message(self):
        await self.add_user()
        challenge = await self.add_challenge()

        for callback in (
            self.callback(100, message_chat=OTHER_CHAT),
            self.callback(100, user=USER.model_copy(update={"id": 1})),
            self.callback(101),
        ):
            await captcha_callback(callback)

        self.assertEqual((await user_table.get_user(USER.id)).user_status, 0)
        self.assertEqual((await captcha_table.get_captcha(challenge.captcha_id)).captcha_attempts, 0)
        self.bot.delete_message.assert_not_awaited()
        self.assertEqual(self.answer.await_count, 3)

    async def test_failed_write_rolls_back_status_and_challenge(self):
        await self.add_user()
        challenge = await self.add_challenge()
        async with connect(self.database) as db:
            await db.execute(
                "CREATE TRIGGER refuse_retirement BEFORE UPDATE OF captcha_expires_at ON captcha_table "
                "BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END"
            )
            await db.commit()

        await captcha_callback(self.callback(100))

        self.answer.assert_awaited_once_with(text="❌ Ошибка капчи. Попробуйте ещё раз.", show_alert=True)
        self.assertEqual((await user_table.get_user(USER.id)).user_status, 0)
        self.assertEqual(await captcha_table.get_captcha(challenge.captcha_id), challenge)
        self.bot.delete_message.assert_not_awaited()

    async def test_concurrent_wrong_answers_stop_at_limit(self):
        await self.add_user()
        challenge = await self.add_challenge()

        async def wrong():
            return await captcha_verification.apply_captcha_answer(USER.id, CHAT.id, 100, "wrong")

        a, b = await asyncio.gather(wrong(), wrong())
        self.assertCountEqual([a.status, b.status], ["incorrect", "exhausted"])
        await captcha_callback(self.callback(100))
        self.assertEqual((await user_table.get_user(USER.id)).user_status, 0)
        self.assertIsNone(await captcha_table.get_captcha(challenge.captcha_id))
        self.assertCountEqual(self.deleted(), [(CHAT.id, 100), (CHAT.id, 10)])

    async def test_success_retains_retry_state_for_failed_captcha_deletion(self):
        await self.add_user()
        challenge = await self.add_challenge()
        self.bot.delete_message.side_effect = [False, True]

        await captcha_callback(self.callback(100))
        self.assertEqual((await user_table.get_user(USER.id)).user_status, 1)
        expired, = await captcha_verification.get_expired_captchas()
        self.assertEqual(expired.captcha_user_message_id, 0)
        self.assertEqual(expired.captcha_id, challenge.captcha_id)

        await cleanup_captcha(self.bot, expired)
        self.assertEqual(self.deleted(), [(CHAT.id, 100), (CHAT.id, 100)])
        self.assertIsNone(await captcha_table.get_captcha(challenge.captcha_id))

    async def test_expired_callback_cleans_both_messages_without_expected_error_notification(self):
        await self.add_user()
        challenge = await self.add_challenge(expired=True)
        self.bot.delete_message.side_effect = [
            TelegramBadRequest(DeleteMessage(chat_id=CHAT.id, message_id=100), "message to delete not found"),
            True,
        ]

        await captcha_callback(self.callback(100))

        self.assertEqual(self.deleted(), [(CHAT.id, 100), (CHAT.id, 10)])
        self.assertIsNone(await captcha_table.get_captcha(challenge.captcha_id))
        self.notify.assert_not_awaited()
        self.answer.assert_awaited_once_with(text="❌ Время капчи истекло", show_alert=True)

    async def test_background_cleanup_deletes_both_messages(self):
        await self.add_user()
        challenge = await self.add_challenge(expired=True)
        stop = asyncio.Event()

        async def delete(chat_id, message_id):
            if message_id == 10:
                stop.set()
            return True

        self.bot.delete_message.side_effect = delete
        await asyncio.wait_for(cleanup_expired_captchas(self.bot, stop), timeout=2)
        self.assertEqual(self.deleted(), [(CHAT.id, 100), (CHAT.id, 10)])
        self.assertIsNone(await captcha_table.get_captcha(challenge.captcha_id))

    async def test_delete_rate_limit_defers_pending_cleanup(self):
        await self.add_user()
        challenge = await self.add_challenge(expired=True)
        rate_limit = TelegramRetryAfter(
            DeleteMessage(chat_id=CHAT.id, message_id=100), "flood control", retry_after=30
        )
        self.bot.delete_message.side_effect = [rate_limit, True, True]

        with patch.object(helpers, "monotonic", return_value=100) as clock:
            await cleanup_captcha(self.bot, challenge)
            clock.return_value = 129
            await cleanup_captcha(self.bot, challenge)
            self.assertEqual(self.deleted(), [(CHAT.id, 100)])
            self.assertIsNotNone(await captcha_table.get_captcha(challenge.captcha_id))

            clock.return_value = 130
            await cleanup_captcha(self.bot, challenge)
        self.assertEqual(self.deleted(), [(CHAT.id, 100), (CHAT.id, 100), (CHAT.id, 10)])
        self.assertIsNone(await captcha_table.get_captcha(challenge.captcha_id))
        self.notify.assert_not_awaited()

    async def test_untracked_deletion_is_retried_and_unexpected_error_is_reported(self):
        await self.add_user()
        await self.add_challenge()
        error = "Unexpected deletion error with <angle brackets> & ampersand"
        self.bot.delete_message.side_effect = [RuntimeError(error), True]

        await self.send_message(11)
        await captcha.retry_untracked_deletions(self.bot)

        self.assertEqual(self.deleted(), [(CHAT.id, 11), (CHAT.id, 11)])
        self.notify.assert_awaited_once_with(self.bot, "captcha_delete_message_failed", CHAT.id, 11, error)
        self.reply.assert_not_awaited()

    async def test_simultaneous_messages_issue_one_challenge_and_remove_followup(self):
        await asyncio.gather(self.send_message(10), self.send_message(11))

        challenge, = await captcha_table.get_captchas_for_user(USER.id, CHAT.id)
        followup_id = 11 if challenge.captcha_user_message_id == 10 else 10
        self.assertEqual(self.deleted(), [(CHAT.id, followup_id)])
        self.reply.assert_awaited_once()
        reply = self.reply.await_args.kwargs["reply_parameters"]
        self.assertEqual(reply.message_id, challenge.captcha_user_message_id)
        self.assertTrue(reply.allow_sending_without_reply)
        markup = self.reply.await_args.kwargs["reply_markup"]
        self.assertTrue(all(len(button.callback_data.encode()) <= 64
                            for row in markup.inline_keyboard for button in row))
        self.handler.assert_not_awaited()

    async def test_callback_waits_for_challenge_insert(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        real_add = captcha.add_captcha
        insert = {}

        async def slow_add(**kwargs):
            insert.update(kwargs)
            entered.set()
            await release.wait()
            return await real_add(**kwargs)

        with patch.object(captcha, "add_captcha", side_effect=slow_add):
            issuing = asyncio.create_task(self.send_message(10))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                accepting = asyncio.create_task(captcha_callback(self.callback(100, insert["captcha_payload"])))
                await asyncio.sleep(0)
                self.answer.assert_not_awaited()
            finally:
                release.set()
            await asyncio.gather(issuing, accepting)

        self.assertEqual((await user_table.get_user(USER.id)).user_status, 1)
        self.assertEqual(self.deleted(), [(CHAT.id, 100)])

    async def test_chat_admin_does_not_gain_global_verification(self):
        await self.add_user()
        await chat_table.add_chat(OTHER_CHAT.id, "Other chat")

        async def member(chat_id, user_id):
            if chat_id == CHAT.id and user_id == USER.id:
                return SimpleNamespace(status=ChatMemberStatus.ADMINISTRATOR)
            return await self.member(chat_id, user_id)

        self.bot.get_chat_member.side_effect = member
        await self.send_message(10)
        self.handler.assert_awaited_once()
        self.assertEqual((await user_table.get_user(USER.id)).user_status, 0)

        await self.send_message(11, OTHER_CHAT)
        self.reply.assert_awaited_once()
        self.assertEqual(self.handler.await_count, 1)

    async def test_failed_insert_retries_deletion_of_unsaved_prompt(self):
        self.bot.delete_message.side_effect = [False, True]
        with patch.object(captcha, "add_captcha", side_effect=RuntimeError("simulated insert failure")):
            await self.send_message(10)
        await captcha.retry_untracked_deletions(self.bot)

        self.assertEqual(await captcha_table.get_captchas_for_user(USER.id, CHAT.id), [])
        self.assertEqual(self.deleted(), [(CHAT.id, 100), (CHAT.id, 100)])

    async def test_no_delete_permission_leaves_message_and_handlers_available(self):
        self.bot.get_chat_member.return_value = SimpleNamespace(
            status=ChatMemberStatus.ADMINISTRATOR, can_delete_messages=False
        )
        self.bot.get_chat_member.side_effect = None

        await self.send_message(10)

        self.handler.assert_awaited_once()
        self.reply.assert_not_awaited()
        self.bot.delete_message.assert_not_awaited()

    async def test_disabled_passes_messages_through_and_rejects_existing_challenge(self):
        await self.add_user()
        await self.add_challenge()
        await chat_table.update_chat("chat_captcha_enabled", 0, CHAT.id)

        await self.send_message(11)
        await captcha_callback(self.callback(100))

        self.handler.assert_awaited_once()
        self.reply.assert_not_awaited()
        self.bot.delete_message.assert_not_awaited()
        self.assertEqual((await user_table.get_user(USER.id)).user_status, 0)
        self.answer.assert_awaited_once_with(text="❌ Капча отключена в этом чате", show_alert=True)
