"""Тесты каталога активов."""
from bot.assets import (
    CATALOG, CRYPTO_KEYS, DEFAULT_TRACKED, FIAT_KEYS, asset_name,
    asset_precision, fmt_value, get_asset, primary_source, resolve_asset,
)


def test_catalog_contains_defaults():
    assert set(DEFAULT_TRACKED) <= set(CATALOG)
    assert "usd" in FIAT_KEYS and "rub" in FIAT_KEYS and "cny" in FIAT_KEYS
    assert "btc_usd" in CRYPTO_KEYS and "eth_usd" in CRYPTO_KEYS


def test_aliases():
    assert resolve_asset("btc") == "btc_usd"
    assert resolve_asset("ETH") == "eth_usd"
    assert resolve_asset("usd") == "usd"
    assert resolve_asset("nope") is None


def test_sources_and_formatting():
    assert primary_source("usd") == "bcse"
    assert primary_source("gbp") == "nbrb"
    assert primary_source("btc_usd") == "bynex"
    assert primary_source("eth_usd") == "binance"
    assert asset_name("btc_usd") == "BTC/USD"
    assert asset_precision("doge_usd") == 5
    assert fmt_value("usd", 3.0298) == "3.0298"
    assert fmt_value("btc_usd", 90000) == "90 000.00"


def test_rub_scales():
    rub = get_asset("rub")
    assert rub.nbrb_scale == 100 and rub.bcse_scale == 100
    cny = get_asset("cny")
    assert cny.nbrb_scale == 10 and cny.bcse_scale == 10
