import pandas as pd
import pytest

import backtest_0dte as bt


@pytest.mark.parametrize(("high", "low", "reason", "raw_exit", "fill", "net"), [
    (2.70, 1.70, "STOP_SAME_BAR", 1.818, 1.7998, -46.64),
    (2.70, 1.99, "TARGET", 2.525, 2.4997, 93.35),
    (2.10, 1.99, "TIME", 2.05, 2.0295, -0.70),
])
def test_simulation_charges_both_sides_and_prefers_stop(high, low, reason, raw_exit, fill, net):
    cfg = bt.Config(
        underlyings=["QQQ"], starting_capital=1000, lookback_calendar_days=1,
        opening_range_minutes=15, entry_cutoff="12:00", time_exit="14:00",
        take_profit_pct=0.25, stop_loss_pct=0.10, option_slippage_pct=0.01,
        commission_per_contract_each_side=0.65, max_position_pct=1, max_contracts=2,
        first_otm_offset=1, max_otm_offset=1, min_option_price=0.01,
        min_entry_bar_volume=1, api_min_interval_seconds=0, cache_dir="", output_dir="",
    )
    clock = pd.Timestamp("2026-11-11 10:00", tz="America/New_York")
    ts = int(clock.timestamp() * 1000)
    trigger = bt.Trigger("2026-11-11", "QQQ", "CALL", "10:00", ts, 100, 99, 98, 98.5, 1.0)
    bars = pd.DataFrame([dict(timestamp=ts, dt_et=clock, open=2, close=2.05, high=high, low=low)])
    trade = bt.simulate_trade(cfg, trigger, 1000, "TEST", 101, 1, bars, bars.iloc[0], 2)
    assert trade.exit_reason == reason
    assert trade.option_entry_fill == 2.02
    assert trade.option_exit_raw == raw_exit
    assert trade.option_exit_fill == fill
    assert (trade.invested, trade.fees, trade.net_pnl) == (405.30, 2.60, net)
    assert trade.capital_after == pytest.approx(1000 + net)
    assert bt.summarize([trade], 1000)["net_pnl"] == net


def test_drawdown_dollars_and_percent_can_have_different_peaks():
    assert bt.max_drawdown([100, 50, 300, 200, 350]) == (-100, -50)
