"""Тесты парсеров источников на сохранённых фикстурах."""
import json
from pathlib import Path

import pytest

from bot.sources import parse_bcse, parse_bynex, parse_nbrb, _num

FIX = Path(__file__).parent / "fixtures"


def test_parse_bcse():
    out = parse_bcse((FIX / "bcse.html").read_text())
    assert out == {"usd": 3.0149, "eur": 3.2915}


def test_parse_bcse_broken():
    with pytest.raises(ValueError):
        parse_bcse("<html>ничего нет</html>")


def test_parse_bcse_nbsp():
    page = (FIX / "bcse.html").read_text().replace("3.0149", "3&#xA0;014.9")
    # html.unescape превратит &#xA0; в неразрывный пробел — парсер должен его съесть
    out = parse_bcse(page)
    assert out["usd"] == 3014.9


def test_parse_nbrb():
    out = parse_nbrb(json.loads((FIX / "nbrb.json").read_text()))
    assert out == {"usd": 3.0065, "eur": 3.2955}


def test_parse_nbrb_scale():
    data = [{"Cur_Abbreviation": "USD", "Cur_Scale": 100, "Cur_OfficialRate": 300.65},
            {"Cur_Abbreviation": "EUR", "Cur_Scale": 1, "Cur_OfficialRate": 3.3}]
    assert parse_nbrb(data)["usd"] == pytest.approx(3.0065)


def test_parse_bynex():
    out = parse_bynex(json.loads((FIX / "bynex.json").read_text()))
    assert out["btc_byn"] == pytest.approx(181390.165)
    assert out["btc_usd"] == pytest.approx(59694.09)


def test_parse_bynex_missing_pair():
    with pytest.raises(ValueError):
        parse_bynex([{"code": "BTC-USD", "price": 1}])


def test_num_formats():
    assert _num("3\xa0184.16") == 3184.16
    assert _num("3 184,16") == 3184.16
    assert _num("3.0149") == 3.0149
