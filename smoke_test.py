"""Смоук-тест: реальные источники + аналитика/график на синтетической истории."""
import asyncio
import random
from datetime import date, timedelta

from bot.sources import collect_rates
from bot.db import Database
from bot.analytics import stats, profitability
from bot.charts import render_chart
from bot.handlers import _strategy_block


async def main():
    print("=== Реальные источники ===")
    rates = await collect_rates()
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
                "usd_src": "bcse", "eur_src": "bcse", "btc_src": "bynex",
            })
    rows = await db.get_range((today - timedelta(days=30)).isoformat())
    print(f"  снимков: {len(rows)}")

    st = stats(rows)
    for key, s in st.items():
        print(f"  {s['name']}: change {s['change_pct']:+.2f}%, "
              f"avg intraday {s['avg_intraday_pct']:+.3f}%, vol {s['volatility_pct']:.3f}%")

    pr = profitability(rows, 1000, fee_pct=0.2)
    for key, a in pr.items():
        unit = "USD" if key == "btc" else "BYN"
        print(f"\n  --- {a['name']} ---")
        print("  " + _strategy_block("intraday", a["intraday"], 1000, unit).replace("\n", "\n  "))
        print("  " + _strategy_block("overnight", a["overnight"], 1000, unit).replace("\n", "\n  "))
        print(f"  hold: {a['hold']}")

    buf = render_chart(rows, 30)
    assert buf and buf.getbuffer().nbytes > 10000
    with open("test_chart.png", "wb") as f:
        f.write(buf.read())
    print("\nГрафик: test_chart.png записан")
    await db.close()
    print("\nOK")


asyncio.run(main())
