import asyncio
import os
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, DeleteMessage, EditMessageText, SendDocument
from aiogram.types import Update

BOT_ID = 700001
OWNER_ID = 700002
MEMBER_ID = 700003
GROUP_ID = -100500
STAMP = 1700000000
TOKEN = f"{BOT_ID}:synthetic_token"

with patch.dict(os.environ, {"BOT_TOKEN": TOKEN, "BOT_USERNAME": "test_defender_bot", "OWNER_ID": str(OWNER_ID)}):
    from database.chat_table import ChatModel
    from handlers import chat_member, owner, settings, start


def telegram_user(user_id):
    return {"id": user_id, "is_bot": user_id == BOT_ID, "first_name": "Test"}


def telegram_chat(chat_id=GROUP_ID, kind="supergroup"):
    return {"id": chat_id, "type": kind, "title": "<b>Test & chat</b>", "username": "test<&"}


def telegram_message(chat, sender=BOT_ID, **fields):
    message = {"message_id": 50, "date": STAMP, "chat": chat, **fields}
    if sender is not None:
        message["from"] = telegram_user(sender)
    return message


def keyboard_for(data):
    return {"inline_keyboard": [[{"text": "Test action", "callback_data": data}]]}


class AdminHandlersTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = Bot(TOKEN)
        self.addAsyncCleanup(self.bot.session.close)
        self.transport = self.start_patch(Bot, "__call__", AsyncMock(return_value=True))
        self.start_patch(owner.settings, "owner_id", OWNER_ID)

    def start_patch(self, target, attribute, replacement):
        patcher = patch.object(target, attribute, replacement)
        self.addCleanup(patcher.stop)
        return patcher.start()

    async def dispatch(self, router, **event):
        update = Update.model_validate({"update_id": 1, **event}, context={"bot": self.bot})
        await router.propagate_event(
            update_type=update.event_type,
            event=update.event,
            bot=self.bot,
        )

    async def click(self, router, data, message, actor_id=OWNER_ID):
        await self.dispatch(router, callback_query={
            "id": "query",
            "chat_instance": "chat-instance",
            "from": telegram_user(actor_id),
            "data": data,
            "message": message,
        })

    def requests(self):
        return [call.args[0] for call in self.transport.await_args_list]

    def assert_alert(self):
        requests = self.requests()
        self.assertEqual(len(requests), 1)
        self.assertIsInstance(requests[0], AnswerCallbackQuery)
        self.assertTrue(requests[0].show_alert)

    async def test_settings_rejects_bad_payloads_or_message_identity(self):
        bot_admin = self.start_patch(settings, "is_bot_admin", AsyncMock(return_value=True))
        get_chat = self.start_patch(settings, "get_chat", AsyncMock())
        update_chat = self.start_patch(settings, "update_chat", AsyncMock())
        valid = f"settings:delete:{GROUP_ID}"
        cases = [
            ("settings:", {}),
            ("settings:delete:not-a-chat", {}),
            ("settings:delete:-100600", {}),
            (valid + ":extra", {}),
            (f"settings:unknown:{GROUP_ID}", {}),
            (f"settings:set_timeout:{GROUP_ID}", {}),
            (f"settings:set_timeout:{GROUP_ID}:9999", {}),
            (f"settings:set_attempts:{GROUP_ID}:1:2", {}),
            (f"settings:set_attempts:{GROUP_ID}:02", {}),
            (valid, {"sender": MEMBER_ID}),
            (valid, {"date": 0}),
            (valid, {"message_id": 0}),
            (valid, {"reply_markup": keyboard_for(f"settings:main:{GROUP_ID}")}),
        ]
        for data, overrides in cases:
            with self.subTest(data=data, overrides=overrides):
                self.transport.reset_mock()
                fields = {"reply_markup": keyboard_for(data), **overrides}
                await self.click(settings.settings_router, data, telegram_message(telegram_chat(), **fields))
                self.assert_alert()
        bot_admin.assert_not_awaited()
        get_chat.assert_not_awaited()
        update_chat.assert_not_awaited()

    async def test_settings_requires_current_bot_and_user_admin_roles(self):
        get_chat = self.start_patch(settings, "get_chat", AsyncMock())
        get_member = self.start_patch(Bot, "get_chat_member", AsyncMock())
        data = f"settings:delete:{GROUP_ID}"
        message = telegram_message(telegram_chat(), reply_markup=keyboard_for(data))
        for bot_role, actor_role in [("member", "creator"), ("administrator", "member"), ("administrator", "left")]:
            with self.subTest(bot_role=bot_role, actor_role=actor_role):
                self.transport.reset_mock()
                get_member.side_effect = [SimpleNamespace(status=bot_role), SimpleNamespace(status=actor_role)]
                await self.click(settings.settings_router, data, message)
                self.assert_alert()
        get_chat.assert_not_awaited()

    async def test_settings_command_checks_sender_chat_and_escapes_title(self):
        stored = ChatModel(GROUP_ID, "<b>Stored & title</b>", 1, 10, 2)
        self.start_patch(settings, "get_chat", AsyncMock(return_value=stored))
        self.start_patch(settings, "is_bot_admin", AsyncMock(return_value=True))
        actor_admin = self.start_patch(settings, "is_admin", AsyncMock(return_value=True))
        for sender_chat, allowed in [(telegram_chat(-100600, "channel"), False), (telegram_chat(), True)]:
            self.transport.reset_mock()
            await self.dispatch(settings.settings_router, message=telegram_message(
                telegram_chat(), sender=MEMBER_ID, sender_chat=sender_chat, text="/settings"
            ))
            message = self.requests()[0]
            self.assertEqual(message.reply_markup is not None, allowed)
            if allowed:
                self.assertIn("&lt;b&gt;Stored &amp; title&lt;/b&gt;", message.text)
        actor_admin.assert_not_awaited()

    async def test_settings_applies_allowed_values_and_acknowledges_delete(self):
        stored = ChatModel(GROUP_ID, "<b>Stored & title</b>", 1, 10, 2)
        self.start_patch(settings, "get_chat", AsyncMock(return_value=stored))
        write_chat = self.start_patch(settings, "update_chat", AsyncMock())
        self.start_patch(settings, "is_bot_admin", AsyncMock(return_value=True))
        self.start_patch(settings, "is_admin", AsyncMock(return_value=True))
        for action, value, field, text in [
            ("set_timeout", 30, "chat_captcha_timeout", "30 сек"),
            ("set_attempts", 3, "chat_max_attempts", "<b>Попыток:</b> 3"),
        ]:
            self.transport.reset_mock()
            data = f"settings:{action}:{GROUP_ID}:{value}"
            await self.click(settings.settings_router, data,
                             telegram_message(telegram_chat(), reply_markup=keyboard_for(data)))
            write_chat.assert_awaited_with(field=field, data=value, chat_id=GROUP_ID)
            edited, answer = self.requests()
            self.assertIsInstance(edited, EditMessageText)
            self.assertIn(text, edited.text)
            self.assertIn("&lt;b&gt;Stored &amp; title&lt;/b&gt;", edited.text)
            self.assertIsInstance(answer, AnswerCallbackQuery)
        self.transport.reset_mock()
        data = f"settings:delete:{GROUP_ID}"
        await self.click(settings.settings_router, data, telegram_message(telegram_chat(), reply_markup=keyboard_for(data)))
        deleted, answer = self.requests()
        self.assertIsInstance(deleted, DeleteMessage)
        self.assertIsInstance(answer, AnswerCallbackQuery)

    async def test_simultaneous_toggles_read_and_render_in_order(self):
        stored = ChatModel(GROUP_ID, "Title", 1, 10, 2)

        async def write_chat(field, data, chat_id):
            nonlocal stored
            await asyncio.sleep(0)
            stored = replace(stored, **{field: data})

        self.start_patch(settings, "get_chat", AsyncMock(side_effect=lambda **_: stored))
        self.start_patch(settings, "update_chat", AsyncMock(side_effect=write_chat))
        self.start_patch(settings, "is_bot_admin", AsyncMock(return_value=True))
        self.start_patch(settings, "is_admin", AsyncMock(return_value=True))
        data = f"settings:toggle_captcha:{GROUP_ID}"
        message = telegram_message(telegram_chat(), reply_markup=keyboard_for(data))
        await asyncio.gather(
            self.click(settings.settings_router, data, message),
            self.click(settings.settings_router, data, message),
        )
        edits = [request.text for request in self.requests() if isinstance(request, EditMessageText)]
        self.assertEqual(stored.chat_captcha_enabled, 1)
        self.assertIn("❌ Выключена", edits[0])
        self.assertIn("✅ Включена", edits[1])

    async def test_bot_join_return_and_ban_send_one_notice_without_touching_users(self):
        stored = ChatModel(GROUP_ID, "Saved", 0, 120, 5)
        self.start_patch(chat_member, "get_chat", AsyncMock(side_effect=[None, stored]))
        add_chat = self.start_patch(chat_member, "add_chat", AsyncMock())
        get_user = self.start_patch(chat_member, "get_user", AsyncMock())
        add_user = self.start_patch(chat_member, "add_user", AsyncMock())
        bot_user = telegram_user(BOT_ID)
        admin = {
            "status": "administrator", "user": bot_user,
            **dict.fromkeys((
                "can_be_edited", "is_anonymous", "can_manage_chat", "can_delete_messages",
                "can_manage_video_chats", "can_restrict_members", "can_promote_members",
                "can_change_info", "can_invite_users", "can_post_stories", "can_edit_stories",
                "can_delete_stories",
            ), True),
        }
        left = {"status": "left", "user": bot_user}
        banned = {"status": "kicked", "user": bot_user, "until_date": 0}
        for old, new, wording, expected_requests in [
            (left, admin, "Бот добавлен", 2),
            (admin, banned, "Бот удален", 1),
            (banned, admin, "Бот возвращен", 2),
        ]:
            self.transport.reset_mock()
            await self.dispatch(chat_member.chat_member_router, my_chat_member={
                "chat": telegram_chat(),
                "date": STAMP,
                "from": telegram_user(OWNER_ID),
                "old_chat_member": old,
                "new_chat_member": new,
            })
            requests = self.requests()
            self.assertEqual(len(requests), expected_requests)
            self.assertEqual(requests[0].chat_id, OWNER_ID)
            self.assertIn(wording, requests[0].text)
            self.assertIn("&lt;b&gt;Test &amp; chat&lt;/b&gt;", requests[0].text)
            if old is left:
                self.assertIn("https://t.me/test&lt;&amp;", requests[0].text)
        add_chat.assert_awaited_once_with(chat_id=GROUP_ID, chat_title="<b>Test & chat</b>")
        get_user.assert_not_awaited()
        add_user.assert_not_awaited()

    async def test_owner_export_requires_owner_and_owner_private_panel(self):
        export = self.start_patch(owner, "export_database", AsyncMock())
        data = "owner:export_db"
        for actor_id, chat_id, kind, sender in [
            (MEMBER_ID, OWNER_ID, "private", BOT_ID),
            (OWNER_ID, MEMBER_ID, "private", BOT_ID),
            (OWNER_ID, GROUP_ID, "supergroup", BOT_ID),
            (OWNER_ID, OWNER_ID, "private", MEMBER_ID),
        ]:
            with self.subTest(actor=actor_id, chat=chat_id, sender=sender):
                self.transport.reset_mock()
                message = telegram_message(telegram_chat(chat_id, kind), sender, reply_markup=keyboard_for(data))
                await self.click(owner.owner_router, data, message, actor_id=actor_id)
                self.assert_alert()
        export.assert_not_awaited()

    async def test_owner_exports_standalone_snapshot_with_committed_wal_data(self):
        snapshots = []

        async def upload(request, **kwargs):
            if isinstance(request, SendDocument):
                self.assertEqual(request.chat_id, OWNER_ID)
                self.assertEqual(request.document.filename, "data.db")
                snapshot = Path(request.document.path)
                snapshots.append(snapshot)
                self.assertFalse(snapshot.with_name("data.db-wal").exists())
                with closing(sqlite3.connect(snapshot)) as exported:
                    self.assertEqual(exported.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(exported.execute("SELECT value FROM sample").fetchall(), [("committed",)])
            return True

        self.transport.side_effect = upload
        data = "owner:export_db"
        message = telegram_message(telegram_chat(OWNER_ID, "private"), reply_markup=keyboard_for(data))
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "live # db.sqlite"
            with closing(sqlite3.connect(db_path)) as source:
                source.execute("PRAGMA journal_mode=WAL")
                source.execute("CREATE TABLE sample (value TEXT)")
                source.execute("INSERT INTO sample VALUES ('committed')")
                source.commit()
                source.execute("INSERT INTO sample VALUES ('pending')")
                self.assertTrue(db_path.with_name(db_path.name + "-wal").exists())
                with patch.object(owner, "BASE_PATH", db_path):
                    await self.click(owner.owner_router, data, message)
        self.assertEqual(len(snapshots), 1)
        self.assertFalse(snapshots[0].exists())
        self.assertEqual([type(req) for req in self.requests()], [SendDocument, AnswerCallbackQuery])
        self.assertFalse(self.requests()[-1].show_alert)

    async def test_owner_export_failure_is_reported_without_creating_a_source(self):
        data = "owner:export_db"
        message = telegram_message(telegram_chat(OWNER_ID, "private"), reply_markup=keyboard_for(data))
        with TemporaryDirectory() as directory:
            absent = Path(directory) / "missing.db"
            with patch.object(owner, "BASE_PATH", absent):
                await self.click(owner.owner_router, data, message)
            self.assertFalse(absent.exists())
        self.assert_alert()
        self.assertNotIn("missing.db", self.requests()[0].text)

    async def test_owner_cleans_up_snapshot_after_upload_failure(self):
        snapshots = []

        async def fail_upload(request, **kwargs):
            if isinstance(request, SendDocument):
                snapshots.append(Path(request.document.path))
                raise RuntimeError("synthetic upload failure")
            return True

        self.transport.side_effect = fail_upload
        data = "owner:export_db"
        message = telegram_message(telegram_chat(OWNER_ID, "private"), reply_markup=keyboard_for(data))
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "live.db"
            with closing(sqlite3.connect(db_path)) as source:
                source.execute("CREATE TABLE sample (value TEXT)")
            with patch.object(owner, "BASE_PATH", db_path):
                await self.click(owner.owner_router, data, message)
        self.assertEqual(len(snapshots), 1)
        self.assertFalse(snapshots[0].parent.exists())
        answer = self.requests()[-1]
        self.assertIsInstance(answer, AnswerCallbackQuery)
        self.assertTrue(answer.show_alert)
        self.assertNotIn("synthetic upload failure", answer.text)

    async def test_start_ignores_missing_sender_and_handles_missing_bot_username(self):
        get_user = self.start_patch(start, "get_user", AsyncMock(return_value=object()))
        self.start_patch(Bot, "get_me", AsyncMock(return_value=SimpleNamespace(username=None)))
        chat = telegram_chat(MEMBER_ID, "private")
        await self.dispatch(start.start_router, message=telegram_message(chat, sender=None, text="/start"))
        get_user.assert_not_awaited()
        self.transport.assert_not_awaited()
        await self.dispatch(start.start_router, message=telegram_message(chat, sender=MEMBER_ID, text="/start"))
        get_user.assert_awaited_once_with(user_id=MEMBER_ID)
        self.assertIsNone(self.requests()[0].reply_markup)
