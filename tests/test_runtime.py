import asyncio
from contextlib import redirect_stdout
import io
import logging
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Router
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import DeleteWebhook, GetMe, GetUpdates, SendMessage
from aiogram.types import Chat, User

SYNTHETIC_TOKEN = "777:synthetic-fixture"
CREDENTIALS = {
    "BOT_TOKEN": SYNTHETIC_TOKEN,
    "BOT_USERNAME": "synthetic_bot",
    "OWNER_ID": "10001",
}

with patch.dict(os.environ, CREDENTIALS):
    import main
    from logs.logger import StandardLogHandler, logger
    from utils import filter_sensitive_data, mask_tokens
    from utils.notifications import notify_owner_about_error


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CREDENTIALS))
        self.enterContext(patch.multiple(
            main.settings,
            bot_token=SYNTHETIC_TOKEN,
            bot_username=CREDENTIALS["BOT_USERNAME"],
            owner_id=int(CREDENTIALS["OWNER_ID"]),
        ))
        self.enterContext(patch.multiple(
            main,
            chat_member_router=Router(),
            start_router=Router(),
            settings_router=Router(),
            captcha_router=Router(),
            owner_router=Router(),
        ))
        self.bot = Bot(SYNTHETIC_TOKEN)
        self.addAsyncCleanup(self.bot.session.close)

    async def feed_failing_message(self, error):
        @main.start_router.message()
        async def fail(message):
            raise error

        dp = main.create_dispatcher()
        await dp.feed_raw_update(self.bot, {
            "update_id": 12,
            "message": {
                "message_id": 8,
                "date": 1,
                "chat": {"id": 25, "type": "private"},
                "text": "synthetic update",
            },
        })

    async def test_dispatcher_reports_escaped_error_and_safe_traceback(self):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(self.bot, "send_message", new_callable=AsyncMock) as send:
            await self.feed_failing_message(
                ValueError(f"bad <input> & value api_key='short test secret' {SYNTHETIC_TOKEN}")
            )

        send.assert_awaited_once()
        payload = send.await_args.kwargs
        self.assertEqual(payload["chat_id"], main.settings.owner_id)
        self.assertEqual(payload["parse_mode"], "HTML")
        self.assertIn("Chat ID: 25", payload["text"])
        self.assertIn("ValueError: bad &lt;input&gt; &amp; value", payload["text"])
        self.assertIn("Traceback", output.getvalue())
        self.assertIn("ValueError: bad <input> & value", output.getvalue())
        for text in (payload["text"], output.getvalue()):
            self.assertNotIn(SYNTHETIC_TOKEN, text)
            self.assertNotIn("short test secret", text)

    async def test_dispatcher_reports_forbidden_even_if_delivery_fails(self):
        output = io.StringIO()
        error = TelegramForbiddenError(SendMessage(chat_id=25, text="test"), "blocked <chat>")
        with redirect_stdout(output), patch.object(self.bot, "send_message", new_callable=AsyncMock) as send:
            send.side_effect = RuntimeError(f"delivery unavailable {SYNTHETIC_TOKEN}")
            await self.feed_failing_message(error)

        send.assert_awaited_once()
        self.assertIn("<b>Bot Kicked</b>", send.await_args.kwargs["text"])
        self.assertIn("&lt;chat&gt;", send.await_args.kwargs["text"])
        self.assertIn("TelegramForbiddenError", output.getvalue())
        self.assertIn("delivery unavailable", output.getvalue())
        self.assertNotIn(SYNTHETIC_TOKEN, output.getvalue())

    async def test_chat_error_notification_escapes_metadata_and_handles_missing_chat(self):
        with (
            patch.object(self.bot, "get_chat", new_callable=AsyncMock) as get_chat,
            patch.object(self.bot, "send_message", new_callable=AsyncMock) as send,
            redirect_stdout(io.StringIO()),
        ):
            get_chat.side_effect = [
                Chat(id=42, type="group", title="<Team & support>"),
                RuntimeError("chat unavailable"),
            ]
            for _ in range(2):
                await notify_owner_about_error(
                    self.bot, "test<tag>", 42, 7, f"<problem> {SYNTHETIC_TOKEN}"
                )

        self.assertEqual(send.await_count, 2)
        first, second = (call.kwargs["text"] for call in send.await_args_list)
        self.assertIn("&lt;Team &amp; support&gt;", first)
        self.assertIn("Chat 42", second)
        for text in (first, second):
            self.assertIn("test&lt;tag&gt;", text)
            self.assertIn("&lt;problem&gt;", text)
            self.assertNotIn(SYNTHETIC_TOKEN, text)

    async def test_polling_preserves_updates_and_closes_session_after_cleanup(self):
        dp = main.create_dispatcher()
        listening = asyncio.Event()
        requests = []

        async def make_request(bot, method, **kwargs):
            requests.append(method)
            if isinstance(method, GetMe):
                return User(id=777, is_bot=True, first_name="Test", username="synthetic_bot")
            if isinstance(method, GetUpdates):
                listening.set()
                await asyncio.Future()
            return True

        async def cleanup(bot, stop_event):
            await stop_event.wait()
            requests.append("cleanup")

        async def close():
            requests.append("close")

        with (
            patch.object(main, "Bot", return_value=self.bot),
            patch.object(main, "create_databases", new_callable=AsyncMock),
            patch.object(main, "create_dispatcher", return_value=dp),
            patch.object(main, "cleanup_expired_captchas", side_effect=cleanup),
            patch.object(self.bot.session, "make_request", side_effect=make_request),
            patch.object(self.bot.session, "close", side_effect=close) as session_close,
            redirect_stdout(io.StringIO()),
        ):
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(main.main())
                await asyncio.wait_for(listening.wait(), timeout=2)
                await asyncio.wait_for(dp.stop_polling(), timeout=2)
            session_close.assert_awaited_once()

        self.assertIsInstance(requests[0], GetMe)
        self.assertIsInstance(requests[1], DeleteWebhook)
        self.assertIs(requests[1].drop_pending_updates, False)
        self.assertEqual(sum(isinstance(method, GetMe) for method in requests), 1)
        notices = [method.text for method in requests if isinstance(method, SendMessage)]
        self.assertEqual(notices, ["🟢 Бот запущен\n🤖 @synthetic_bot", "🔴 Бот остановлен"])
        self.assertEqual(requests[-2:], ["cleanup", "close"])

    async def test_startup_error_closes_session_without_running_cleanup(self):
        with (
            patch.object(main, "Bot", return_value=self.bot),
            patch.object(main, "create_databases", new_callable=AsyncMock),
            patch.object(main, "cleanup_expired_captchas", new_callable=AsyncMock) as cleanup_task,
            patch.object(self.bot.session, "make_request", side_effect=RuntimeError("startup failed")),
            patch.object(self.bot.session, "close", new_callable=AsyncMock) as session_close,
        ):
            with self.assertRaisesRegex(RuntimeError, "startup failed"):
                await main.main()
        cleanup_task.assert_not_called()
        session_close.assert_awaited_once()


class ConsoleTests(unittest.TestCase):
    def test_console_redacts_standard_logs_and_exception_chains(self):
        output = io.StringIO()
        telegram_token = "12345678:" + "A" * 35
        with patch.dict(os.environ, CREDENTIALS), redirect_stdout(output):
            hidden_local = "synthetic-secret-from-locals"
            try:
                try:
                    raise ValueError(f"https://api.telegram.org/bot{telegram_token}/getMe")
                except ValueError as cause:
                    raise RuntimeError(f"outer credential {SYNTHETIC_TOKEN}") from cause
            except RuntimeError:
                logger.exception("fatal operation ({} bytes)", len(hidden_local))

            StandardLogHandler().handle(logging.LogRecord(
                "aiogram.dispatcher", logging.ERROR, __file__, 0,
                "retry failed: %s", ("Bearer synthetic-bearer",), None,
            ))

        console = output.getvalue()
        for secret in (SYNTHETIC_TOKEN, telegram_token, "synthetic-bearer", hidden_local):
            self.assertNotIn(secret, console)
        self.assertIn("RuntimeError: outer credential", console)
        self.assertIn("/getMe", console)
        self.assertIn("aiogram.dispatcher: retry failed", console)
        with patch.dict(os.environ, CREDENTIALS):
            self.assertNotIn("short key", filter_sensitive_data('Error: "secret_key": "short key"'))
            self.assertNotIn("F" * 32, mask_tokens("hash " + "F" * 32))

    def test_fatal_entry_point_exits_nonzero_with_redacted_traceback(self):
        program = """
import runpy
from unittest.mock import patch

from aiogram.client.session.aiohttp import AiohttpSession
import database.user_table

with (
    patch.object(AiohttpSession, "make_request", side_effect=AssertionError("unexpected API request")),
    patch.object(database.user_table, "create_db", side_effect=RuntimeError("fatal api_key=synthetic-private")),
):
    runpy.run_module("main", run_name="__main__")
"""
        result = subprocess.run(
            [sys.executable, "-c", program],
            cwd=Path(main.__file__).parent,
            env={**os.environ, **CREDENTIALS, "PYTHONUTF8": "1"},
            capture_output=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Fatal error", result.stdout)
        self.assertIn("RuntimeError: fatal", result.stdout)
        self.assertNotIn("synthetic-private", result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
