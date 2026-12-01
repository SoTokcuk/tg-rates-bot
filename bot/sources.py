"""Открытые источники курсов для РБ.

USD/EUR: биржевые цены последних сделок БВФБ (bcse.by),
         запасной вариант - официальный курс НБРБ (api.nbrb.by).
BTC:     BYNEX (bynex.io) - прямая пара BTC/BYN с белорусской криптобиржи.
         Публичного API нет, но фронтенд ходит в открытый JSON
         /exchange/ru/api/rate/market - его и используем.
         Запасной вариант - Binance BTCUSDT (BTC/BYN тогда расчётный).

Парсеры вынесены в чистые функции (parse_*) — покрываются тестами на фикстурах.
"""
from __future__ import annotations

import html
import logging
import re
import time
from datetime import datetime, timezone

import aiohttp

log = logging.getLogger(__name__)

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
TIMEOUT = aiohttp.ClientTimeout(total=25)

BCSE_URL = "https://www.bcse.by/ru/currencyemarket/rates"
NBRB_URL = "https://api.nbrb.by/exrates/rates?periodicity=0"
NBRB_DYNAMICS_URL = "https://api.nbrb.by/exrates/rates/dynamics/{cur_id}"
BYNEX_URL = "https://bynex.io/exchange/ru/api/rate/market"
BINANCE_URL = "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT"
BINANCE_KLINES_URL = "https://api.binance.com/api/v3/klines"
COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd"
COINGECKO_RANGE_URL = "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart/range"

NBRB_CUR_ID = {"usd": 431, "eur": 451}

# кэш /now
_cache: dict = {"ts": 0.0, "rates": None}


def _num(text: str) -> float:
    # "3 184,16" / "3\xa0184.16" -> 3184.16
    return float(text.replace("\xa0", "").replace(" ", "").replace(",", "."))


def parse_bcse(page: str) -> dict[str, float]:
    """Цены последних сделок USD/BYN_TOD и EUR/BYN_TOD из бегущей строки bcse.by."""
    page = html.unescape(page)
    out: dict[str, float] = {}
    for cur in ("USD", "EUR"):
        m = re.search(
            rf"{cur}/BYN_TOD</a>.*?text-secondary\">\s*([\d\s.,\xa0]+?)\s*<",
            page,
            re.S,
        )
        if m:
            out[cur.lower()] = _num(m.group(1))
    if "usd" not in out or "eur" not in out:
        raise ValueError("Не удалось разобрать курсы БВФБ")
    return out


def parse_nbrb(data: list[dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    for item in data:
        ab = item.get("Cur_Abbreviation")
        if ab in ("USD", "EUR"):
            out[ab.lower()] = item["Cur_OfficialRate"] / item["Cur_Scale"]
    if "usd" not in out or "eur" not in out:
        raise ValueError("НБРБ не вернул USD/EUR")
    return out


def parse_bynex(data: list[dict]) -> dict[str, float]:
    """Курсы BYNEX: прямые BTC/BYN и BTC/USD (цена последней сделки)."""
    out: dict[str, float] = {}
    for item in data:
        if item.get("code") == "BTC-BYN" and item.get("price"):
            out["btc_byn"] = float(item["price"])
        elif item.get("code") == "BTC-USD" and item.get("price"):
            out["btc_usd"] = float(item["price"])
    if "btc_byn" not in out:
        raise ValueError("BYNEX не вернул пару BTC-BYN")
    return out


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


async def fetch_btc_fallback(session: aiohttp.ClientSession) -> tuple[float, str]:
    try:
        async with session.get(BINANCE_URL) as resp:
            resp.raise_for_status()
            data = await resp.json()
        return float(data["price"]), "binance"
    except Exception as e:  # noqa: BLE001
        log.warning("Binance недоступен (%s), пробую CoinGecko", e)
    async with session.get(COINGECKO_URL, headers=UA) as resp:
        resp.raise_for_status()
        data = await resp.json()
    return float(data["bitcoin"]["usd"]), "coingecko"


async def collect_rates(include_fx: bool = True) -> dict:
    """Собрать курсы. include_fx=False — только BTC (выходные: БВФБ закрыта).

    Бросает исключение, только если нужные источники недоступны.
    """
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        usd = eur = None
        fx_src = None
        if include_fx:
            try:
                fx = await fetch_bcse(session)
                usd, eur = fx["usd"], fx["eur"]
                fx_src = "bcse"
            except Exception as e:  # noqa: BLE001
                log.warning("БВФБ недоступен (%s), беру официальный курс НБРБ", e)
                fx = await fetch_nbrb(session)
                usd, eur = fx["usd"], fx["eur"]
                fx_src = "nbrb"

        btc_byn = btc_usd = None
        try:
            btc = await fetch_bynex(session)
            btc_byn = btc["btc_byn"]
            btc_usd = btc.get("btc_usd") or (round(btc_byn / usd, 2) if usd else None)
            btc_src = "bynex"
        except Exception as e:  # noqa: BLE001
            log.warning("BYNEX недоступен (%s), беру Binance/CoinGecko", e)
            btc_usd, btc_src = await fetch_btc_fallback(session)
            btc_byn = round(btc_usd * usd, 2) if usd else None  # расчётный

    return {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "usd": usd,
        "eur": eur,
        "btc_usd": btc_usd,
        "btc_byn": btc_byn,
        "usd_src": fx_src,
        "eur_src": fx_src,
        "btc_src": btc_src,
    }


async def collect_rates_cached(ttl: int = 60, include_fx: bool = True) -> dict:
    """/now с кэшем, чтобы не спамить источники."""
    now = time.monotonic()
    if _cache["rates"] is not None and now - _cache["ts"] < ttl:
        return _cache["rates"]
    rates = await collect_rates(include_fx=include_fx)
    _cache.update(ts=now, rates=rates)
    return rates


# ---------- история для бэкфилла ----------

async def fetch_nbrb_history(session: aiohttp.ClientSession, cur: str,
                             start: str, end: str) -> dict[str, float]:
    """Официальные курсы НБРБ за период: {дата: курс}."""
    url = NBRB_DYNAMICS_URL.format(cur_id=NBRB_CUR_ID[cur])
    async with session.get(url, params={"startdate": start, "enddate": end}) as resp:
        resp.raise_for_status()
        data = await resp.json()
    return {item["Date"][:10]: item["Cur_OfficialRate"] for item in data}


async def fetch_binance_hourly(session: aiohttp.ClientSession,
                               start_ms: int, end_ms: int) -> list[list]:
    """Часовые свечи BTCUSDT [open_time, open, high, low, close, ...]."""
    out: list[list] = []
    cur = start_ms
    while cur < end_ms:
        async with session.get(BINANCE_KLINES_URL, params={
            "symbol": "BTCUSDT", "interval": "1h",
            "startTime": cur, "endTime": end_ms, "limit": 1000,
        }) as resp:
            resp.raise_for_status()
            batch = await resp.json()
        if not batch:
            break
        out.extend(batch)
        cur = batch[-1][0] + 3_600_000
    return out


async def fetch_coingecko_daily(session: aiohttp.ClientSession,
                                start_ts: int, end_ts: int) -> list[tuple[int, float]]:
    """Запасная история BTC: [(timestamp_ms, price_usd)] (~дневная гранулярность)."""
    async with session.get(COINGECKO_RANGE_URL, headers=UA, params={
        "vs_currency": "usd", "from": start_ts, "to": end_ts,
    }) as resp:
        resp.raise_for_status()
        data = await resp.json()
    return [(int(t), float(p)) for t, p in data["prices"]]
