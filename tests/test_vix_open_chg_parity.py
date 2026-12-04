from unittest.mock import Mock

import pandas as pd
import pytest

import odte
from odte import NY, dt, yf


VIX_OPEN_LAST = None


# Frozen copy from odte.py at 78bd242a, before shadow pricing was added.
def legacy_vix_open_chg():
    """당일 VIX 시가 vs 전일 종가 변화 (%). 실패 시 None.
    시가는 1분봉 당일 첫 봉 시가를 먼저 쓴다 — 일봉은 개장 후 한참 뒤에야 당일 행이 생겨서
    09:45에 못 쓰는 날이 있다 (2026-11-05: 10:40에야 도착 → 모멘텀 신호를 '늦은 발견'으로 놓침)."""
    try:
        global VIX_OPEN_LAST
        now_ = dt.datetime.now(NY)
        today_ = now_.date()
        if now_.time() < dt.time(9, 30):
            return None                # 09:30 전 값은 야간 시세 — 정규장 시가가 아님
        h = yf.Ticker("^VIX").history(period="5d")[["Open", "Close"]].dropna()
        prev = h[[x.date() < today_ for x in h.index]]
        if not len(prev):
            return None
        pc = float(prev["Close"].iloc[-1])
        op = None
        try:
            # VIX는 03:00 ET부터 야간(GTH) 값이 나온다 → 09:30 ET 이후 첫 봉만 시가로 쓴다
            # (2026-11-09: 03:00 첫 봉 25.08 → 변화 -2.18%로 잡힘. 09:30 시가 23.37 기준이면 -8.85%)
            m = yf.Ticker("^VIX").history(period="1d", interval="1m")[["Open"]].dropna()
            if len(m):
                ix = m.index.tz_convert(NY) if m.index.tz is not None else m.index.tz_localize(NY)
                rth = m[[(x.date() == today_ and x.time() >= dt.time(9, 30)) for x in ix]]
                if len(rth):
                    op = float(rth["Open"].iloc[0])
        except Exception as e:
            print(f"  VIX 1분봉 조회 실패: {type(e).__name__}: {e}")
        if op is None and len(h) and h.index[-1].date() == today_:
            op = float(h["Open"].iloc[-1])
        if op is None:
            return None                # 오늘 VIX 시가 미도착 — 다음 실행에서 재시도
        VIX_OPEN_LAST = op
        return round((op / pc - 1) * 100, 2)
    except Exception as e:
        print(f"  VIX 개장변화 조회 실패: {type(e).__name__}: {e}")
        return None


NAN = float("nan")


@pytest.mark.parametrize("now, previous_close, daily_open, minute_rows, timezone, expected", [
    pytest.param("09:29", 20, 19, [("09:30", 21)], "UTC", None, id="before-open"),
    pytest.param("10:00", 20, 19, [("03:00", 25), ("09:30", 21), ("09:31", 22)],
                 "UTC", 5.0, id="exact-open-after-overnight"),
    pytest.param("10:00", 20, 19, [("09:35", 18), ("09:36", 22)], None, -10.0,
                 id="first-bar-after-0930"),
    pytest.param("10:00", NAN, 19, [("09:30", 21)], "UTC", None, id="missing-previous-close"),
    pytest.param("10:00", 20, NAN, [("09:30", NAN), ("09:34", 20.731)], "UTC", 3.66,
                 id="nan-opens-then-valid-minute"),
    pytest.param("10:00", 20, pd.NA, [("09:30", 21)], "UTC", 5.0, id="nullable-daily-open"),
    pytest.param("10:00", 20, 19, [("09:30", NAN)], None, -5.0, id="daily-open-fallback"),
    pytest.param("10:00", 20, NAN, [("09:30", NAN)], None, None, id="no-valid-open"),
])
def test_vix_open_chg_matches_legacy_signal(
        monkeypatch, now, previous_close, daily_open, minute_rows, timezone, expected):
    clock = Mock(wraps=dt)
    clock.datetime.now.return_value = pd.Timestamp(f"2026-11-11 {now}", tz=NY).to_pydatetime()
    monkeypatch.setitem(globals(), "dt", clock)
    monkeypatch.setattr(odte, "dt", clock)
    monkeypatch.setitem(globals(), "VIX_OPEN_LAST", 17.0)
    monkeypatch.setattr(odte, "VIX_OPEN_LAST", 17.0)

    daily = pd.DataFrame({"Open": [20, daily_open], "Close": [previous_close, 19]},
                         index=pd.to_datetime(["2026-11-10", "2026-11-11"]))
    times = ["2026-11-10 15:59"] + [f"2026-11-11 {time}" for time, _ in minute_rows]
    index = pd.to_datetime(times)
    if timezone:
        index = index.tz_localize(NY).tz_convert(timezone)
    minute = pd.DataFrame({"Open": [30] + [price for _, price in minute_rows]}, index=index)
    ticker = Mock()
    frames = {("5d", None): daily, ("1d", "1m"): minute}
    ticker.history.side_effect = lambda period, interval=None: frames[period, interval]
    monkeypatch.setattr(yf, "Ticker", lambda _: ticker)

    reference = legacy_vix_open_chg()
    assert reference == expected
    for args in ((), ({},)):
        monkeypatch.setattr(odte, "VIX_OPEN_LAST", 17.0)
        assert odte.vix_open_chg(*args) == reference
        assert odte.VIX_OPEN_LAST == VIX_OPEN_LAST
