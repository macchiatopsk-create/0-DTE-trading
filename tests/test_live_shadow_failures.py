"""Shadow hook failures must leave the persisted live ledger unchanged at every poll."""
import json
from datetime import timedelta
from unittest.mock import Mock

import pytest

import odte
from test_iv_shadow_live import SHADOW_FIELDS, bars, market, timed


class ShadowHookFailure(Exception):
    pass


def live_fields(value):
    if isinstance(value, list):
        return [live_fields(item) for item in value]
    if isinstance(value, dict):
        return {key: live_fields(item) for key, item in value.items()
                if key not in SHADOW_FIELDS and key not in {"cal_tp1_prem", "model_history"}}
    return value


def session_polls(frames, track, catch_up):
    if track == "l3":
        closes = [1000] * 6 + [999, 1000, 1001]
        frames["QQQ"] = frames["SPY"] = bars([(p, p, p, p) for p in closes])
        return ([timed(10, 5), timed(10, 20)] if catch_up
                else [timed(10, 5), timed(10, 10), timed(10, 15)])

    decision = 1008 if track == "momentum" else 1006
    frames["QQQ"] = bars([(1010, 1011, 1009, 1010), (1010, 1011, 1009, 1010),
                          (1010, 1011, decision - 1, decision), (decision, 1011, 999, 1002)])
    frames["SPY"] = bars([(990, 991, 989, 990), (990, 991, 989, 990),
                          (990, 995, 989, 994), (994, 1001, 993, 997)])
    return [timed(9, 45), timed(9, 50) + timedelta(minutes=5 if catch_up else 0)]


@pytest.mark.parametrize("track", ["gap", "momentum", "l3"])
@pytest.mark.parametrize("catch_up", [False, True], ids=["live", "missed-polls"])
def test_live_ledger_survives_shadow_failures(market, monkeypatch, capsys, track, catch_up):
    frames, poll = market
    times = session_polls(frames, track, catch_up)
    seed = odte.LOG.read_bytes()

    def run_session():
        odte.LOG.write_bytes(seed)
        monkeypatch.setattr(odte, "VIX_OPEN_LAST", None)
        snapshots = []
        for when in times:
            poll(when)
            snapshots.append(live_fields(json.loads(odte.LOG.read_bytes())))
        return snapshots

    expected = run_session()
    settled = expected[-1]
    if track == "l3":
        assert settled["trades"][0]["tp1_time"] == "10:10"
        assert any(book["trades"] for book in settled["l3_books"].values())
    else:
        tracks = ([settled["mom_track"]] if track == "momentum" else
                  [settled["gap_tracks"]["15m|" + mode] for mode in ("now", "vwap", "take", "1m")])
        for ledger in [*tracks, settled["gap_v2"], settled["comb"]]:
            trade, = ledger["trades"]
            assert bool(trade.get("catchup")) == catch_up
            assert any(book["trades"] for book in ledger["books"].values())

    # Inject one failure at a time so a failed outer hook cannot mask a nested one.
    hooks = ["_record_shadow_entry", "shadow_exit"]
    if track == "l3":
        hooks.extend(["shadow_entry", "shadow_tp1"])
    if track == "gap" and not catch_up:
        # The seed already has today's live signal, so this VIX call is shadow-only.
        hooks.extend(["record_model_versions", "vix_open_chg"])
    for name in hooks:
        capsys.readouterr()
        failure = Mock(side_effect=ShadowHookFailure(name))
        with monkeypatch.context() as patch:
            patch.setattr(odte, name, failure)
            actual = run_session()
        assert failure.called, name
        assert json.dumps(actual) == json.dumps(expected), name
        assert "ShadowHookFailure" in capsys.readouterr().out, name
