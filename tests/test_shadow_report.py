import json

import pytest

import ui
from research import realprice


@pytest.mark.parametrize("render", [lambda t: ui.trade_list([t], "test"), lambda t: ui._done_card(t, None)])
def test_shadow_line_keeps_current_pnl_and_shows_zero(render):
    trade = {"strike": 500, "pnl_pct": 12}
    original = render(trade)
    assert "보정 추정 손익(시험)" not in original
    line = '<small class="mut">보정 추정 손익(시험) +0.0%</small>'
    html = render(dict(trade, cal_pnl_pct=0))
    assert line in html
    assert html.replace(line, "") == original


def test_summary_compares_only_matching_fills_and_shows_each_version(tmp_path, capsys):
    date = "2026-12-07"
    trade = dict(date=date, tk="SPY", opt_side="put", strike=600, pnl_pct=8.4, cal_version="test-a", cal_pnl_pct=0)
    fill = dict(d=date, track="v2", tk="SPY", side="put", K=600, real_pnl=2.5, model_pnl=9)
    # This trade was updated in place by apply_real and has no separate realprice entry.
    patched = dict(trade, tk="QQQ", pnl_pct=-1.1, model_pnl_pct=4, price_src="실가(로빈후드)",
                   cal_version="test-b", cal_pnl_pct=-2)
    log = {"gap_v2": {"trades": [trade]}, "trades": [patched], "comb": {"trades": [trade, patched]},
           "gap_tracks": {"15m|now": {"trades": [trade]}},
           "mom_track": {"trades": [dict(trade, strike=601)]},
           "model_history": {date: {"model_version": "base"}}}
    realprice.save({"iv": [], "trades": [fill, dict(fill, track="통합", real_pnl=2.1), dict(fill, track="모멘텀"),
                                         dict(fill, track="이전갭필 15m|now", side="call")]})
    (tmp_path / "odte_log.json").write_text(json.dumps(log), encoding="utf-8")
    realprice.summary()
    comparison = capsys.readouterr().out.split("세 가지 손익을 모두 확인한 거래 ")[1]
    assert comparison.startswith("3건")
    assert "v2 SPY · 실가 +2.5% · 현재 모델 +8.4% · 보정 추정 손익(시험) +0.0% (모델 base · 보정 test-a)" in comparison
    assert "3층 QQQ · 실가 -1.1% · 현재 모델 +4.0% · 보정 추정 손익(시험) -2.0% (모델 base · 보정 test-b)" in comparison
    assert "통합 SPY · 실가 +2.1% · 현재 모델 +8.4%" in comparison
    assert "통합 QQQ" not in comparison
    assert "모멘텀" not in comparison
    assert "15m|now" not in comparison
