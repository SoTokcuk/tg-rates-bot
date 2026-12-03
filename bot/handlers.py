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

from .analytics import build_days, stats
from .assets import (
    CATALOG, CRYPTO_KEYS, FIAT_KEYS, asset_name, asset_precision,
    get_asset, resolve_asset, source_label,
)
from .backfill import backfill
from .charts import render_chart
from .config import Config
from .db import Database
from .keyboards import (
    alerts_menu, asset_group_menu, assets_menu, chart_assets_menu,
    chart_period_menu, chart_result_menu, main_menu, nav_menu, period_menu,
)
from .scheduler import format_snapshot, is_fx_trading_day, today_str
from .sources import clear_cache, collect_rates_cached

log = logging.getLogger(__name__)
router = Router()
START_TIME = time.monotonic()

HISTORY_MAX_LINES = 110

HELP = """<b>Курсы РБ: валюты (БВФБ/НБРБ) и крипта (BYNEX/Binance)</b>

Снимки: 🌅 {morning} и 🌇 {evening} (Минск). В выходные валюты не торгуются — снимается только крипта.

<b>Команды:</b>
/today — снимки за сегодня и изменение за день
/now — текущие курсы (кэш 60 с)
/chart — график: выбрать актив и период
/history [дней] — история утро→вечер (7)
/stats [дней] — мин/макс, средние, волатильность (30)
/export [дней] — CSV со снимками
/alert btc &gt; 90000 — уведомить при пересечении порога (usd, eur, rub, cny, btc, eth…)
/alerts — список алертов
/subscribe /unsubscribe — рассылка снимков и вечернего графика
/backfill [дней] — заполнить историю (админ)
/status — состояние бота (админ)

<b>Активы:</b> кнопка 🧺 в меню — добавить или убрать валюту/криптовалюту.
<b>График:</b> выберите актив, затем период; кнопка «Дневной» переключает вид.
"""


# ---------- форматирование ----------

def _fmt_date(d: str) -> str:
    return datetime.strptime(d, "%Y-%m-%d").strftime("%d.%m")


def _pct(x: float) -> str:
    return f"{x:+.2f}%"


def _num(value: float, precision: int) -> str:
    return f"{value:,.{precision}f}".replace(",", " ")


def _start_date(cfg: Config, days: int) -> str:
    return (datetime.now(cfg.tz) - timedelta(days=days - 1)).strftime("%Y-%m-%d")


def _parse_days(text: str | None, default: int, limit: int = 1000) -> int:
    if not text:
        return default
    try:
        return max(1, min(limit, int(text)))
    except ValueError:
        return default


def _fmt_hist(key: str, value: float | None) -> str:
    if value is None:
        return "—"
    meta = get_asset(key)
    if meta and meta.kind == "fiat":
        return f"{value:.{meta.precision}f}"
    if value >= 1000:
        return f"{value / 1000:.2f}k"
    if value >= 1:
        return f"{value:.2f}"
    return f"{value:.{asset_precision(key)}f}"


def _menu_text(cfg: Config) -> str:
    return (
        "📊 <b>Курсы РБ</b>\n"
        "Валюты — БВФБ/НБРБ · крипта — BYNEX/Binance\n"
        f"Снимки: 🌅 {cfg.morning_str} · 🌇 {cfg.evening_str} (Минск)\n\n"
        "Выберите раздел кнопками ниже. Все команды — /help."
    )


def _help_text(cfg: Config) -> str:
    return HELP.format(morning=cfg.morning_str, evening=cfg.evening_str)


def _now_text(rates: dict, cfg: Config, assets: list[str]) -> str:
    body = format_snapshot(rates, cfg, "morning", assets).split("\n", 1)
    return "📡 <b>Сейчас</b>\n" + (body[1] if len(body) > 1 else "")


# ---------- builders ----------

async def build_today(db: Database, cfg: Config) -> str:
    date = today_str(cfg)
    assets = await db.tracked_assets()
    m = await db.get_snapshot(date, "morning")
    e = await db.get_snapshot(date, "evening")
    if not m and not e:
        return (f"За {date} снимков ещё нет.\n"
                f"🌅 {cfg.morning_str} · 🌇 {cfg.evening_str} (Минск). Можно посмотреть /now.")
    parts = []
    if m:
        parts.append(format_snapshot(m, cfg, "morning", assets))
    if e:
        parts.append(format_snapshot(e, cfg, "evening", assets))
    if m and e:
        lines = ["\n<b>За день (утро → вечер):</b>"]
        for key in assets:
            if m.get(key) and e.get(key):
                lines.append(f"{asset_name(key)}: {_pct((e[key] / m[key] - 1) * 100)}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def build_stats(rows: list[dict], days: int, assets: list[str]) -> str:
    st = stats(rows, assets)
    if not st:
        return "Данных пока нет — подождите первые снимки или сделайте /backfill."
    parts = [f"<b>Статистика за {days} дн.</b>"]
    for s in st.values():
        p = s["prec"]
        parts.append(
            f"\n<b>{s['name']}</b> ({s['n_days']} дн. с данными)\n"
            f"Изменение: {_pct(s['change_pct'])} "
            f"({_fmt_date(s['first'][0])} → {_fmt_date(s['last'][0])})\n"
            f"Мин: {_num(s['min'][1], p)} ({_fmt_date(s['min'][0])}) · "
            f"Макс: {_num(s['max'][1], p)} ({_fmt_date(s['max'][0])})\n"
            f"Среднее: утро {_num(s['avg_morning'], p)} · "
            f"вечер {_num(s['avg_evening'], p)}\n"
            f"Среднее движение утро→вечер: {_pct(s['avg_intraday_pct'])} "
            f"(волатильность {s['volatility_pct']:.2f}%)"
        )
    return "\n".join(parts)


def build_history(rows: list[dict], days: int, assets: list[str],
                  max_lines: int = HISTORY_MAX_LINES) -> str:
    data = build_days(rows)
    if not data:
        return "История пуста — подождите первые снимки или /backfill."
    keys = [k for k in assets
            if any(slots.get("morning", {}).get(k) or slots.get("evening", {}).get(k)
                   for slots in data.values())]
    if not keys:
        return "По выбранным активам истории пока нет."
    per_asset = max(3, max_lines // len(keys))
    show_days = min(days, per_asset)
    dates = list(data)[-show_days:]
    parts = [f"<b>История, {days} дн.</b>"]
    for key in keys:
        lines = []
        for date in dates:
            slots = data[date]
            m = slots.get("morning", {}).get(key)
            e = slots.get("evening", {}).get(key)
            if m is None and e is None:
                continue
            lines.append(f"{_fmt_date(date)}  {_fmt_hist(key, m)}→{_fmt_hist(key, e)}")
        if lines:
            parts.append(f"\n<b>{asset_name(key)}</b>\n<pre>"
                         + "\n".join(lines) + "</pre>")
    if len(data) > show_days:
        parts.append(f"\n<i>показаны последние {show_days} дн. из {len(data)}; "
                     f"полные данные — /export {days}</i>")
    return "\n".join(parts)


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


# ---------- активы ----------

async def _assets_view(cb: CallbackQuery, db: Database, group: str | None = None,
                       status: str | None = None, msg: Message | None = None) -> None:
    tracked = set(await db.tracked_assets())
    if group in ("fiat", "crypto"):
        keys = FIAT_KEYS if group == "fiat" else CRYPTO_KEYS
        items = [CATALOG[k] for k in keys]
        title = "💵 Валюты" if group == "fiat" else "₿ Криптовалюты"
        text = (f"<b>{title}</b>\n"
                "Нажмите на актив, чтобы включить или выключить сбор.")
        markup = asset_group_menu(items, tracked)
    else:
        names = ", ".join(asset_name(k) for k in tracked) or "—"
        text = (f"🧺 <b>Активы</b>\nОтслеживается: {names}.\n"
                "Выберите группу:")
        markup = assets_menu()
    if status:
        text = f"{status}\n\n{text}"
    await _edit_text(cb, text, markup, msg=msg)


async def _toggle_asset(cb: CallbackQuery, db: Database, cfg: Config,
                        key: str) -> None:
    meta = get_asset(key)
    if meta is None:
        await _assets_view(cb, db, status="Актив не найден.")
        return
    tracked = await db.tracked_assets()
    if key in tracked:
        if len(tracked) == 1:
            await _assets_view(cb, db, meta.kind,
                               status=f"⚠️ {meta.name} — последний актив, отключить нельзя.")
            return
        await db.set_tracked(key, False)
        clear_cache()
        await _assets_view(cb, db, meta.kind, status=f"⬜ {meta.name} выключен.")
        return

    await db.set_tracked(key, True)
    clear_cache()
    msg = await _edit_text(cb, f"⏳ {meta.name} добавлен, загружаю историю за 365 дн.…",
                           nav_menu())
    try:
        added = await backfill(db, cfg, 365, assets=[key])
        status = f"✅ {meta.name} добавлен, история: {added['points']} снимков."
    except Exception:  # noqa: BLE001
        log.exception("backfill %s", key)
        status = f"✅ {meta.name} добавлен, но история не загрузилась."
    await _assets_view(cb, db, meta.kind, status=status, msg=msg)


# ---------- график ----------

async def _chart_assets_view(cb: CallbackQuery, db: Database,
                             status: str | None = None) -> None:
    items = [get_asset(k) for k in await db.tracked_assets()]
    text = "📈 <b>График</b>\nВыберите актив:"
    if status:
        text = f"{status}\n\n{text}"
    await _edit_text(cb, text, chart_assets_menu(items))


async def _chart_period_view(cb: CallbackQuery, key: str) -> None:
    meta = get_asset(key)
    await _edit_text(cb, f"📈 <b>{meta.name}</b>\nВыберите период:",
                     chart_period_menu(key))


async def _chart_view(cb: CallbackQuery, db: Database, cfg: Config,
                      key: str, days: int, mode: str) -> None:
    meta = get_asset(key)
    buf = render_chart(await db.get_range(_start_date(cfg, days)), key, days, mode)
    if buf is None:
        await _edit_text(cb, f"По {meta.name} пока нет данных за {days} дн.",
                         nav_menu(f"ui:chart:{key}"))
        return
    label = "дневной" if mode == "daily" else "утро/вечер"
    await _edit_photo(cb, buf, f"📈 {meta.name} · {days} дн. · {label}",
                      chart_result_menu(key, days, mode))


# ---------- команды ----------

@router.message(CommandStart())
async def cmd_start(message: Message, cfg: Config):
    await message.answer(_menu_text(cfg), reply_markup=main_menu())


@router.message(Command("help"))
async def cmd_help(message: Message, cfg: Config):
    await message.answer(_help_text(cfg), reply_markup=main_menu())


@router.message(Command("now"))
async def cmd_now(message: Message, db: Database, cfg: Config):
    msg = await message.answer("⏳ Запрашиваю источники…")
    try:
        assets = await db.tracked_assets()
        rates = await collect_rates_cached(cfg.now_cache_ttl, assets,
                                           include_fx=is_fx_trading_day(cfg))
    except Exception:  # noqa: BLE001
        log.exception("/now: источники недоступны")
        await msg.edit_text("😔 Источники сейчас недоступны, попробуйте позже.",
                            reply_markup=nav_menu("ui:now"))
        return
    await msg.edit_text(_now_text(rates, cfg, assets), reply_markup=nav_menu("ui:now"))


@router.message(Command("today"))
async def cmd_today(message: Message, db: Database, cfg: Config):
    await message.answer(await build_today(db, cfg), reply_markup=nav_menu("ui:today"))


@router.message(Command("history"))
async def cmd_history(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 7)
    assets = await db.tracked_assets()
    text = build_history(await db.get_range(_start_date(cfg, days)), days, assets)
    await message.answer(text, reply_markup=period_menu("history", days))


@router.message(Command("stats"))
async def cmd_stats(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 30)
    assets = await db.tracked_assets()
    text = build_stats(await db.get_range(_start_date(cfg, days)), days, assets)
    await message.answer(text, reply_markup=period_menu("stats", days))


@router.message(Command("chart"))
async def cmd_chart(message: Message, db: Database):
    items = [get_asset(k) for k in await db.tracked_assets()]
    await message.answer("📈 <b>График</b>\nВыберите актив:",
                         reply_markup=chart_assets_menu(items))


@router.message(Command("export"))
async def cmd_export(message: Message, db: Database, cfg: Config, command: CommandObject):
    days = _parse_days(command.args, 90)
    rows = await db.get_range(_start_date(cfg, days))
    if not rows:
        await message.answer("Нет данных для экспорта.")
        return
    assets = [k for k in CATALOG if any(k in r for r in rows)]
    if not assets:
        assets = await db.tracked_assets()
    header = (["date", "slot", "ts", "backfill", "anomaly"] + assets
              + [f"{k}_src" for k in assets])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(k) for k in header])
    await message.answer_document(
        BufferedInputFile(buf.getvalue().encode("utf-8"), filename=f"rates_{days}d.csv"),
        caption=f"Снимки за {days} дн.: {len(rows)} строк",
    )


@router.message(Command("alert"))
async def cmd_alert(message: Message, db: Database, command: CommandObject):
    args = (command.args or "").split()
    key = resolve_asset(args[0]) if args else None
    if len(args) != 3 or key is None or args[1] not in (">", "<"):
        await message.answer(
            "Формат: /alert btc &gt; 90000\n"
            "Активы: usd, eur, rub, cny, gbp, pln, uah, kzt, "
            "btc, eth, sol, bnb, xrp, ton, doge, ada, ltc, trx.")
        return
    try:
        value = float(args[2])
    except ValueError:
        await message.answer("Порог должен быть числом.")
        return
    aid = await db.add_alert(message.from_user.id, key, args[1], value)
    await message.answer(f"🔔 Алерт #{aid} создан: {asset_name(key)} {args[1]} {value:g}. "
                         f"Проверяю на снимках и каждые ~30 мин. Сработает один раз.")


@router.message(Command("alerts"))
async def cmd_alerts(message: Message, db: Database):
    alerts = await db.user_alerts(message.from_user.id)
    if not alerts:
        await message.answer("Активных алертов нет. Создать: /alert btc &gt; 90000",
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
    msg = await message.answer(f"⏳ Заполняю историю за {days} дн.…")
    try:
        added = await backfill(db, cfg, days)
        await msg.edit_text(f"✅ Бэкфилл готов: {added['points']} снимков "
                            f"по {added['assets']} активам.\n"
                            f"<i>Помечены как история.</i>")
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
    async with db.conn.execute("SELECT COUNT(*) FROM quotes WHERE anomaly=1") as cur:
        n_anomaly = (await cur.fetchone())[0]
    assets = await db.tracked_assets()
    text = (
        f"🩺 <b>Статус</b>\n"
        f"Аптайм: {uptime // 3600} ч {(uptime % 3600) // 60} мин\n"
        f"Активов: {len(assets)} · снимков: {await db.count_snapshots()} "
        f"(аномальных котировок: {n_anomaly})\n"
        f"Подписчиков: {len(await db.subscribers())} · алертов: {n_alerts}\n"
        f"Снимки: 🌅 {cfg.morning_str} · 🌇 {cfg.evening_str} ({cfg.tz})\n"
    )
    if last:
        srcs = []
        for key in assets:
            label = source_label(last.get(f"{key}_src"))
            if label != "—" and label not in srcs:
                srcs.append(label)
        text += (f"Последний: {last['date']} {last['slot']} "
                 f"({', '.join(srcs) or '—'})")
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
    parts = cb.data.split(":")
    view = parts[1] if len(parts) > 1 else ""
    await cb.answer()

    if view == "today":
        await _edit_text(cb, await build_today(db, cfg), nav_menu("ui:today"))
    elif view == "now":
        assets = await db.tracked_assets()
        msg = await _edit_text(cb, "⏳ Запрашиваю источники…", nav_menu("ui:now"))
        try:
            rates = await collect_rates_cached(
                cfg.now_cache_ttl, assets, include_fx=is_fx_trading_day(cfg))
            await _edit_text(cb, _now_text(rates, cfg, assets),
                             nav_menu("ui:now"), msg=msg)
        except Exception:  # noqa: BLE001
            log.exception("/now: источники недоступны")
            await _edit_text(cb, "😔 Источники сейчас недоступны, попробуйте позже.",
                             nav_menu("ui:now"), msg=msg)
    elif view in ("stats", "history"):
        assets = await db.tracked_assets()
        default = 30 if view == "stats" else 7
        days = _parse_days(parts[2] if len(parts) > 2 else None, default)
        rows = await db.get_range(_start_date(cfg, days))
        text = (build_stats(rows, days, assets) if view == "stats"
                else build_history(rows, days, assets))
        await _edit_text(cb, text, period_menu(view, days))
    elif view == "chart":
        if len(parts) == 2:
            await _chart_assets_view(cb, db)
        elif parts[2] not in CATALOG:
            await _chart_assets_view(cb, db, "Актив не найден, выберите из списка.")
        elif len(parts) == 3:
            await _chart_period_view(cb, parts[2])
        else:
            days = _parse_days(parts[3] if len(parts) > 3 else None, 30)
            mode = parts[4] if len(parts) > 4 and parts[4] in ("both", "daily") else "both"
            await _chart_view(cb, db, cfg, parts[2], days, mode)
    elif view == "assets":
        group = parts[2] if len(parts) > 2 and parts[2] in ("fiat", "crypto") else None
        await _assets_view(cb, db, group)
    elif view == "asset":
        await _toggle_asset(cb, db, cfg, parts[2] if len(parts) > 2 else "")
    elif view == "alerts":
        alerts = await db.user_alerts(cb.from_user.id)
        if alerts:
            await _edit_text(cb, "🔔 <b>Ваши алерты</b> (нажмите, чтобы удалить):",
                             alerts_menu(alerts))
        else:
            await _edit_text(cb, "Активных алертов нет.\n"
                                 "Создать: /alert btc &gt; 90000", nav_menu("ui:alerts"))
    elif view == "help":
        await _edit_text(cb, _help_text(cfg), nav_menu())
    elif view == "subscribe":
        subs = await db.subscribers()
        if cb.message.chat.id in subs:
            await db.remove_subscriber(cb.message.chat.id)
            text = "🔕 Рассылка отключена."
        else:
            await db.add_subscriber(cb.message.chat.id)
            text = "✅ Подписка оформлена: снимки утром/вечером + вечерний график."
        await _edit_text(cb, text, nav_menu("ui:subscribe"))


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
