"""Тесты меню и форматирования разделов (без Telegram)."""
from datetime import date, timedelta

from bot.handlers import build_history, build_stats
from bot.keyboards import alerts_menu, main_menu, nav_menu, period_menu


def _kb_buttons(kb):
    return [b for row in kb.inline_keyboard for b in row]


def test_menu_callbacks_short_and_unique():
    kbs = [main_menu(), nav_menu("ui:now"), period_menu("stats", 30),
           alerts_menu([{"id": 1, "asset": "usd", "op": ">", "value": 3.05}])]
    for kb in kbs:
        data = [b.callback_data for b in _kb_buttons(kb)]
        assert len(data) == len(set(data))
        assert all(len(d.encode()) <= 64 for d in data)
        assert "ui:close" in data
    for kb in kbs[1:]:
        assert "ui:menu" in [b.callback_data for b in _kb_buttons(kb)]


def test_period_menu_marks_selected():
    texts = [b.text for b in _kb_buttons(period_menu("chart", 90))]
    assert "✅ 90" in texts
    assert "90" not in texts


def test_history_is_capped_for_long_periods():
    rows = []
    start = date(2026, 1, 1)
    for i in range(200):
        d = (start + timedelta(days=i)).isoformat()
        for slot, usd in (("morning", 3.0), ("evening", 3.01)):
            rows.append({"date": d, "slot": slot, "usd": usd, "eur": 3.3,
                         "btc_usd": 90000, "usd_src": "bcse", "eur_src": "bcse",
                         "btc_src": "bynex", "backfill": 0, "anomaly": 0})
    text = build_history(rows, 365)
    assert len(text) < 4096
    assert "показаны последние 70 дн." in text
    assert "BTC/USD" in text


def test_stats_mentions_btc_usd():
    rows = [{"date": "2026-11-20", "slot": "morning", "usd": 3.0, "eur": 3.3,
             "btc_usd": 90000, "usd_src": "bcse", "eur_src": "bcse",
             "btc_src": "bynex", "backfill": 0, "anomaly": 0}]
    text = build_stats(rows, 30)
    assert "BTC/USD" in text
    assert "90000.00" in text
