"""Offline regression against the pre-calibration source and its stored trade inputs."""
import json
import subprocess
from datetime import date, datetime
from types import ModuleType

import pandas as pd
import pytest

import odte
import recon
from compare_full_days import ROOT, session


BASE = "78bd242a58e5c0203d77a659b328e5a77914103f"
SHADOW = {"cal_iv", "cal_premium", "cal_exit_premium", "cal_pnl_pct", "cal_per_contract", "cal_version"}


def archived(path):
    return subprocess.check_output(["git", "show", f"{BASE}:{path}"], cwd=ROOT)


def old_module(name, tmp_path):
    module = ModuleType("baseline_" + name)
    module.__file__ = str(tmp_path / f"{name}.py")
    exec(compile(archived(f"{name}.py"), module.__file__, "exec"), module.__dict__)
    return module


def trades(log):
    yield from log["trades"]
    for track in [*log["gap_tracks"].values(), log["mom_track"], log["comb"]]:
        yield from track["trades"]


def market_from_trade(trade):
    day = date.fromisoformat(trade["date"])
    prior = (pd.Timestamp(day) - pd.offsets.BDay()).date()
    gap = trade["gap"] / 100
    entry = trade["entry"]
    # The momentum record stores cover and entry in place of a numeric prior-close target.
    previous = (entry / (1 + gap * (1 - trade["cover"])) if trade["tf"] == "mom"
                else trade["target"])
    opening = previous * (1 + gap)
    closes = [opening, entry, entry] + [previous] * 3 + [previous * 0.98, previous * 1.01] + [previous] * 70
    bars = pd.concat([session(prior, [previous] * 78), session(day, closes)])
    vix = trade.get("vlvl") or 20.0  # synthetic market input for rows without a captured VIX open
    return {"px": bars, "closes": {prior: previous, day: previous},
            "vopen": {day: vix}, "vclose": {prior: vix / (1 - trade["sgn"] * 0.01), day: vix},
            "ivm": {day: trade.get("iv_m") or trade.get("iv") or 0.30},
            "vix_pct": {day: 80}, "pm_pos": {day: 0.8}}


def test_stored_day_ledger_before_and_after(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "1")
    if not (ROOT / ".git").exists():
        pytest.skip("비교 기준 커밋이 있는 Git 작업 사본에서 실행")
    shallow = subprocess.check_output(["git", "rev-parse", "--is-shallow-repository"], cwd=ROOT)
    if shallow.strip() == b"true" and subprocess.run(
        ["git", "cat-file", "-e", BASE], cwd=ROOT, capture_output=True
    ).returncode:
        pytest.skip("얕은 복제에 비교 기준 커밋이 없음")

    before = old_module("recon", tmp_path)
    before.A = old_module("odte", tmp_path)
    snapshot = json.loads(archived("odte_log.json"))
    gaps = snapshot["gap_tracks"]["15m|now"]["trades"]
    momentum = snapshot["mom_track"]["trades"]
    sampled = [t for t in gaps if date.fromisoformat(t["date"]) >= before.OUTAGE_START] + momentum[-3:]
    dates = {t["date"] for t in sampled}
    markets = [market_from_trade(t) for t in sampled]
    # One old, closed row and fresh books in the temp ledger. Never load the real app ledger.
    seed = {"open": None, "days": {}, "trades": [snapshot["trades"][0]]}
    results = []
    for module, filename in [(before, "before.json"), (recon, "after.json")]:
        ledger = tmp_path / filename
        monkeypatch.setattr(module.A, "LOG", ledger)
        monkeypatch.setattr(module.A, "COMB_ON", True)
        ledger.write_text(json.dumps(seed), encoding="utf-8")
        for market in markets:
            module.main(market=market, now=datetime(2026, 12, 4, 17))
        results.append(json.loads(ledger.read_bytes()))

    expected, actual = results
    assert set(actual.pop("model_history")) == dates
    rows = [t for t in trades(actual) if t["date"] in dates]
    assert {t["date"] for t in rows} == dates
    for row in rows:
        assert SHADOW <= row.keys()
        for key in SHADOW | {"cal_tp1_prem"}:
            row.pop(key, None)
    # Serialization catches key order and numeric types as well as values, including every book.
    assert json.dumps(actual, ensure_ascii=False) == json.dumps(expected, ensure_ascii=False)
    print(f"{len(dates)} stored dates, {len(rows)} replayed trade records and all books identical against {BASE[:8]}")
