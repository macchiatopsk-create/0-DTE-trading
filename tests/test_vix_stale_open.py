"""VIX 개장 봉이 전일 종가 그대로 찍힌 날 — 12/28부터 값이 바뀔 때까지 기다린다."""
from datetime import date, datetime
from unittest.mock import Mock

import pandas as pd
import pytest

import odte
import recon

MON, THU = date(2026, 12, 28), date(2026, 12, 24)


def run(monkeypatch, day, minutes, daily_open=None):
    """minutes: {(시,분): 시가}. 전일 종가는 15.0."""
    clock = Mock(wraps=odte.dt)
    clock.datetime.now.return_value = datetime(day.year, day.month, day.day, 9, 36, tzinfo=odte.NY)
    monkeypatch.setattr(odte, "dt", clock)
    monkeypatch.setattr(odte, "VIX_OPEN_LAST", None)
    daily = pd.DataFrame({"Open": [14.0], "Close": [15.0]}, index=pd.DatetimeIndex([odte.prev_session(day)]))
    if daily_open:
        daily.loc[pd.Timestamp(day)] = [daily_open, daily_open]
    ix = pd.DatetimeIndex([datetime(day.year, day.month, day.day, h, m) for h, m in minutes]).tz_localize(odte.NY)
    tk = Mock()
    tk.history.side_effect = [daily, pd.DataFrame({"Open": list(minutes.values())}, index=ix)]
    monkeypatch.setattr(odte.yf, "Ticker", lambda _: tk)
    shadow = {}
    return odte.vix_open_chg(shadow), odte.VIX_OPEN_LAST, shadow.get("vix_open")


@pytest.mark.parametrize(("day", "minutes", "daily", "want"), [
    (MON, {(3, 0): 14.0, (9, 30): 15.0}, 15.0, (None, None, None)),                          # 아직 전일 종가 → 대기
    (MON, {(3, 0): 14.0, (9, 30): 15.0, (9, 31): 15.0, (9, 32): 14.7}, 15.0, (-2.0, 14.7, 14.7)),  # 바뀐 첫 값
    (MON, {(3, 0): 14.0}, 15.0, (None, None, None)),                                         # 1분봉 없음 + 일봉도 전일 종가
    (MON, {(9, 30): 15.3, (9, 31): 14.0}, 15.3, (2.0, 15.3, 15.3)),                           # 정상일은 첫 봉 그대로
    (MON, {(9, 31): 14.7}, 15.0, (-2.0, 14.7, 14.7)),                                        # 09:30 봉이 없고 일봉만 전일 종가
    (THU, {(9, 30): 15.0, (9, 31): 14.7}, 15.0, (0.0, 15.0, 15.0)),                           # 12/24까지는 종전대로
])
def test_live(monkeypatch, day, minutes, daily, want):
    assert run(monkeypatch, day, minutes, daily) == want


def test_recon_fix(monkeypatch):
    def feed(vals):
        ix = pd.date_range("2026-12-28 09:25", periods=len(vals), freq="5min", tz="America/New_York")
        monkeypatch.setattr(recon.yf, "Ticker", lambda _: Mock(history=lambda **k: pd.DataFrame({"Open": vals}, index=ix)))
    vclose, days = {date(2026, 12, 23): 15.0, THU: 15.0}, {THU, MON}
    feed([14.0, 15.0, 14.7, 14.5])                       # 09:25 야간 값은 쓰지 않는다
    vopen = {THU: 15.0, MON: 15.0}
    assert recon.fix_stale_vopen(vopen, vclose, days) == set() and vopen == {THU: 15.0, MON: 14.7}
    feed([14.0, 15.0, 15.0, 15.0, 14.7])                 # 09:45 전에 안 바뀜 → 판정 불가
    vopen = {MON: 15.0}
    assert recon.fix_stale_vopen(vopen, vclose, days) == {MON} and vopen == {MON: 15.0}
    monkeypatch.setattr(recon.yf, "Ticker", Mock(side_effect=OSError))
    assert recon.fix_stale_vopen(vopen, vclose, days) == {MON}
    vopen = {MON: 15.3}
    assert recon.fix_stale_vopen(vopen, vclose, days) == set() and vopen == {MON: 15.3}
