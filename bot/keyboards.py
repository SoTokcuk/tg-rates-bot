"""Inline-клавиатуры бота."""
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 Сегодня", callback_data="menu:today"),
         InlineKeyboardButton(text="📡 Сейчас", callback_data="menu:now")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="menu:stats"),
         InlineKeyboardButton(text="📈 График", callback_data="menu:chart")],
        [InlineKeyboardButton(text="💰 Прибыль", callback_data="menu:profit"),
         InlineKeyboardButton(text="⚖️ Сравнение", callback_data="menu:compare")],
        [InlineKeyboardButton(text="📜 История", callback_data="menu:history"),
         InlineKeyboardButton(text="⚙️ Настройки", callback_data="menu:settings")],
        [InlineKeyboardButton(text="🔔 Алерты", callback_data="menu:alerts"),
         InlineKeyboardButton(text="🔕 Подписка вкл/выкл", callback_data="menu:subscribe")],
    ])


def period_menu(view: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=str(d), callback_data=f"period:{view}:{d}")
         for d in (7, 30, 90, 365)],
        [InlineKeyboardButton(text="⬅️ Меню", callback_data="menu:back")],
    ])


def preset_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏦 Банк", callback_data="preset:bank"),
         InlineKeyboardButton(text="📈 Биржа", callback_data="preset:birzha")],
        [InlineKeyboardButton(text="₿ BYNEX", callback_data="preset:bynex"),
         InlineKeyboardButton(text="0️⃣ Без издержек", callback_data="preset:zero")],
    ])


def alerts_menu(alerts: list[dict]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"❌ #{a['id']} {a['asset'].upper()} {a['op']} {a['value']:g}",
            callback_data=f"alertdel:{a['id']}")]
        for a in alerts
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
