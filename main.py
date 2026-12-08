import asyncio
from html import escape

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from logs.logger import configure_standard_logging, logger

from config import settings
from database.captcha_table import create_db as create_captcha_db, migrate_captcha_table, migrate_captcha_table_v2
from database.chat_table import create_db as create_chat_db, migrate_chat_table
from database.user_table import create_db as create_user_db, migrate_user_table
from handlers.captcha import captcha_router
from handlers.chat_member import chat_member_router
from handlers.settings import settings_router
from handlers.start import start_router
from handlers.owner import owner_router
from middleware.verification import VerificationMiddleware
from middleware.error_handler import handle_update_error
from tasks.cleanup import cleanup_expired_captchas


# ~~~~ CREATE DATABASES ~~~~
async def create_databases() -> None:
    """Создание всех таблиц базы данных"""
    await create_user_db()
    await create_captcha_db()
    await create_chat_db()

    await migrate_captcha_table_v2()  # Новая миграция для captcha_id
    await migrate_captcha_table()  # Старая миграция для captcha_attempts
    await migrate_chat_table()
    await migrate_user_table()  # Миграция для аналитики (is_premium, rating)

    logger.info("All database tables created and migrated")


# ~~~~ STARTUP ~~~~
async def on_startup(bot: Bot) -> None:
    """Действия при запуске бота"""
    bot_info = await bot.me()
    logger.info(f"Bot started as @{bot_info.username}")

    try:
        await bot.send_message(
            chat_id=settings.owner_id,
            text=f"🟢 Бот запущен\n🤖 @{escape(bot_info.username or settings.bot_username)}"
        )
    except Exception:
        logger.exception("Failed to send startup notification")


# ~~~~ SHUTDOWN ~~~~
async def on_shutdown(bot: Bot) -> None:
    """Действия при остановке бота"""

    try:
        await bot.send_message(
            chat_id=settings.owner_id,
            text="🔴 Бот остановлен"
        )
    except Exception:
        logger.exception("Failed to send shutdown notification")


def create_dispatcher() -> Dispatcher:
    dp = Dispatcher()

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    dp.message.outer_middleware(VerificationMiddleware())
    dp.errors.register(handle_update_error)

    dp.include_router(chat_member_router)
    dp.include_router(start_router)
    dp.include_router(settings_router)
    dp.include_router(captcha_router)
    dp.include_router(owner_router)
    return dp


# ~~~~ MAIN ~~~~
async def main() -> None:
    """Главная функция запуска бота"""
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode="HTML", link_preview_is_disabled=True),
    )
    async with bot.context():
        await create_databases()
        dp = create_dispatcher()

        # Authenticate before the cleanup job can act on expired entries.
        await bot.me()
        try:
            await bot.delete_webhook(drop_pending_updates=False)
        except Exception:
            logger.exception("[Main] Failed to delete webhook before polling")

        cleanup_stop_event = asyncio.Event()
        cleanup_task = asyncio.create_task(cleanup_expired_captchas(bot, cleanup_stop_event))
        try:
            await dp.start_polling(bot, close_bot_session=False)
        finally:
            cleanup_stop_event.set()
            try:
                await asyncio.wait_for(cleanup_task, timeout=5.0)
            except TimeoutError:
                logger.error("[Main] Cleanup task timeout, forcing shutdown")


# ~~~~ ENTRY POINT ~~~~
if __name__ == "__main__":
    configure_standard_logging()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception:
        logger.exception("Fatal error")
        raise SystemExit(1) from None
