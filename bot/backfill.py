"""Бэкфилл истории: НБРБ (официальные USD/EUR) + Binance/CoinGecko (BTC).

Снимки помечаются backfill=1 и источниками *_hist:
- внутридневные сделки по ним не считаются (официальный курс один на день);
- overnight и hold считаются (это реальные дневные изменения официальных курсов).
Живые снимки не перезаписываются (INSERT OR IGNORE).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone

import aiohttp

from .config import Config
from .db import Database
from .sources import (
    TIMEOUT, UA, fetch_nbrb_history, fetch_binance_hourly, fetch_coingecko_daily,
)

log = logging.getLogger(__name__)


def _slot_hours_utc(cfg: Config, d: date) -> tuple[int, int]:
    """Часы UTC, соответствующие утреннему/вечернему слотам в Минске."""
    offset = datetime(d.year, d.month, d.day, 12, tzinfo=cfg.tz).utcoffset().total_seconds() / 3600
    return int(cfg.morning[0] - offset), int(cfg.evening[0] - offset)


async def backfill(db: Database, cfg: Config, days: int = 365) -> dict:
    end = datetime.now(cfg.tz).date()
    start = end - timedelta(days=days)
    start_s, end_s = start.isoformat(), end.isoformat()
    added = {"fx": 0, "btc": 0}

    async with aiohttp.ClientSession(timeout=TIMEOUT, headers=UA) as session:
        # --- USD/EUR: официальный курс НБРБ за каждый день ---
        usd_hist = await fetch_nbrb_history(session, "usd", start_s, end_s)
        await asyncio.sleep(0.3)
        eur_hist = await fetch_nbrb_history(session, "eur", start_s, end_s)

        for d, usd in usd_hist.items():
            eur = eur_hist.get(d)
            for slot in ("morning", "evening"):
                ok = await db.save_snapshot(d, slot, {
                    "ts": f"{d}T00:00:00+00:00",
                    "usd": usd, "eur": eur,
                    "btc_usd": None, "btc_byn": None,
                    "usd_src": "nbrb_hist", "eur_src": "nbrb_hist", "btc_src": None,
                }, backfill=1, ignore_existing=True)
                added["fx"] += int(ok)

        # --- BTC: часовые свечи Binance в моменты слотов ---
        start_ms = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp() * 1000)
        end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        btc_points: dict[tuple[str, str], float] = {}
        try:
            klines = await fetch_binance_hourly(session, start_ms, end_ms)
            by_hour = {k[0]: k for k in klines}  # open_time_ms -> свеча
            d = start
            while d <= end:
                mh, eh = _slot_hours_utc(cfg, d)
                base = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
                m_ms = int(base.timestamp() * 1000) + mh * 3_600_000
                e_ms = int(base.timestamp() * 1000) + eh * 3_600_000
                if m_ms in by_hour:
                    btc_points[(d.isoformat(), "morning")] = float(by_hour[m_ms][1])  # open
                if e_ms in by_hour:
                    btc_points[(d.isoformat(), "evening")] = float(by_hour[e_ms][4])  # close
                d += timedelta(days=1)
            btc_src = "binance_hist"
        except Exception as e:  # noqa: BLE001
            log.warning("Binance klines недоступны (%s), пробую CoinGecko", e)
            points = await fetch_coingecko_daily(session, start_ms // 1000, end_ms // 1000)
            per_day: dict[str, list[float]] = {}
            for t_ms, price in points:
                day = datetime.fromtimestamp(t_ms / 1000, timezone.utc).date().isoformat()
                per_day.setdefault(day, []).append(price)
            for day, prices in per_day.items():
                btc_points[(day, "morning")] = prices[0]
                btc_points[(day, "evening")] = prices[-1]
            btc_src = "coingecko_hist"

        for (d, slot), btc_usd in btc_points.items():
            usd = usd_hist.get(d)
            row = await db.get_snapshot(d, slot)
            if row is not None:
                # живой или уже заполненный снимок не трогаем; дописываем BTC в backfill-FX
                if not row.get("backfill") or row.get("btc_usd"):
                    continue
            await db.save_snapshot(d, slot, {
                "ts": f"{d}T00:00:00+00:00",
                "usd": row["usd"] if row else usd,
                "eur": row["eur"] if row else eur_hist.get(d),
                "btc_usd": btc_usd,
                "btc_byn": round(btc_usd * usd, 2) if usd else None,
                "usd_src": row["usd_src"] if row else "nbrb_hist",
                "eur_src": row["eur_src"] if row else "nbrb_hist",
                "btc_src": btc_src,
            }, backfill=1, ignore_existing=row is None)
            added["btc"] += 1

    log.info("Бэкфилл завершён: %s", added)
    return added
