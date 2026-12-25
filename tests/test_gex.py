"""감마 기록: 계산·시간대·실패 처리. 매매 원장과 분리돼 있는지."""
import json
import math
import re
from datetime import datetime
from types import SimpleNamespace

import pandas as pd
import pytest

import gex
import ui

T = 5 / 365


def at(h, m, d=28):
    return datetime(2026, 12, d, h, m, tzinfo=gex.NY)


def test_gamma_matches_price_curvature():
    def call(S, K=100, iv=.2):
        d1 = (math.log(S / K) + iv * iv / 2 * T) / (iv * T ** .5)
        n = lambda x: .5 * (1 + math.erf(x / 2 ** .5))
        return S * n(d1) - K * n(d1 - iv * T ** .5)
    h = .05
    assert gex.gamma(101, 100, T, .2) == pytest.approx((call(101 + h) - 2 * call(101) + call(101 - h)) / h ** 2, rel=1e-3)


def test_summary_walls_sign_flip():
    rows = [(1, 105.0, 1000, T, .2), (1, 110.0, 10, T, .2), (-1, 95.0, 1000, T, .2)]
    up, dn = gex.summary(rows, 104), gex.summary(rows, 96)
    assert (up["sign"], up["call_wall"], up["put_wall"], up["oi_c"], up["oi_p"]) == (1, 105.0, 95.0, 1010, 1000)
    assert dn["sign"] == -1 and up["flip"] == pytest.approx(100, abs=.5) == dn["flip"]
    assert gex.summary([], 100) is None
    assert gex.summary(rows[:1], 104)["flip"] is None and gex.summary(rows[:1], 104)["put_wall"] is None


@pytest.mark.parametrize(("iv", "want"), [(.25, (.25, 1)), (1e-5, (.2, 0)), (float("nan"), (.2, 0)), (None, (.2, 0)), (3.0, (.2, 0))])
def test_clean_iv(iv, want):
    assert gex.clean_iv(iv, .2) == want


def fake_yf(monkeypatch):
    import yfinance
    fr = lambda oi: pd.DataFrame(dict(strike=[99.0, 101.0], openInterest=oi, impliedVolatility=[.2, 0.0]))
    chain = SimpleNamespace(calls=fr([5, 50]), puts=fr([40, float("nan")]),
                            underlying=dict(regularMarketPrice=100.0, preMarketPrice=100.5))
    asked = []
    monkeypatch.setattr(yfinance, "Ticker", lambda t: SimpleNamespace(
        history=lambda **k: pd.DataFrame({"Close": [20.0]}), options=("2026-12-28", "2026-12-31", "2027-06-18"),
        option_chain=lambda e: asked.append((t, e)) or chain))
    return asked


def test_records_once_per_slot(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    asked = fake_yf(monkeypatch)
    for t in (at(9, 10), at(9, 45), at(12, 0), at(9, 20, 25)):        # 시간 밖 · 휴장일
        gex.main(t)
    assert not (tmp_path / "gex.json").exists() and not asked
    gex.main(at(9, 20)); n = len(asked)
    gex.main(at(9, 25))
    assert len(asked) == n == 4                                       # 35일 넘는 만기 제외, 같은 구간은 한 번만
    gex.main(at(9, 35))
    day = json.load(open("gex.json"))["days"]["2026-12-28"]
    assert day["pre"]["QQQ"]["S"] == 100.5 and day["open"]["QQQ"]["S"] == 100.0
    x = day["open"]["SPY"]
    assert (x["d0"]["oi_c"], x["d0"]["oi_p"], x["all"]["oi_c"], x["exps"]) == (55, 40, 110, 2)
    assert "감마 추정 · 12/28 09:35" in ui.gamma_card() and "판정에는 쓰지 않음" in ui.gamma_card()


def test_failures_are_harmless(monkeypatch, tmp_path):
    import yfinance
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(yfinance, "Ticker", lambda t: (_ for _ in ()).throw(OSError("x")))
    gex.main(at(9, 20))
    assert not (tmp_path / "gex.json").exists() and ui.gamma_card() == ""
    (tmp_path / "gex.json").write_text("{깨짐")
    assert ui.gamma_card() == ""
    fake_yf(monkeypatch)
    with pytest.raises(ValueError):
        gex.main(at(9, 20))
    assert (tmp_path / "gex.json").read_text() == "{깨짐"            # 깨진 파일을 빈 기록으로 덮어쓰지 않는다


def test_trading_code_does_not_read_gamma():
    for f in ("odte.py", "recon.py"):
        assert not re.search(r"\bgex\b", open(f, encoding="utf-8").read(), re.I)
