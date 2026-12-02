"""Статистика, динамика и расчёт прибыльности стратегий.

Реализм: покупка по ask, продажа по bid (спред) + комиссия на каждую сторону.
Пресеты: bank / birzha / bynex / zero или своя комиссия числом.
Сделки между снимками с разными источниками (БВФБ vs НБРБ) исключаются;
бэкфилл-снимки (официальный курс, один на день) не участвуют во внутридневных сделках.
"""
from __future__ import annotations

import math
from collections import OrderedDict
from datetime import datetime

# актив -> (поле значения, имя, точность, поле источника)
# USD/EUR — в BYN, BTC — в USD (пара BTC/USD).
ASSETS = OrderedDict(
    usd=("usd", "USD/BYN", 4, "usd_src"),
    eur=("eur", "EUR/BYN", 4, "eur_src"),
    btc=("btc_usd", "BTC/USD", 2, "btc_src"),
)

# пресет: спред round-trip %, комиссия на сторону %
PRESETS = {
    "zero":   {"spread": 0.0, "fee": 0.0,  "desc": "без издержек"},
    "bank":   {"spread": 1.5, "fee": 0.0,  "desc": "банк: спред ~1.5%"},
    "birzha": {"spread": 0.1, "fee": 0.1,  "desc": "БВФБ/брокер: спред 0.1% + 0.1%/сторона"},
    "bynex":  {"spread": 0.3, "fee": 0.25, "desc": "BYNEX: спред 0.3% + 0.25%/сторона"},
}

WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def roundtrip_factor(spread_pct: float, fee_pct: float) -> float:
    """Множитель доходности: продажа(bid, -fee) / покупка(ask, +fee) при равных mid."""
    s = spread_pct / 200  # половина спреда в долях
    f = fee_pct / 100
    return (1 - s) / (1 + s) * (1 - f) / (1 + f)


def resolve_costs(preset: str | float | None, default_fee: float = 0.0) -> tuple[float, float, str]:
    """-> (spread, fee, описание). Число = своя комиссия на сторону, спред 0."""
    if preset is None:
        return 0.0, default_fee, f"комиссия {default_fee:g}%/сторона"
    if isinstance(preset, (int, float)):
        return 0.0, float(preset), f"комиссия {preset:g}%/сторона"
    p = PRESETS.get(str(preset).lower())
    if p is None:
        raise ValueError(f"Неизвестный пресет: {preset}")
    return p["spread"], p["fee"], p["desc"]


def build_days(rows: list[dict]) -> "OrderedDict[str, dict]":
    days: OrderedDict[str, dict] = OrderedDict()
    for r in sorted(rows, key=lambda r: (r["date"], r["slot"])):
        days.setdefault(r["date"], {})[r["slot"]] = r
    return days


def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def _std(xs):
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def _usable(row: dict | None, field: str) -> bool:
    return bool(row and row.get(field) and not row.get("anomaly"))


def _src(row: dict, src_field: str) -> str | None:
    return row.get(src_field)


def asset_series(days, field):
    morning, evening, intraday = [], [], []
    for date, slots in days.items():
        m = slots.get("morning", {}).get(field)
        e = slots.get("evening", {}).get(field)
        if m:
            morning.append((date, m))
        if e:
            evening.append((date, e))
        if m and e:
            intraday.append((date, (e / m - 1) * 100))
    return morning, evening, intraday


def stats(rows: list[dict]) -> dict:
    days = build_days(rows)
    out = {}
    for key, (field, name, prec, _srcf) in ASSETS.items():
        morning, evening, intraday = asset_series(days, field)
        all_pts = sorted(morning + evening)
        if not all_pts:
            continue
        lo = min(all_pts, key=lambda p: p[1])
        hi = max(all_pts, key=lambda p: p[1])
        out[key] = {
            "name": name, "prec": prec, "n_days": len(days),
            "first": all_pts[0], "last": all_pts[-1],
            "change_pct": (all_pts[-1][1] / all_pts[0][1] - 1) * 100,
            "min": lo, "max": hi,
            "avg_morning": _mean([v for _, v in morning]),
            "avg_evening": _mean([v for _, v in evening]),
            "avg_intraday_pct": _mean([v for _, v in intraday]),
            "volatility_pct": _std([v for _, v in intraday]),
        }
    return out


def _max_drawdown(returns: list[float]) -> float:
    """Макс. просадка кривой капитала (сложный %), в %."""
    equity, peak, dd = 1.0, 1.0, 0.0
    for r in returns:
        equity *= 1 + r
        peak = max(peak, equity)
        dd = max(dd, 1 - equity / peak)
    return dd * 100


def _streaks(returns: list[float]) -> tuple[int, int]:
    best_win = best_loss = win = loss = 0
    for r in returns:
        if r > 0:
            win += 1
            loss = 0
        elif r < 0:
            loss += 1
            win = 0
        else:
            win = loss = 0
        best_win = max(best_win, win)
        best_loss = max(best_loss, loss)
    return best_win, best_loss


def _best_weekday(trades: list[tuple[str, float]]) -> tuple[str, float] | None:
    by_wd: dict[int, list[float]] = {}
    for label, r in trades:
        try:
            wd = datetime.strptime(label[:10], "%Y-%m-%d").weekday()
        except ValueError:
            continue
        by_wd.setdefault(wd, []).append(r * 100)
    if not by_wd:
        return None
    wd = max(by_wd, key=lambda k: _mean(by_wd[k]))
    return WEEKDAYS[wd], _mean(by_wd[wd])


def _trade_stats(trades: list[tuple[str, float]], amount: float) -> dict | None:
    if not trades:
        return None
    compounded = 1.0
    for _, r in trades:
        compounded *= 1 + r
    wins = sum(1 for _, r in trades if r > 0)
    best = max(trades, key=lambda t: t[1])
    worst = min(trades, key=lambda t: t[1])
    win_streak, loss_streak = _streaks([r for _, r in trades])
    return {
        "n": len(trades), "wins": wins, "win_pct": wins / len(trades) * 100,
        "total_pct": (compounded - 1) * 100,
        "fixed_profit": amount * sum(r for _, r in trades),
        "avg_pct": _mean([r for _, r in trades]) * 100,
        "best": (best[0], best[1] * 100),
        "worst": (worst[0], worst[1] * 100),
        "max_drawdown_pct": _max_drawdown([r for _, r in trades]),
        "win_streak": win_streak, "loss_streak": loss_streak,
        "best_weekday": _best_weekday(trades),
    }


def profitability(rows: list[dict], amount: float,
                  spread_pct: float = 0.0, fee_pct: float = 0.0) -> dict:
    """Стратегии для каждого актива (USD/EUR — в BYN, BTC — в USD).

    intraday  — купить утром (ask), продать вечером (bid) того же дня;
    short     — продать утром, откупить вечером (без стоимости займа);
    overnight — купить вечером, продать утром следующего торгового дня;
    hold      — первый утренний снимок → последний вечерний.
    Сделки с разными источниками или с аномалиями исключаются (skipped).
    """
    days = build_days(rows)
    dates = list(days)
    factor = roundtrip_factor(spread_pct, fee_pct)
    out = {}
    for key, (field, name, prec, srcf) in ASSETS.items():
        intraday, short, overnight = [], [], []
        skipped = 0
        for date, slots in days.items():
            mrow, erow = slots.get("morning"), slots.get("evening")
            if _usable(mrow, field) and _usable(erow, field):
                if _src(mrow, srcf) != _src(erow, srcf) or mrow.get("backfill") or erow.get("backfill"):
                    skipped += 1
                else:
                    m, e = mrow[field], erow[field]
                    intraday.append((date, e / m * factor - 1))
                    short.append((date, m / e * factor - 1))
        for d1, d2 in zip(dates, dates[1:]):
            erow, mrow = days[d1].get("evening"), days[d2].get("morning")
            if _usable(erow, field) and _usable(mrow, field):
                if _src(erow, srcf) != _src(mrow, srcf):
                    skipped += 1
                else:
                    overnight.append((f"{d1}→{d2}", mrow[field] / erow[field] * factor - 1))
        morning, evening, _ = asset_series(days, field)
        hold = None
        if morning and evening:
            r = evening[-1][1] / morning[0][1] * factor - 1
            hold = {"from": morning[0][0], "to": evening[-1][0],
                    "pct": r * 100, "profit": amount * r}
        out[key] = {
            "name": name, "skipped": skipped,
            "intraday": _trade_stats(intraday, amount),
            "short": _trade_stats(short, amount),
            "overnight": _trade_stats(overnight, amount),
            "hold": hold,
        }
    return out
