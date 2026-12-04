"""Compare full-day replays offline: python tests/compare_full_days.py (needs local Git history)."""
import json
import subprocess
import sys
from datetime import date, time
from pathlib import Path
from types import ModuleType

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import recon

BASELINE = "af28c70155641d598685ee74dc164c896aa525d5"


def baseline_file(path):
    return subprocess.check_output(["git", "show", f"{BASELINE}:{path}"], cwd=ROOT)


def session(day, closes):
    index = pd.date_range(f"{day} 09:30", periods=78, freq="5min")
    close = pd.Series(closes, index=index)
    open_px = close.shift(fill_value=closes[0])
    ends = pd.concat([open_px, close], axis=1)
    return pd.DataFrame({"Open": open_px, "High": ends.max(axis=1) + 0.01,
                         "Low": ends.min(axis=1) - 0.01, "Close": close, "Volume": 100})


def replay(module, trade):
    day = date.fromisoformat(trade["date"])
    target, entry, sign = trade["target"], trade["entry"], trade["sgn"]
    opening = target * (1 + trade["gap"] / 100)
    # Recreate the recorded gap and entry, then fill it and hold to the regular 14:00 cut.
    bars = session(day, [opening, entry, entry] + [target] * 75)
    gap = module.recon_gap(bars, target, sign, time(9, 45))
    # A gap that holds its opening price has zero cover and qualifies for momentum.
    mom = module.recon_mom(session(day, [opening] * 78), sign, time(9, 45))
    assert gap["filled"] and gap["exit_at"] == mom["exit_at"] == "14:00"
    side = "put" if sign > 0 else "call"
    iv = 0.30
    day_arg = {"d": day} if module is recon else {}
    leg = module._option_leg(side, entry, gap["at"], gap["exit_px"], gap["exit_at"], iv, **day_arg)
    assert leg is not None

    # A dip at 10:00 followed by a rally exercises L3 entry, TP1, and runner pricing.
    previous = (pd.Timestamp(day) - pd.offsets.BDay()).date()
    l3_bars = pd.concat([session(previous, [target] * 78),
                         session(day, [target] * 6 + [target * 0.99, target * 1.01] + [target] * 70)])
    l3 = module.recon_l3(l3_bars, day, iv)
    assert l3 and l3["tp1_time"]
    log = {"trades": [dict(l3, date=trade["date"], version="itm")]}
    converted = module.to_rt_basis(log, l3_bars, lambda d: iv)
    assert converted == 1
    return {"gap": gap, "momentum": mom, "option_leg": leg, "l3": l3, "rt_basis": log}


def main():
    before = ModuleType("recon_baseline")
    exec(compile(baseline_file("recon.py"), f"{BASELINE}:recon.py", "exec"), before.__dict__)
    # Pin the read-only ledger snapshot too, so later appends do not change this sample.
    trades = json.loads(baseline_file("odte_log.json"))["gap_tracks"]["15m|now"]["trades"]
    days = set()
    for trade in trades:
        day = date.fromisoformat(trade["date"])
        if recon.A.session_close(day) != time(16):
            continue
        expected = replay(before, trade)
        actual = replay(recon, trade)
        for name in expected:
            assert actual[name] == expected[name], f"{day} {name}: {actual[name]} != {expected[name]}"
        days.add(day)
    assert len(days) >= 5
    print(f"{len(days)} full days identical ({min(days)} to {max(days)}) against {BASELINE[:8]}")


if __name__ == "__main__":
    main()
