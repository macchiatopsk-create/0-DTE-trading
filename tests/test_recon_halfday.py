from datetime import date, datetime

import pandas as pd
import pytest

import odte
import recon


HALF_DAY = date(2026, 11, 27)
FULL_DAY = date(2026, 11, 25)
IV = 0.65


def five_minute_bars(day, closes):
    index = pd.date_range(f"{day} 09:30", periods=len(closes), freq="5min")
    return pd.DataFrame({"Open": closes, "High": closes, "Low": closes,
                         "Close": closes, "Volume": 100}, index=index)


@pytest.mark.parametrize(("clock", "hours"), [("12:30", 0.5), ("13:00", 0.02)])
def test_half_day_time_to_expiry(clock, hours):
    assert recon._tau(clock, d=HALF_DAY) == pytest.approx(hours / (24 * 365))


@pytest.mark.parametrize(("day", "count", "decision_px", "expected"), [
    (HALF_DAY, 42, 100.5, ("11:30", 0.79, 0.63)),  # 15m gap-fill put
    (HALF_DAY, 33, 101.0, ("12:15", 1.15, 0.98)),  # momentum call, last bar
    (HALF_DAY, 32, 101.0, None),
    (FULL_DAY, 60, 101.0, ("14:00", 1.31, 1.05)),
    (FULL_DAY, 59, 101.0, None),
])
def test_replay_bar_minimum_and_option_leg(day, count, decision_px, expected, tmp_path):
    bars = five_minute_bars(day, [decision_px] * count)
    bars.iloc[0] = [101.0, 101.0, decision_px - 0.05, decision_px, 100]
    prior = FULL_DAY if day == HALF_DAY else date(2026, 11, 24)
    market = {"px": bars, "closes": {prior: 100, day: decision_px},
              "vopen": {day: 19.8}, "vclose": {prior: 20, day: 20}, "ivm": {day: IV}}

    assert odte.LOG == tmp_path / "odte_log.json"
    recon.main(market=market, now=datetime(2026, 11, 28, 12))
    log = odte.load_log()
    if expected is None:
        assert str(day) not in log["l3_recon"]
        assert not log["gap_tracks"]
        assert not log["mom_track"]["trades"]
    else:
        assert str(day) in log["l3_recon"]
        track = log["gap_tracks"]["15m|now"] if decision_px < 101 else log["mom_track"]
        trade, = track["trades"]
        assert (trade["exit_at"], trade["premium"], trade["exit_premium"]) == expected


def test_half_day_l3_entry_and_stop_premiums():
    prior = five_minute_bars(FULL_DAY, [100] * 78)
    today = five_minute_bars(HALF_DAY, [100] * 6 + [99, 98.9])
    trade = recon.recon_l3(pd.concat([prior, today]), HALF_DAY, IV)
    # The 98 call has 2h55m left on entry and 2h50m on exit.
    assert (trade["strike"], trade["entry_time"], trade["premium"]) == (98, "10:05", 1.13)
    assert (trade["exit_time"], trade["exit_premium"]) == ("10:10", 1.04)


def test_half_day_rt_basis_prices_entry_partial_and_exit():
    bars = five_minute_bars(HALF_DAY, [100] * 42)
    trade = {"date": str(HALF_DAY), "version": "itm", "strike": 100,
             "entry_time": "10:00", "tp1_time": "11:00", "exit_time": "12:30",
             "tp1_prem": 1.0}
    assert recon.to_rt_basis({"trades": [trade]}, bars, lambda d: IV) == 1
    # ATM call with 3h, 2h and 30m left; the exit blends both halves less spread.
    assert (trade["premium"], trade["tp1_prem"], trade["eff_exit"], trade["pnl_pct"]) == (
        0.48, 0.39, 0.28, -41.2,
    )
