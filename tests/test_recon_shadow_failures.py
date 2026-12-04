import json

import pandas as pd
import pytest

import odte
import recon
from test_shadow_recon import DAY, NOW, PRIOR, VIX, market, session


def replay_input(track):
    if track == "l3":
        prior = session(PRIOR, [100.0] * 78)
        bars = session(DAY, [100.0] * 6 + [99.0, 99.95, 101.0] + [100.0] * 33)
        return market(pd.concat([prior, bars]), VIX)
    spot = 100.5 if track == "gap" else 101.0
    bars = session(DAY, [spot] * 42)
    bars.iloc[0, bars.columns.get_loc("Open")] = 101.0
    bars["High"], bars["Low"] = 101.0, spot - 0.05
    return market(bars, VIX)


@pytest.mark.parametrize(("track", "hook"), [
    ("gap", "shadow_entry"),
    ("gap", "shadow_exit"),
    ("gap", "_record_shadow_leg"),
    ("gap", "record_model_versions"),
    ("momentum", "_record_shadow_leg"),
    ("momentum", "record_model_versions"),
    ("l3", "shadow_entry"),
    ("l3", "shadow_tp1"),
    ("l3", "shadow_exit"),
    ("l3", "record_model_versions"),
])
def test_replay_shadow_failure_preserves_trades_and_books(track, hook, tmp_path, monkeypatch, capsys):
    data = replay_input(track)
    owner = recon if hook == "_record_shadow_leg" else odte
    monkeypatch.setattr(odte, "COMB_ON", True)

    # The control skips only this shadow hook; all other calculations and ledger writes run.
    monkeypatch.setattr(owner, hook, lambda *args: {})
    control = tmp_path / "control.json"
    monkeypatch.setattr(odte, "LOG", control)
    recon.main(market=data, now=NOW)
    expected = json.loads(control.read_bytes())
    if track == "l3":
        trade, = expected["trades"]
        assert trade["tp1_time"] == "10:10"
        assert any(book["trades"] for book in expected["l3_books"].values())
    else:
        source = expected["gap_tracks"]["15m|now"] if track == "gap" else expected["mom_track"]
        for ledger in (source, expected["comb"]):
            assert len(ledger["trades"]) == 1
            assert any(book["trades"] for book in ledger["books"].values())

    message = f"injected replay failure in {hook}"

    def fail(*args):
        raise RuntimeError(message)

    monkeypatch.setattr(owner, hook, fail)
    failed = tmp_path / "failed.json"
    monkeypatch.setattr(odte, "LOG", failed)
    recon.main(market=data, now=NOW)
    assert message in capsys.readouterr().out
    assert failed.read_bytes() == control.read_bytes()
