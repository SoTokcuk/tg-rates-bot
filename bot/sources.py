"""Открытые источники курсов для РБ.

USD/EUR/RUB/CNY: биржевые цены последних сделок БВФБ (bcse.by),
                 запасной вариант - официальные курсы НБРБ (api.nbrb.by).
Остальной фиат:  официальные курсы НБРБ.
BTC/USD:         BYNEX (bynex.io) - пара BTC-USD.
Остальная крипта: Binance (USDT), запасной вариант - CoinGecko.
Все значения хранятся за 1 единицу валюты (RUB/CNY на бирже котируются лотами).

Парсеры вынесены в чистые функции (parse_*) — покрываются тестами на фикстурах.
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Iterable, Sequence

import aiohttp

from .assets import CATALOG

log = logging.getLogger(__name__)

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
TIMEOUT = aiohttp.ClientTimeout(total=25)

BCSE_URL = "https://www.bcse.by/ru/currencyemarket/rates"
NBRB_URL = "https://api.nbrb.by/exrates/rates?periodicity=0"
NBRB_DYNAMICS_URL = "https://api.nbrb.by/exrates/rates/dynamics/{cur_id}"
BYNEX_URL = "https://bynex.io/exchange/ru/api/rate/market"
BINANCE_TICKER_URL = "https://api.binance.com/api/v3/ticker/price"
BINANCE_KLINES_URL = "https://api.binance.com/api/v3/klines"
COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price"
COINGECKO_RANGE_URL = "https://api.coingecko.com/api/v3/coins/{coin_id}/market_chart/range"

# БВФБ котирует RUB лотом 100, CNY — лотом 10
BCSE_SCALES = {"USD": 1, "EUR": 1, "RUB": 100, "CNY": 10}
NBRB_MAP = {"USD": "usd", "EUR": "eur", "RUB": "rub", "CNY": "cny",
            "GBP": "gbp", "PLN": "pln", "UAH": "uah", "KZT": "kzt"}

# кэш /now: ключ -> (monotonic, rates)
_cache: dict[tuple, tuple[float, dict]] = {}


def _num(text: str) -> float:
    # "3 184,16" / "3\xa0184.16" -> 3184.16
    return float(text.replace("\xa0", "").replace(" ", "").replace(",", "."))


def parse_bcse(page: str) -> dict[str, float]:
    """Цены последних сделок БВФБ: USD/EUR/RUB/CNY к BYN за 1 единицу."""
    page = html.unescape(page)
    out: dict[str, float] = {}
    for cur, scale in BCSE_SCALES.items():
        m = re.search(
            rf"{cur}/BYN_TOD</a>.*?text-secondary\">\s*([\d\s.,\xa0]+?)\s*<",
            page,
            re.S,
        )
        if m:
            out[cur.lower()] = _num(m.group(1)) / scale
    if not out:
        raise ValueError("Не удалось разобрать курсы БВФБ")
    return out


def parse_nbrb(data: list[dict]) -> dict[str, float]:
    """Официальные курсы НБРБ за 1 единицу валюты."""
    out: dict[str, float] = {}
    for item in data:
        key = NBRB_MAP.get(item.get("Cur_Abbreviation"))
        if key:
            out[key] = item["Cur_OfficialRate"] / item["Cur_Scale"]
    if not out:
        raise ValueError("НБРБ не вернул поддерживаемые валюты")
    return out


def parse_bynex(data: list[dict]) -> dict[str, float]:
    """Курс BYNEX: BTC/USD (цена последней сделки)."""
    for item in data:
        if item.get("code") == "BTC-USD" and item.get("price"):
            return {"btc_usd": float(item["price"])}
    raise ValueError("BYNEX не вернул пару BTC-USD")


async def fetch_bcse(session: aiohttp.ClientSession) -> dict[str, float]:
    async with session.get(BCSE_URL, headers=UA) as resp:
        resp.raise_for_status()
        return parse_bcse(await resp.text())


async def fetch_nbrb(session: aiohttp.ClientSession) -> dict[str, float]:
    async with session.get(NBRB_URL) as resp:
        resp.raise_for_status()
        return parse_nbrb(await resp.json())


async def fetch_bynex(session: aiohttp.ClientSession) -> dict[str, float]:
    async with session.get(BYNEX_URL, headers=UA) as resp:
        resp.raise_for_status()
        return parse_bynex(await resp.json(content_type=None))


async def fetch_binance_prices(session: aiohttp.ClientSession,
                               symbols: Iterable[str]) -> dict[str, float]:
    payload = json.dumps(sorted(set(symbols)), separators=(",", ":"))
    async with session.get(BINANCE_TICKER_URL, params={"symbols": payload}) as resp:
        resp.raise_for_status()
        data = await resp.json()
    return {item["symbol"]: float(item["price"]) for item in data}


async def fetch_coingecko_prices(session: aiohttp.ClientSession,
                                 ids: Iterable[str]) -> dict[str, float]:
    async with session.get(COINGECKO_URL, headers=UA, params={
        "ids": ",".join(sorted(set(ids))), "vs_currencies": "usd",
    }) as resp:
        resp.raise_for_status()
        data = await resp.json()
    return {key: float(item["usd"]) for key, item in data.items()
            if isinstance(item, dict) and item.get("usd") is not None}


async def collect_rates(assets: Sequence[str], include_fx: bool = True) -> dict:
    """Собрать курсы выбранных активов.

    include_fx=False — выходной: фиат не запрашиваем, только крипту.
    Возвращает плоский dict: {asset: value, "asset_src": src, "ts": ...}.
    """
    keys = [k for k in assets if k in CATALOG]
    quotes: dict[str, tuple[float, str]] = {}
    fx_error = False

    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        fiat = [k for k in keys if CATALOG[k].kind == "fiat"]
        if fiat and include_fx:
            bcse: dict[str, float] = {}
            try:
                bcse = await fetch_bcse(session)
            except Exception as e:  # noqa: BLE001
                log.warning("БВФБ недоступен (%s)", e)
            for key in fiat:
                code = (CATALOG[key].bcse_code or "").lower()
                if code and code in bcse:
                    quotes[key] = (bcse[code], "bcse")

            missing = [k for k in fiat if k not in quotes]
            if missing:
                try:
                    nbrb = await fetch_nbrb(session)
                except Exception as e:  # noqa: BLE001
                    log.warning("НБРБ недоступен (%s)", e)
                    nbrb = {}
                for key in missing:
                    if key in nbrb:
                        quotes[key] = (nbrb[key], "nbrb")

            if not any(k in quotes for k in fiat):
                fx_error = True

        crypto = [k for k in keys if CATALOG[k].kind == "crypto"]
        btc = next((k for k in crypto if CATALOG[k].bynex), None)
        if btc:
            try:
                bynex = await fetch_bynex(session)
                quotes[btc] = (bynex["btc_usd"], "bynex")
            except Exception as e:  # noqa: BLE001
                log.warning("BYNEX недоступен (%s), беру Binance/CoinGecko", e)

        binance_assets = {
            k: CATALOG[k].binance for k in crypto
            if k not in quotes and CATALOG[k].binance
        }
        if binance_assets:
            try:
                prices = await fetch_binance_prices(session, binance_assets.values())
                for key, symbol in binance_assets.items():
                    if symbol in prices:
                        quotes[key] = (prices[symbol], "binance")
            except Exception as e:  # noqa: BLE001
                log.warning("Binance недоступен (%s), пробую CoinGecko", e)

        cg_assets = {
            k: CATALOG[k].coingecko for k in crypto
            if k not in quotes and CATALOG[k].coingecko
        }
        if cg_assets:
            try:
                prices = await fetch_coingecko_prices(session, cg_assets.values())
                for key, coin_id in cg_assets.items():
                    if coin_id in prices:
                        quotes[key] = (prices[coin_id], "coingecko")
            except Exception as e:  # noqa: BLE001
                log.warning("CoinGecko недоступен (%s)", e)

    if not quotes:
        # выходной и в отслеживании только валюты — снимать нечего
        if not include_fx and not any(CATALOG[k].kind == "crypto" for k in keys):
            return {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        raise RuntimeError("Не удалось получить ни одного курса")

    out: dict = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    for key, (value, src) in quotes.items():
        out[key] = value
        out[f"{key}_src"] = src
    if fx_error:
        out["fx_error"] = 1
    return out


async def collect_rates_cached(ttl: int = 60, assets: Sequence[str] = (),
                               include_fx: bool = True) -> dict:
    """/now с кэшем, чтобы не спамить источники."""
    cache_key = (tuple(sorted(set(assets))), include_fx)
    now = time.monotonic()
    entry = _cache.get(cache_key)
    if entry and now - entry[0] < ttl:
        return entry[1]
    rates = await collect_rates(assets, include_fx=include_fx)
    _cache[cache_key] = (now, rates)
    return rates


def clear_cache() -> None:
    _cache.clear()


# ---------- история для бэкфилла ----------

async def fetch_nbrb_history(session: aiohttp.ClientSession, cur_id: int,
                             start: str, end: str) -> dict[str, float]:
    """Официальные курсы НБРБ за период: {дата: курс за единицу с учётом scale}."""
    url = NBRB_DYNAMICS_URL.format(cur_id=cur_id)
    async with session.get(url, params={"startdate": start, "enddate": end}) as resp:
        resp.raise_for_status()
        data = await resp.json()
    return {item["Date"][:10]: item["Cur_OfficialRate"] for item in data}


async def fetch_binance_daily(session: aiohttp.ClientSession, symbol: str,
                              start_ms: int, end_ms: int) -> list[list]:
    """Дневные свечи Binance: [[open_time, open, high, low, close, ...], ...]."""
    async with session.get(BINANCE_KLINES_URL, params={
        "symbol": symbol, "interval": "1d",
        "startTime": start_ms, "endTime": end_ms, "limit": 1000,
    }) as resp:
        resp.raise_for_status()
        return await resp.json()


async def fetch_coingecko_daily(session: aiohttp.ClientSession, coin_id: str,
                                start_ts: int, end_ts: int) -> list[tuple[int, float]]:
    """Запасная история: [(timestamp_ms, price_usd)] (~дневная гранулярность)."""
    url = COINGECKO_RANGE_URL.format(coin_id=coin_id)
    async with session.get(url, headers=UA, params={
        "vs_currency": "usd", "from": start_ts, "to": end_ts,
    }) as resp:
        resp.raise_for_status()
        data = await resp.json()
    return [(int(t), float(p)) for t, p in data["prices"]]
