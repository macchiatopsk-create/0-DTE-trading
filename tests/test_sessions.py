import sys
from datetime import date, time

import pandas as pd
import pandas_market_calendars as mcal
import pytest

import backtest_0dte as bt
import odte


@pytest.mark.parametrize(("day", "close", "cut", "eod"), [
    ("2026-11-25", time(16), time(14), time(15, 55)),
    ("2026-11-27", time(13), time(12, 30), time(12, 55)),
    ("2025-07-03", time(13), time(12, 30), time(12, 55)),
])
def test_nyse_close_and_exit_deadlines(day, close, cut, eod):
    noon = pd.Timestamp(day + " 12:00", tz=odte.NY)
    assert odte.session_close(noon) == close
    assert odte.cut_time(noon.date()) == cut
    assert odte.eod_time(noon.date()) == eod
    assert odte._tau_years(noon) == pytest.approx((close.hour - 12) / (24 * 365))


def test_thanksgiving_has_no_session_but_close_helper_returns_default():
    day = date(2026, 11, 26)
    assert mcal.get_calendar("XNYS").schedule(day, day).empty
    assert odte.session_close(day) == time(16)


def test_without_optional_calendar_uses_local_early_close_table(monkeypatch):
    monkeypatch.setitem(sys.modules, "pandas_market_calendars", None)
    assert odte.session_close(date(2026, 12, 24)) == time(13)
    assert odte.session_close(date(2026, 12, 23)) == time(16)
    after_close = pd.Timestamp("2026-12-24 13:15", tz=odte.NY)
    assert odte._tau_years(after_close) == pytest.approx(0.02 / (24 * 365))


@pytest.mark.parametrize(("day", "utc_open"), [
    ("2026-03-06", "14:30"), ("2026-03-09", "13:30"),
    ("2026-10-30", "13:30"), ("2026-11-02", "14:30"),
])
def test_regular_session_from_utc_across_dst(day, utc_open):
    opening = pd.Timestamp(f"{day} {utc_open}", tz="UTC")
    utc = opening + pd.to_timedelta([-1, 0, 389, 390], unit="min")
    bars = pd.DataFrame({"dt_et": utc.tz_convert(odte.NY)})
    kept = bt.regular_session(bars)
    assert kept.index.tolist() == [1, 2]
    assert kept["dt_et"].dt.strftime("%H:%M").tolist() == ["09:30", "15:59"]
