from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

import odte


DAY = date(2026, 11, 11)
SHADOW_FIELDS = {
    "cal_iv", "cal_premium", "cal_exit_premium", "cal_pnl_pct",
    "cal_per_contract", "cal_version",
}


def timed(hour, minute):
    return datetime(2026, 11, 11, hour, minute, tzinfo=odte.NY)


def bars(rows):
    columns = ["Open", "High", "Low", "Close"]
    prior = pd.DataFrame([(1000, 1020, 980, 1000)] * 16, columns=columns,
                         index=pd.date_range("2026-11-10 14:40", periods=16, freq="5min", tz=odte.NY))
    today = pd.DataFrame(rows, columns=columns,
                         index=pd.date_range(timed(9, 30), periods=len(rows), freq="5min"))
    return pd.concat([prior, today]).assign(Volume=100)


@pytest.fixture
def market(monkeypatch):
    # step() reads only these synthetic bars and the temporary ledger from conftest.
    clock = Mock(wraps=odte.dt)
    monkeypatch.setattr(odte, "dt", clock)
    frames = {}
    def snapshot(ticker):
        return frames[ticker].loc[frames[ticker].index < clock.datetime.now.return_value]
    monkeypatch.setattr(odte, "intraday", lambda: snapshot("QQQ"))
    monkeypatch.setattr(odte, "intraday_t", snapshot)
    monkeypatch.setattr(odte, "intraday_1m", lambda: snapshot("QQQ"))
    monkeypatch.setattr(odte, "base_iv_today", lambda *_: 0.31)
    monkeypatch.setattr(odte, "official_prev_close", lambda *_: 1000.0)
    monkeypatch.setattr(odte, "vix_gate", lambda: dict(state="LIVE", pct=70, ratio=1, asof=str(DAY)))
    monkeypatch.setattr(odte, "premarket_pos", lambda: dict(ok=True, pos=0.7))
    monkeypatch.setattr(odte, "macro_match", lambda: None)
    monkeypatch.setattr(odte, "notify", lambda *_: None)
    monkeypatch.setattr(odte, "COMB_ON", True)

    def option(spot, expiry, side="call", cap=None, sym=None):
        return dict(strike=round(spot), premium=3, iv=0.31, symbol="TEST")
    monkeypatch.setattr(odte, "itm_call", option)
    monkeypatch.setattr(odte, "itm_opt", option)
    monkeypatch.setattr(odte, "opt_premium", lambda *_: 3)
    # L3 looks up its delayed exit quote separately.
    option_table = pd.DataFrame({"strike": [999], "bid": [2.9], "ask": [3.1]})
    ticker = Mock()
    ticker.option_chain.return_value = SimpleNamespace(calls=option_table, puts=option_table)
    daily = pd.DataFrame({"Open": [20.2, 20.0], "Close": [20.2, 20.4]},
                         index=pd.to_datetime(["2026-11-10", str(DAY)]))
    minute = pd.DataFrame({"Open": [20.0]}, index=[timed(9, 30)])
    ticker.history.side_effect = lambda period, interval=None: minute if interval == "1m" else daily
    monkeypatch.setattr(odte.yf, "Ticker", lambda *_: ticker)

    odte.save_log(dict(days={}, vixchg=dict(d=str(DAY), v=-1.0, lvl=20.0)))
    def poll(at):
        clock.datetime.now.return_value = at
        log, _ = odte.step()
        return log
    return frames, poll


def assert_prices(trade, symbol, entered, spot_in, exited, spot_out, partial=None):
    """Reprice the recorded contract independently using the model's public pricing function."""
    assert SHADOW_FIELDS <= trade.keys()
    iv = {"QQQ": 0.454, "SPY": 0.30}[symbol]
    side = trade.get("opt_side") or trade["side"]
    price = lambda when, spot: odte.rt_premium(side, trade["strike"], when, spot, iv)
    entry, final = price(entered, spot_in), price(exited, spot_out)
    if partial:
        final = (price(*partial) + final) / 2
    pct = round(max((final / entry - 1) * 100 - 2.2, -100), 1)
    net = round(entry * (1 + pct / 100), 2)
    assert trade["cal_version"] == odte.IV_CAL_VERSION
    assert trade["cal_iv"] == pytest.approx(iv)
    assert (trade["cal_premium"], trade["cal_exit_premium"], trade["cal_pnl_pct"],
            trade["cal_per_contract"]) == (entry, net, pct, round((net - entry) * 100, 2))


def test_stale_cached_vix_is_excluded_from_new_entry():
    log = {"vixchg": {"d": "2026-11-10", "lvl": 20},
           "model_history": {"2026-11-10": {"vix_open": 20}}}
    pos = {"date": str(DAY), "side": "call", "strike": 999}
    odte._record_shadow_entry(log, pos, timed(10, 5), 999)
    assert SHADOW_FIELDS.isdisjoint(pos)


@pytest.mark.parametrize(("first_minute", "daily_open", "expected"),
                         [(30, 19.0, 21.0), (35, 19.0, 19.0), (35, None, None)])
def test_shadow_requires_opening_minute_or_dated_daily_open(monkeypatch, first_minute, daily_open, expected):
    clock = Mock(wraps=odte.dt)
    clock.datetime.now.return_value = timed(10, 0)
    monkeypatch.setattr(odte, "dt", clock)
    monkeypatch.setattr(odte, "VIX_OPEN_LAST", None)
    daily = pd.DataFrame({"Open": [20.0], "Close": [20.0]}, index=pd.to_datetime(["2026-11-10"]))
    if daily_open is not None:
        daily.loc[pd.Timestamp(DAY)] = [daily_open, float("nan")]
    minute = pd.DataFrame({"Open": [25.0, 21.0]}, index=[timed(3, 0), timed(9, first_minute)])
    ticker = Mock()
    ticker.history.side_effect = [daily, minute]
    monkeypatch.setattr(odte.yf, "Ticker", lambda _: ticker)
    history = {}
    assert odte.vix_open_chg(history) == 5.0  # existing signal still uses its first regular-hours bar
    assert odte.VIX_OPEN_LAST == 21.0
    assert history.get("vix_open") == expected


@pytest.mark.parametrize("momentum", [False, True], ids=["gap-and-QQQ-v2", "momentum-and-SPY-v2"])
@pytest.mark.parametrize("catch_up", [False, True], ids=["live", "missed-poll"])
def test_live_tracks_and_comb(market, momentum, catch_up):
    frames, poll = market
    decision = 1008 if momentum else 1006  # 20% vs 40% gap coverage
    frames["QQQ"] = bars([(1010, 1011, 1009, 1010), (1010, 1011, 1009, 1010),
                          (1010, 1011, decision - 1, decision), (decision, 1011, 999, 1002)])
    frames["SPY"] = bars([(990, 991, 989, 990), (990, 991, 989, 990),
                          (990, 995, 989, 994), (994, 1001, 993, 997)])
    opened, closed = timed(9, 45), timed(9, 50)
    poll(opened)
    log = poll(closed + timedelta(minutes=5) if catch_up else closed)
    assert log["model_history"][str(DAY)] == dict(
        model_version=odte.MODEL_VERSION, iv_cal_version=odte.IV_CAL_VERSION, vix_open=20)
    if momentum:
        track = log["mom_track"]
        symbol, v2_entry, v2_exit = "SPY", 994, 1000  # call limit fills at target
    else:
        track = log["gap_tracks"]["15m|now"]
        symbol, v2_entry, v2_exit = "QQQ", decision, 1002
        for name in ("15m|vwap", "15m|take", "15m|1m"):
            trade, = log["gap_tracks"][name]["trades"]
            assert_prices(trade, "QQQ", opened, decision, closed, 1002)
    original, = track["trades"]
    combined, = log["comb"]["trades"]
    for trade in (original, combined):
        assert bool(trade.get("catchup")) == catch_up
        assert_prices(trade, "QQQ", opened, decision, closed, 1002)
    v2, = log["gap_v2"]["trades"]
    assert v2["tk"] == symbol
    assert bool(v2.get("catchup")) == catch_up
    assert_prices(v2, symbol, opened, v2_entry, closed, v2_exit)


@pytest.mark.parametrize("catch_up", [False, True], ids=["live", "missed-polls"])
def test_l3_partial_and_runner(market, catch_up):
    frames, poll = market
    closes = [1000] * 6 + [999, 1000, 1001]
    frames["QQQ"] = frames["SPY"] = bars([(p, p, p, p) for p in closes])
    entered, partial, exited = timed(10, 5), timed(10, 10), timed(10, 15)
    log = poll(entered)
    assert log["open"]["cal_premium"] > 0
    if catch_up:
        # Both missed five-minute polls can be replayed by 10:20.
        log = poll(exited + timedelta(minutes=5))
    else:
        logged_tp1 = poll(partial)["open"]
        assert logged_tp1["tp1_time"] == "10:10"
        log = poll(exited)
    trade, = log["trades"]
    assert (trade["exit_time"], trade["tp1_time"]) == ("10:15", "10:10")
    assert bool(trade.get("catchup")) == catch_up
    assert_prices(trade, "QQQ", entered, 999, exited, 1001, (partial, 1000))
