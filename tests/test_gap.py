from datetime import date, datetime, time, timedelta
from unittest.mock import Mock

import pandas as pd
import pytest

import odte
import recon


@pytest.fixture
def decision_clock(monkeypatch):
    clock = Mock(wraps=odte.dt)
    clock.datetime.now.return_value = datetime(2026, 11, 11, 9, 45, tzinfo=odte.NY)
    monkeypatch.setattr(odte, "dt", clock)


def opening_bars(open_px, decision_px, previous_range=40):
    # Previous session and three complete five-minute bars up to the 09:45 decision.
    index = pd.to_datetime(["2026-11-10 15:55", "2026-11-11 09:30",
                            "2026-11-11 09:35", "2026-11-11 09:40"]).tz_localize(odte.NY)
    return pd.DataFrame([
        (1000, 1000 + previous_range / 2, 1000 - previous_range / 2, 1000, 100),
        (open_px, open_px + 1, open_px - 1, open_px, 100),
        (open_px, open_px + 1, open_px - 1, open_px, 100),
        (open_px, max(open_px, decision_px) + 1, min(open_px, decision_px) - 1, decision_px, 100),
    ], columns=["Open", "High", "Low", "Close", "Volume"], index=index)


@pytest.mark.parametrize(("open_px", "close", "prior_range", "vix", "side", "cover", "rv", "ok"), [
    (1010, 1006, 40, 4.99, "put", 0.4, 0.15, True),
    (1010, 1007, 40, 0, "put", 0.3, 0.175, False),
    (1010, 1000, 40, 0, "put", 1.0, 0.0, False),
    (1010, 1006, 40, -5, "put", 0.4, 0.15, False),
    (990, 994, 40, 0, "call", 0.4, 0.15, True),
    (990, 994, 30, 0, "call", 0.4, 0.2, False),
])
def test_gap_signal_to_v2_entry(open_px, close, prior_range, vix, side, cover, rv, ok, decision_clock):
    bars = opening_bars(open_px, close, prior_range)
    signal = odte.gap_signal(bars, {})
    result = odte.v2_check("QQQ", signal, bars, vix)
    assert signal["tfs"]["15m"]["ready"]
    assert (result["side"], result["entry"], result["target"]) == (side, close, 1000)
    assert (result["cover"], result["rv"], result["ok"], result["wait"]) == (cover, rv, ok, False)


def test_missing_decision_bar_waits_and_gap_ceiling_is_exclusive(decision_clock):
    bars = opening_bars(1010, 1006).iloc[:-1]
    result = odte.v2_check("QQQ", odte.gap_signal(bars, {}), bars, 0)
    assert (result["ok"], result["wait"]) == (False, True)
    assert odte.gap_signal(opening_bars(1015, 1007), {})["state"] == "NO_GAP"


@pytest.mark.parametrize(("sgn", "highs", "lows", "trail"), [
    (1, [101, 102, 102], [95, 101, 99], 99.15),
    (-1, [105, 99, 101], [98, 97, 97], 100.85),
])
def test_fill_uses_only_bars_from_rounded_entry(sgn, highs, lows, trail):
    bars = pd.DataFrame({"High": highs, "Low": lows}, index=pd.date_range(
        "2026-11-11 09:45", periods=3, freq="5min", tz=odte.NY))
    day = date(2026, 11, 11)
    assert odte.gap_fill_since(bars.iloc[:2], day, "09:47", sgn, 100) == (False, None, None)
    assert odte.gap_fill_since(bars, day, "09:47", sgn, 100) == (True, trail, "09:55")
    assert odte.gap_fill_since(bars, day, "09:46", sgn, 100)[2] == "09:45"


@pytest.mark.parametrize(("side", "filled", "clock", "expected"), [
    ("put", False, time(11, 29), (None, None)),
    ("call", False, time(11, 30), ("TIMECUT", 101)),
    ("put", True, time(11, 30), ("TAKE", 101)),
    ("call", True, time(11, 30), ("LIMIT", 100)),
])
def test_v2_exit_priority_and_fill_price(side, filled, clock, expected):
    pos = {"date": "2026-11-11", "opt_side": side, "target": 100}
    assert odte.v2_decide(pos, filled, 101, clock) == expected


def test_reconstructed_gap_uses_completed_bar_and_trailing_exit():
    bars = opening_bars(1010, 1006).iloc[1:].copy()
    bars.loc[bars.index[-1] + timedelta(minutes=5)] = [1006, 1007, 999, 1002, 100]
    result = recon.recon_gap(bars, 1000, 1, time(9, 45))
    assert result == dict(cover=0.4, ep=1006, spot=1006, at="09:45", res="TRAIL",
                          exit_px=1002, exit_at="09:50", filled=True, fill_t="09:45")


def test_reconstructed_gap_cuts_at_early_close_deadline():
    # A filled put stays below its trailing stop through the last available bar.
    bars = pd.DataFrame({"High": 100.0, "Low": 100.0, "Close": 100.0},
                        index=pd.date_range("2026-11-27 09:45", "2026-11-27 12:55",
                                            freq="5min", tz=odte.NY))
    result = recon._manage_gap(bars, 100, 1)
    assert (result["res"], result["exit_at"]) == ("CUT", "12:30")


@pytest.mark.parametrize(("last_bar", "exit_at", "exit_px"), [
    ("12:55", "12:30", 100.05),  # 12:25 bar closes at the half-day cut.
    ("12:10", "12:15", 100.0),   # Truncated feed ends before the cut.
])
def test_reconstructed_gap_and_momentum_cut_on_last_used_bar(last_bar, exit_at, exit_px):
    index = pd.date_range("2026-11-27 09:30", f"2026-11-27 {last_bar}", freq="5min", tz=odte.NY)
    bars = pd.DataFrame({"High": 100.0, "Low": 100.0, "Close": 100.0}, index=index)
    bars.loc[index[0], "Low"] = 99.0  # Momentum stays above its opening-range stop.
    bars.loc[index.time >= time(12, 25), ["High", "Close"]] = 100.05
    bars.loc[index.time >= time(12, 30), ["High", "Close"]] = 101.0
    entry = time(9, 45)
    gap = recon._manage_gap(bars[index.time >= entry], 100, 1)
    mom = recon.recon_mom(bars, 1, entry)
    for result in (gap, mom):
        assert (result["res"], result["exit_at"], result["exit_px"]) == ("CUT", exit_at, exit_px)
