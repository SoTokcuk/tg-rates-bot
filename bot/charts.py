"""График динамики курсов (PNG)."""
from __future__ import annotations

import io
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.dates as mdates  # noqa: E402

from .analytics import build_days, asset_series  # noqa: E402


def render_chart(rows: list[dict], days: int) -> io.BytesIO | None:
    data = build_days(rows)
    if not data:
        return None

    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(10, 8), sharex=True, gridspec_kw={"height_ratios": [1, 1]}
    )
    fig.suptitle(f"Динамика курсов, последние {days} дн. (утро / вечер)", fontsize=14)

    for field, label, color in (
        ("usd", "USD/BYN", "#2e7d32"),
        ("eur", "EUR/BYN", "#1565c0"),
    ):
        morning, evening, _ = asset_series(data, field)
        for pts, mark, suffix in ((morning, "o", "утро"), (evening, "s", "вечер")):
            if pts:
                xs = [datetime.strptime(d, "%Y-%m-%d") for d, _ in pts]
                ys = [v for _, v in pts]
                ax1.plot(xs, ys, marker=mark, markersize=4, label=f"{label} {suffix}",
                         color=color, alpha=0.9 if suffix == "утро" else 0.55,
                         linestyle="-" if suffix == "утро" else "--")
    ax1.set_ylabel("BYN")
    ax1.legend(fontsize=8, ncol=2)
    ax1.grid(alpha=0.3)

    morning, evening, _ = asset_series(data, "btc_byn")
    for pts, mark, suffix in ((morning, "o", "утро"), (evening, "s", "вечер")):
        if pts:
            xs = [datetime.strptime(d, "%Y-%m-%d") for d, _ in pts]
            ys = [v / 1000 for _, v in pts]
            ax2.plot(xs, ys, marker=mark, markersize=4, label=f"BTC/BYN {suffix}",
                     color="#f57f17", alpha=0.9 if suffix == "утро" else 0.55,
                     linestyle="-" if suffix == "утро" else "--")
    ax2.set_ylabel("BTC/BYN, тыс.")
    ax2.legend(fontsize=8)
    ax2.grid(alpha=0.3)

    ax2.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
    fig.autofmt_xdate()
    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110)
    plt.close(fig)
    buf.seek(0)
    return buf
