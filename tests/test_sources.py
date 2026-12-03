"""Тесты парсеров источников на фикстурах."""
import json
from pathlib import Path

import pytest

from bot.sources import _num, parse_bcse, parse_bynex, parse_nbrb

FIX = Path(__file__).parent / "fixtures"


def test_parse_bcse():
    out = parse_bcse((FIX / "bcse.html").read_text())
    assert out["usd"] == 3.0149
    assert out["eur"] == 3.2915
    assert out["rub"] == pytest.approx(0.036636)


def test_parse_bcse_broken():
    with pytest.raises(ValueError):
        parse_bcse("<html>ничего нет</html>")


def test_parse_bcse_nbsp():
    page = (FIX / "bcse.html").read_text().replace("3.0149", "3&#xA0;014.9")
    # html.unescape превращает &#xA0; в пробел, затем _num убирает пробел
    out = parse_bcse(page)
    assert out["usd"] == 3014.9


def test_parse_bcse_rub_cny_scaled():
    page = (
        '<a href="#">RUB/BYN_TOD</a><span class="text-secondary"> 3.6621 </span>'
        '<a href="#">CNY/BYN_TOD</a><span class="text-secondary"> 4.5518 </span>'
    )
    out = parse_bcse(page)
    assert out["rub"] == pytest.approx(0.036621)
    assert out["cny"] == pytest.approx(0.45518)


def test_parse_nbrb():
    out = parse_nbrb(json.loads((FIX / "nbrb.json").read_text()))
    assert out["usd"] == 3.0065
    assert out["eur"] == 3.2955


def test_parse_nbrb_scale():
    data = [
        {"Cur_Abbreviation": "USD", "Cur_Scale": 100, "Cur_OfficialRate": 300.65},
        {"Cur_Abbreviation": "RUB", "Cur_Scale": 100, "Cur_OfficialRate": 3.6621},
        {"Cur_Abbreviation": "CNY", "Cur_Scale": 10, "Cur_OfficialRate": 4.5518},
    ]
    out = parse_nbrb(data)
    assert out["usd"] == pytest.approx(3.0065)
    assert out["rub"] == pytest.approx(0.036621)
    assert out["cny"] == pytest.approx(0.45518)


def test_parse_bynex():
    out = parse_bynex(json.loads((FIX / "bynex.json").read_text()))
    assert out["btc_usd"] == pytest.approx(59694.09)
    assert set(out) == {"btc_usd"}


def test_parse_bynex_missing_pair():
    with pytest.raises(ValueError):
        parse_bynex([{"code": "BTC-BYN", "price": 1}])


def test_num_formats():
    assert _num("3\xa0184.16") == 3184.16
    assert _num("3 184,16") == 3184.16
    assert _num("3.0149") == 3.0149
