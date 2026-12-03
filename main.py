"""Точка входа: python main.py"""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from bot.backfill import backfill
from bot.config import load_config
from bot.db import Database
from bot.handlers import router
from bot.scheduler import catch_up, setup_scheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("main")

COMMANDS = [
    BotCommand(command="start", description="Меню и кнопки разделов"),
    BotCommand(command="help", description="Справка по командам"),
    BotCommand(command="today", description="Снимки за сегодня"),
    BotCommand(command="now", description="Текущие курсы"),
    BotCommand(command="history", description="История утро → вечер"),
    BotCommand(command="stats", description="Статистика и волатильность"),
    BotCommand(command="chart", description="График по активу и периоду"),
    BotCommand(command="export", description="CSV со снимками"),
    BotCommand(command="alert", description="Создать алерт по курсу"),
    BotCommand(command="alerts", description="Мои алерты"),
    BotCommand(command="subscribe", description="Подписка на снимки"),
    BotCommand(command="unsubscribe", description="Отписаться от рассылки"),
    BotCommand(command="backfill", description="Заполнить историю (админ)"),
    BotCommand(command="status", description="Статус бота (админ)"),
]


async def main() -> None:
    cfg = load_config()
    db = Database(cfg.db_path)
    await db.connect()

    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await bot.set_my_commands(COMMANDS)
    log.info("Список команд установлен (%d шт.)", len(COMMANDS))
    dp = Dispatcher()
    dp.include_router(router)
    # зависимости для хендлеров (aiogram пробрасывает их по имени параметра)
    dp["db"] = db
    dp["cfg"] = cfg

    sched = setup_scheduler(bot, db, cfg)
    sched.start()
    log.info("Снимки: утро %s, вечер %s (%s)", cfg.morning_str, cfg.evening_str, cfg.tz)

    asyncio.create_task(catch_up(bot, db, cfg))

    async def auto_backfill():
        if cfg.backfill_on_start and await db.count_snapshots() == 0:
            log.info("База пуста — автоматический бэкфилл за 365 дней")
            try:
                await backfill(db, cfg, 365)
            except Exception:  # noqa: BLE001
                log.exception("Автобэкфилл не удался (не критично)")

    asyncio.create_task(auto_backfill())

    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        sched.shutdown(wait=False)
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except SystemExit as e:
        if e.code:
            print(e.code)
