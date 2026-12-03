"""Тесты меню и форматирования разделов (без Telegram)."""
from datetime import date, timedelta

from bot.assets import CATALOG, CRYPTO_KEYS, FIAT_KEYS
from bot.handlers import build_history, build_stats
from bot.keyboards import (
    alerts_menu, asset_group_menu, assets_menu, chart_assets_menu,
    chart_period_menu, chart_result_menu, main_menu, nav_menu, period_menu,
)


def _kb_buttons(kb):
    return [b for row in kb.inline_keyboard for b in row]


def test_menu_callbacks_short_and_unique():
    items = [CATALOG[FIAT_KEYS[0]], CATALOG[CRYPTO_KEYS[0]]]
    kbs = [main_menu(), nav_menu("ui:now"), period_menu("stats", 30),
           assets_menu(), asset_group_menu(items, {FIAT_KEYS[0]}),
           chart_assets_menu(items), chart_period_menu(CRYPTO_KEYS[0]),
           chart_result_menu(CRYPTO_KEYS[0], 30, "both"),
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


def test_chart_menu_mode_toggle():
    both = [b.callback_data for b in _kb_buttons(chart_result_menu("usd", 7, "both"))]
    daily = [b.callback_data for b in _kb_buttons(chart_result_menu("usd", 7, "daily"))]
    assert "ui:chart:usd:7:daily" in both
    assert "ui:chart:usd:7:both" in daily


def test_history_is_capped_for_long_periods():
    rows = []
    start = date(2026, 1, 1)
    for i in range(200):
        d = (start + timedelta(days=i)).isoformat()
        for slot, usd in (("morning", 3.0), ("evening", 3.01)):
            rows.append({"date": d, "slot": slot, "usd": usd, "eur": 3.3,
                         "btc_usd": 90000, "usd_src": "bcse",
                         "eur_src": "bcse", "btc_usd_src": "bynex",
                         "backfill": 0, "anomaly": 0})
    text = build_history(rows, 365, ["usd", "eur", "btc_usd"])
    assert len(text) < 4096
    assert "показаны последние" in text
    assert "BTC/USD" in text


def test_stats_mentions_btc_usd():
    rows = [{"date": "2026-11-20", "slot": "morning", "usd": 3.0, "eur": 3.3,
             "btc_usd": 90000, "usd_src": "bcse", "eur_src": "bcse",
             "btc_usd_src": "bynex", "backfill": 0, "anomaly": 0}]
    text = build_stats(rows, 30, ["usd", "btc_usd"])
    assert "BTC/USD" in text
    assert "90 000.00" in text
