"""Статистика и динамика курсов.

Ключи активов — из bot.assets (usd, eur, rub, ..., btc_usd).
"""
from __future__ import annotations

import math
from collections import OrderedDict

from .assets import asset_name, asset_precision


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


def stats(rows: list[dict], assets: list[str]) -> dict:
    days = build_days(rows)
    out = {}
    for key in assets:
        field = key
        morning, evening, intraday = asset_series(days, field)
        all_pts = sorted(morning + evening)
        if not all_pts:
            continue
        lo = min(all_pts, key=lambda p: p[1])
        hi = max(all_pts, key=lambda p: p[1])
        out[key] = {
            "name": asset_name(key), "prec": asset_precision(key),
            "n_days": len(days),
            "first": all_pts[0], "last": all_pts[-1],
            "change_pct": (all_pts[-1][1] / all_pts[0][1] - 1) * 100,
            "min": lo, "max": hi,
            "avg_morning": _mean([v for _, v in morning]),
            "avg_evening": _mean([v for _, v in evening]),
            "avg_intraday_pct": _mean([v for _, v in intraday]),
            "volatility_pct": _std([v for _, v in intraday]),
        }
    return out
