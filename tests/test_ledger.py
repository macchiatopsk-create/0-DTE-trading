from pathlib import Path

import pytest

import odte
import recon
from research import apply_real, realprice


def test_rebuild_books_uses_trade_time_and_each_books_available_cash():
    day = "2026-11-11"
    later = dict(date=day, at="10:00", premium=2, per_contract=-10, pnl_pct=-5, res="CUT")
    early = dict(date=day, entry_time="09:45", premium=2, per_contract=200,
                 pnl_pct=100, reason="TAKE", recon=True)
    missing_price = dict(date=day, per_contract=20)
    trades = [later, missing_price, early]
    books = recon.rebuild_books(trades, [0.1, 0.5], 1000)
    assert early["contracts"] == {"10": 0, "50": 2}
    assert later["contracts"] == {"10": 0, "50": 3}
    assert "contracts" not in missing_price
    assert books == {
        "10": {"cap": 1000, "trades": [
            dict(d=day, nc=0, usd=0, pct=0, res="SKIP_FUND", recon=True),
            dict(d=day, nc=0, usd=0, pct=0, res="SKIP_FUND"),
        ]},
        "50": {"cap": 1370, "trades": [
            dict(d=day, nc=2, usd=400, pct=100, res="TAKE", recon=True),
            dict(d=day, nc=3, usd=-30, pct=-5, res="CUT"),
        ]},
    }
    assert recon.rebuild_books(trades, [0.1, 0.5], 1000) == books


def test_l3_book_uses_rounded_pct_and_omits_unfunded_rows():
    trade = dict(date="2026-11-11", premium=3.11, pnl_pct=-12.3, per_contract=99)
    books = recon.rebuild_books([trade], [0.1, 0.5], 2000, per_key=None, skip_fund=False)
    assert trade["contracts"] == {"10": 0, "50": 3}
    assert books["10"] == {"cap": 2000, "trades": []}
    assert books["50"]["cap"] == 1885.25
    assert books["50"]["trades"][0]["usd"] == -114.75


@pytest.mark.parametrize("contents", [None, "{", "[]"])
def test_log_fallback_for_missing_invalid_or_old_shape(contents):
    if contents is not None:
        Path(odte.LOG).write_text(contents, encoding="utf-8")
    assert odte.load_log() == {"open": None, "trades": [], "days": {}}


def test_log_utf8_round_trip():
    log = {"open": None, "trades": [{"res": "소급", "pnl_usd": -12.34}], "days": {}}
    odte.save_log(log)
    assert odte.load_log() == log


@pytest.mark.parametrize(("day", "effective", "pct", "dollars", "gap"), [
    ("2026-11-11", 7.13, 9.9, 62.96, -17.2),
    ("2026-11-18", 6.10, -17.1, -122.61, -7.2),
    ("2026-11-30", 6.77, 7.3, 45.11, -14.3),
])
def test_historical_l3_repricing(day, effective, pct, dollars, gap, historical_ledgers):
    log, prices = historical_ledgers
    trade, = [t for t in log["trades"] if t["date"] == day]
    price, = [t for t in prices["trades"] if t["d"] == day and t["track"] == "3층"]
    entry, last, first = trade["premium"], trade["exit_premium"], trade["tp1_real"]
    # Recompute derived fields from the fills. One independent book starts at $3,000.
    for key in ("eff_exit", "pnl_pct", "pnl_usd"):
        del trade[key]
    local_log = {"trades": [trade]}
    result = apply_real.patch(local_log, day, "l3", entry, last, tp1=first)
    assert (result["eff_exit"], result["pnl_pct"], result["pnl_usd"]) == (effective, pct, dollars)
    assert local_log["l3_books"]["30"]["cap"] == pytest.approx(3000 + dollars)

    # Replace the selected entry in a temporary, two-row real-price ledger.
    other = next(t for t in prices["trades"] if t["d"] != day)
    realprice.save({"trades": [other, dict(price, real_pnl=999)], "iv": []})
    realprice.add_trade(day, price["track"], price["tk"], price["side"], price["K"],
                        entry, effective, price["model_pnl"])
    restored = realprice.load()["trades"]
    assert len(restored) == 2 and other in restored
    rebuilt, = [t for t in restored if t["d"] == day]
    assert (rebuilt["real_pnl"], rebuilt["gap"]) == (pct, gap)
    assert rebuilt == price
