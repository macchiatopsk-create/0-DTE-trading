from datetime import date, datetime

import pandas as pd
import pytest

import odte
import recon


PRIOR = date(2026, 11, 25)
DAY = date(2026, 11, 27)  # 조기 폐장
NOW = datetime(2026, 11, 28, 12)
VIX = 19.8
CURRENT_IV = 0.65


def session(day, closes):
    index = pd.date_range(f"{day} 09:30", periods=len(closes), freq="5min")
    return pd.DataFrame({"Open": closes, "High": closes, "Low": closes,
                         "Close": closes, "Volume": 100}, index=index)


def market(bars, vix_open):
    return {"px": bars, "closes": {PRIOR: 100, DAY: 101},
            "vopen": {} if vix_open is None else {DAY: vix_open},
            "vclose": {PRIOR: 20, DAY: 20}, "ivm": {DAY: CURRENT_IV},
            "vix_pct": {DAY: 80}, "pm_pos": {DAY: 0.8}}


def expected_premium(side, strike, clock, spot):
    iv = VIX * 2.27 / 100
    return round(recon.bsm(side, spot, strike, recon._tau(clock, DAY), iv), 2)


def assert_outcome(trade, premium, exit_mark):
    pct = round(max((exit_mark / premium - 1) * 100 - 2.2, -100), 1)
    net_exit = round(premium * (1 + pct / 100), 2)
    assert trade["cal_iv"] == pytest.approx(VIX * 2.27 / 100, abs=0.00005)
    assert trade["cal_version"] == "ivcal-2026-12-04"
    assert trade["cal_premium"] == premium
    assert trade["cal_exit_premium"] == net_exit
    assert trade["cal_pnl_pct"] == pct
    assert trade["cal_per_contract"] == round((net_exit - premium) * 100, 2)


@pytest.mark.parametrize("gap_fill", [True, False], ids=["gap", "momentum"])
def test_replay_gap_momentum_and_comb_share_entry_spot_and_exit(gap_fill, monkeypatch):
    monkeypatch.setattr(odte, "COMB_ON", True)
    entry_spot = 100.5 if gap_fill else 101.0
    bars = session(DAY, [entry_spot] * 42)
    bars.iloc[0, bars.columns.get_loc("Open")] = 101.0
    bars["High"] = 101.0
    bars["Low"] = entry_spot - 0.05
    data = market(bars, VIX)
    recon.main(market=data, now=NOW)
    log = odte.load_log()
    if gap_fill:
        tracks = log["gap_tracks"]
        assert set(tracks) == {f"{tf}|{mode}" for tf in odte.GAP_TFS for mode in odte.GAP_ENTRIES}
        trades = [tr["trades"][0] for tr in tracks.values()]
        assert tracks["15m|vwap"]["trades"][0]["entry"] != entry_spot
        combined_source = tracks[odte.COMB_FILL_KEY]["trades"][0]
    else:
        combined_source, = log["mom_track"]["trades"]
        trades = [combined_source]
    for trade in trades:
        side = "p" if gap_fill else "c"
        premium = expected_premium(side, trade["strike"], trade["at"], entry_spot)
        exit_mark = expected_premium(side, trade["strike"], trade["exit_at"], trade["exit"])
        assert_outcome(trade, premium, exit_mark)
    combined, = log["comb"]["trades"]
    for key, value in combined_source.items():
        if key.startswith("cal_"):
            assert combined[key] == value
    assert log["model_history"] == {str(DAY): {"model_version": odte.MODEL_VERSION,
                                               "iv_cal_version": odte.IV_CAL_VERSION}}
    recon.main(market=data, now=NOW)
    assert odte.load_log() == log


@pytest.mark.parametrize("vix_open", [VIX, None])
def test_replay_l3_blends_tp1_and_runner_only_with_observed_vix(vix_open):
    prior = session(PRIOR, [100.0] * 78)
    bars = session(DAY, [100.0] * 6 + [99.0, 99.95, 101.0] + [100.0] * 33)
    recon.main(market=market(pd.concat([prior, bars]), vix_open), now=NOW)
    trade, = odte.load_log()["trades"]
    assert (trade["entry_time"], trade["tp1_time"], trade["exit_time"]) == ("10:05", "10:10", "10:15")
    assert trade["iv"] == CURRENT_IV
    if vix_open is None:
        assert not any(key.startswith("cal_") for key in trade)
    else:
        premium = expected_premium("c", trade["strike"], "10:05", 99)
        tp1 = expected_premium("c", trade["strike"], "10:10", 99.95)
        last = expected_premium("c", trade["strike"], "10:15", 101)
        assert tp1 != last
        assert_outcome(trade, premium, (tp1 + last) / 2)


@pytest.mark.parametrize("outcome", ["gap-skip", "momentum-veto", "l3-no-go", "pending"])
def test_replay_stamps_new_final_decisions_only(outcome):
    # Isolate a single track's decision; the others do not trade.
    close = 101.0 if outcome == "momentum-veto" else 100.0
    bars = session(DAY, [close] * 42)
    if outcome in ("gap-skip", "momentum-veto"):
        bars.iloc[0, bars.columns.get_loc("Open")] = 101.0
    data = market(bars, 20.2)  # gap up + rising VIX vetoes momentum
    data["vix_pct"] = {DAY: 1.0} if outcome == "l3-no-go" else {}
    recon.main(market=data, now=NOW)
    log = odte.load_log()
    day = str(DAY)
    if outcome == "gap-skip":
        assert log["gap_tracks"]["15m|now"]["skips"][0]["d"] == day
    elif outcome == "momentum-veto":
        assert log["mom_track"]["done"][day] == "veto"
    elif outcome == "l3-no-go":
        assert log["l3_recon"][day]["final"] and "NO-GO" in log["l3_recon"][day]["res"]
    else:
        assert not log["l3_recon"][day].get("final")
        assert day not in log.get("model_history", {})
        return
    assert log["model_history"][day] == {"model_version": odte.MODEL_VERSION,
                                         "iv_cal_version": odte.IV_CAL_VERSION}
    # A legacy ledger with this decision already finalized must keep its original provenance.
    del log["model_history"]
    odte.save_log(log)
    recon.main(market=data, now=NOW)
    assert odte.load_log() == log
