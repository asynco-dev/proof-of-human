import asyncio
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


CAPTCHA_FIELDS = """
    captcha_user_id INTEGER,
    captcha_chat_id INTEGER,
    captcha_expires_at TEXT,
    captcha_payload TEXT,
    captcha_message_id INTEGER,
    captcha_correct_emoji TEXT,
    captcha_user_message_id INTEGER
"""
CAPTCHA_ROW = (11, -22, "2026-12-08 12:00:00", "test-payload", 41, "A", 40)


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {
            "BOT_TOKEN": "123456:synthetic-test-token",
            "BOT_USERNAME": "synthetic_test_bot",
            "OWNER_ID": "1",
        }):
            from database import captcha_table, chat_table, user_table

        cls.captcha = captcha_table
        cls.chat = chat_table
        cls.user = user_table

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "test.db"
        for table in (self.captcha, self.chat, self.user):
            self.enterContext(patch.object(table, "BASE_PATH", self.path))

    def sql(self, statement, parameters=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(statement, parameters).fetchall()

    def legacy_captcha_table(self, *, with_attempts=False):
        attempts = "captcha_attempts INTEGER DEFAULT 0," if with_attempts else ""
        self.sql(f"""
            CREATE TABLE captcha_table (
                {CAPTCHA_FIELDS}, {attempts}
                PRIMARY KEY (captcha_user_id, captcha_chat_id)
            )
        """)

    def current_captcha_table(self, table, *, with_attempts=True):
        attempts = ", captcha_attempts INTEGER DEFAULT 0" if with_attempts else ""
        self.sql(f"""
            CREATE TABLE {table} (
                captcha_id INTEGER PRIMARY KEY AUTOINCREMENT,
                {CAPTCHA_FIELDS}{attempts}
            )
        """)

    def assert_captcha_schema(self):
        primary_key = [
            name for _, name, _, _, _, pk in self.sql("PRAGMA table_info(captcha_table)") if pk
        ]
        self.assertEqual(primary_key, ["captcha_id"])
        index_columns = self.sql("PRAGMA index_info(idx_captcha_user_chat)")
        self.assertEqual([column[2] for column in index_columns], ["captcha_user_id", "captcha_chat_id"])
        self.assertFalse(self.sql("PRAGMA table_info(captcha_table_new)"))

    async def test_captcha_migration_creates_fresh_database(self):
        await self.captcha.migrate_captcha_table_v2()
        await self.captcha.create_db()
        await self.captcha.migrate_captcha_table()
        saved = await self.captcha.add_captcha(*CAPTCHA_ROW)
        self.assertEqual(saved.captcha_attempts, 0)
        self.assertEqual(await self.captcha.get_captcha(saved.captcha_id), saved)
        self.assert_captcha_schema()

    async def test_original_captcha_schema_with_leftover_staging_table(self):
        self.legacy_captcha_table()
        self.current_captcha_table("captcha_table_new")
        self.sql("CREATE INDEX legacy_payload_index ON captcha_table(captcha_payload)")
        self.sql("INSERT INTO captcha_table VALUES (?, ?, ?, ?, ?, ?, ?)", CAPTCHA_ROW)

        await self.captcha.migrate_captcha_table_v2()
        restored, = await self.captcha.get_captchas_for_user(11, -22)
        self.assertEqual(restored, self.captcha.CaptchaModel(restored.captcha_id, *CAPTCHA_ROW, 0))
        await self.captcha.migrate_captcha_table()
        await self.captcha.migrate_captcha_table_v2()
        self.assertEqual(await self.captcha.get_captchas_for_user(11, -22), [restored])
        self.assertTrue(self.sql("PRAGMA index_info(legacy_payload_index)"))

        added = await self.captcha.add_captcha(*CAPTCHA_ROW)
        self.assertGreater(added.captcha_id, restored.captcha_id)
        self.assert_captcha_schema()

    async def test_original_captcha_schema_without_staging_table(self):
        self.legacy_captcha_table()
        self.sql("INSERT INTO captcha_table VALUES (?, ?, ?, ?, ?, ?, ?)", CAPTCHA_ROW)

        await self.captcha.migrate_captcha_table_v2()
        restored, = await self.captcha.get_captchas_for_user(11, -22)
        self.assertEqual(restored, self.captcha.CaptchaModel(restored.captcha_id, *CAPTCHA_ROW, 0))
        self.assert_captcha_schema()

    async def test_legacy_migration_preserves_attempts_and_recovers_staged_rows(self):
        self.legacy_captcha_table(with_attempts=True)
        self.current_captcha_table("captcha_table_new")
        self.sql("INSERT INTO captcha_table VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*CAPTCHA_ROW, 7))
        self.sql("INSERT INTO captcha_table_new VALUES (20, ?, ?, ?, ?, ?, ?, ?, ?)", (*CAPTCHA_ROW, 1))
        staged_row = (*CAPTCHA_ROW[:3], "staged-payload", *CAPTCHA_ROW[4:])
        legacy_row = (13, *CAPTCHA_ROW[1:])
        self.sql("INSERT INTO captcha_table_new VALUES (21, ?, ?, ?, ?, ?, ?, ?, ?)", (*staged_row, 2))
        self.sql("INSERT INTO captcha_table VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*legacy_row, None))

        await self.captcha.migrate_captcha_table_v2()
        restored = self.sql("SELECT * FROM captcha_table ORDER BY captcha_id")
        self.assertEqual(restored, [(20, *CAPTCHA_ROW, 7), (21, *staged_row, 2), (22, *legacy_row, None)])
        self.assert_captcha_schema()

    async def test_staged_attempts_are_kept_when_legacy_schema_has_no_counter(self):
        self.legacy_captcha_table()
        self.current_captcha_table("captcha_table_new")
        self.sql("INSERT INTO captcha_table VALUES (?, ?, ?, ?, ?, ?, ?)", CAPTCHA_ROW)
        self.sql("INSERT INTO captcha_table_new VALUES (20, ?, ?, ?, ?, ?, ?, ?, ?)", (*CAPTCHA_ROW, 3))

        await self.captcha.migrate_captcha_table_v2()
        self.assertEqual(self.sql("SELECT * FROM captcha_table"), [(20, *CAPTCHA_ROW, 3)])
        self.assert_captcha_schema()

    async def test_current_migration_adds_missing_attempts_and_index_in_place(self):
        self.current_captcha_table("captcha_table", with_attempts=False)
        self.sql("INSERT INTO captcha_table VALUES (8, ?, ?, ?, ?, ?, ?, ?)", CAPTCHA_ROW)
        self.sql("INSERT INTO captcha_table VALUES (50, ?, ?, ?, ?, ?, ?, ?)", CAPTCHA_ROW)
        self.sql("DELETE FROM captcha_table WHERE captcha_id = 50")

        await asyncio.gather(*(self.captcha.migrate_captcha_table_v2() for _ in range(4)))
        self.assertEqual(await self.captcha.get_captcha(8), self.captcha.CaptchaModel(8, *CAPTCHA_ROW, 0))
        saved = await self.captcha.add_captcha(*CAPTCHA_ROW, captcha_attempts=4)
        await self.captcha.migrate_captcha_table_v2()
        self.assertEqual(saved.captcha_id, 51)
        self.assertEqual(await self.captcha.get_captcha(51), saved)
        self.assert_captcha_schema()

    async def test_staging_only_is_restored_with_existing_ids_and_sequence(self):
        self.current_captcha_table("captcha_table_new")
        self.sql("INSERT INTO captcha_table_new VALUES (31, ?, ?, ?, ?, ?, ?, ?, ?)", (*CAPTCHA_ROW, 5))
        self.sql("INSERT INTO captcha_table_new VALUES (50, ?, ?, ?, ?, ?, ?, ?, ?)", (*CAPTCHA_ROW, 0))
        self.sql("DELETE FROM captcha_table_new WHERE captcha_id = 50")

        await self.captcha.create_db()
        self.assertEqual(await self.captcha.get_captcha(31), self.captcha.CaptchaModel(31, *CAPTCHA_ROW, 5))
        self.assertEqual((await self.captcha.add_captcha(*CAPTCHA_ROW)).captcha_id, 51)
        self.assert_captcha_schema()

    async def test_current_table_recovers_staged_rows_with_id_collisions(self):
        self.current_captcha_table("captcha_table")
        self.current_captcha_table("captcha_table_new")
        distinct_row = (*CAPTCHA_ROW[:3], "colliding-payload", *CAPTCHA_ROW[4:])
        self.sql("INSERT INTO captcha_table VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)", (*CAPTCHA_ROW, 5))
        self.sql("INSERT INTO captcha_table VALUES (2, ?, ?, ?, ?, ?, ?, ?, ?)", (*CAPTCHA_ROW, 5))
        self.sql("INSERT INTO captcha_table_new VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)", (*CAPTCHA_ROW, 1))
        self.sql("INSERT INTO captcha_table_new VALUES (2, ?, ?, ?, ?, ?, ?, ?, ?)", (*distinct_row, 2))
        self.sql("INSERT INTO captcha_table_new VALUES (7, ?, ?, ?, ?, ?, ?, ?, ?)", (*CAPTCHA_ROW, 3))

        await self.captcha.migrate_captcha_table_v2()
        self.assertEqual(self.sql("SELECT * FROM captcha_table ORDER BY captcha_id"), [
            (1, *CAPTCHA_ROW, 5), (2, *CAPTCHA_ROW, 5), (7, *CAPTCHA_ROW, 3), (8, *distinct_row, 2),
        ])
        self.assert_captcha_schema()

    async def test_captcha_failed_index_rebuild_rolls_back_and_can_be_retried(self):
        self.legacy_captcha_table()
        self.current_captcha_table("captcha_table_new")
        self.sql("CREATE UNIQUE INDEX legacy_payload_index ON captcha_table(captcha_payload)")
        self.sql("INSERT INTO captcha_table VALUES (?, ?, ?, ?, ?, ?, ?)", CAPTCHA_ROW)
        staged_row = (12, *CAPTCHA_ROW[1:], 0)
        self.sql("INSERT INTO captcha_table_new VALUES (12, ?, ?, ?, ?, ?, ?, ?, ?)", staged_row)

        with self.assertRaises(sqlite3.IntegrityError):
            await self.captcha.migrate_captcha_table_v2()
        self.assertEqual(self.sql("SELECT * FROM captcha_table"), [CAPTCHA_ROW])
        self.assertEqual(self.sql("SELECT * FROM captcha_table_new"), [(12, *staged_row)])
        self.assertTrue(self.sql("PRAGMA index_info(legacy_payload_index)"))

        self.sql("UPDATE captcha_table_new SET captcha_payload = 'another-payload'")
        await self.captcha.migrate_captcha_table_v2()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM captcha_table"), [(2,)])
        self.assertTrue(self.sql("PRAGMA index_info(legacy_payload_index)"))
        self.assert_captcha_schema()

    async def test_captcha_count_only_includes_rows_expiring_after_now(self):
        await self.captcha.create_db()
        now = "2026-12-08 12:00:00"
        for expiry in ("2026-12-08 12:00:01", "2026-12-08 11:59:59", now, "", None):
            self.sql("INSERT INTO captcha_table (captcha_expires_at) VALUES (?)", (expiry,))

        with patch("utils.time_helpers.get_timestamp", return_value=now):
            self.assertEqual(await self.captcha.get_captchas_count(), 1)

    async def test_attempt_increments_return_their_own_updates(self):
        await self.captcha.create_db()
        saved = await self.captcha.add_captcha(*CAPTCHA_ROW)
        self.sql("UPDATE captcha_table SET captcha_attempts = NULL")

        results = await asyncio.gather(*(
            self.captcha.increment_captcha_attempts(saved.captcha_id) for _ in range(12)
        ))
        self.assertEqual(sorted(result.captcha_attempts for result in results), list(range(1, 13)))
        self.assertEqual((await self.captcha.get_captcha(saved.captcha_id)).captcha_attempts, 12)
        self.assertIsNone(await self.captcha.increment_captcha_attempts(-1))

    async def test_chat_and_user_migrations_preserve_legacy_values(self):
        self.sql("""
            CREATE TABLE chat_table (
                chat_id INTEGER PRIMARY KEY, chat_title TEXT,
                chat_captcha_enabled INTEGER DEFAULT 1, chat_captcha_timeout INTEGER DEFAULT 10
            )
        """)
        self.sql("""
            CREATE TABLE user_table (
                user_id INTEGER PRIMARY KEY, user_username TEXT, user_name TEXT,
                user_status INTEGER DEFAULT 0, user_first_seen_at TEXT, user_language TEXT
            )
        """)
        self.sql("INSERT INTO chat_table VALUES (-22, 'Existing chat', 0, 60)")
        self.sql("INSERT INTO user_table VALUES (11, 'old', 'Old name', 1, 'yesterday', 'en')")

        await self.chat.create_db()
        await self.user.create_db()
        await asyncio.gather(
            self.chat.migrate_chat_table(), self.chat.migrate_chat_table(),
            self.user.migrate_user_table(), self.user.migrate_user_table(),
        )
        self.assertEqual(await self.chat.get_chat(-22), self.chat.ChatModel(-22, "Existing chat", 0, 60, 2))
        self.assertEqual(
            await self.user.get_user(11),
            self.user.UserModel(11, "old", "Old name", 1, "yesterday", "en", None),
        )

    async def test_chat_and_user_schema_errors_are_visible(self):
        self.sql("CREATE VIEW chat_table AS SELECT 1 AS chat_id")
        self.sql("CREATE VIEW user_table AS SELECT 1 AS user_id")
        with self.assertRaises(sqlite3.OperationalError):
            await self.chat.migrate_chat_table()
        with self.assertRaises(sqlite3.OperationalError):
            await self.user.migrate_user_table()

    async def test_duplicate_chat_and_user_creation_preserves_saved_values(self):
        await self.chat.migrate_chat_table()
        await self.user.migrate_user_table()
        chats = await asyncio.gather(*(
            self.chat.add_chat(-22, str(i), i % 2, 60 + i, 2 + i) for i in range(12)
        ))
        users = await asyncio.gather(*(
            self.user.add_user(11, str(i), "Name", str(i), "en", i % 2) for i in range(12)
        ))
        self.assertEqual(chats, [chats[0]] * 12)
        self.assertEqual(users, [users[0]] * 12)
        self.assertEqual(await self.chat.get_chats_count(), 1)
        self.assertEqual(await self.user.get_users_count(), 1)

        await self.chat.update_chat("chat_captcha_timeout", 120, -22)
        await self.chat.update_chat("chat_captcha_timeout", 120, -22)
        await self.user.update_user("user_status", 1, 11)
        await self.user.update_user("user_is_premium", None, 11)
        self.assertEqual((await self.chat.add_chat(-22, "New title")).chat_captcha_timeout, 120)
        saved = await self.user.add_user(11, "new", "New name", "today", "en", 1)
        self.assertEqual(saved.user_first_seen_at, users[0].user_first_seen_at)
        self.assertEqual(saved.user_status, 1)
        self.assertIsNone(saved.user_is_premium)

        with self.assertRaises(LookupError):
            await self.chat.update_chat("chat_captcha_timeout", 30, -1)
        with self.assertRaises(LookupError):
            await self.user.update_user("user_status", 1, -1)
