"""Бэкфилл истории выбранных активов.

Фиат — официальные курсы НБРБ (один на день), крипта — дневные свечи Binance
(утро = open, вечер = close), запасной вариант — CoinGecko.
Снимки помечаются backfill=1 и источниками *_hist; живые данные не перезаписываются.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import aiohttp

from .assets import CATALOG, get_asset
from .config import Config
from .db import Database
from .sources import (
    TIMEOUT, UA, fetch_binance_daily, fetch_coingecko_daily, fetch_nbrb_history,
)

log = logging.getLogger(__name__)


async def backfill(db: Database, cfg: Config, days: int = 365,
                   assets: list[str] | None = None) -> dict:
    if assets is None:
        assets = await db.tracked_assets()
    keys = [k for k in assets if k in CATALOG]
    end = datetime.now(cfg.tz).date()
    start = end - timedelta(days=days)
    start_s, end_s = start.isoformat(), end.isoformat()
    start_ms = int(datetime(start.year, start.month, start.day,
                            tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    fx: dict[str, dict[str, float]] = {}
    crypto: dict[str, dict] = {}  # key -> {"data": {date: (open, close)}, "src": ...}
    points = 0

    async with aiohttp.ClientSession(timeout=TIMEOUT, headers=UA) as session:
        for key in keys:
            meta = get_asset(key)
            if meta.kind == "fiat":
                if not meta.nbrb_id:
                    continue
                try:
                    hist = await fetch_nbrb_history(
                        session, meta.nbrb_id, start_s, end_s)
                    fx[key] = {d: v / meta.nbrb_scale for d, v in hist.items()}
                except Exception as e:  # noqa: BLE001
                    log.warning("НБРБ история %s недоступна: %s", key, e)
                await asyncio.sleep(0.2)
            else:
                data, src = {}, "binance_hist"
                try:
                    candles = (await fetch_binance_daily(
                        session, meta.binance, start_ms, end_ms)
                        if meta.binance else [])
                    for c in candles:
                        d = datetime.fromtimestamp(
                            c[0] / 1000, timezone.utc).date().isoformat()
                        data[d] = (float(c[1]), float(c[4]))
                    if not data:
                        raise ValueError("Binance вернул пустую историю")
                except Exception as e:  # noqa: BLE001
                    log.warning("Binance история %s недоступна (%s), беру CoinGecko",
                                key, e)
                    data, src = {}, "coingecko_hist"
                    if meta.coingecko:
                        try:
                            pts = await fetch_coingecko_daily(
                                session, meta.coingecko,
                                start_ms // 1000, end_ms // 1000)
                            per_day: dict[str, list[float]] = {}
                            for t_ms, price in pts:
                                day = datetime.fromtimestamp(
                                    t_ms / 1000, timezone.utc).date().isoformat()
                                per_day.setdefault(day, []).append(price)
                            for day, prices in per_day.items():
                                data[day] = (prices[0], prices[-1])
                        except Exception as e2:  # noqa: BLE001
                            log.warning("CoinGecko история %s недоступна: %s", key, e2)
                if data:
                    crypto[key] = {"data": data, "src": src}
                await asyncio.sleep(0.2)

    dates = sorted({d for hist in fx.values() for d in hist} |
                   {d for item in crypto.values() for d in item["data"]})
    for d in dates:
        for slot, crypto_idx in (("morning", 0), ("evening", 1)):
            rates: dict = {"ts": f"{d}T00:00:00+00:00"}
            for key, hist in fx.items():
                if d in hist:
                    rates[key] = hist[d]
                    rates[f"{key}_src"] = "nbrb_hist"
            for key, item in crypto.items():
                if d in item["data"]:
                    rates[key] = item["data"][d][crypto_idx]
                    rates[f"{key}_src"] = item["src"]
            if len(rates) > 1:
                if await db.save_snapshot(d, slot, rates, backfill=1,
                                          ignore_existing=True):
                    points += 1

    log.info("Бэкфилл завершён: активов %d, снимков %d", len(keys), points)
    return {"points": points, "assets": len(keys)}
