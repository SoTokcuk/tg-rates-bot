"""Inline-клавиатуры бота: меню работает в одном редактируемом сообщении."""
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

PERIODS = (7, 30, 90, 365)


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn("📅 Сегодня", "ui:today"), _btn("📡 Сейчас", "ui:now")],
        [_btn("📊 Статистика", "ui:stats:30"), _btn("📈 График", "ui:chart:30")],
        [_btn("📜 История", "ui:history:7"), _btn("🔔 Алерты", "ui:alerts")],
        [_btn("📣 Подписка", "ui:subscribe"), _btn("ℹ️ Помощь", "ui:help")],
        [_btn("✖️ Закрыть", "ui:close")],
    ])


def nav_menu(refresh: str | None = None) -> InlineKeyboardMarkup:
    """Кнопки под разделом: обновить (опционально), в меню, закрыть."""
    row = []
    if refresh:
        row.append(_btn("🔄 Обновить", refresh))
    row += [_btn("⬅️ Меню", "ui:menu"), _btn("✖️ Закрыть", "ui:close")]
    return InlineKeyboardMarkup(inline_keyboard=[row])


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
            text=f"❌ #{a['id']} {a['asset'].upper()} {a['op']} {a['value']:g}",
            data=f"alertdel:{a['id']}",
        )]
        for a in alerts
    ]
    rows.append([_btn("⬅️ Меню", "ui:menu"), _btn("✖️ Закрыть", "ui:close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
