"""Команды и единое интерактивное меню Telegram-бота.

Разделы открываются в том же сообщении: текст редактируется на месте,
график заменяет сообщение (edit_media), поэтому в чате всегда одно окно.
"""
from __future__ import annotations

import csv
import io
import logging
import time
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BufferedInputFile, CallbackQuery, InputMediaPhoto, Message,
)

from .analytics import ASSETS, build_days, stats
from .backfill import backfill
from .charts import render_chart
from .config import Config
from .db import Database
from .keyboards import alerts_menu, main_menu, nav_menu, period_menu
from .scheduler import format_snapshot, is_fx_trading_day, today_str
from .sources import collect_rates_cached

log = logging.getLogger(__name__)
router = Router()
START_TIME = time.monotonic()

# больше строк история в одно сообщение Telegram не влезет
HISTORY_MAX_ROWS = 70

HELP = """<b>Курсы РБ: USD/EUR (БВФБ) и BTC/USD (BYNEX)</b>

Снимки: 🌅 {morning} и 🌇 {evening} (Минск). В выходные валюты не торгуются — снимается только BTC/USD.

<b>Команды:</b>
/today — снимки за сегодня и изменение за день
/now — текущие курсы (кэш 60 с)
/history [дней] — таблица утро→вечер (7)
/stats [дней] — мин/макс, средние, волатильность (30)
/chart [дней] — график динамики (30)
/export [дней] — CSV со снимками
/alert usd &gt; 3.05 — уведомить при пересечении порога (usd/eur/btc; BTC в USD)
/alerts — список алертов
/subscribe /unsubscribe — рассылка снимков и вечернего графика
/backfill [дней] — заполнить историю из НБРБ/Binance (админ)
/status — состояние бота (админ)

Все разделы также открываются кнопками в меню /start.
"""


# ---------- форматирование ----------

def _fmt_date(d: str) -> str:
    return datetime.strptime(d, "%Y-%m-%d").strftime("%d.%m")


def _pct(x: float) -> str:
    return f"{x:+.2f}%"


def _start_date(cfg: Config, days: int) -> str:
    return (datetime.now(cfg.tz) - timedelta(days=days - 1)).strftime("%Y-%m-%d")


def _parse_days(text: str | None, default: int, limit: int = 1000) -> int:
    if not text:
        return default
    try:
        return max(1, min(limit, int(text)))
    except ValueError:
        return default


def _menu_text(cfg: Config) -> str:
    return (
        "📊 <b>Курсы РБ</b>\n"
        "USD/BYN и EUR/BYN — БВФБ · BTC/USD — BYNEX\n"
        f"Снимки: 🌅 {cfg.morning_str} · 🌇 {cfg.evening_str} (Минск)\n\n"
        "Выберите раздел кнопками ниже. Все команды — /help."
    )


def _help_text(cfg: Config) -> str:
    return HELP.format(morning=cfg.morning_str, evening=cfg.evening_str)


def _now_text(rates: dict, cfg: Config) -> str:
    body = format_snapshot(rates, cfg, "morning").split("\n", 1)
    return "📡 <b>Сейчас</b>\n" + (body[1] if len(body) > 1 else "")


# ---------- builders ----------

async def build_today(db: Database, cfg: Config) -> str:
    date = today_str(cfg)
    m = await db.get_snapshot(date, "morning")
    e = await db.get_snapshot(date, "evening")
    if not m and not e:
        return (f"За {date} снимков ещё нет.\n"
                f"🌅 {cfg.morning_str} · 🌇 {cfg.evening_str} (Минск). Можно посмотреть /now.")
    parts = []
    if m:
        parts.append(format_snapshot(m, cfg, "morning"))
    if e:
        parts.append(format_snapshot(e, cfg, "evening"))
    if m and e:
        lines = ["\n<b>За день (утро → вечер):</b>"]
        for field, name, _, _ in ASSETS.values():
            if m.get(field) and e.get(field):
                lines.append(f"{name}: {_pct((e[field] / m[field] - 1) * 100)}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def build_stats(rows: list[dict], days: int) -> str:
    st = stats(rows)
    if not st:
        return "Данных пока нет — подождите первые снимки или сделайте /backfill."
    parts = [f"<b>Статистика за {days} дн.</b>"]
    for s in st.values():
        p = s["prec"]
        parts.append(
            f"\n<b>{s['name']}</b> ({s['n_days']} дн. с данными)\n"
            f"Изменение: {_pct(s['change_pct'])} "
            f"({_fmt_date(s['first'][0])} → {_fmt_date(s['last'][0])})\n"
            f"Мин: {s['min'][1]:.{p}f} ({_fmt_date(s['min'][0])}) · "
            f"Макс: {s['max'][1]:.{p}f} ({_fmt_date(s['max'][0])})\n"
            f"Среднее: утро {s['avg_morning']:.{p}f} · вечер {s['avg_evening']:.{p}f}\n"
            f"Среднее движение утро→вечер: {_pct(s['avg_intraday_pct'])} "
            f"(волатильность {s['volatility_pct']:.2f}%)"
        )
    return "\n".join(parts)


def build_history(rows: list[dict], days: int, max_rows: int = HISTORY_MAX_ROWS) -> str:
    data = build_days(rows)
    if not data:
        return "История пуста — подождите первые снимки или /backfill."
    items = list(data.items())[-days:]
    truncated = len(items) > max_rows
    if truncated:
        items = items[-max_rows:]
    lines = ["дата   USD у→в       EUR у→в       BTC/USD у→в, тыс"]
    for date, slots in items:
        cells = [_fmt_date(date)]
        for field, _, _, _ in ASSETS.values():
            mv = slots.get("morning", {}).get(field)
            ev = slots.get("evening", {}).get(field)
            if field == "btc_usd":
                f = lambda v: f"{v / 1000:.1f}" if v else "—"  # noqa: E731
            else:
                f = lambda v: f"{v:.4f}" if v else "—"  # noqa: E731
            cells.append(f"{f(mv)}→{f(ev)}")
        lines.append("  ".join(cells))
    note = ""
    if truncated:
        note = (f"\n<i>показаны последние {max_rows} дн. из {len(data)}; "
                f"полные данные — /export {days}</i>")
    return f"<b>История, {days} дн.</b>\n<pre>" + "\n".join(lines) + "</pre>" + note


# ---------- единое окно меню ----------

async def _edit_text(cb: CallbackQuery, text: str, markup,
                     msg: Message | None = None) -> Message:
    """Показать текст в текущем сообщении; фото при необходимости заменить."""
    msg = msg or cb.message
    if msg.photo:
        try:
            await msg.delete()
        except TelegramBadRequest:
            pass
        return await msg.answer(text, reply_markup=markup)
    try:
        await msg.edit_text(text, reply_markup=markup)
        return msg
    except TelegramBadRequest as e:
        if "message is not modified" in str(e):
            return msg
        log.warning("Не удалось отредактировать сообщение (%s), отправляю новое", e)
        return await msg.answer(text, reply_markup=markup)


async def _edit_photo(cb: CallbackQuery, buf: io.BytesIO,
                      caption: str, markup) -> None:
    """Показать график в текущем сообщении, заменив текст или прошлый график."""
    data = buf.read()
    msg = cb.message
    if msg.photo:
        media = InputMediaPhoto(
            media=BufferedInputFile(data, filename="rates.png"),
            caption=caption, parse_mode="HTML",
        )
        try:
            await msg.edit_media(media=media, reply_markup=markup)
            return
        except TelegramBadRequest as e:
            if "message is not modified" in str(e):
                try:
                    await msg.edit_reply_markup(reply_markup=markup)
                except TelegramBadRequest:
                    pass
                return
            log.warning("Не удалось заменить график (%s), отправляю новый", e)
    await msg.answer_photo(BufferedInputFile(data, filename="rates.png"),
                           caption=caption, reply_markup=markup)
    try:
        await msg.delete()
    except TelegramBadRequest:
        pass


async def _show_view(cb: CallbackQuery, db: Database, cfg: Config,
                     view: str, days: int) -> None:
    if view == "today":
        await _edit_text(cb, await build_today(db, cfg), nav_menu("ui:today"))
    elif view == "now":
        msg = await _edit_text(cb, "⏳ Запрашиваю источники…", nav_menu("ui:now"))
        try:
            rates = await collect_rates_cached(
                cfg.now_cache_ttl, include_fx=is_fx_trading_day(cfg))
            await _edit_text(cb, _now_text(rates, cfg), nav_menu("ui:now"), msg=msg)
        except Exception:  # noqa: BLE001
            log.exception("/now: источники недоступны")
            await _edit_text(cb, "😔 Источники сейчас недоступны, попробуйте позже.",
                             nav_menu("ui:now"), msg=msg)
    elif view == "stats":
        await _edit_text(cb, build_stats(await db.get_range(_start_date(cfg, days)), days),
                         period_menu(view, days))
    elif view == "history":
        await _edit_text(cb, build_history(await db.get_range(_start_date(cfg, days)), days),
                         period_menu(view, days))
    elif view == "chart":
        buf = render_chart(await db.get_range(_start_date(cfg, days)), days)
        if buf is None:
            await _edit_text(cb, "Данных для графика пока нет.",
                             nav_menu(f"ui:chart:{days}"))
            return
        await _edit_photo(cb, buf, f"📈 Динамика за {days} дн. (утро/вечер)",
                          period_menu(view, days))
    elif view == "alerts":
        alerts = await db.user_alerts(cb.from_user.id)
        if alerts:
            await _edit_text(cb, "🔔 <b>Ваши алерты</b> (нажмите, чтобы удалить):",
                             alerts_menu(alerts))
        else:
            await _edit_text(cb, "Активных алертов нет.\n"
                                 "Создать: /alert usd &gt; 3.05", nav_menu("ui:alerts"))
    elif view == "help":
        await _edit_text(cb, _help_text(cfg), nav_menu())


# ---------- команды ----------

@router.message(CommandStart())
async def cmd_start(message: Message, cfg: Config):
    await message.answer(_menu_text(cfg), reply_markup=main_menu())


@router.message(Command("help"))
async def cmd_help(message: Message, cfg: Config):
    await message.answer(_help_text(cfg), reply_markup=main_menu())


@router.message(Command("now"))
async def cmd_now(message: Message, cfg: Config):
    msg = await message.answer("⏳ Запрашиваю источники…")
    try:
        rates = await collect_rates_cached(cfg.now_cache_ttl,
                                           include_fx=is_fx_trading_day(cfg))
    except Exception:  # noqa: BLE001
        log.exception("/now: источники недоступны")
        await msg.edit_text("😔 Источники сейчас недоступны, попробуйте позже.",
                            reply_markup=nav_menu("ui:now"))
        return
    await msg.edit_text(_now_text(rates, cfg), reply_markup=nav_menu("ui:now"))


@router.message(Command("today"))
async def cmd_today(message: Message, db: Database, cfg: Config):
    await message.answer(await build_today(db, cfg), reply_markup=nav_menu("ui:today"))


@router.message(Command("history"))
async def cmd_history(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 7)
    text = build_history(await db.get_range(_start_date(cfg, days)), days)
    await message.answer(text, reply_markup=period_menu("history", days))


@router.message(Command("stats"))
async def cmd_stats(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 30)
    text = build_stats(await db.get_range(_start_date(cfg, days)), days)
    await message.answer(text, reply_markup=period_menu("stats", days))


@router.message(Command("chart"))
async def cmd_chart(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 30)
    buf = render_chart(await db.get_range(_start_date(cfg, days)), days)
    if buf is None:
        await message.answer("Данных для графика пока нет.")
        return
    await message.answer_photo(BufferedInputFile(buf.read(), filename="rates.png"),
                               caption=f"Динамика за {days} дн. (утро/вечер)",
                               reply_markup=period_menu("chart", days))


@router.message(Command("export"))
async def cmd_export(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 90)
    rows = await db.get_range(_start_date(cfg, days))
    if not rows:
        await message.answer("Нет данных для экспорта.")
        return
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "slot", "ts", "usd", "eur", "btc_usd",
                "usd_src", "eur_src", "btc_src", "backfill", "anomaly"])
    for r in rows:
        w.writerow([r.get(k) for k in ("date", "slot", "ts", "usd", "eur", "btc_usd",
                                       "usd_src", "eur_src", "btc_src",
                                       "backfill", "anomaly")])
    await message.answer_document(
        BufferedInputFile(buf.getvalue().encode("utf-8"), filename=f"rates_{days}d.csv"),
        caption=f"Снимки за {days} дн.: {len(rows)} строк",
    )


@router.message(Command("alert"))
async def cmd_alert(message: Message, db: Database, command: CommandObject):
    args = (command.args or "").split()
    if len(args) != 3 or args[0] not in ("usd", "eur", "btc") or args[1] not in (">", "<"):
        await message.answer("Формат: /alert usd &gt; 3.05\nАктивы: usd, eur, btc (BTC в USD). Пример: /alert btc &gt; 90000")
        return
    try:
        value = float(args[2])
    except ValueError:
        await message.answer("Порог должен быть числом.")
        return
    aid = await db.add_alert(message.from_user.id, args[0], args[1], value)
    await message.answer(f"🔔 Алерт #{aid} создан: {args[0].upper()} {args[1]} {value:g}. "
                         f"Проверяю на снимках и каждые ~30 мин. Сработает один раз.")


@router.message(Command("alerts"))
async def cmd_alerts(message: Message, db: Database):
    alerts = await db.user_alerts(message.from_user.id)
    if not alerts:
        await message.answer("Активных алертов нет. Создать: /alert usd &gt; 3.05",
                             reply_markup=nav_menu("ui:alerts"))
        return
    await message.answer("🔔 <b>Ваши алерты</b> (нажмите, чтобы удалить):",
                         reply_markup=alerts_menu(alerts))


@router.message(Command("subscribe"))
async def cmd_subscribe(message: Message, db: Database):
    await db.add_subscriber(message.chat.id)
    await message.answer("✅ Подписка оформлена: снимки утром/вечером + вечерний график.",
                         reply_markup=nav_menu())


@router.message(Command("unsubscribe"))
async def cmd_unsubscribe(message: Message, db: Database):
    await db.remove_subscriber(message.chat.id)
    await message.answer("🔕 Рассылка отключена.", reply_markup=nav_menu())


@router.message(Command("backfill"))
async def cmd_backfill(message: Message, db: Database, cfg: Config, command: CommandObject):
    if not cfg.is_admin(message.from_user.id):
        await message.answer("Команда доступна только админу.")
        return
    days = _parse_days(command.args, 365)
    msg = await message.answer(f"⏳ Заполняю историю за {days} дн. (НБРБ + Binance)…")
    try:
        added = await backfill(db, cfg, days)
        await msg.edit_text(f"✅ Бэкфилл готов: FX-снимков {added['fx']}, BTC-точек {added['btc']}.\n"
                            f"<i>Помечены как история: во внутридневных сделках не участвуют.</i>")
    except Exception:  # noqa: BLE001
        log.exception("backfill")
        await msg.edit_text("😔 Бэкфилл не удался — смотрите логи.")


@router.message(Command("status"))
async def cmd_status(message: Message, db: Database, cfg: Config):
    if not cfg.is_admin(message.from_user.id):
        await message.answer("Команда доступна только админу.")
        return
    last = await db.last_snapshot()
    uptime = int(time.monotonic() - START_TIME)
    async with db.conn.execute("SELECT COUNT(*) FROM alerts WHERE active=1") as cur:
        n_alerts = (await cur.fetchone())[0]
    async with db.conn.execute("SELECT COUNT(*) FROM snapshots WHERE anomaly=1") as cur:
        n_anomaly = (await cur.fetchone())[0]
    text = (
        f"🩺 <b>Статус</b>\n"
        f"Аптайм: {uptime // 3600} ч {(uptime % 3600) // 60} мин\n"
        f"Снимков: {await db.count_snapshots()} (аномальных: {n_anomaly})\n"
        f"Подписчиков: {len(await db.subscribers())} · алертов: {n_alerts}\n"
        f"Снимки: 🌅 {cfg.morning_str} · 🌇 {cfg.evening_str} ({cfg.tz})\n"
    )
    if last:
        text += (f"Последний: {last['date']} {last['slot']} "
                 f"(FX: {last['usd_src'] or '—'}, BTC: {last['btc_src'] or '—'})")
    else:
        text += "Снимков ещё не было."
    await message.answer(text, reply_markup=main_menu())


# ---------- inline-меню ----------

@router.callback_query(F.data == "ui:menu")
async def cb_menu(cb: CallbackQuery, cfg: Config):
    await cb.answer()
    await _edit_text(cb, _menu_text(cfg), main_menu())


@router.callback_query(F.data == "ui:close")
async def cb_close(cb: CallbackQuery):
    await cb.answer("Закрыто")
    try:
        await cb.message.delete()
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("ui:"))
async def cb_ui(cb: CallbackQuery, db: Database, cfg: Config):
    _, view, *rest = cb.data.split(":")
    await cb.answer()
    if view == "subscribe":
        subs = await db.subscribers()
        if cb.message.chat.id in subs:
            await db.remove_subscriber(cb.message.chat.id)
            text = "🔕 Рассылка отключена."
        else:
            await db.add_subscriber(cb.message.chat.id)
            text = "✅ Подписка оформлена: снимки утром/вечером + вечерний график."
        await _edit_text(cb, text, nav_menu("ui:subscribe"))
        return
    defaults = {"stats": 30, "history": 7, "chart": 30}
    days = _parse_days(rest[0] if rest else None, defaults.get(view, 30))
    await _show_view(cb, db, cfg, view, days)


@router.callback_query(F.data.startswith("alertdel:"))
async def cb_alertdel(cb: CallbackQuery, db: Database):
    aid = int(cb.data.split(":")[1])
    await db.deactivate_alert(aid, cb.from_user.id)
    await cb.answer(f"Алерт #{aid} удалён")
    alerts = await db.user_alerts(cb.from_user.id)
    if alerts:
        await _edit_text(cb, "🔔 <b>Ваши алерты</b> (нажмите, чтобы удалить):",
                         alerts_menu(alerts))
    else:
        await _edit_text(cb, "Активных алертов больше нет.", nav_menu("ui:alerts"))


# старые кнопки из уже отправленных сообщений: открываем новое меню
@router.callback_query(
    F.data.startswith("menu:") | F.data.startswith("period:") | F.data.startswith("preset:")
)
async def cb_legacy(cb: CallbackQuery, cfg: Config):
    await cb.answer("Меню обновилось")
    await _edit_text(cb, _menu_text(cfg), main_menu())
