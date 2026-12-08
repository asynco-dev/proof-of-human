from dataclasses import dataclass
from aiosqlite import Connection, connect
from config import BASE_PATH, settings
from logs.logger import logger


# ~~~~ TABLE MODEL ~~~~
@dataclass
class ChatModel:
    """
    Параметры:
        chat_id (int): уникальный Telegram ID чата
        chat_title (str): название чата
        chat_captcha_enabled (int): 0 - выключена, 1 - включена
        chat_captcha_timeout (int): время на капчу в секундах
        chat_max_attempts (int): максимальное количество неправильных попыток
    """
    chat_id: int
    chat_title: str
    chat_captcha_enabled: int
    chat_captcha_timeout: int
    chat_max_attempts: int


# ~~~~ BASE CREATING ~~~~
CREATE_CHAT_TABLE = """
    CREATE TABLE IF NOT EXISTS chat_table (
        chat_id INTEGER PRIMARY KEY,
        chat_title TEXT,
        chat_captcha_enabled INTEGER DEFAULT 1,
        chat_captcha_timeout INTEGER DEFAULT 10,
        chat_max_attempts INTEGER DEFAULT 2
    )
"""


async def create_db() -> None:
    async with connect(BASE_PATH) as db:
        await db.execute(CREATE_CHAT_TABLE)
        await db.commit()


# ~~~~ DATA GETTING ~~~~
async def get_chat(chat_id: int) -> ChatModel | None:
    async with connect(BASE_PATH) as db:
        return await _get_chat(db, chat_id)


async def _get_chat(db: Connection, chat_id: int) -> ChatModel | None:
    async with db.execute(
        "SELECT chat_id, chat_title, chat_captcha_enabled, chat_captcha_timeout, chat_max_attempts "
        "FROM chat_table WHERE chat_id = ?",
        (chat_id,)
    ) as cursor:
        row = await cursor.fetchone()
    return ChatModel(*row) if row else None


# ~~~~ DATA ADDING ~~~~
async def add_chat(
    chat_id: int,
    chat_title: str,
    chat_captcha_enabled: int = 1,
    chat_captcha_timeout: int = settings.default_captcha_timeout,
    chat_max_attempts: int = settings.default_max_attempts
) -> ChatModel | None:
    async with connect(BASE_PATH) as db:
        await db.execute(
            "INSERT INTO chat_table (chat_id, chat_title, chat_captcha_enabled, chat_captcha_timeout, chat_max_attempts) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(chat_id) DO NOTHING",
            (chat_id, chat_title, chat_captcha_enabled, chat_captcha_timeout, chat_max_attempts)
        )
        result = await _get_chat(db, chat_id)
        if result is None:
            logger.error(f"Failed to retrieve chat {chat_id} after insert")
            raise RuntimeError(f"Database inconsistency: chat {chat_id} was inserted but not found")
        await db.commit()
        return result


# ~~~~ DATA UPDATING ~~~~
ALLOWED_CHAT_FIELDS = {"chat_title", "chat_captcha_enabled", "chat_captcha_timeout", "chat_max_attempts"}

async def update_chat(field: str, data: str | int, chat_id: int) -> None:
    if field not in ALLOWED_CHAT_FIELDS:
        return logger.error(f"Invalid field name: {field}")

    async with connect(BASE_PATH) as db:
        cursor = await db.execute(
            f"UPDATE chat_table SET {field} = ? WHERE chat_id = ?",
            (data, chat_id)
        )
        if cursor.rowcount == 0:
            raise LookupError(f"Chat {chat_id} not found")
        await db.commit()


# ~~~~ STATISTICS ~~~~
async def get_chats_count() -> int:
    """Получить общее количество чатов"""
    async with connect(BASE_PATH) as db:
        cursor = await db.execute("SELECT COUNT(*) FROM chat_table")
        result = await cursor.fetchone()
        return result[0] if result else 0


# ~~~~ MIGRATION ~~~~
async def migrate_chat_table() -> None:
    """Добавить chat_max_attempts в существующие таблицы"""
    async with connect(BASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(CREATE_CHAT_TABLE)
        async with db.execute("PRAGMA table_info(chat_table)") as cursor:
            columns = {column[1] for column in await cursor.fetchall()}
        if "chat_max_attempts" not in columns:
            await db.execute("ALTER TABLE chat_table ADD COLUMN chat_max_attempts INTEGER DEFAULT 2")
        await db.commit()
