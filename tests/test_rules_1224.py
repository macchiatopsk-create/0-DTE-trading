"""12/24 개정: 모멘텀 추세 조건 · 12:30 시간 정리 · 야후 VIX 누락 보완. 그 전 날짜는 그대로인지."""
from datetime import date, datetime, time
from types import SimpleNamespace

import pandas as pd
import pytest

import odte
import recon
from test_iv_shadow_live import DAY, bars, market, timed  # noqa: F401
from test_rules_1223 import new, qqq  # noqa: F401
from test_shadow_recon import DAY as RDAY, NOW, VIX, market as rmarket, session

WITH, AGAINST = dict(ok=False, gap=1.0, ma=1.0), dict(ok=True, gap=1.0, ma=-1.0)


@pytest.fixture
def new2(new, monkeypatch):  # noqa: F811
    monkeypatch.setattr(odte, "RULES2_FROM", date(2026, 11, 1))
    monkeypatch.setattr(odte, "vix_gate", lambda: dict(state="LIVE", pct=70, ratio=1, asof="x"))
    monkeypatch.setattr(odte, "fill_prev_close", lambda s, tk, day: s)
    return new


def test_boundary():
    assert not odte.rules2("2026-12-23") and odte.rules2("2026-12-24")
    assert odte.rules2(datetime(2026, 12, 24, 10)) and not odte.rules2(datetime(2026, 12, 23, 10))
    assert (odte.gap_timecut("2026-12-23"), odte.gap_timecut("2026-12-24")) == (time(11, 30), time(12, 30))
    assert (odte.l3_timecut("2026-12-23"), odte.l3_timecut("2026-12-24")) == (time(11, 30), time(12, 30))
    assert [odte.rules_tag(d) for d in ("2026-12-22", "2026-12-23", "2026-12-24")] == [None, "2026-12-23", "2026-12-24"]
    assert [odte.model_version(d) for d in ("2026-12-22", "2026-12-23", "2026-12-24")] == ["itm-2.0", "itm-2.1", "itm-2.2"]


@pytest.mark.parametrize(("tc", "opened", "done"), [(WITH, True, True), (AGAINST, False, "trend"), (None, False, None)])
def test_momentum_needs_trend(new2, monkeypatch, tc, opened, done):
    frames, poll, _ = new2
    monkeypatch.setattr(odte, "trend_today", lambda *_: tc)
    frames["QQQ"] = frames["SPY"] = qqq(1010, 1008)
    mt = poll(timed(9, 45))["mom_track"]
    assert bool(mt["open"]) == opened and mt["done"].get(str(DAY)) == done
    if opened:
        assert mt["open"]["rules"] == "2026-12-24"


def test_momentum_ignores_trend_before_1224(new, monkeypatch):  # noqa: F811
    frames, poll, _ = new
    monkeypatch.setattr(odte, "vix_gate", lambda: dict(state="LIVE", pct=70, ratio=1, asof="x"))
    monkeypatch.setattr(odte, "trend_today", lambda *_: AGAINST)
    frames["QQQ"] = frames["SPY"] = qqq(1010, 1008)
    assert poll(timed(9, 45))["mom_track"]["open"]


@pytest.mark.parametrize(("day", "t", "res"), [
    ("2026-12-23", time(11, 30), "TIMECUT"), ("2026-12-24", time(11, 30), None),
    ("2026-12-24", time(12, 25), None), ("2026-12-24", time(12, 30), "TIMECUT"), ("2026-12-28", time(12, 30), "TIMECUT")])
def test_v2_timecut_by_date(day, t, res):
    assert odte.v2_decide(dict(opt_side="call", target=100, date=day), False, 101, t)[0] == res


def test_l3_holds_past_1130_but_no_new_entry(new2):
    frames, poll, _ = new2
    px = [1000] * 6 + [999]
    frames["QQQ"] = frames["SPY"] = bars([(p, p, p, p) for p in px])
    assert poll(timed(10, 5)).get("open")
    fill = lambda n: bars([(p, p, p, p) for p in px + [999.0] * n])
    frames["QQQ"] = frames["SPY"] = fill(17)
    assert poll(timed(11, 30)).get("open")
    frames["QQQ"] = frames["SPY"] = fill(29)
    log = poll(timed(12, 30))
    assert not log.get("open") and log["trades"][-1]["reason"].startswith("CUTOFF(12:30)")


@pytest.mark.parametrize(("tc", "done"), [(WITH, True), (AGAINST, "trend"), (None, None)])
def test_recon_momentum_trend(monkeypatch, tc, done):
    b = session(RDAY, [101.0] * 42)
    b["Low"] = 100.95
    data = rmarket(b, VIX)
    data["vix_pct"] = {RDAY: 80}
    monkeypatch.setattr(odte, "RULES_FROM", date(2026, 11, 1))
    monkeypatch.setattr(odte, "RULES2_FROM", date(2026, 11, 1))
    monkeypatch.setattr(odte, "prev_session", lambda d: max((k for k in data["vclose"] if k < d), default=d))
    monkeypatch.setattr(odte, "trend_check", lambda *_: tc)
    recon.main(market=data, now=NOW)
    mt = odte.load_log()["mom_track"]
    assert mt["done"].get(str(RDAY)) == done and len(mt["trades"]) == (done is True)


@pytest.mark.parametrize("tz", [None, "America/New_York", "America/Chicago"])
def test_fill_prev_close(monkeypatch, tz):
    s = pd.Series([1.0, 2.0, 9.0], index=pd.DatetimeIndex(["2026-12-18", "2026-12-21", "2026-12-23"], tz=tz))
    day = date(2026, 12, 23)
    assert odte.prev_session(day) == date(2026, 12, 22) and odte.prev_session(date(2026, 12, 28)) == date(2026, 12, 24)
    monkeypatch.setattr(odte, "cboe_close", lambda tk: {date(2026, 12, 22): 5.0})
    out = odte.fill_prev_close(s, "^VIX", day)
    assert list(out) == [1.0, 2.0, 5.0, 9.0] and out.index[2].date() == date(2026, 12, 22)
    assert odte.fill_prev_close(out, "^VIX", day) is out                      # 이미 있으면 손대지 않는다
    monkeypatch.setattr(odte, "cboe_close", lambda tk: {})
    assert odte.fill_prev_close(s, "^VIX", day) is None                       # 둘 다 없으면 판정 불가


def test_cboe_parse(monkeypatch):
    csv = b"DATE,OPEN,HIGH,LOW,CLOSE\r\n12/21/2026,17.74,17.94,16.85,17.00\r\n12/22/2026,17.5,18.2,17.0,17.35\r\nbad\r\n"
    import urllib.request
    monkeypatch.setattr(odte, "_CBOE_CACHE", {})
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: SimpleNamespace(read=lambda: csv))
    assert odte.cboe_close("^VIX") == {date(2026, 12, 21): 17.0, date(2026, 12, 22): 17.35}
