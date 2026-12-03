"""Каталог поддерживаемых активов и их источников.

Фиатные курсы — к BYN, криптовалюты — к USD.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass


@dataclass(frozen=True)
class Asset:
    key: str
    name: str
    kind: str                      # fiat | crypto
    precision: int
    nbrb_id: int | None = None
    nbrb_scale: float = 1.0        # сколько единиц валюты в официальном курсе НБРБ
    bcse_code: str | None = None   # код пары на БВФБ
    bcse_scale: float = 1.0        # сколько единиц валюты в котировке БВФБ
    binance: str | None = None
    coingecko: str | None = None
    bynex: str | None = None


# порядок = порядок в меню и отчётах
CATALOG: "OrderedDict[str, Asset]" = OrderedDict()


def _add(*assets: Asset) -> None:
    for a in assets:
        CATALOG[a.key] = a


_add(
    Asset("usd", "USD/BYN", "fiat", 4, nbrb_id=431, bcse_code="USD"),
    Asset("eur", "EUR/BYN", "fiat", 4, nbrb_id=451, bcse_code="EUR"),
    Asset("rub", "RUB/BYN", "fiat", 4, nbrb_id=456, nbrb_scale=100,
          bcse_code="RUB", bcse_scale=100),
    Asset("cny", "CNY/BYN", "fiat", 4, nbrb_id=462, nbrb_scale=10,
          bcse_code="CNY", bcse_scale=10),
    Asset("gbp", "GBP/BYN", "fiat", 4, nbrb_id=429),
    Asset("pln", "PLN/BYN", "fiat", 4, nbrb_id=452, nbrb_scale=10),
    Asset("uah", "UAH/BYN", "fiat", 4, nbrb_id=449, nbrb_scale=100),
    Asset("kzt", "KZT/BYN", "fiat", 6, nbrb_id=459, nbrb_scale=1000),
)

_add(
    Asset("btc_usd", "BTC/USD", "crypto", 2, binance="BTCUSDT",
          coingecko="bitcoin", bynex="BTC-USD"),
    Asset("eth_usd", "ETH/USD", "crypto", 2, binance="ETHUSDT",
          coingecko="ethereum"),
    Asset("sol_usd", "SOL/USD", "crypto", 2, binance="SOLUSDT",
          coingecko="solana"),
    Asset("bnb_usd", "BNB/USD", "crypto", 2, binance="BNBUSDT",
          coingecko="binancecoin"),
    Asset("xrp_usd", "XRP/USD", "crypto", 4, binance="XRPUSDT",
          coingecko="ripple"),
    Asset("ton_usd", "TON/USD", "crypto", 4, binance="TONUSDT",
          coingecko="the-open-network"),
    Asset("doge_usd", "DOGE/USD", "crypto", 5, binance="DOGEUSDT",
          coingecko="dogecoin"),
    Asset("ada_usd", "ADA/USD", "crypto", 5, binance="ADAUSDT",
          coingecko="cardano"),
    Asset("ltc_usd", "LTC/USD", "crypto", 2, binance="LTCUSDT",
          coingecko="litecoin"),
    Asset("trx_usd", "TRX/USD", "crypto", 5, binance="TRXUSDT",
          coingecko="tron"),
)

DEFAULT_TRACKED = ("usd", "eur", "btc_usd")

FIAT_KEYS = tuple(k for k, a in CATALOG.items() if a.kind == "fiat")
CRYPTO_KEYS = tuple(k for k, a in CATALOG.items() if a.kind == "crypto")

# короткие имена для /alert
ALIASES = {k: k for k in CATALOG}
ALIASES.update({
    "btc": "btc_usd", "eth": "eth_usd", "sol": "sol_usd", "bnb": "bnb_usd",
    "xrp": "xrp_usd", "ton": "ton_usd", "doge": "doge_usd", "ada": "ada_usd",
    "ltc": "ltc_usd", "trx": "trx_usd",
})

SOURCE_LABELS = {
    "bcse": "БВФБ", "nbrb": "НБРБ", "bynex": "BYNEX",
    "binance": "Binance", "coingecko": "CoinGecko",
    "nbrb_hist": "НБРБ (история)", "binance_hist": "Binance (история)",
    "coingecko_hist": "CoinGecko (история)",
}


def get_asset(key: str) -> Asset | None:
    return CATALOG.get(key)


def resolve_asset(token: str) -> str | None:
    """'btc' -> 'btc_usd', 'rub' -> 'rub', неизвестное -> None."""
    return ALIASES.get((token or "").strip().lower())


def asset_name(key: str) -> str:
    a = get_asset(key)
    return a.name if a else key.upper()


def asset_precision(key: str) -> int:
    a = get_asset(key)
    return a.precision if a else 2


def primary_source(key: str) -> str:
    a = get_asset(key)
    if a is None:
        return ""
    if a.kind == "fiat":
        return "bcse" if a.bcse_code else "nbrb"
    if a.bynex:
        return "bynex"
    return "binance"


def source_label(src: str | None) -> str:
    if not src:
        return "—"
    return SOURCE_LABELS.get(src, src)


def fmt_value(key: str, value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:,.{asset_precision(key)}f}".replace(",", " ")
