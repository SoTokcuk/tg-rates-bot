"""Команды и inline-меню Telegram-бота."""
from __future__ import annotations

import csv
import io
import logging
import time
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from .analytics import (
    ASSETS, PRESETS, build_days, profitability, resolve_costs, stats,
)
from .backfill import backfill
from .charts import render_chart
from .config import Config
from .db import Database
from .keyboards import alerts_menu, main_menu, period_menu, preset_menu
from .scheduler import format_snapshot, is_fx_trading_day, today_str
from .sources import collect_rates_cached

log = logging.getLogger(__name__)
router = Router()
START_TIME = time.monotonic()

HELP = """<b>Курсы РБ: USD/EUR (БВФБ) и BTC/USD (BYNEX)</b>

Снимки: 🌅 {morning} и 🌇 {evening} (Минск). В выходные валюты не торгуются — снимается только BTC.

<b>Команды:</b>
/today — снимки за сегодня и изменение за день
/now — текущие курсы (кэш 60 с)
/history [дней] — таблица утро→вечер (7)
/stats [дней] — мин/макс, средние, волатильность (30)
/chart [дней] — график динамики (30)
/profit [дней] [сумма] [пресет|комиссия%] — стратегии (30, {amount}, {preset})
/compare [дней] — сравнение стратегий таблицей
/export [дней] — CSV со снимками
/alert usd &gt; 3.05 — уведомить при пересечении порога (usd/eur/btc, &gt; или &lt;; BTC в USD)
/alerts — список алертов
/settings [сумма] [пресет] — свои умолчания для /profit
/subscribe /unsubscribe — рассылка снимков и вечернего графика
/backfill [дней] — заполнить историю из НБРБ/Binance (админ)
/status — состояние бота (админ)

<b>Пресеты издержек:</b> bank (спред 1.5%), birzha (0.1% + 0.1%/сторона), bynex (0.3% + 0.25%/сторона), zero. Можно число — своя комиссия %/сторона.

<b>Стратегии:</b> купил утром→продал вечером · шорт (продал утром→откупил вечером) · купил вечером→продал утром · купить и держать. Сумма — в BYN для USD/EUR и в USD для BTC.
"""


# ---------- форматирование ----------

def _fmt_date(d: str) -> str:
    return datetime.strptime(d, "%Y-%m-%d").strftime("%d.%m")


def _pct(x: float) -> str:
    return f"{x:+.2f}%"


def _money(x: float) -> str:
    return f"{x:+,.2f}".replace(",", " ")


def _start_date(cfg: Config, days: int) -> str:
    return (datetime.now(cfg.tz) - timedelta(days=days - 1)).strftime("%Y-%m-%d")


def _parse_days(text: str | None, default: int, limit: int = 1000) -> int:
    if not text:
        return default
    try:
        return max(1, min(limit, int(text)))
    except ValueError:
        return default


async def _user_costs(db: Database, cfg: Config, user_id: int,
                      override: str | None = None):
    """-> (amount, spread, fee, desc) с учётом настроек пользователя."""
    s = await db.get_settings(user_id)
    amount = s.get("amount") or cfg.default_amount
    preset = override if override is not None else s.get("preset")
    if preset is not None:
        try:
            preset = float(preset)
        except (TypeError, ValueError):
            pass
    spread, fee, desc = resolve_costs(preset, cfg.fee_pct)
    return amount, spread, fee, desc


async def _send_long(message: Message, text: str, **kw) -> None:
    """Telegram-лимит 4096: режем по строкам, клавиатуру — к последней части."""
    if len(text) <= 4096:
        await message.answer(text, **kw)
        return
    chunks, cur, cur_len = [], [], 0
    for line in text.split("\n"):
        if cur_len + len(line) + 1 > 4000 and cur:
            chunks.append("\n".join(cur))
            cur, cur_len = [], 0
        cur.append(line)
        cur_len += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))
    for i, chunk in enumerate(chunks):
        await message.answer(chunk, **({} if i < len(chunks) - 1 else kw))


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


def build_history(rows: list[dict], days: int) -> str:
    data = build_days(rows)
    if not data:
        return "История пуста — подождите первые снимки или /backfill."
    lines = ["дата   USD у→в       EUR у→в       BTC/USD у→в, тыс"]
    for date, slots in list(data.items())[-days:]:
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
    return f"<b>История, {days} дн.</b>\n<pre>" + "\n".join(lines) + "</pre>"


def _strategy_block(title: str, t: dict | None, amount: float, unit: str = "BYN") -> str:
    if not t:
        return f"<b>{title}</b>\nнедостаточно данных"
    lines = [
        f"<b>{title}</b>",
        f"Сделок: {t['n']} · прибыльных: {t['wins']} ({t['win_pct']:.0f}%) · "
        f"итог: <b>{_pct(t['total_pct'])}</b> · ср/сделку {_pct(t['avg_pct'])}",
        f"На {amount:g} {unit}: <b>{_money(t['fixed_profit'])} {unit}</b> · "
        f"просадка {t['max_drawdown_pct']:.2f}% · серии +{t['win_streak']}/−{t['loss_streak']}",
        f"Лучшая {_pct(t['best'][1])} ({t['best'][0]}) · худшая {_pct(t['worst'][1])} ({t['worst'][0]})",
    ]
    if t["best_weekday"]:
        wd, avg = t["best_weekday"]
        lines[-1] += f" · лучший день: {wd} ({_pct(avg)})"
    return "\n".join(lines)


def build_profit(rows: list[dict], days: int, amount: float,
                 spread: float, fee: float, desc: str) -> str:
    pr = profitability(rows, amount, spread, fee)
    if not any(v["intraday"] or v["overnight"] for v in pr.values()):
        return "Недостаточно данных: нужны утренние и вечерние снимки (или /backfill)."
    parts = [f"<b>Прибыльность за {days} дн.</b>\n"
             f"Сумма {amount:g} (BYN для USD/EUR, USD для BTC) · издержки: {desc}"]
    for key, a in pr.items():
        unit = "USD" if key == "btc" else "BYN"
        block = [f"\n━━━ <b>{a['name']}</b> ━━━"]
        if a["skipped"]:
            block.append(f"<i>пропущено сделок (разные источники/бэкфилл/аномалии): {a['skipped']}</i>")
        block.append(_strategy_block("🌅→🌇 Купил утром, продал вечером", a["intraday"], amount, unit))
        block.append(_strategy_block("📉 Шорт: продал утром, откупил вечером", a["short"], amount, unit))
        block.append(_strategy_block("🌇→🌅 Купил вечером, продал утром", a["overnight"], amount, unit))
        if a["hold"]:
            h = a["hold"]
            block.append(
                f"<b>📦 Купить и держать</b> ({_fmt_date(h['from'])} → {_fmt_date(h['to'])}): "
                f"{_pct(h['pct'])} ({_money(h['profit'])} {unit})"
            )
        parts.append("\n".join(block))
    parts.append("\n<i>Покупка по ask, продажа по bid (спред) + комиссия на сторону. "
                 "BTC — пара BTC/USD (BYNEX), прибыль в USD. Overnight между соседними торговыми днями.</i>")
    return "\n".join(parts)


def build_compare(rows: list[dict], days: int, spread: float, fee: float) -> str:
    pr = profitability(rows, 1000, spread, fee)
    lines = [f"актив     утро→вечер   шорт    overnight   hold", "─" * 52]
    any_data = False
    for a in pr.values():
        cells = [a["name"].ljust(9)]
        for key in ("intraday", "short", "overnight"):
            t = a[key]
            cells.append(f"{t['total_pct']:+8.2f}%" if t else "      —  ")
            any_data |= t is not None
        h = a["hold"]
        cells.append(f"{h['pct']:+8.2f}%" if h else "      —  ")
        lines.append(" ".join(cells))
    if not any_data:
        return "Недостаточно данных для сравнения."
    return f"<b>Сравнение стратегий, {days} дн.</b> (итог, сложные %)\n<pre>" + "\n".join(lines) + "</pre>"


# ---------- команды ----------

def _help_text(cfg: Config, preset: str) -> str:
    return HELP.format(morning=cfg.morning_str, evening=cfg.evening_str,
                       amount=f"{cfg.default_amount:g}", preset=preset)


@router.message(CommandStart())
async def cmd_start(message: Message, cfg: Config):
    await message.answer(_help_text(cfg, f"{cfg.fee_pct:g}%"), reply_markup=main_menu())


@router.message(Command("help"))
async def cmd_help(message: Message, cfg: Config):
    await message.answer(_help_text(cfg, f"{cfg.fee_pct:g}%"), reply_markup=main_menu())


@router.message(Command("now"))
async def cmd_now(message: Message, cfg: Config):
    msg = await message.answer("⏳ Запрашиваю источники…")
    try:
        rates = await collect_rates_cached(cfg.now_cache_ttl, include_fx=is_fx_trading_day(cfg))
    except Exception:  # noqa: BLE001
        log.exception("/now: источники недоступны")
        await msg.edit_text("😔 Источники сейчас недоступны, попробуйте позже.")
        return
    await msg.edit_text("📡 <b>Сейчас</b>\n" + format_snapshot(rates, cfg, "morning").split("\n", 1)[1])


@router.message(Command("today"))
async def cmd_today(message: Message, db: Database, cfg: Config):
    await message.answer(await build_today(db, cfg), reply_markup=main_menu())


@router.message(Command("history"))
async def cmd_history(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 7)
    await _send_long(message, build_history(await db.get_range(_start_date(cfg, days)), days),
                     reply_markup=main_menu())


@router.message(Command("stats"))
async def cmd_stats(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 30)
    await _send_long(message, build_stats(await db.get_range(_start_date(cfg, days)), days),
                     reply_markup=main_menu())


@router.message(Command("chart"))
async def cmd_chart(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 30)
    buf = render_chart(await db.get_range(_start_date(cfg, days)), days)
    if buf is None:
        await message.answer("Данных для графика пока нет.")
        return
    await message.answer_photo(BufferedInputFile(buf.read(), filename="rates.png"),
                               caption=f"Динамика за {days} дн. (утро/вечер)")


@router.message(Command("profit"))
async def cmd_profit(message: Message, db: Database, cfg: Config, command: CommandObject):
    args = (command.args or "").split()
    days = _parse_days(args[0] if args else None, 30)
    amount, spread, fee, desc = await _user_costs(db, cfg, message.from_user.id,
                                                  args[2] if len(args) > 2 else None)
    if len(args) > 1:
        try:
            amount = float(args[1])
        except ValueError:
            await message.answer("Формат: /profit [дней] [сумма BYN] [пресет|комиссия %]")
            return
    rows = await db.get_range(_start_date(cfg, days))
    await _send_long(message, build_profit(rows, days, amount, spread, fee, desc),
                     reply_markup=main_menu())


@router.message(Command("compare"))
async def cmd_compare(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 30)
    _, spread, fee, desc = await _user_costs(db, cfg, message.from_user.id)
    text = build_compare(await db.get_range(_start_date(cfg, days)), days, spread, fee)
    await message.answer(text + f"\n<i>Издержки: {desc}</i>", reply_markup=main_menu())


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


@router.message(Command("settings"))
async def cmd_settings(message: Message, db: Database, cfg: Config, command: CommandObject):
    args = (command.args or "").split()
    if args:
        amount = preset = None
        for arg in args:
            try:
                amount = float(arg)
            except ValueError:
                if arg in PRESETS:
                    preset = arg
                else:
                    await message.answer(f"Пресет должен быть {'/'.join(PRESETS)} или числом (%).")
                    return
        await db.set_settings(message.from_user.id, amount=amount, preset=preset)
    s = await db.get_settings(message.from_user.id)
    amount = s.get("amount") or cfg.default_amount
    preset = s.get("preset") or f"{cfg.fee_pct:g}% (из .env)"
    await message.answer(
        f"⚙️ <b>Ваши умолчания для /profit</b>\n"
        f"Сумма: <b>{amount:g}</b> (BYN для USD/EUR, USD для BTC)\nИздержки: <b>{preset}</b>\n\n"
        f"Сменить: /settings 2000 bynex\nИли выберите пресет кнопками:",
        reply_markup=preset_menu(),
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
        await message.answer("Активных алертов нет. Создать: /alert usd &gt; 3.05")
        return
    await message.answer("🔔 <b>Ваши алерты</b> (нажмите, чтобы удалить):",
                         reply_markup=alerts_menu(alerts))


@router.message(Command("subscribe"))
async def cmd_subscribe(message: Message, db: Database):
    await db.add_subscriber(message.chat.id)
    await message.answer("✅ Подписка оформлена: снимки утром/вечером + вечерний график.")


@router.message(Command("unsubscribe"))
async def cmd_unsubscribe(message: Message, db: Database):
    await db.remove_subscriber(message.chat.id)
    await message.answer("🔕 Рассылка отключена.")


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
    await message.answer(text)


# ---------- inline-меню ----------

@router.callback_query(F.data == "menu:back")
async def cb_back(cb: CallbackQuery, cfg: Config):
    await cb.message.edit_text(_help_text(cfg, f"{cfg.fee_pct:g}%"), reply_markup=main_menu())
    await cb.answer()


@router.callback_query(F.data.startswith("menu:"))
async def cb_menu(cb: CallbackQuery, db: Database, cfg: Config):
    action = cb.data.split(":")[1]
    await cb.answer()
    if action == "today":
        await cb.message.answer(await build_today(db, cfg), reply_markup=main_menu())
    elif action == "now":
        try:
            rates = await collect_rates_cached(cfg.now_cache_ttl, include_fx=is_fx_trading_day(cfg))
            await cb.message.answer("📡 <b>Сейчас</b>\n" + format_snapshot(rates, cfg, "morning").split("\n", 1)[1])
        except Exception:  # noqa: BLE001
            await cb.message.answer("😔 Источники недоступны.")
    elif action in ("stats", "chart", "profit", "history", "compare"):
        titles = {"stats": "📊 Статистика", "chart": "📈 График", "profit": "💰 Прибыльность",
                  "history": "📜 История", "compare": "⚖️ Сравнение"}
        await cb.message.answer(f"{titles[action]} — за сколько дней?",
                                reply_markup=period_menu(action))
    elif action == "settings":
        s = await db.get_settings(cb.from_user.id)
        amount = s.get("amount") or cfg.default_amount
        preset = s.get("preset") or f"{cfg.fee_pct:g}% (из .env)"
        await cb.message.answer(
            f"⚙️ Сумма: <b>{amount:g}</b> (BYN для USD/EUR, USD для BTC) · издержки: <b>{preset}</b>\n"
            f"Сменить: /settings 2000 bynex · пресет кнопками:",
            reply_markup=preset_menu())
    elif action == "alerts":
        alerts = await db.user_alerts(cb.from_user.id)
        if alerts:
            await cb.message.answer("🔔 Ваши алерты (нажмите, чтобы удалить):",
                                    reply_markup=alerts_menu(alerts))
        else:
            await cb.message.answer("Алертов нет. Создать: /alert usd &gt; 3.05")
    elif action == "subscribe":
        subs = await db.subscribers()
        if cb.message.chat.id in subs:
            await db.remove_subscriber(cb.message.chat.id)
            await cb.message.answer("🔕 Рассылка отключена.")
        else:
            await db.add_subscriber(cb.message.chat.id)
            await cb.message.answer("✅ Подписка оформлена.")


@router.callback_query(F.data.startswith("period:"))
async def cb_period(cb: CallbackQuery, db: Database, cfg: Config):
    _, view, days_s = cb.data.split(":")
    days = int(days_s)
    await cb.answer()
    rows = await db.get_range(_start_date(cfg, days))
    if view == "chart":
        buf = render_chart(rows, days)
        if buf is None:
            await cb.message.answer("Данных для графика пока нет.")
            return
        await cb.message.answer_photo(BufferedInputFile(buf.read(), filename="rates.png"),
                                      caption=f"Динамика за {days} дн.")
        await cb.message.answer("Что дальше?", reply_markup=main_menu())
        return
    if view == "stats":
        text = build_stats(rows, days)
    elif view == "history":
        text = build_history(rows, days)
    elif view == "compare":
        _, spread, fee, desc = await _user_costs(db, cfg, cb.from_user.id)
        text = build_compare(rows, days, spread, fee) + f"\n<i>Издержки: {desc}</i>"
    else:  # profit
        amount, spread, fee, desc = await _user_costs(db, cfg, cb.from_user.id)
        text = build_profit(rows, days, amount, spread, fee, desc)
    await _send_long(cb.message, text, reply_markup=main_menu())


@router.callback_query(F.data.startswith("preset:"))
async def cb_preset(cb: CallbackQuery, db: Database):
    preset = cb.data.split(":")[1]
    await db.set_settings(cb.from_user.id, preset=preset)
    await cb.answer(f"Пресет {preset} сохранён")
    await cb.message.answer(f"✅ Издержки по умолчанию: <b>{preset}</b> ({PRESETS[preset]['desc']}). "
                            f"Действует в /profit и /compare.")


@router.callback_query(F.data.startswith("alertdel:"))
async def cb_alertdel(cb: CallbackQuery, db: Database):
    aid = int(cb.data.split(":")[1])
    await db.deactivate_alert(aid, cb.from_user.id)
    await cb.answer(f"Алерт #{aid} удалён")
    alerts = await db.user_alerts(cb.from_user.id)
    if alerts:
        await cb.message.edit_reply_markup(reply_markup=alerts_menu(alerts))
    else:
        await cb.message.edit_text("Активных алертов больше нет.")
