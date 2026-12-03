"""Тесты аналитики: статистика и динамика курсов."""
import pytest

from bot.analytics import stats


def _row(date, slot, usd=None, eur=None, btc=None):
    return {"date": date, "slot": slot, "usd": usd, "eur": eur,
            "btc_usd": btc,
            "usd_src": "bcse" if usd else None,
            "eur_src": "bcse" if eur else None,
            "btc_usd_src": "bynex" if btc else None,
            "backfill": 0, "anomaly": 0}


def test_stats_basic():
    rows = [_row("2026-11-20", "morning", usd=3.0, btc=90000),
            _row("2026-11-20", "evening", usd=3.03, btc=91000)]
    st = stats(rows, ["usd", "btc_usd"])
    assert st["usd"]["change_pct"] == pytest.approx(1.0)
    assert st["usd"]["min"][1] == 3.0
    assert st["btc_usd"]["max"][1] == 91000
    assert st["btc_usd"]["name"] == "BTC/USD"


def test_stats_intraday_and_volatility():
    rows = [_row("2026-11-20", "morning", usd=3.0),
            _row("2026-11-20", "evening", usd=3.03)]
    st = stats(rows, ["usd"])
    assert st["usd"]["avg_intraday_pct"] == pytest.approx(1.0)
    assert st["usd"]["volatility_pct"] == 0.0
    assert st["usd"]["n_days"] == 1


def test_stats_skips_missing_assets():
    rows = [_row("2026-11-20", "morning", usd=3.0)]
    assert set(stats(rows, ["usd", "eth_usd"])) == {"usd"}


def test_stats_empty():
    assert stats([], ["usd"]) == {}
