"""Смоук-тест: реальные источники + аналитика/графики на синтетической истории."""
import asyncio
import random
from datetime import date, timedelta

from bot.assets import DEFAULT_TRACKED
from bot.analytics import stats
from bot.charts import render_chart, render_overview_chart
from bot.db import Database
from bot.handlers import build_history, build_stats
from bot.sources import collect_rates


async def main():
    print("=== Реальные источники ===")
    rates = await collect_rates(list(DEFAULT_TRACKED))
    for k, v in rates.items():
        print(f"  {k}: {v}")
    assert rates["usd"] and rates["eur"] and rates["btc_usd"]

    print("\n=== Синтетическая история (20 дней) ===")
    db = Database(":memory:")
    await db.connect()
    random.seed(42)
    usd, eur, btc = 3.0, 3.3, 90000.0
    today = date.today()
    for i in range(20, 0, -1):
        d = (today - timedelta(days=i)).isoformat()
        usd *= 1 + random.uniform(-0.004, 0.005)
        eur *= 1 + random.uniform(-0.004, 0.005)
        btc *= 1 + random.uniform(-0.03, 0.033)
        for slot, drift in (("morning", 0.0), ("evening", random.uniform(-0.003, 0.004))):
            await db.save_snapshot(d, slot, {
                "ts": f"{d}T{'07:05' if slot == 'morning' else '09:55'}:00+00:00",
                "usd": round(usd * (1 + drift), 4),
                "eur": round(eur * (1 + drift), 4),
                "btc_usd": round(btc * (1 + drift), 2),
                "usd_src": "bcse", "eur_src": "bcse", "btc_usd_src": "bynex",
            })
    assets = await db.tracked_assets()
    rows = await db.get_range((today - timedelta(days=30)).isoformat())
    print(f"  снимков: {len(rows)} · активов: {assets}")

    for s in stats(rows, assets).values():
        print(f"  {s['name']}: change {s['change_pct']:+.2f}%, "
              f"avg intraday {s['avg_intraday_pct']:+.3f}%, vol {s['volatility_pct']:.3f}%")

    assert len(build_history(rows, 30, assets)) < 4096
    assert len(build_stats(rows, 30, assets)) < 4096

    for key in assets:
        assert render_chart(rows, key, 30, "both")
        assert render_chart(rows, key, 30, "daily")
    assert render_overview_chart(rows, assets, 30)

    with open("test_chart.png", "wb") as f:
        f.write(render_chart(rows, "btc_usd", 30, "daily").read())
    print("\nГрафик: test_chart.png записан")
    await db.close()
    print("\nOK")


asyncio.run(main())
