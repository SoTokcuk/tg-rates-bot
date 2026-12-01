"""Тесты аналитики: издержки, стратегии, фильтрация снимков."""
import pytest

from bot.analytics import (
    PRESETS, profitability, resolve_costs, roundtrip_factor, stats,
)


def _row(date, slot, usd=None, eur=None, btc=None, src="bcse", btc_src="bynex",
         backfill=0, anomaly=0):
    return {"date": date, "slot": slot, "usd": usd, "eur": eur,
            "btc_usd": None, "btc_byn": btc,
            "usd_src": src if usd else None, "eur_src": src if eur else None,
            "btc_src": btc_src if btc else None,
            "backfill": backfill, "anomaly": anomaly}


def test_roundtrip_factor_zero():
    assert roundtrip_factor(0, 0) == 1.0


def test_roundtrip_factor_fee():
    # 1% на сторону: продали за 100, купили за 100 -> 99/101
    assert roundtrip_factor(0, 1) == pytest.approx(99 / 101)


def test_roundtrip_factor_spread():
    # спред 2%: bid 99 / ask 101
    assert roundtrip_factor(2, 0) == pytest.approx(99 / 101)


def test_resolve_costs():
    assert resolve_costs("bank")[:2] == (1.5, 0.0)
    assert resolve_costs(0.5)[:2] == (0.0, 0.5)
    assert resolve_costs(None, 0.2)[:2] == (0.0, 0.2)
    with pytest.raises(ValueError):
        resolve_costs("nope")
    assert set(PRESETS) == {"zero", "bank", "birzha", "bynex"}


def test_intraday_simple():
    rows = [_row("2026-11-20", "morning", usd=3.0),
            _row("2026-11-20", "evening", usd=3.03)]
    pr = profitability(rows, 1000)
    t = pr["usd"]["intraday"]
    assert t["n"] == 1
    assert t["total_pct"] == pytest.approx(1.0)
    assert t["fixed_profit"] == pytest.approx(10.0)
    # шорт — зеркальная доходность
    s = pr["usd"]["short"]
    assert s["total_pct"] == pytest.approx((3.0 / 3.03 - 1) * 100)


def test_overnight_and_hold():
    rows = [_row("2026-11-20", "morning", usd=3.0),
            _row("2026-11-20", "evening", usd=3.03),
            _row("2026-11-23", "morning", usd=3.06),
            _row("2026-11-23", "evening", usd=3.09)]
    pr = profitability(rows, 1000)
    o = pr["usd"]["overnight"]
    assert o["n"] == 1  # пт -> пн считается
    assert o["total_pct"] == pytest.approx((3.06 / 3.03 - 1) * 100)
    assert pr["usd"]["hold"]["pct"] == pytest.approx(3.0)


def test_mixed_sources_skipped():
    rows = [_row("2026-11-20", "morning", usd=3.0, src="bcse"),
            _row("2026-11-20", "evening", usd=3.03, src="nbrb")]
    pr = profitability(rows, 1000)
    assert pr["usd"]["intraday"] is None
    assert pr["usd"]["skipped"] == 1


def test_backfill_excluded_from_intraday():
    rows = [_row("2026-11-20", "morning", usd=3.0, src="nbrb_hist", backfill=1),
            _row("2026-11-20", "evening", usd=3.0, src="nbrb_hist", backfill=1),
            _row("2026-11-21", "morning", usd=3.03, src="nbrb_hist", backfill=1)]
    pr = profitability(rows, 1000)
    assert pr["usd"]["intraday"] is None
    # overnight по официальным курсам считается
    assert pr["usd"]["overnight"]["n"] == 1


def test_anomaly_excluded():
    rows = [_row("2026-11-20", "morning", usd=3.0),
            _row("2026-11-20", "evening", usd=3.5, anomaly=1)]
    assert profitability(rows, 1000)["usd"]["intraday"] is None


def test_fee_eats_profit():
    rows = [_row("2026-11-20", "morning", usd=3.0),
            _row("2026-11-20", "evening", usd=3.003)]  # +0.1%
    pr = profitability(rows, 1000, spread_pct=1.5, fee_pct=0.0)
    assert pr["usd"]["intraday"]["total_pct"] < 0  # спред 1.5% съел движение


def test_drawdown_and_streaks():
    rows = []
    prices = [3.0, 3.03, 3.0, 2.97, 3.0]  # +1%, -1%, -1%, +1%
    for i, p in enumerate(prices):
        rows.append(_row(f"2026-11-{20 + i}", "morning", usd=p))
        rows.append(_row(f"2026-11-{20 + i}", "evening", usd=p))
    # overnight между днями: +1%, -1%, -1%, +1%
    pr = profitability(rows, 1000)
    o = pr["usd"]["overnight"]
    assert o["loss_streak"] == 2
    assert o["win_streak"] == 1
    assert o["max_drawdown_pct"] > 1.9


def test_stats_basic():
    rows = [_row("2026-11-20", "morning", usd=3.0, btc=180000),
            _row("2026-11-20", "evening", usd=3.03, btc=181000)]
    st = stats(rows)
    assert st["usd"]["change_pct"] == pytest.approx(1.0)
    assert st["usd"]["min"][1] == 3.0
    assert st["btc"]["max"][1] == 181000
