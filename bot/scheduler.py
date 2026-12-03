"""Планировщик: снимки, валидация, алерты, рассылка, мониторинг источников."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .assets import (
    CATALOG, asset_name, asset_precision, get_asset, primary_source,
    resolve_asset, source_label,
)
from .charts import render_overview_chart
from .config import Config
from .db import Database
from .sources import collect_rates, collect_rates_cached

log = logging.getLogger(__name__)

RETRIES = 3
RETRY_DELAY = 60
# пороги аномального скачка относительно предыдущего снимка, %
ANOMALY_FX_PCT = 3.0
ANOMALY_CRYPTO_PCT = 15.0

_notified_fallback: set[tuple[str, str]] = set()


def today_str(cfg: Config) -> str:
    return datetime.now(cfg.tz).strftime("%Y-%m-%d")


def is_fx_trading_day(cfg: Config) -> bool:
    """БВФБ не торгуется в выходные (праздники не учитываются)."""
    return datetime.now(cfg.tz).weekday() < 5


def _anomalies(prev: dict | None, rates: dict, assets: list[str]) -> list[str]:
    if not prev:
        return []
    bad = []
    for key in assets:
        meta = get_asset(key)
        threshold = ANOMALY_CRYPTO_PCT if meta and meta.kind == "crypto" else ANOMALY_FX_PCT
        p, c = prev.get(key), rates.get(key)
        if p and c and abs(c / p - 1) * 100 > threshold:
            bad.append(key)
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
    assets = await db.tracked_assets()
    include_fx = is_fx_trading_day(cfg)
    prev = await db.last_snapshot()
    for attempt in range(1, RETRIES + 1):
        try:
            rates = await collect_rates(assets, include_fx=include_fx)
            bad = _anomalies(prev, rates, assets)
            if bad and attempt == 1:
                log.warning("Аномальный скачок %s — перепроверяю через 30 с", bad)
                await asyncio.sleep(30)
                rates = await collect_rates(assets, include_fx=include_fx)
                bad = _anomalies(prev, rates, assets)
            for key in bad:
                rates[f"{key}_anomaly"] = 1
            await db.save_snapshot(today_str(cfg), slot, rates)
            log.info("Снимок %s сохранён (аномалии: %s): %s", slot, bad or "нет", rates)
            if bot:
                if bad:
                    names = ", ".join(asset_name(k) for k in bad)
                    await _notify_admin(bot, cfg, f"⚠️ Аномальный скачок в снимке {slot}: {names}. Снимок помечен.")
                fallbacks: dict[str, list[str]] = {}
                for key in assets:
                    src = rates.get(f"{key}_src")
                    if src and src != primary_source(key):
                        fallbacks.setdefault(src, []).append(asset_name(key))
                for src, names in fallbacks.items():
                    key = (today_str(cfg), src)
                    if key not in _notified_fallback:
                        _notified_fallback.add(key)
                        await _notify_admin(
                            bot, cfg,
                            f"⚠️ Запасной источник {source_label(src)} для: "
                            f"{', '.join(names)}")
            return rates
        except Exception:  # noqa: BLE001
            log.exception("Снимок %s: попытка %d/%d не удалась", slot, attempt, RETRIES)
            if attempt < RETRIES:
                await asyncio.sleep(RETRY_DELAY)
    return None


def format_snapshot(rates: dict, cfg: Config, slot: str,
                    assets: list[str] | None = None) -> str:
    label = "🌅 Утро" if slot == "morning" else "🌇 Вечер"
    keys = assets or [k for k in CATALOG if rates.get(k)]
    lines = [f"{label} <b>{rates.get('date') or today_str(cfg)}</b>"]

    fiat = [k for k in keys if CATALOG[k].kind == "fiat" and rates.get(k)]
    if fiat:
        for key in fiat:
            lines.append(f"{CATALOG[key].name}: <b>{rates[key]:,.{asset_precision(key)}f}</b>".replace(",", " "))
    elif any(CATALOG[k].kind == "fiat" for k in keys):
        if rates.get("fx_error"):
            lines.append("<i>⚠️ курсы валют сейчас недоступны</i>")
        else:
            lines.append("<i>Выходной — валюты на БВФБ не торгуются</i>")

    for key in keys:
        meta = CATALOG[key]
        if meta.kind == "crypto" and rates.get(key):
            lines.append(f"{meta.name}: <b>{rates[key]:,.{asset_precision(key)}f}</b>".replace(",", " "))

    srcs: list[str] = []
    for key in keys:
        if rates.get(key):
            src = rates.get(f"{key}_src")
            name = source_label(src)
            if name not in srcs:
                srcs.append(name)
    if srcs:
        lines.append(f"<i>Источники: {' · '.join(srcs)}</i>")

    anomalous = [asset_name(k) for k in keys if rates.get(f"{k}_anomaly")]
    if anomalous:
        lines.append(f"⚠️ <i>аномальный скачок: {', '.join(anomalous)}</i>")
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
    for a in await db.active_alerts():
        key = resolve_asset(a["asset"]) or a["asset"]
        value = rates.get(key)
        if not value:
            continue
        hit = value > a["value"] if a["op"] == ">" else value < a["value"]
        if hit:
            fired += 1
            await db.deactivate_alert(a["id"])
            prec = asset_precision(key)
            try:
                await bot.send_message(
                    a["user_id"],
                    f"🔔 <b>Алерт #{a['id']}</b>: {asset_name(key)} {a['op']} {a['value']:g}\n"
                    f"Текущий курс: <b>{value:,.{prec}f}</b>\n<i>Алерт сработал и отключён.</i>".replace(",", " "),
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
        assets = await db.tracked_assets()
        text = format_snapshot(rates, cfg, slot, assets)
        if slot == "evening":
            m = await db.get_snapshot(today_str(cfg), "morning")
            if m:
                deltas = []
                for key in assets:
                    if m.get(key) and rates.get(key):
                        name = asset_name(key).split("/")[0]
                        deltas.append(f"{name} {(rates[key] / m[key] - 1) * 100:+.2f}%")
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
            assets = await db.tracked_assets()
            rates = await collect_rates_cached(
                ttl=max(60, cfg.alert_check_minutes * 30),
                assets=assets,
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
    """Вечерний сводный график за 14 дней подписчикам."""
    subs = await db.subscribers()
    if not subs:
        return
    start = (datetime.now(cfg.tz) - timedelta(days=13)).strftime("%Y-%m-%d")
    assets = await db.tracked_assets()
    buf = render_overview_chart(await db.get_range(start), assets, 14)
    if buf is None:
        return
    from aiogram.types import BufferedInputFile
    photo = BufferedInputFile(buf.read(), filename="digest.png")
    for chat_id in subs:
        try:
            await bot.send_photo(chat_id, photo, caption="📈 Динамика активов за 14 дней (100 = начало)")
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
                assets = await db.tracked_assets()
                await broadcast(bot, db, format_snapshot(rates, cfg, slot, assets) + "\n<i>(догоняющий снимок)</i>")
