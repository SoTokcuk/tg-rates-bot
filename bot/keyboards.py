"""Inline-клавиатуры бота: меню работает в одном редактируемом сообщении."""
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .assets import Asset, asset_name

PERIODS = (7, 30, 90, 365)


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _nav_row(*extra: InlineKeyboardButton) -> list[InlineKeyboardButton]:
    return [*extra, _btn("⬅️ Меню", "ui:menu"), _btn("✖️ Закрыть", "ui:close")]


def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn("📅 Сегодня", "ui:today"), _btn("📡 Сейчас", "ui:now")],
        [_btn("📊 Статистика", "ui:stats:30"), _btn("📈 График", "ui:chart")],
        [_btn("📜 История", "ui:history:7"), _btn("🔔 Алерты", "ui:alerts")],
        [_btn("🧺 Активы", "ui:assets"), _btn("📣 Подписка", "ui:subscribe")],
        [_btn("ℹ️ Помощь", "ui:help"), _btn("✖️ Закрыть", "ui:close")],
    ])


def nav_menu(refresh: str | None = None) -> InlineKeyboardMarkup:
    """Кнопки под разделом: обновить (опционально), в меню, закрыть."""
    extra = [_btn("🔄 Обновить", refresh)] if refresh else []
    return InlineKeyboardMarkup(inline_keyboard=[_nav_row(*extra)])


def period_menu(view: str, days: int) -> InlineKeyboardMarkup:
    """Выбор периода + навигация; выбранный период отмечен галочкой."""
    row = [
        _btn(f"✅ {d}" if d == days else str(d), f"ui:{view}:{d}")
        for d in PERIODS
    ]
    return InlineKeyboardMarkup(inline_keyboard=[
        row,
        [_btn("⬅️ Меню", "ui:menu"), _btn("✖️ Закрыть", "ui:close")],
    ])


def alerts_menu(alerts: list[dict]) -> InlineKeyboardMarkup:
    rows = [
        [_btn(
            text=f"❌ #{a['id']} {asset_name(a['asset'])} {a['op']} {a['value']:g}",
            data=f"alertdel:{a['id']}",
        )]
        for a in alerts
    ]
    rows.append([_btn("⬅️ Меню", "ui:menu"), _btn("✖️ Закрыть", "ui:close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------- активы ----------

def assets_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn("💵 Валюты", "ui:assets:fiat"), _btn("₿ Криптовалюты", "ui:assets:crypto")],
        [_btn("⬅️ Меню", "ui:menu"), _btn("✖️ Закрыть", "ui:close")],
    ])


def asset_group_menu(items: list[Asset], tracked: set[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for a in items:
        mark = "✅" if a.key in tracked else "⬜"
        row.append(_btn(f"{mark} {a.name}", f"ui:asset:{a.key}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([_btn("⬅️ Активы", "ui:assets"),
                 _btn("🏠 Меню", "ui:menu"),
                 _btn("✖️ Закрыть", "ui:close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------- график ----------

def chart_assets_menu(items: list[Asset]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for a in items:
        row.append(_btn(a.name, f"ui:chart:{a.key}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([_btn("⬅️ Меню", "ui:menu"), _btn("✖️ Закрыть", "ui:close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def chart_period_menu(asset_key: str) -> InlineKeyboardMarkup:
    row = [_btn(str(d), f"ui:chart:{asset_key}:{d}") for d in PERIODS]
    return InlineKeyboardMarkup(inline_keyboard=[
        row,
        [_btn("⬅️ Меню", "ui:menu"), _btn("✖️ Закрыть", "ui:close")],
    ])


def chart_result_menu(asset_key: str, days: int, mode: str) -> InlineKeyboardMarkup:
    periods = [
        _btn(f"✅ {d}" if d == days else str(d),
             f"ui:chart:{asset_key}:{d}:{mode}")
        for d in PERIODS
    ]
    toggle_text = "📅 Дневной" if mode != "daily" else "🌅/🌇 Утро-вечер"
    toggle_mode = "daily" if mode != "daily" else "both"
    return InlineKeyboardMarkup(inline_keyboard=[
        periods,
        [_btn(toggle_text, f"ui:chart:{asset_key}:{days}:{toggle_mode}")],
        [_btn("⬅️ Меню", "ui:menu"), _btn("✖️ Закрыть", "ui:close")],
    ])
