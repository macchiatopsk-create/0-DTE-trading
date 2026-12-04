from datetime import time

import pytest

import odte
import recon
from research import realprice


@pytest.mark.parametrize(("flag", "expected"), [
    ("c", 0.214655798872), ("p", 0.211587923558),
])
def test_atm_price_and_recovered_iv(flag, expected):
    hours = 6.25
    years = hours / (24 * 365)
    assert odte._bsm(flag, 100, 100, years, 0.2) == pytest.approx(expected)
    assert recon.bsm(flag, 100, 100, years, 0.2) == pytest.approx(expected)
    assert realprice.bsm(flag, 100, 100, hours, 0.2) == pytest.approx(expected)
    assert realprice.implied(flag, 100, 100, hours, expected) == pytest.approx(0.2)


@pytest.mark.parametrize(("flag", "spot", "years", "iv", "intrinsic"), [
    ("c", 103, 0, 0.2, 3), ("p", 103, 0, 0.2, 0),
    ("p", 97, 0.001, 0, 3), ("c", 97, 0.001, 0, 0),
])
def test_expiry_or_zero_iv(flag, spot, years, iv, intrinsic):
    assert odte._bsm(flag, spot, 100, years, iv) == intrinsic
    assert recon.bsm(flag, spot, 100, years, iv) == intrinsic


@pytest.mark.parametrize(("spot", "tp1", "expected"), [
    (103, None, (2.96, 47.8, 96.0)),
    (103, 5, (3.96, 97.8, 196.0)),  # L3: half at 5, runner at 3.
    (102, None, (1.96, -2.2, -4.0)),
    (90, None, (0.0, -100.0, -200.0)),
])
def test_model_settlement_with_round_trip_spread(spot, tp1, expected):
    pos = {"basis": "rt", "strike": 100, "premium": 2, "premium_q": 4}
    # Zero IV gives an exact intrinsic exit, including a worthless contract.
    result = odte.settle_prices(pos, 3, time(10), spot, 0, side="call", tp1=tp1)
    assert result == (*expected, {"exit_premium_q": 3, "pnl_q": -25.0})


def test_live_put_premium_and_cash_rounding():
    pos = {"basis": "rt", "strike": 100, "opt_side": "put", "premium": 0.50}
    assert odte.rt_premium("put", 100, time(9, 45), 100, 0.2) == 0.21
    assert odte.settle_prices(pos, None, time(9, 45), 100, 0.2) == (
        0.20, -60.2, -30.0, {"exit_premium_q": None},
    )


@pytest.mark.parametrize(("basis", "quote", "expected"), [
    ("legacy", 3, (3, 50.0, 100.0)),
    ("rt", 3, (3, 50.0, 100.0)),
    ("rt", None, (2, 0.0, 0.0)),
])
def test_quote_and_missing_model_fallback(basis, quote, expected):
    pos = {"basis": basis, "premium": 2, "strike": 100}
    assert odte.settle_prices(pos, quote, time(10), None, 0.2) == (
        *expected, {"exit_premium_q": quote},
    )


@pytest.mark.parametrize(("side", "exit_spot", "expected"), [
    ("put", 99, (101.0, 1.00, 1.97, 97.0, 97.0)),
    ("call", 101, (99.0, 1.01, 1.98, 96.0, 97.0)),
])
def test_reconstructed_option_leg(side, exit_spot, expected):
    assert recon._option_leg(side, 100, "09:45", exit_spot, "10:30", 0.2) == expected


def test_spot_below_strike_prices_calls_and_puts_differently():
    assert odte.rt_premium("call", 100, time(9, 45), 99, 0.2) == 0.01
    assert odte.rt_premium("put", 100, time(9, 45), 99, 0.2) == 1.00


def test_position_keeps_entry_iv_and_old_position_uses_fallback():
    assert odte._piv({"iv_m": 0.25}, 0.45) == 0.25
    assert odte._piv({}, 0.45) == 0.45


@pytest.mark.parametrize(("ticker", "iv"), [("QQQ", 0.416772), ("SPY", 0.2754)])
def test_calibration_uses_vix_open_in_index_points(ticker, iv):
    assert odte.calibrated_iv(ticker, 18.36) == pytest.approx(iv)


@pytest.mark.parametrize("missing", [None, 0, -1, float("nan"), float("inf"), "", False])
def test_no_shadow_prices_without_a_valid_vix_open(missing):
    assert odte.shadow_entry("QQQ", missing, "put", 100, time(9, 45), 100) == {}
    legacy = {"premium": 1.25, "iv_m": 0.45, "tp1_prem": 1.5, "strike": 100}
    assert odte.shadow_tp1(legacy, time(10), 100) == {}
    assert odte.shadow_exit(legacy, time(11), 101) == {}


def test_shadow_half_exit_keeps_zero_value_and_requires_observed_partial():
    pos = {"strike": 100, "cal_iv": 0.45, "cal_premium": 2.0, "tp1_prem": 1.0}
    when = time(15, 59)
    assert odte.shadow_exit(pos, when, 102) == {}
    partial = odte.shadow_tp1(pos, when, 1)
    assert partial == {"cal_tp1_prem": 0.0}
    assert odte.shadow_exit({**pos, **partial}, when, 102) == {
        "cal_exit_premium": 0.96, "cal_pnl_pct": -52.2, "cal_per_contract": -104.0,
    }
