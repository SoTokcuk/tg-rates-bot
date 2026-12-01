"""Планировщик: снимки, валидация, алерты, рассылка, мониторинг источников."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .analytics import ASSETS
from .charts import render_chart
from .config import Config
from .db import Database
from .sources import collect_rates, collect_rates_cached

log = logging.getLogger(__name__)

RETRIES = 3
RETRY_DELAY = 60
# пороги аномального скачка относительно предыдущего снимка, %
ANOMALY_FX_PCT = 3.0
ANOMALY_BTC_PCT = 15.0

_notified_fallback: set[tuple[str, str]] = set()


def today_str(cfg: Config) -> str:
    return datetime.now(cfg.tz).strftime("%Y-%m-%d")


def is_fx_trading_day(cfg: Config) -> bool:
    """БВФБ не торгуется в выходные (праздники не учитываются)."""
    return datetime.now(cfg.tz).weekday() < 5


def _anomalies(prev: dict | None, rates: dict) -> list[str]:
    if not prev:
        return []
    bad = []
    for field, threshold in (("usd", ANOMALY_FX_PCT), ("eur", ANOMALY_FX_PCT),
                             ("btc_byn", ANOMALY_BTC_PCT)):
        p, c = prev.get(field), rates.get(field)
        if p and c and abs(c / p - 1) * 100 > threshold:
            bad.append(field)
    return bad


async def _notify_admin(bot: Bot, cfg: Config, text: str) -> None:
    if cfg.admin_id:
        try:
            await bot.send_message(cfg.admin_id, text)
        except Exception:  # noqa: BLE001
            log.warning("Не удалось уведомить админа")


async def take_snapshot(db: Database, cfg: Config, slot: str,
                        bot: Bot | None = None) -> dict | None:
    """Собрать и сохранить снимок: повторы, валидация скачков, мониторинг источников."""
    include_fx = is_fx_trading_day(cfg)
    prev = await db.last_snapshot()
    for attempt in range(1, RETRIES + 1):
        try:
            rates = await collect_rates(include_fx=include_fx)
            bad = _anomalies(prev, rates)
            if bad and attempt == 1:
                log.warning("Аномальный скачок %s — перепроверяю через 30 с", bad)
                await asyncio.sleep(30)
                rates = await collect_rates(include_fx=include_fx)
                bad = _anomalies(prev, rates)
            anomaly = int(bool(bad))
            await db.save_snapshot(today_str(cfg), slot, rates, anomaly=anomaly)
            log.info("Снимок %s сохранён (anomaly=%d): %s", slot, anomaly, rates)
            if bot:
                if bad:
                    await _notify_admin(bot, cfg, f"⚠️ Аномальный скачок в снимке {slot}: {', '.join(bad)}. Снимок помечен и исключён из расчётов.")
                for src_key, primary in (("usd_src", "bcse"), ("btc_src", "bynex")):
                    src = rates.get(src_key)
                    if include_fx or src_key == "btc_src":
                        if src and src != primary:
                            key = (today_str(cfg), src_key)
                            if key not in _notified_fallback:
                                _notified_fallback.add(key)
                                await _notify_admin(bot, cfg, f"⚠️ Источник {src_key} переключился на запасной: {src}")
            return rates
        except Exception:  # noqa: BLE001
            log.exception("Снимок %s: попытка %d/%d не удалась", slot, attempt, RETRIES)
            if attempt < RETRIES:
                await asyncio.sleep(RETRY_DELAY)
    return None


def format_snapshot(rates: dict, cfg: Config, slot: str) -> str:
    label = "🌅 Утро" if slot == "morning" else "🌇 Вечер"
    lines = [f"{label} <b>{rates.get('date') or today_str(cfg)}</b>"]
    if rates.get("usd"):
        src_fx = {"bcse": "БВФБ", "nbrb": "НБРБ (офиц.)", "nbrb_hist": "НБРБ (история)"}.get(rates["usd_src"], rates["usd_src"])
        lines.append(f"USD/BYN: <b>{rates['usd']:.4f}</b>")
        lines.append(f"EUR/BYN: <b>{rates['eur']:.4f}</b>")
    else:
        src_fx = None
        lines.append("<i>Выходной — валюты на БВФБ не торгуются</i>")
    if rates.get("btc_byn"):
        btc_note = "" if rates["btc_src"] == "bynex" else " (расчётный)"
        lines.append(f"BTC/BYN: <b>{rates['btc_byn']:,.2f}</b>{btc_note}".replace(",", " "))
    if rates.get("btc_usd"):
        lines.append(f"BTC/USD: {rates['btc_usd']:,.2f}".replace(",", " "))
    src_btc = {"bynex": "BYNEX", "binance_hist": "Binance (история)", "coingecko_hist": "CoinGecko (история)"}.get(rates.get("btc_src"), rates.get("btc_src"))
    srcs = " · ".join(s for s in (src_fx, f"BTC: {src_btc}" if src_btc else None) if s)
    if srcs:
        lines.append(f"<i>{srcs}</i>")
    if rates.get("anomaly"):
        lines.append("⚠️ <i>аномальный скачок, исключён из расчётов</i>")
    return "\n".join(lines)


async def broadcast(bot: Bot, db: Database, text: str) -> None:
    for chat_id in await db.subscribers():
        try:
            await bot.send_message(chat_id, text)
        except Exception:  # noqa: BLE001
            log.warning("Не удалось отправить подписчику %s, удаляю", chat_id)
            await db.remove_subscriber(chat_id)


async def check_alerts(bot: Bot, db: Database, rates: dict) -> int:
    """Сработать и погасить алерты по текущим курсам. Вернёт число сработавших."""
    fired = 0
    fields = {"usd": "usd", "eur": "eur", "btc": "btc_byn"}
    for a in await db.active_alerts():
        value = rates.get(fields[a["asset"]])
        if not value:
            continue
        hit = value > a["value"] if a["op"] == ">" else value < a["value"]
        if hit:
            fired += 1
            await db.deactivate_alert(a["id"])
            try:
                await bot.send_message(
                    a["user_id"],
                    f"🔔 <b>Алерт #{a['id']}</b>: {a['asset'].upper()} {a['op']} {a['value']:g}\n"
                    f"Текущий курс: <b>{value:,.4f}</b>\n<i>Алерт сработал и отключён.</i>".replace(",", " "),
                )
            except Exception:  # noqa: BLE001
                log.warning("Алерт %s: не удалось отправить %s", a["id"], a["user_id"])
    return fired


def setup_scheduler(bot: Bot, db: Database, cfg: Config) -> AsyncIOScheduler:
    sched = AsyncIOScheduler(timezone=cfg.tz)

    async def snapshot_job(slot: str):
        rates = await take_snapshot(db, cfg, slot, bot)
        if rates is None:
            await broadcast(bot, db, f"⚠️ Не удалось получить курсы ({slot}) — источники недоступны.")
            return
        text = format_snapshot(rates, cfg, slot)
        if slot == "evening":
            m = await db.get_snapshot(today_str(cfg), "morning")
            if m:
                deltas = []
                for field, name, _, _ in ASSETS.values():
                    if m.get(field) and rates.get(field):
                        deltas.append(f"{name.split('/')[0]} {(rates[field] / m[field] - 1) * 100:+.2f}%")
                if deltas:
                    text += "\n\nЗа день: " + ", ".join(deltas)
        await broadcast(bot, db, text)
        await check_alerts(bot, db, rates)
        if slot == "evening":
            await send_digest_chart(bot, db, cfg)

    async def alert_job():
        if not await db.active_alerts():
            return
        try:
            rates = await collect_rates_cached(
                ttl=max(60, cfg.alert_check_minutes * 30),
                include_fx=is_fx_trading_day(cfg),
            )
            await check_alerts(bot, db, rates)
        except Exception:  # noqa: BLE001
            log.exception("Проверка алертов не удалась")

    for slot, (h, m) in (("morning", cfg.morning), ("evening", cfg.evening)):
        sched.add_job(
            snapshot_job, CronTrigger(hour=h, minute=m, timezone=cfg.tz),
            args=[slot], id=f"snapshot_{slot}",
            misfire_grace_time=30 * 60, coalesce=True,
        )
    sched.add_job(
        alert_job, IntervalTrigger(minutes=cfg.alert_check_minutes, timezone=cfg.tz),
        id="alerts", misfire_grace_time=120, coalesce=True,
    )
    return sched


async def send_digest_chart(bot: Bot, db: Database, cfg: Config) -> None:
    """Вечерний график за 14 дней подписчикам."""
    subs = await db.subscribers()
    if not subs:
        return
    start = (datetime.now(cfg.tz) - timedelta(days=13)).strftime("%Y-%m-%d")
    buf = render_chart(await db.get_range(start), 14)
    if buf is None:
        return
    from aiogram.types import BufferedInputFile
    photo = BufferedInputFile(buf.read(), filename="digest.png")
    for chat_id in subs:
        try:
            await bot.send_photo(chat_id, photo, caption="📈 Динамика за 14 дней")
        except Exception:  # noqa: BLE001
            pass


async def catch_up(bot: Bot, db: Database, cfg: Config) -> None:
    """Если бот запустился позже времени снимка — догнать пропущенный."""
    now = datetime.now(cfg.tz)
    for slot, (h, m) in (("morning", cfg.morning), ("evening", cfg.evening)):
        if (now.hour, now.minute) >= (h, m) and not await db.get_snapshot(today_str(cfg), slot):
            log.info("Догоняю пропущенный снимок %s", slot)
            rates = await take_snapshot(db, cfg, slot, bot)
            if rates:
                await broadcast(bot, db, format_snapshot(rates, cfg, slot) + "\n<i>(догоняющий снимок)</i>")
