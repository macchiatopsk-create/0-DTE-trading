"""12/23 규칙 개정: 새 규칙 날짜에만 필터·행사가가 바뀌고, 그 전 날짜는 그대로인지."""
from datetime import date, datetime

import pytest

import odte
import recon
from test_iv_shadow_live import DAY, bars, market, timed  # noqa: F401  (픽스처 재사용)
from test_shadow_recon import DAY as RDAY, NOW, VIX, market as rmarket, session


def option(seen):
    def pick(spot, expiry, side="call", cap=None, sym=None, itm=odte.ITM_OLD):
        seen.append((sym or "QQQ", itm))
        return dict(strike=round(spot * (1 - itm if side == "call" else 1 + itm)), premium=3, iv=0.31, symbol="T")
    return pick


@pytest.fixture
def new(monkeypatch, market):  # noqa: F811
    seen = []
    monkeypatch.setattr(odte, "RULES_FROM", date(2026, 11, 1))
    monkeypatch.setattr(odte, "itm_opt", option(seen))
    monkeypatch.setattr(odte, "itm_call", option(seen))
    monkeypatch.setattr(odte, "trend_today", lambda *_: dict(ok=True, gap=0.1, ma=-1.0))
    return (*market, seen)


def qqq(open_px, at_0945):
    return bars([(open_px, open_px + 1, open_px - 1, open_px)] * 2
                + [(open_px, max(open_px, at_0945) + 1, min(open_px, at_0945) - 1, at_0945)])


def test_boundary_and_fractions():
    assert not odte.new_rules("2026-12-22") and odte.new_rules("2026-12-23")
    assert (odte.itm_frac("2026-12-22"), odte.itm_frac("2026-12-23")) == (0.008, 0.015)
    assert (odte.model_version("2026-12-22"), odte.model_version("2026-12-23")) == ("itm-2.0", "itm-2.1")
    assert odte.v2_tickers("2026-12-22") == ("QQQ", "SPY") and odte.v2_tickers("2026-12-23") == ("QQQ",)


def test_gap_fill_opens_qqq_only_at_new_strike(new):
    frames, poll, seen = new
    frames["QQQ"], frames["SPY"] = qqq(1010, 1006), qqq(1010, 1006)
    log = poll(timed(9, 45))
    assert log["gap_v2"]["open"]["strike"] == round(1006 * 1.015)
    assert log["gap_v2"]["open"]["rules"] == odte.RULES_TAG
    assert set(log["gap_v2"]["days"][str(DAY)]) & {"QQQ", "SPY"} == {"QQQ"}
    assert seen and set(seen) == {("QQQ", 0.015)}


def test_small_gap_and_spy_do_not_trade(new):
    frames, poll, _ = new
    frames["QQQ"], frames["SPY"] = qqq(1005, 1003), qqq(1010, 1006)   # QQQ 0.5%, SPY는 조건 충족
    log = poll(timed(9, 45))
    assert log["gap_v2"]["open"] is None and log["gap_v2"]["days"][str(DAY)]["pick"] is None
    assert "0.6% 미만" in log["gap_v2"]["days"][str(DAY)]["QQQ"]["why"]
    assert log["gap_tracks"]["15m|now"]["open"] is None


def test_hour_track_stays_closed(new):
    frames, poll, _ = new
    frames["QQQ"] = frames["SPY"] = bars([(1010, 1011, 1005, 1006)] * 12)
    log = poll(timed(10, 30))
    assert log["gap_tracks"]["1h|now"]["open"] is None and not log["gap_tracks"]["1h|now"]["done"]


@pytest.mark.parametrize(("state", "opened", "done"), [("LIVE", True, True), ("DEAD", False, "l1"), ("ERR", False, None)])
def test_momentum_needs_l1(new, monkeypatch, state, opened, done):
    frames, poll, _ = new
    monkeypatch.setattr(odte, "vix_gate", lambda: dict(state=state, pct=70 if state == "LIVE" else 20, ratio=1, asof="x"))
    frames["QQQ"] = frames["SPY"] = qqq(1010, 1008)
    log = poll(timed(9, 45))
    mt = log["mom_track"]
    assert bool(mt["open"]) == opened and mt["done"].get(str(DAY)) == done
    if opened:
        assert mt["open"]["strike"] == round(1008 * 0.985)


@pytest.mark.parametrize(("tc", "opened"), [(dict(ok=True, gap=-.1, ma=1.0), True), (dict(ok=False, gap=.1, ma=1.0), False), (None, False)])
def test_l3_needs_counter_trend(new, monkeypatch, tc, opened):
    frames, poll, _ = new
    monkeypatch.setattr(odte, "trend_today", lambda *_: tc)
    frames["QQQ"] = frames["SPY"] = bars([(p, p, p, p) for p in [1000] * 6 + [999]])
    log = poll(timed(10, 5))
    assert bool(log.get("open")) == opened
    if opened:
        assert log["open"]["strike"] == round(999 * 0.985)


def test_trend_check():
    up = [100 + i for i in range(20)]
    assert odte.trend_check(up[-1] - 1, up)["ok"] and not odte.trend_check(up[-1] + 1, up)["ok"]
    down = up[::-1]
    assert odte.trend_check(down[-1] + 1, down)["ok"] and not odte.trend_check(down[-1] - 1, down)["ok"]
    assert odte.trend_check(100, up[:19]) is None


@pytest.mark.parametrize(("vix_pct", "traded"), [(80, True), (20, False), (None, False)])
def test_recon_momentum_uses_same_filter(monkeypatch, vix_pct, traded):
    monkeypatch.setattr(odte, "RULES_FROM", date(2026, 11, 1))
    b = session(RDAY, [101.0] * 42)
    b["Low"] = 100.95
    data = rmarket(b, VIX)
    data["vix_pct"] = {} if vix_pct is None else {RDAY: vix_pct}
    recon.main(market=data, now=NOW)
    mt = odte.load_log()["mom_track"]
    assert len(mt["trades"]) == traded
    assert mt["done"].get(str(RDAY)) == (True if traded else ("l1" if vix_pct else None))


def test_recon_gap_floor_and_hour_track(monkeypatch):
    monkeypatch.setattr(odte, "RULES_FROM", date(2026, 11, 1))
    b = session(RDAY, [100.5] * 42)
    b.iloc[0, b.columns.get_loc("Open")] = 101.0
    b["High"], b["Low"] = 101.0, 100.45
    recon.main(market=rmarket(b, VIX), now=NOW)
    tr = odte.load_log()["gap_tracks"]
    assert tr["15m|now"]["trades"][0]["strike"] == round(100.5 * 1.015)
    assert not any(k.startswith("1h") for k in tr)
