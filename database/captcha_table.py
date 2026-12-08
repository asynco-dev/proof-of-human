from dataclasses import dataclass
from aiosqlite import Connection, IntegrityError, connect
from config import BASE_PATH
from logs.logger import logger


# ~~~~ TABLE MODEL ~~~~
@dataclass
class CaptchaModel:
    """
    Параметры:
        captcha_id (int): Уникальный ID капчи
        captcha_user_id (int): Telegram ID пользователя
        captcha_chat_id (int): Telegram ID чата
        captcha_expires_at (str): timestamp истечения капчи
        captcha_payload (str): токен правильного ответа
        captcha_message_id (int): ID сообщения капчи
        captcha_correct_emoji (str): правильный эмодзи для отображения в тексте
        captcha_user_message_id (int): ID сообщения пользователя, вызвавшего капчу
        captcha_attempts (int): количество сделанных попыток
    """
    captcha_id: int
    captcha_user_id: int
    captcha_chat_id: int
    captcha_expires_at: str
    captcha_payload: str
    captcha_message_id: int
    captcha_correct_emoji: str
    captcha_user_message_id: int
    captcha_attempts: int


# ~~~~ BASE CREATING ~~~~
_CREATE_CAPTCHA_TABLE = """
    CREATE TABLE IF NOT EXISTS {table} (
        captcha_id INTEGER PRIMARY KEY AUTOINCREMENT,
        captcha_user_id INTEGER,
        captcha_chat_id INTEGER,
        captcha_expires_at TEXT,
        captcha_payload TEXT,
        captcha_message_id INTEGER,
        captcha_correct_emoji TEXT,
        captcha_user_message_id INTEGER,
        captcha_attempts INTEGER DEFAULT 0
    )
"""


async def create_db() -> None:
    await migrate_captcha_table_v2()


# ~~~~ DATA GETTING ~~~~
async def get_captcha(captcha_id: int) -> CaptchaModel | None:
    """Получить капчу по ID"""
    async with connect(BASE_PATH) as db:
        return await _get_captcha(db, captcha_id)


async def _get_captcha(db: Connection, captcha_id: int) -> CaptchaModel | None:
    async with db.execute(
        "SELECT captcha_id, captcha_user_id, captcha_chat_id, captcha_expires_at, captcha_payload, "
        "captcha_message_id, captcha_correct_emoji, captcha_user_message_id, captcha_attempts "
        "FROM captcha_table WHERE captcha_id = ?",
        (captcha_id,)
    ) as cursor:
        row = await cursor.fetchone()
    return CaptchaModel(*row) if row else None


async def get_captchas_for_user(captcha_user_id: int, captcha_chat_id: int) -> list[CaptchaModel]:
    """Получить все активные капчи для пользователя в чате"""
    async with connect(BASE_PATH) as db:
        cursor = await db.execute(
            "SELECT captcha_id, captcha_user_id, captcha_chat_id, captcha_expires_at, captcha_payload, "
            "captcha_message_id, captcha_correct_emoji, captcha_user_message_id, captcha_attempts "
            "FROM captcha_table WHERE captcha_user_id = ? AND captcha_chat_id = ?",
            (captcha_user_id, captcha_chat_id)
        )
        rows = await cursor.fetchall()
        return [CaptchaModel(*row) for row in rows]


async def get_captcha_by_payload(captcha_payload: str) -> CaptchaModel | None:
    """Получить капчу по токену payload"""
    async with connect(BASE_PATH) as db:
        cursor = await db.execute(
            "SELECT captcha_id, captcha_user_id, captcha_chat_id, captcha_expires_at, captcha_payload, "
            "captcha_message_id, captcha_correct_emoji, captcha_user_message_id, captcha_attempts "
            "FROM captcha_table WHERE captcha_payload = ?",
            (captcha_payload,)
        )
        row = await cursor.fetchone()
        return CaptchaModel(*row) if row else None


# ~~~~ DATA ADDING ~~~~
async def add_captcha(
    captcha_user_id: int,
    captcha_chat_id: int,
    captcha_expires_at: str,
    captcha_payload: str,
    captcha_message_id: int,
    captcha_correct_emoji: str,
    captcha_user_message_id: int,
    captcha_attempts: int = 0
) -> CaptchaModel:
    """Добавить новую капчу. Возвращает созданную капчу или выбрасывает RuntimeError."""
    async with connect(BASE_PATH) as db:
        try:
            cursor = await db.execute(
                "INSERT INTO captcha_table (captcha_user_id, captcha_chat_id, captcha_expires_at, "
                "captcha_payload, captcha_message_id, captcha_correct_emoji, captcha_user_message_id, captcha_attempts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (captcha_user_id, captcha_chat_id, captcha_expires_at, captcha_payload,
                 captcha_message_id, captcha_correct_emoji, captcha_user_message_id, captcha_attempts)
            )
            captcha_id = cursor.lastrowid

            result = await _get_captcha(db, captcha_id)
            if result is None:
                logger.error(
                    f"[CaptchaTable] Failed to retrieve captcha after insert: "
                    f"captcha_id={captcha_id}, user_id={captcha_user_id}, chat_id={captcha_chat_id}"
                )
                raise RuntimeError(
                    f"Database inconsistency: captcha_id={captcha_id} was inserted but not found"
                )

            await db.commit()
            return result
            
        except IntegrityError as e:
            logger.error(
                f"[CaptchaTable] IntegrityError while adding captcha: "
                f"user_id={captcha_user_id}, chat_id={captcha_chat_id}, error={e}"
            )
            raise RuntimeError(f"Failed to add captcha: integrity constraint violated") from e
        except Exception as e:
            logger.error(
                f"[CaptchaTable] Unexpected error while adding captcha: "
                f"user_id={captcha_user_id}, chat_id={captcha_chat_id}, error={e}"
            )
            raise RuntimeError(f"Failed to add captcha: {e}") from e


# ~~~~ DATA DELETING ~~~~
async def delete_captcha(captcha_id: int) -> bool:
    """Удалить капчу по ID. Возвращает True если запись была удалена."""
    async with connect(BASE_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM captcha_table WHERE captcha_id = ?",
            (captcha_id,)
        )
        await db.commit()
        deleted = cursor.rowcount > 0
        return deleted


async def delete_all_captchas_for_user(captcha_user_id: int, captcha_chat_id: int) -> int:
    """Удалить все капчи пользователя в чате. Возвращает количество удалённых записей."""
    async with connect(BASE_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM captcha_table WHERE captcha_user_id = ? AND captcha_chat_id = ?",
            (captcha_user_id, captcha_chat_id)
        )
        await db.commit()
        deleted_count = cursor.rowcount
        return deleted_count


# ~~~~ STATISTICS ~~~~
async def get_captchas_count() -> int:
    """Получить количество активных капч"""
    # Import lazily because utils imports this module when the package loads.
    from utils.time_helpers import get_timestamp

    async with connect(BASE_PATH) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM captcha_table WHERE captcha_expires_at > ?",
            (get_timestamp(),),
        )
        result = await cursor.fetchone()
        return result[0] if result else 0


# ~~~~ INCREMENT ATTEMPTS ~~~~
async def increment_captcha_attempts(captcha_id: int) -> CaptchaModel | None:
    """Увеличить счётчик попыток на 1"""
    async with connect(BASE_PATH) as db:
        await db.execute(
            "UPDATE captcha_table SET captcha_attempts = COALESCE(captcha_attempts, 0) + 1 "
            "WHERE captcha_id = ?",
            (captcha_id,)
        )
        result = await _get_captcha(db, captcha_id)
        await db.commit()
        return result


# ~~~~ MIGRATION ~~~~
_CAPTCHA_FIELDS = (
    "captcha_user_id", "captcha_chat_id", "captcha_expires_at", "captcha_payload",
    "captcha_message_id", "captcha_correct_emoji", "captcha_user_message_id",
)
_CAPTCHA_COLUMNS_SQL = ", ".join((*_CAPTCHA_FIELDS, "captcha_attempts"))
_MATCHING_FIELDS_SQL = " AND ".join(f"live.{field} IS staged.{field}" for field in _CAPTCHA_FIELDS)
_MATCHING_LEGACY_ROW_SQL = f"""
    live.captcha_user_id IS NOT NULL AND live.captcha_chat_id IS NOT NULL AND {_MATCHING_FIELDS_SQL}
"""


async def migrate_captcha_table_v2() -> None:
    """Создать или обновить таблицу капч и восстановить прерванную миграцию."""
    async with connect(BASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute("PRAGMA table_info(captcha_table)") as cursor:
            columns = {column[1] for column in await cursor.fetchall()}
        async with db.execute("PRAGMA table_info(captcha_table_new)") as cursor:
            staged_columns = {column[1] for column in await cursor.fetchall()}

        if not columns:
            if staged_columns:
                await db.execute("ALTER TABLE captcha_table_new RENAME TO captcha_table")
                columns, staged_columns = staged_columns, set()
            else:
                await db.execute(_CREATE_CAPTCHA_TABLE.format(table="captcha_table"))

        if columns and "captcha_attempts" not in columns:
            await db.execute("ALTER TABLE captcha_table ADD COLUMN captcha_attempts INTEGER DEFAULT 0")
        if staged_columns and "captcha_attempts" not in staged_columns:
            await db.execute("ALTER TABLE captcha_table_new ADD COLUMN captcha_attempts INTEGER DEFAULT 0")

        if columns and "captcha_id" not in columns:
            await _migrate_composite_key(db, preserve_live_attempts="captcha_attempts" in columns)
        elif staged_columns:
            await _merge_staged_captchas(db)

        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_captcha_user_chat ON captcha_table(captcha_user_id, captcha_chat_id)"
        )
        await db.commit()


async def _migrate_composite_key(db: Connection, *, preserve_live_attempts: bool) -> None:
    async with db.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name = 'captcha_table' "
        "AND type IN ('index', 'trigger') AND sql IS NOT NULL"
    ) as cursor:
        schema_objects = await cursor.fetchall()

    await db.execute(_CREATE_CAPTCHA_TABLE.format(table="captcha_table_new"))
    if preserve_live_attempts:
        # A staged copy can be older than the corresponding live row.
        await db.execute(f"""
            UPDATE captcha_table_new AS staged
            SET captcha_attempts = (
                SELECT live.captcha_attempts FROM captcha_table AS live WHERE {_MATCHING_LEGACY_ROW_SQL}
            )
            WHERE EXISTS (SELECT 1 FROM captcha_table AS live WHERE {_MATCHING_LEGACY_ROW_SQL})
        """)
    await db.execute(f"""
        INSERT INTO captcha_table_new ({_CAPTCHA_COLUMNS_SQL})
        SELECT {_CAPTCHA_COLUMNS_SQL}
        FROM captcha_table AS live
        WHERE NOT EXISTS (
            SELECT 1 FROM captcha_table_new AS staged
            WHERE {_MATCHING_LEGACY_ROW_SQL}
        )
    """)
    await db.execute("DROP TABLE captcha_table")
    await db.execute("ALTER TABLE captcha_table_new RENAME TO captcha_table")
    for (sql,) in schema_objects:
        await db.execute(sql)


async def _merge_staged_captchas(db: Connection) -> None:
    # Restore unclaimed IDs first so newly allocated IDs cannot collide with them.
    await db.execute(f"""
        INSERT INTO captcha_table (captcha_id, {_CAPTCHA_COLUMNS_SQL})
        SELECT captcha_id, {_CAPTCHA_COLUMNS_SQL}
        FROM captcha_table_new AS staged
        WHERE NOT EXISTS (SELECT 1 FROM captcha_table AS live WHERE live.captcha_id = staged.captcha_id)
    """)
    # Matching rows keep the live counter. A different captcha using the same ID gets a new ID.
    await db.execute(f"""
        INSERT INTO captcha_table ({_CAPTCHA_COLUMNS_SQL})
        SELECT {_CAPTCHA_COLUMNS_SQL}
        FROM captcha_table_new AS staged
        WHERE EXISTS (
            SELECT 1 FROM captcha_table AS live
            WHERE live.captcha_id = staged.captcha_id AND NOT ({_MATCHING_FIELDS_SQL})
        )
    """)
    await db.execute("DROP TABLE captcha_table_new")


async def migrate_captcha_table() -> None:
    """Сохранить совместимость со старой точкой входа миграции."""
    await migrate_captcha_table_v2()
