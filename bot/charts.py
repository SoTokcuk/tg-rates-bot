"""Графики динамики курсов (PNG)."""
from __future__ import annotations

import io
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

from .analytics import asset_series, build_days  # noqa: E402
from .assets import asset_name, get_asset  # noqa: E402


def _daily(days, field):
    """Одна точка на день: вечер, иначе утро."""
    out = []
    for date, slots in days.items():
        value = slots.get("evening", {}).get(field) or slots.get("morning", {}).get(field)
        if value:
            out.append((date, value))
    return out


def _fmt_axis(value: float, precision: int) -> str:
    if value >= 1000:
        return f"{value:,.0f}".replace(",", " ")
    if value >= 1:
        return f"{value:,.{min(precision, 4)}f}".replace(",", " ")
    return f"{value:.{precision}f}"


def _save(fig) -> io.BytesIO:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110)
    plt.close(fig)
    buf.seek(0)
    return buf


def render_chart(rows: list[dict], asset_key: str, days: int,
                 mode: str = "both") -> io.BytesIO | None:
    """График одного актива: mode='both' (утро/вечер) или 'daily'."""
    data = build_days(rows)
    if not data:
        return None
    meta = get_asset(asset_key)
    name = asset_name(asset_key)
    precision = meta.precision if meta else 2

    fig, ax = plt.subplots(figsize=(10, 5))
    mode_label = "дневной" if mode == "daily" else "утро / вечер"
    fig.suptitle(f"{name} · последние {days} дн. · {mode_label}", fontsize=14)

    if mode == "daily":
        pts = _daily(data, asset_key)
        if not pts:
            plt.close(fig)
            return None
        xs = [datetime.strptime(d, "%Y-%m-%d") for d, _ in pts]
        ys = [v for _, v in pts]
        ax.plot(xs, ys, marker="o", markersize=4, color="#f57f17", label=name)
    else:
        morning, evening, _ = asset_series(data, asset_key)
        if not morning and not evening:
            plt.close(fig)
            return None
        for pts, mark, suffix, alpha, style in (
            (morning, "o", "утро", 0.9, "-"),
            (evening, "s", "вечер", 0.55, "--"),
        ):
            if pts:
                xs = [datetime.strptime(d, "%Y-%m-%d") for d, _ in pts]
                ys = [v for _, v in pts]
                ax.plot(xs, ys, marker=mark, markersize=4,
                        label=f"{name} {suffix}", color="#1565c0",
                        alpha=alpha, linestyle=style)

    ax.set_ylabel("BYN" if meta and meta.kind == "fiat" else "USD")
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: _fmt_axis(v, precision)))
    ax.grid(alpha=0.3)
    ax.legend(fontsize=9)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
    fig.autofmt_xdate()
    fig.tight_layout()
    return _save(fig)


def render_overview_chart(rows: list[dict], assets: list[str],
                          days: int) -> io.BytesIO | None:
    """Сводный график: все активы, нормализовано к 100 на начало периода."""
    data = build_days(rows)
    if not data:
        return None

    series = []
    for key in assets:
        pts = _daily(data, key)[-days:]
        if len(pts) < 2 or not pts[0][1]:
            continue
        base = pts[0][1]
        series.append((key, [(d, v / base * 100) for d, v in pts]))
    if not series:
        return None

    fig, ax = plt.subplots(figsize=(10, 6))
    fig.suptitle(f"Динамика активов за {days} дн. (100 = начало)", fontsize=14)
    for key, pts in series:
        xs = [datetime.strptime(d, "%Y-%m-%d") for d, _ in pts]
        ys = [v for _, v in pts]
        ax.plot(xs, ys, marker="o", markersize=3, label=asset_name(key))
    ax.set_ylabel("% от начала периода")
    ax.axhline(100, color="#888", linewidth=0.8, linestyle=":")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8, ncol=2)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
    fig.autofmt_xdate()
    fig.tight_layout()
    return _save(fig)
