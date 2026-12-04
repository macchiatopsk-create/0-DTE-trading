# -*- coding: utf-8 -*-
"""Read-only analysis of paper-trade model vs real Robinhood 0DTE option prices.

Reads repository data and the Git history of realprice.json for point-in-time
evaluation. Writes summary.json and charts/*.png in this script's own folder.

Usage:
    python research/analysis/2026-12-04-realfill/analyze.py
"""
from __future__ import annotations

import datetime as dt
import json
import math
import random
import statistics
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt


SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
CHARTS_DIR = SCRIPT_DIR / "charts"
SUMMARY_PATH = SCRIPT_DIR / "summary.json"

# Import read-only BSM pricing and SPREAD constant from research/realprice.py
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO_ROOT / "research"))
import realprice as rp_mod  # noqa: E402

BSM_SPREAD = rp_mod.SPREAD  # 2.2 (%)
BSM_TOLERANCE_PP = 0.2
CURRENT_VIX_MULT = {"QQQ": 1.15, "SPY": 1.00}
EARLY_CLOSE_DATES = {"2026-11-27": 13.0, "2026-12-24": 13.0}
BOOTSTRAP_ITERS = 10000
BOOTSTRAP_SEED = 20261204


def configure_korean_font() -> str:
    """Pick the first installed Korean-capable font so charts render cleanly."""
    available = {f.name for f in fm.fontManager.ttflist}
    for candidate in ("Malgun Gothic", "Noto Sans KR", "AppleGothic", "NanumGothic", "DejaVu Sans"):
        if candidate in available:
            plt.rcParams["font.family"] = candidate
            plt.rcParams["axes.unicode_minus"] = False
            return candidate
    plt.rcParams["axes.unicode_minus"] = False
    return "DejaVu Sans"


def quantile(sorted_vals: list[float], p: float) -> float:
    """Linear-interpolated quantile on an already-sorted non-empty list."""
    n = len(sorted_vals)
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * p
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def bootstrap_ci(values: list[float], stat_fn, iters: int = BOOTSTRAP_ITERS,
                 seed: int = BOOTSTRAP_SEED) -> tuple[float, float]:
    """Deterministic percentile 95% bootstrap confidence interval."""
    n = len(values)
    if n == 0:
        return (math.nan, math.nan)
    if n == 1:
        v = float(stat_fn(values))
        return (v, v)
    rng = random.Random(seed)
    boots = []
    for _ in range(iters):
        sample = [values[rng.randrange(n)] for _ in range(n)]
        boots.append(float(stat_fn(sample)))
    boots.sort()
    return (quantile(boots, 0.025), quantile(boots, 0.975))


def cluster_bootstrap_ci(day_groups: list[list[float]], stat_fn, iters: int = BOOTSTRAP_ITERS,
                         seed: int = BOOTSTRAP_SEED) -> tuple[float, float]:
    """Day-level cluster bootstrap 95% CI when multiple rows share a calendar date."""
    k = len(day_groups)
    if k == 0:
        return (math.nan, math.nan)
    if k == 1:
        v = float(stat_fn(day_groups[0]))
        return (v, v)
    rng = random.Random(seed)
    boots = []
    for _ in range(iters):
        sample: list[float] = []
        for _ in range(k):
            sample.extend(day_groups[rng.randrange(k)])
        boots.append(float(stat_fn(sample)))
    boots.sort()
    return (quantile(boots, 0.025), quantile(boots, 0.975))


def pearson_r(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def _ranks(vals: list[float]) -> list[float]:
    indexed = sorted(enumerate(vals), key=lambda kv: kv[1])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def spearman_rho(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2:
        return None
    return pearson_r(_ranks(xs), _ranks(ys))


def ols_fit(xs: list[float], ys: list[float]) -> dict:
    """Simple OLS y = intercept + slope * x."""
    if len(xs) < 2:
        return {"slope": None, "intercept": None, "r2": None}
    mx, my = statistics.mean(xs), statistics.mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return {"slope": None, "intercept": None, "r2": None}
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    intercept = my - slope * mx
    r = pearson_r(xs, ys)
    return {
        "slope": round(slope, 6),
        "intercept": round(intercept, 6),
        "r2": round(r * r, 4) if r is not None else None,
    }


def hours_to_close(hhmm: str, date_str: str) -> float:
    hh, mm = map(int, hhmm.split(":"))
    close_h = EARLY_CLOSE_DATES.get(date_str, 16.0)
    return max(close_h - (hh + mm / 60.0), 0.02)


def invert_spot_from_bsm(cp: str, K: float, h: float, iv: float, target_px: float) -> float:
    """Recover underlying spot price S that matches a recorded BSM option price (for TP1)."""
    lo, hi = K * 0.5, K * 1.5
    for _ in range(100):
        mid = (lo + hi) / 2.0
        val = rp_mod.bsm(cp, mid, K, h, iv)
        if (val > target_px) if cp == "c" else (val < target_px):
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2.0


def track_family(track: str) -> str:
    if track == "3층":
        return "3층"
    if track == "모멘텀":
        return "모멘텀"
    if track.startswith("이전갭필"):
        return "이전갭필"
    return track


def load_repo_inputs() -> tuple[dict, dict, dict]:
    rp = json.loads((REPO_ROOT / "realprice.json").read_text(encoding="utf-8"))
    log = json.loads((REPO_ROOT / "odte_log.json").read_text(encoding="utf-8"))
    cfg = json.loads((REPO_ROOT / "config.json").read_text(encoding="utf-8"))
    return rp, log, cfg


def iv_rows_at_market_open(trade_dates: set[str]) -> dict[str, list[dict]]:
    """Read the ledger available at 09:30 New York time on each trade date."""
    history = subprocess.check_output(
        ["git", "log", "--format=%ct %H", "--", "realprice.json"], cwd=REPO_ROOT, text=True
    )
    revisions = []
    for line in history.splitlines():
        stamp, sha = line.split()
        revisions.append((int(stamp), sha))
    revisions.sort(reverse=True)
    # Missing history must not look like a day with no observations.
    if not any(sha.startswith("ce1417df") for _, sha in revisions):
        raise ValueError("워크포워드 계산에는 첫 원장 커밋 ce1417df부터의 Git 이력이 필요합니다.")

    eastern = ZoneInfo("America/New_York")
    rows_by_date = {}
    for day in sorted(trade_dates):
        market_open = dt.datetime.combine(dt.date.fromisoformat(day), dt.time(9, 30), eastern)
        cutoff = market_open.timestamp()
        sha = next((sha for stamp, sha in revisions if stamp <= cutoff), None)
        if sha is None:
            rows_by_date[day] = []
            continue
        ledger = subprocess.check_output(["git", "show", f"{sha}:realprice.json"], cwd=REPO_ROOT)
        rows_by_date[day] = [row for row in json.loads(ledger)["iv"] if row["d"] < day]
    return rows_by_date


def build_odte_trade_index(log: dict) -> dict[tuple[str, str], dict]:
    """Map (date, track_name_as_in_realprice) -> full trade record from odte_log.json."""
    idx: dict[tuple[str, str], dict] = {}
    for t in log.get("trades", []):
        idx[(t["date"], "3층")] = {**t, "_source_bucket": "trades"}
    mom = log.get("mom_track") or {}
    for t in mom.get("trades", []):
        idx[(t["date"], "모멘텀")] = {**t, "_source_bucket": "mom_track.trades"}
    for t in mom.get("excluded", []):
        idx[(t["date"], "모멘텀")] = {**t, "_source_bucket": "mom_track.excluded"}
    for k, v in (log.get("gap_tracks") or {}).items():
        for t in v.get("trades", []):
            idx[(t["date"], f"이전갭필 {k}")] = {**t, "_source_bucket": f"gap_tracks.{k}"}
    for t in (log.get("gap_v2") or {}).get("trades", []):
        idx[(t["date"], "v2")] = {**t, "_source_bucket": "gap_v2.trades"}
    return idx


def verify_code_assumptions(rp: dict, log: dict) -> dict:
    """Confirm model IV logic in odte.py and realprice.json programmatically."""
    odte_text = (REPO_ROOT / "odte.py").read_text(encoding="utf-8")
    has_qqq_115 = "* 1.15 / 100" in odte_text
    has_spy_100 = 'round(vc["lvl"] / 100, 4)' in odte_text
    has_vxn_primary = 'yf.Ticker("^VXN")' in odte_text
    has_rt_spread_22 = "RT_SPREAD = 2.2" in odte_text

    # Verify QQQ model_iv / SPY model_iv == 1.15 in realprice.json
    by_date_tk: dict[tuple[str, str], float] = {}
    for row in rp["iv"]:
        by_date_tk[(row["d"], row["tk"])] = row["model_iv"]
    common_dates = sorted({d for d, tk in by_date_tk if (d, "QQQ") in by_date_tk and (d, "SPY") in by_date_tk})
    mult_ratios = [by_date_tk[(d, "QQQ")] / by_date_tk[(d, "SPY")] for d in common_dates]
    vix_diffs = [abs((by_date_tk[(d, "QQQ")] / 1.15 - by_date_tk[(d, "SPY")]) * 100) for d in common_dates]

    # Cross-check derived VIX open vs odte_log.json vlvl on matching momentum dates
    vlvl_checks = []
    mom = log.get("mom_track") or {}
    for t in mom.get("trades", []) + mom.get("excluded", []):
        d = t.get("date")
        vlvl = t.get("vlvl")
        if vlvl is not None and (d, "QQQ") in by_date_tk:
            derived_vix = by_date_tk[(d, "QQQ")] / 1.15 * 100.0
            vlvl_checks.append({
                "date": d,
                "odte_log_vlvl": round(float(vlvl), 4),
                "realprice_derived_vix": round(derived_vix, 4),
                "diff": round(derived_vix - float(vlvl), 4),
                "note": t.get("vix_note") or "",
            })

    return {
        "odte_py_confirmed": {
            "qqq_vix_fallback_1_15_found": has_qqq_115,
            "spy_vix_1_00_found": has_spy_100,
            "qqq_vxn_primary_before_vix_fallback": has_vxn_primary,
            "rt_spread_2_2_found": has_rt_spread_22,
            "realprice_py_spread": BSM_SPREAD,
        },
        "realprice_json_model_iv_ratio_qqq_over_spy": {
            "common_dates": len(common_dates),
            "min": round(min(mult_ratios), 5),
            "max": round(max(mult_ratios), 5),
            "max_derived_vix_diff_pts": round(max(vix_diffs), 5),
        },
        "vix_open_crosscheck_vs_odte_log_vlvl": vlvl_checks,
        "important_code_nuance": (
            "realprice.json의 model_iv는 모든 날짜에서 정확히 VIX시가×1.15(QQQ) / ×1.00(SPY)이다. "
            "반면 odte.py의 base_iv_today()는 QQQ에 대해 ^VXN 시가를 먼저 시도하고 실패할 때만 "
            "VIX시가×1.15를 쓴다. 진입 IV는 18건이 원장의 VIX 기준값과 같고 7건은 당시 VXN과 같다. "
            "11월 2일은 진입 IV 칸이 비어 원장의 VIX 기준값(0.2191)으로 채웠다."
        ),
    }


def analyze_iv(rp: dict) -> tuple[dict, list[dict]]:
    """Section (a): IV ratio analysis per ticker and atm vs itm, time trend, VIX relation."""
    rows = []
    all_dates = sorted({r["d"] for r in rp["iv"]})
    date_to_idx = {d: i for i, d in enumerate(all_dates)}
    d0 = dt.date.fromisoformat(all_dates[0])

    for r in rp["iv"]:
        tk = r["tk"]
        kind = r.get("kind", "atm")
        base_mult = CURRENT_VIX_MULT[tk]
        vix_open = (r["model_iv"] / base_mult) * 100.0
        implied_vix_mult = r["real_iv"] / (vix_open / 100.0)
        cal_days = (dt.date.fromisoformat(r["d"]) - d0).days
        rows.append({
            **r,
            "kind": kind,
            "vix_open": round(vix_open, 4),
            "implied_vix_mult": round(implied_vix_mult, 4),
            "t_idx": date_to_idx[r["d"]],
            "cal_days": cal_days,
        })

    def summarize_group(sub: list[dict], tk: str, is_pooled_all: bool, seed_offset: int) -> dict:
        rs = [x["ratio"] for x in sub]
        sorted_rs = sorted(rs)
        base_mult = CURRENT_VIX_MULT[tk]
        med = statistics.median(rs)
        mean = statistics.mean(rs)
        sd = statistics.stdev(rs) if len(rs) > 1 else 0.0

        if is_pooled_all:
            by_d = defaultdict(list)
            for x in sub:
                by_d[x["d"]].append(x["ratio"])
            day_groups = [by_d[d] for d in sorted(by_d)]
            ci_med = cluster_bootstrap_ci(day_groups, statistics.median, seed=BOOTSTRAP_SEED + seed_offset)
            ci_mean = cluster_bootstrap_ci(day_groups, statistics.mean, seed=BOOTSTRAP_SEED + 100 + seed_offset)
            ci_method = "day_cluster_bootstrap_percentile_10000"
        else:
            ci_med = bootstrap_ci(rs, statistics.median, seed=BOOTSTRAP_SEED + seed_offset)
            ci_mean = bootstrap_ci(rs, statistics.mean, seed=BOOTSTRAP_SEED + 100 + seed_offset)
            ci_method = "iid_bootstrap_percentile_10000"

        # Time trend
        sub_sorted = sorted(sub, key=lambda x: (x["d"], x["kind"]))
        t_idxs = [float(x["t_idx"]) for x in sub_sorted]
        cal_xs = [float(x["cal_days"]) for x in sub_sorted]
        ys = [float(x["ratio"]) for x in sub_sorted]
        ols_t = ols_fit(t_idxs, ys)
        ols_cal = ols_fit(cal_xs, ys)
        unique_ds = sorted({x["d"] for x in sub_sorted})
        mid_cut = unique_ds[len(unique_ds) // 2]
        early_rs = [x["ratio"] for x in sub_sorted if x["d"] < mid_cut]
        late_rs = [x["ratio"] for x in sub_sorted if x["d"] >= mid_cut]

        # Relation to VIX open level
        vix_xs = [float(x["vix_open"]) for x in sub_sorted]
        real_ivs = [float(x["real_iv"]) for x in sub_sorted]
        ols_vix = ols_fit(vix_xs, ys)
        vix_med = statistics.median(vix_xs)
        low_vix = [x["ratio"] for x in sub_sorted if x["vix_open"] < vix_med]
        high_vix = [x["ratio"] for x in sub_sorted if x["vix_open"] >= vix_med]

        return {
            "n": len(rs),
            "n_days": len(unique_ds),
            "date_range": [unique_ds[0], unique_ds[-1]],
            "mean": round(mean, 4),
            "median": round(med, 4),
            "stdev": round(sd, 4),
            "min": round(min(rs), 4),
            "p25": round(quantile(sorted_rs, 0.25), 4),
            "p75": round(quantile(sorted_rs, 0.75), 4),
            "max": round(max(rs), 4),
            "bootstrap_95ci_median": [round(ci_med[0], 4), round(ci_med[1], 4)],
            "bootstrap_95ci_mean": [round(ci_mean[0], 4), round(ci_mean[1], 4)],
            "ci_method": ci_method,
            "current_vix_multiplier": base_mult,
            "fitted_vix_multiplier_median": round(med * base_mult, 4),
            "fitted_vix_multiplier_95ci": [round(ci_med[0] * base_mult, 4), round(ci_med[1] * base_mult, 4)],
            "trend_by_date": {
                "slope_per_trading_day": ols_t["slope"],
                "slope_per_10_trading_days": round(ols_t["slope"] * 10, 4) if ols_t["slope"] is not None else None,
                "slope_per_calendar_day": ols_cal["slope"],
                "pearson_r": round(pearson_r(t_idxs, ys), 4) if pearson_r(t_idxs, ys) is not None else None,
                "spearman_rho": round(spearman_rho(t_idxs, ys), 4) if spearman_rho(t_idxs, ys) is not None else None,
                "r2": ols_t["r2"],
                "split_date": mid_cut,
                "early_half_n": len(early_rs),
                "early_half_median": round(statistics.median(early_rs), 4),
                "late_half_n": len(late_rs),
                "late_half_median": round(statistics.median(late_rs), 4),
            },
            "relation_to_vix": {
                "vix_open_min": round(min(vix_xs), 2),
                "vix_open_median": round(vix_med, 2),
                "vix_open_max": round(max(vix_xs), 2),
                "ratio_vs_vix_pearson_r": round(pearson_r(vix_xs, ys), 4),
                "ratio_vs_vix_spearman_rho": round(spearman_rho(vix_xs, ys), 4),
                "ratio_vs_vix_slope_per_1pt": ols_vix["slope"],
                "ratio_vs_vix_r2": ols_vix["r2"],
                "real_iv_vs_vix_pearson_r": round(pearson_r(vix_xs, real_ivs), 4),
                "low_vix_bucket": {
                    "rule": f"VIX < {vix_med:.2f}",
                    "n": len(low_vix),
                    "median_ratio": round(statistics.median(low_vix), 4) if low_vix else None,
                    "mean_ratio": round(statistics.mean(low_vix), 4) if low_vix else None,
                },
                "high_vix_bucket": {
                    "rule": f"VIX >= {vix_med:.2f}",
                    "n": len(high_vix),
                    "median_ratio": round(statistics.median(high_vix), 4) if high_vix else None,
                    "mean_ratio": round(statistics.mean(high_vix), 4) if high_vix else None,
                },
            },
        }

    by_group: dict[str, dict] = {}
    seed_i = 0
    for tk in ("QQQ", "SPY"):
        by_group[tk] = {}
        for kind in ("atm", "itm", "all"):
            sub = [x for x in rows if x["tk"] == tk and (kind == "all" or x["kind"] == kind)]
            by_group[tk][kind] = summarize_group(sub, tk, is_pooled_all=(kind == "all"), seed_offset=seed_i)
            seed_i += 1

    # Paired ATM vs ITM on identical dates
    paired: dict[str, dict] = {}
    for idx_tk, tk in enumerate(("QQQ", "SPY")):
        by_d: dict[str, dict[str, float]] = defaultdict(dict)
        for x in rows:
            if x["tk"] == tk:
                by_d[x["d"]][x["kind"]] = x["ratio"]
        pairs = [(d, v["atm"], v["itm"]) for d, v in sorted(by_d.items()) if "atm" in v and "itm" in v]
        diffs = [itm - atm for _, atm, itm in pairs]
        rels = [itm / atm for _, atm, itm in pairs]
        ci_diff = bootstrap_ci(diffs, statistics.median, seed=BOOTSTRAP_SEED + 500 + idx_tk)
        paired[tk] = {
            "n_paired_days": len(pairs),
            "date_range": [pairs[0][0], pairs[-1][0]],
            "itm_lower_than_atm_count": sum(1 for d_ in diffs if d_ < 0),
            "mean_diff_itm_minus_atm": round(statistics.mean(diffs), 4),
            "median_diff_itm_minus_atm": round(statistics.median(diffs), 4),
            "bootstrap_95ci_median_diff": [round(ci_diff[0], 4), round(ci_diff[1], 4)],
            "median_ratio_itm_over_atm": round(statistics.median(rels), 4),
            "paired_atm_median": round(statistics.median([p[1] for p in pairs]), 4),
            "paired_itm_median": round(statistics.median([p[2] for p in pairs]), 4),
        }

    # Missing slots check
    missing_slots = []
    for d in all_dates:
        present = {(x["tk"], x["kind"]) for x in rows if x["d"] == d}
        for tk in ("QQQ", "SPY"):
            for kind in ("atm", "itm"):
                if (tk, kind) not in present:
                    missing_slots.append({"date": d, "ticker": tk, "kind": kind})

    return {
        "total_rows": len(rows),
        "unique_dates": len(all_dates),
        "date_range": [all_dates[0], all_dates[-1]],
        "by_ticker": by_group,
        "paired_atm_vs_itm_same_day": paired,
        "missing_slots_note": (
            "2026-10-27~11-02 (5거래일)는 ATM만 기록됐고 ITM은 2026-11-03부터 기록 시작. "
            "이후 2026-11-20 QQQ ATM, 2026-12-01 SPY ATM 2개 슬롯이 비어 있음."
        ),
        "missing_slots_count": len(missing_slots),
    }, rows


def summarize_trade_slice(rows: list[dict]) -> dict:
    n = len(rows)
    if n == 0:
        return {"n": 0}
    reals = [r["real_pnl"] for r in rows]
    models = [r["model_pnl"] for r in rows]
    gaps = [r["gap"] for r in rows]
    abs_gaps = [abs(g) for g in gaps]
    flips = [r for r in rows if (r["real_pnl"] > 0) != (r["model_pnl"] > 0)]

    comp_real = 1.0
    comp_model = 1.0
    for r in rows:
        comp_real *= max(1.0 + r["real_pnl"] / 100.0, 0.0)
        comp_model *= max(1.0 + r["model_pnl"] / 100.0, 0.0)

    usd_real = [r["real_per_contract_usd"] for r in rows if r.get("real_per_contract_usd") is not None]
    usd_model = [r["model_per_contract_usd"] for r in rows if r.get("model_per_contract_usd") is not None]

    return {
        "n": n,
        "unique_dates": len({r["d"] for r in rows}),
        "mean_real_pnl": round(statistics.mean(reals), 2),
        "median_real_pnl": round(statistics.median(reals), 2),
        "mean_model_pnl": round(statistics.mean(models), 2),
        "median_model_pnl": round(statistics.median(models), 2),
        "mean_gap": round(statistics.mean(gaps), 2),
        "median_gap": round(statistics.median(gaps), 2),
        "stdev_gap": round(statistics.stdev(gaps), 2) if n > 1 else 0.0,
        "mae": round(statistics.mean(abs_gaps), 2),
        "rmse": round(math.sqrt(statistics.mean(g * g for g in gaps)), 2),
        "min_gap": round(min(gaps), 2),
        "max_gap": round(max(gaps), 2),
        "sign_flip_count": len(flips),
        "sign_flip_share": round(len(flips) / n, 4),
        "real_win_count": sum(1 for x in reals if x > 0),
        "model_win_count": sum(1 for x in models if x > 0),
        "cum_real_pnl_sum": round(sum(reals), 1),
        "cum_model_pnl_sum": round(sum(models), 1),
        "cum_gap_sum": round(sum(gaps), 1),
        "compounded_real_pct": round((comp_real - 1.0) * 100.0, 1),
        "compounded_model_pct": round((comp_model - 1.0) * 100.0, 1),
        "real_per_contract_usd_sum": round(sum(usd_real), 2) if len(usd_real) == n else None,
        "model_per_contract_usd_sum": round(sum(usd_model), 2) if len(usd_model) == n else None,
    }


def enrich_trades(rp: dict, odte_idx: dict[tuple[str, str], dict], iv_rows: list[dict]) -> list[dict]:
    """Attach odte_log execution metadata and realprice daily IV to each of the 26 trades."""
    iv_lookup: dict[tuple[str, str, str], dict] = {(x["d"], x["tk"], x["kind"]): x for x in iv_rows}
    enriched = []
    for tr in rp["trades"]:
        d, track, tk = tr["d"], tr["track"], tr["tk"]
        log_t = odte_idx[(d, track)]
        iv_itm = iv_lookup.get((d, tk, "itm"))
        iv_atm = iv_lookup.get((d, tk, "atm"))
        iv_ref = iv_itm or iv_atm

        S0 = float(log_t.get("spot_rt") or log_t.get("entry") or log_t.get("entry_px"))
        S1 = float(log_t.get("exit") or log_t.get("exit_px"))
        K = float(log_t["strike"])
        cp = "c" if (log_t.get("opt_side") or log_t.get("side")) == "call" else "p"
        t0 = log_t.get("at") or log_t.get("entry_time")
        t1 = log_t.get("exit_at") or log_t.get("exit_time")
        h0 = hours_to_close(t0, d)
        h1 = hours_to_close(t1, d)

        iv_m_raw = log_t.get("iv_m")
        rp_model_iv = iv_ref["model_iv"] if iv_ref else None
        iv_used_in_app = float(iv_m_raw) if iv_m_raw is not None else float(rp_model_iv)
        used_vxn = (iv_m_raw is not None and rp_model_iv is not None and abs(float(iv_m_raw) - rp_model_iv) > 0.002)

        # Recover TP1 spot if partial profit take occurred (3층)
        tp1_prem = log_t.get("tp1_prem")
        tp1_time = log_t.get("tp1_time")
        tp1_h = None
        tp1_spot = None
        if tp1_prem is not None and tp1_time is not None:
            tp1_h = hours_to_close(tp1_time, d)
            tp1_spot = invert_spot_from_bsm(cp, K, tp1_h, iv_used_in_app, float(tp1_prem))

        real_p0 = float(log_t["premium"])
        real_p1 = float(log_t.get("eff_exit") if track == "3층" else log_t.get("exit_premium"))
        model_p0 = float(log_t["model_premium"])
        model_p1 = float(log_t["model_exit_premium"])
        real_usd = float(log_t.get("pnl_usd") if track == "3층" else log_t.get("per_contract"))
        model_usd = float(log_t["model_per_contract"])

        enriched.append({
            **tr,
            "family": track_family(track),
            "source_bucket": log_t["_source_bucket"],
            "is_excluded_in_odte_log": log_t["_source_bucket"].endswith("excluded"),
            "cp": cp,
            "S0": round(S0, 4),
            "S1": round(S1, 4),
            "K_log": K,
            "t0": t0,
            "t1": t1,
            "h0": round(h0, 4),
            "h1": round(h1, 4),
            "has_tp1": tp1_prem is not None,
            "tp1_time": tp1_time,
            "tp1_h": round(tp1_h, 4) if tp1_h is not None else None,
            "tp1_spot": round(tp1_spot, 4) if tp1_spot is not None else None,
            "iv_m_in_app": iv_used_in_app,
            "iv_m_recorded": iv_m_raw,
            "used_vxn_in_app": used_vxn,
            "rp_model_iv": rp_model_iv,
            "rp_vix_open": iv_ref["vix_open"] if iv_ref else None,
            "rp_real_iv_itm": iv_itm["real_iv"] if iv_itm else None,
            "rp_real_iv_atm": iv_atm["real_iv"] if iv_atm else None,
            "iv_observation_matches_entry": bool(iv_ref and iv_ref["K"] == K and t0 == "09:45"),
            "real_p0": real_p0,
            "real_p1": real_p1,
            "model_p0": model_p0,
            "model_p1": model_p1,
            "real_per_contract_usd": real_usd,
            "model_per_contract_usd": model_usd,
        })
    return enriched


def reprice_trade(tr: dict, iv_new: float) -> dict:
    """Reprice one recorded trade with a candidate IV using realprice.py BSM & SPREAD."""
    p0 = round(rp_mod.bsm(tr["cp"], tr["S0"], tr["K_log"], tr["h0"], iv_new), 2)
    p1_raw = round(rp_mod.bsm(tr["cp"], tr["S1"], tr["K_log"], tr["h1"], iv_new), 2)
    if tr["has_tp1"]:
        p_tp1 = round(rp_mod.bsm(tr["cp"], tr["tp1_spot"], tr["K_log"], tr["tp1_h"], iv_new), 2)
        p1_eff = 0.5 * p_tp1 + 0.5 * p1_raw
    else:
        p1_eff = p1_raw
    pnl = round(max((p1_eff / p0 - 1.0) * 100.0 - BSM_SPREAD, -100.0), 1) if p0 > 0 else -100.0
    return {
        "iv_new": round(iv_new, 4),
        "p0": p0,
        "p1_eff": round(p1_eff, 2),
        "pnl": pnl,
        "gap": round(tr["real_pnl"] - pnl, 1),
        "p0_err": round(p0 - tr["real_p0"], 2),
    }


def evaluate_repriced(trades: list[dict], repriced_list: list[dict], orig_mae: float, orig_rmse: float) -> dict:
    gaps = [r["gap"] for r in repriced_list]
    abs_gaps = [abs(g) for g in gaps]
    mae = statistics.mean(abs_gaps)
    rmse = math.sqrt(statistics.mean(g * g for g in gaps))
    p0_errs = [r["p0_err"] for r in repriced_list]
    p0_abs_errs = [abs(e) for e in p0_errs]
    flips = sum(1 for tr, r in zip(trades, repriced_list) if (tr["real_pnl"] > 0) != (r["pnl"] > 0))
    cum_model = sum(r["pnl"] for r in repriced_list)
    cum_real = sum(tr["real_pnl"] for tr in trades)

    by_family = {}
    for fam in ("3층", "모멘텀", "이전갭필"):
        pairs = [(tr, r) for tr, r in zip(trades, repriced_list) if tr["family"] == fam]
        fgaps = [r["gap"] for _, r in pairs]
        by_family[fam] = {
            "n": len(pairs),
            "mean_gap": round(statistics.mean(fgaps), 2),
            "median_gap": round(statistics.median(fgaps), 2),
            "mae": round(statistics.mean(abs(g) for g in fgaps), 2),
            "cum_repriced_pnl_sum": round(sum(r["pnl"] for _, r in pairs), 1),
            "cum_real_pnl_sum": round(sum(tr["real_pnl"] for tr, _ in pairs), 1),
        }

    return {
        "n": len(trades),
        "mean_gap": round(statistics.mean(gaps), 2),
        "median_gap": round(statistics.median(gaps), 2),
        "mae": round(mae, 2),
        "rmse": round(rmse, 2),
        "mae_reduction_pct": round((1.0 - mae / orig_mae) * 100.0, 1) if orig_mae > 0 else None,
        "rmse_reduction_pct": round((1.0 - rmse / orig_rmse) * 100.0, 1) if orig_rmse > 0 else None,
        "sign_flip_count": flips,
        "cum_repriced_pnl_sum": round(cum_model, 1),
        "cum_real_pnl_sum": round(cum_real, 1),
        "cum_gap_sum": round(cum_real - cum_model, 1),
        "entry_premium_mean_err_usd": round(statistics.mean(p0_errs), 2),
        "entry_premium_mae_usd": round(statistics.mean(p0_abs_errs), 2),
        "by_family": by_family,
    }


def analyze_trades_and_sensitivity(trades: list[dict], iv_rows: list[dict], iv_summary: dict) -> tuple[dict, dict, dict]:
    """Sections (b) and (c): Trade P&L gap + BSM repricing sensitivity + OOS checks."""
    # Section (b)
    by_ticker = {
        "QQQ": summarize_trade_slice([t for t in trades if t["tk"] == "QQQ"]),
        "SPY": summarize_trade_slice([t for t in trades if t["tk"] == "SPY"]),
    }
    by_family = {
        fam: summarize_trade_slice([t for t in trades if t["family"] == fam])
        for fam in ("3층", "모멘텀", "이전갭필")
    }
    by_track = {}
    for track_name in sorted({t["track"] for t in trades}):
        by_track[track_name] = summarize_trade_slice([t for t in trades if t["track"] == track_name])

    wins = [t for t in trades if t["model_pnl"] > 0]
    losses = [t for t in trades if t["model_pnl"] <= 0]
    improved_losses = [t["gap"] for t in losses if t["gap"] > 0]
    # One contract covers 100 shares. Add back its recorded spread cost to get
    # the gross dollar move, then charge the same spread on the new denominator.
    real_move_on_model_entry = sum(
        (t["real_per_contract_usd"] + t["real_p0"] * BSM_SPREAD) / t["model_p0"] - BSM_SPREAD
        for t in trades
    )
    non_excluded = [t for t in trades if not t["is_excluded_in_odte_log"]]

    # Concentration check for 이전갭필
    gap_dates = sorted({t["d"] for t in trades if t["family"] == "이전갭필"})

    trade_analysis = {
        "overall": summarize_trade_slice(trades),
        "overall_excluding_2026_11_09_vix_bug_trade": summarize_trade_slice(non_excluded),
        "by_ticker": by_ticker,
        "by_track_family": by_family,
        "by_individual_track": by_track,
        "win_vs_loss_asymmetry": {
            "model_winning_trades": summarize_trade_slice(wins),
            "model_losing_trades": summarize_trade_slice(losses),
            "wins_overstated_by_25_to_40pp": sum(25 <= -t["gap"] <= 40 for t in wins),
            "losses_improved_count": len(improved_losses),
            "mean_gap_improved_losses_pp": round(statistics.mean(improved_losses), 2) if improved_losses else None,
        },
        "entry_price_effect": {
            "mean_real_entry_usd": round(statistics.mean(t["real_p0"] for t in trades), 2),
            "mean_model_entry_usd": round(statistics.mean(t["model_p0"] for t in trades), 2),
            "real_move_on_model_entry_pnl_sum": round(real_move_on_model_entry, 1),
            "remaining_gap_to_model_pp": round(sum(t["model_pnl"] for t in trades) - real_move_on_model_entry, 1),
        },
        "app_iv_source_breakdown": {
            "vix_x_1_15_trades": sum(1 for t in trades if not t["used_vxn_in_app"]),
            "recorded_iv_matches_vix": sum(t["iv_m_recorded"] is not None and not t["used_vxn_in_app"] for t in trades),
            "missing_entry_iv_filled_from_ledger": sum(t["iv_m_recorded"] is None for t in trades),
            "vxn_trades": sum(1 for t in trades if t["used_vxn_in_app"]),
            "vxn_trade_dates": sorted({t["d"] for t in trades if t["used_vxn_in_app"]}),
        },
        "clustering_warning": (
            f"이전갭필 14건은 실제로 단 {len(gap_dates)}거래일({', '.join(gap_dates)})에서 "
            "여러 변형 트랙이 동시에 진입한 결과이다. 전체 26건도 고유 거래일은 13일뿐이고 SPY 거래는 0건이다."
        ),
    }

    # Section (c) — First verify exact reproduction of recorded app model prices
    repro = []
    for tr in trades:
        r = reprice_trade(tr, tr["iv_m_in_app"])
        repro.append({
            "d": tr["d"],
            "track": tr["track"],
            "p0_diff": round(r["p0"] - tr["model_p0"], 3),
            "pnl_diff": round(r["pnl"] - tr["model_pnl"], 2),
        })
    outside_tolerance = [x for x in repro if abs(x["pnl_diff"]) > BSM_TOLERANCE_PP]

    orig_gaps = [t["gap"] for t in trades]
    orig_mae = statistics.mean(abs(g) for g in orig_gaps)
    orig_rmse = math.sqrt(statistics.mean(g * g for g in orig_gaps))
    orig_p0_errs = [t["model_p0"] - t["real_p0"] for t in trades]

    qqq_itm_ratio = iv_summary["by_ticker"]["QQQ"]["itm"]["median"]
    qqq_atm_ratio = iv_summary["by_ticker"]["QQQ"]["atm"]["median"]
    qqq_itm_mult = iv_summary["by_ticker"]["QQQ"]["itm"]["fitted_vix_multiplier_median"]
    qqq_atm_mult = iv_summary["by_ticker"]["QQQ"]["atm"]["fitted_vix_multiplier_median"]

    # In-sample scenarios
    rep_vix_115 = [reprice_trade(t, t["rp_vix_open"] * 1.15 / 100.0) for t in trades]
    rep_vix_260 = [reprice_trade(t, t["rp_vix_open"] * 2.60 / 100.0) for t in trades]
    rep_itm_fit = [reprice_trade(t, t["rp_vix_open"] * qqq_itm_mult / 100.0) for t in trades]
    rep_atm_fit = [reprice_trade(t, t["rp_vix_open"] * qqq_atm_mult / 100.0) for t in trades]
    rep_scale_iv_m = [reprice_trade(t, t["iv_m_in_app"] * qqq_itm_ratio) for t in trades]
    rep_oracle = [
        reprice_trade(t, t["rp_real_iv_itm"] or t["rp_real_iv_atm"])
        for t in trades
    ]

    # Out-of-sample 1: Leave-One-Day-Out (LODO) on IV (all 27 dates)
    lodo_iv_results = {}
    for tk in ("QQQ", "SPY"):
        lodo_iv_results[tk] = {}
        for kind in ("atm", "itm"):
            sub = [x for x in iv_rows if x["tk"] == tk and x["kind"] == kind]
            base_errs, lodo_errs, mults_used = [], [], []
            for x in sub:
                train_ratios = [y["ratio"] for y in sub if y["d"] != x["d"]]
                fit_r = statistics.median(train_ratios)
                mults_used.append(fit_r * CURRENT_VIX_MULT[tk])
                pred_iv = x["model_iv"] * fit_r
                base_errs.append(abs(x["real_iv"] - x["model_iv"]) / x["real_iv"] * 100.0)
                lodo_errs.append(abs(x["real_iv"] - pred_iv) / x["real_iv"] * 100.0)
            lodo_iv_results[tk][kind] = {
                "n_days": len(sub),
                "baseline_mape_pct": round(statistics.mean(base_errs), 2),
                "lodo_mape_pct": round(statistics.mean(lodo_errs), 2),
                "mape_reduction_pct": round((1.0 - statistics.mean(lodo_errs) / statistics.mean(base_errs)) * 100.0, 1),
                "lodo_vix_mult_range": [round(min(mults_used), 4), round(max(mults_used), 4)],
            }

    # Out-of-sample 2: Leave-One-Day-Out (LODO) on 26 trades (fit QQQ ITM median on dates != d)
    qqq_itm_rows = [x for x in iv_rows if x["tk"] == "QQQ" and x["kind"] == "itm"]
    qqq_atm_rows = [x for x in iv_rows if x["tk"] == "QQQ" and x["kind"] == "atm"]
    rep_lodo_trades = []
    lodo_trade_mults = []
    for t in trades:
        train_ratios = [x["ratio"] for x in qqq_itm_rows if x["d"] != t["d"]]
        fit_mult = statistics.median(train_ratios) * 1.15
        lodo_trade_mults.append(fit_mult)
        rep_lodo_trades.append(reprice_trade(t, t["rp_vix_open"] * fit_mult / 100.0))

    # Out-of-sample 3: Chronological split (train on earlier IV dates, test on later dates)
    all_iv_dates = sorted({x["d"] for x in iv_rows})
    split_idx = len(all_iv_dates) // 2  # 13 earlier dates vs 14 later dates, let's check trade count
    split_date = all_iv_dates[split_idx]  # 2026-11-16
    train_iv_qqq_itm = [x["ratio"] for x in qqq_itm_rows if x["d"] < split_date]
    train_iv_qqq_atm = [x["ratio"] for x in qqq_atm_rows if x["d"] < split_date]
    train_iv_spy_itm = [x["ratio"] for x in iv_rows if x["tk"] == "SPY" and x["kind"] == "itm" and x["d"] < split_date]
    train_iv_spy_atm = [x["ratio"] for x in iv_rows if x["tk"] == "SPY" and x["kind"] == "atm" and x["d"] < split_date]

    train_qqq_itm_mult = statistics.median(train_iv_qqq_itm) * 1.15
    train_qqq_atm_mult = statistics.median(train_iv_qqq_atm) * 1.15
    train_spy_itm_mult = statistics.median(train_iv_spy_itm) * 1.00
    train_spy_atm_mult = statistics.median(train_iv_spy_atm) * 1.00

    # Evaluate time-split on later IV rows
    test_qqq_itm_rows = [x for x in qqq_itm_rows if x["d"] >= split_date]
    test_spy_itm_rows = [x for x in iv_rows if x["tk"] == "SPY" and x["kind"] == "itm" and x["d"] >= split_date]
    ts_iv_qqq_base_mape = statistics.mean(abs(x["real_iv"] - x["model_iv"]) / x["real_iv"] * 100.0 for x in test_qqq_itm_rows)
    ts_iv_qqq_fit_mape = statistics.mean(abs(x["real_iv"] - (x["vix_open"] * train_qqq_itm_mult / 100.0)) / x["real_iv"] * 100.0 for x in test_qqq_itm_rows)
    ts_iv_spy_base_mape = statistics.mean(abs(x["real_iv"] - x["model_iv"]) / x["real_iv"] * 100.0 for x in test_spy_itm_rows)
    ts_iv_spy_fit_mape = statistics.mean(abs(x["real_iv"] - (x["vix_open"] * train_spy_itm_mult / 100.0)) / x["real_iv"] * 100.0 for x in test_spy_itm_rows)

    # Evaluate time-split on later trades (date >= split_date)
    test_trades = [t for t in trades if t["d"] >= split_date]
    test_orig_mae = statistics.mean(abs(t["gap"]) for t in test_trades)
    test_orig_rmse = math.sqrt(statistics.mean(t["gap"] ** 2 for t in test_trades))
    rep_ts_trades = [reprice_trade(t, t["rp_vix_open"] * train_qqq_itm_mult / 100.0) for t in test_trades]

    # Out-of-sample 4: train on prior observations in the ledger available that morning.
    past_iv_by_date = iv_rows_at_market_open({t["d"] for t in trades})
    wf_trades = []
    wf_repriced = []
    wf_mults = []
    wf_excluded = []
    for t in trades:
        past = [x for x in past_iv_by_date[t["d"]] if x["tk"] == t["tk"]]
        past_itm = [x["ratio"] for x in past if x.get("kind", "atm") == "itm"]
        past_atm = [x["ratio"] for x in past if x.get("kind", "atm") == "atm"]
        # Use past ITM if at least 3 days exist, else fall back to past ATM
        if len(past_itm) >= 3:
            train_ratios = past_itm
        elif len(past_atm) >= 3:
            train_ratios = past_atm
        else:
            wf_excluded.append({
                "date": t["d"], "track": t["track"],
                "available_prior_itm_days": len(past_itm), "available_prior_atm_days": len(past_atm),
            })
            continue
        fit_mult = statistics.median(train_ratios) * CURRENT_VIX_MULT[t["tk"]]
        wf_trades.append(t)
        wf_mults.append(fit_mult)
        wf_repriced.append(reprice_trade(t, t["rp_vix_open"] * fit_mult / 100.0))
    wf_orig_mae = statistics.mean(abs(t["gap"]) for t in wf_trades)
    wf_orig_rmse = math.sqrt(statistics.mean(t["gap"] ** 2 for t in wf_trades))

    sensitivity = {
        "bsm_reproduction_check": {
            "total_trades": len(trades),
            "tolerance_pp": BSM_TOLERANCE_PP,
            "within_tolerance_count": len(repro) - len(outside_tolerance),
            "max_p0_diff_usd": round(max(abs(x["p0_diff"]) for x in repro), 3),
            "max_pnl_diff_pp": round(max(abs(x["pnl_diff"]) for x in repro), 2),
            "non_exact_trades": outside_tolerance,
            "note": (
                "11월 2일에는 진입 IV 0.2191을 청산까지 고정하면 +25.3%, "
                "당시 청산 VXN 0.2772를 쓰면 기록과 같은 +27.1%였다."
            ),
        },
        "baseline_recorded_model": {
            "n": len(trades),
            "mean_gap": round(statistics.mean(orig_gaps), 2),
            "median_gap": round(statistics.median(orig_gaps), 2),
            "mae": round(orig_mae, 2),
            "rmse": round(orig_rmse, 2),
            "sign_flip_count": sum(1 for t in trades if (t["real_pnl"] > 0) != (t["model_pnl"] > 0)),
            "cum_model_pnl_sum": round(sum(t["model_pnl"] for t in trades), 1),
            "cum_real_pnl_sum": round(sum(t["real_pnl"] for t in trades), 1),
            "cum_gap_sum": round(sum(orig_gaps), 1),
            "entry_premium_mean_err_usd": round(statistics.mean(orig_p0_errs), 2),
            "entry_premium_mae_usd": round(statistics.mean(abs(e) for e in orig_p0_errs), 2),
        },
        "in_sample_scenarios": {
            "vix_x_1_15_uniform": {
                "description": "모든 26건에 VXN 대신 일괄 VIX×1.15 적용",
                "vix_multiplier": 1.15,
                **evaluate_repriced(trades, rep_vix_115, orig_mae, orig_rmse),
            },
            "vix_x_2_60_uniform": {
                "description": "같은 26건에서 고정 VIX × 2.60을 쓴 비교값",
                "vix_multiplier": 2.60,
                **evaluate_repriced(trades, rep_vix_260, orig_mae, orig_rmse),
            },
            "fitted_qqq_itm_median": {
                "description": "VIX × 2.270 (QQQ ITM 중앙 배율 1.974 × 1.15)",
                "vix_multiplier": qqq_itm_mult,
                **evaluate_repriced(trades, rep_itm_fit, orig_mae, orig_rmse),
            },
            "fitted_qqq_atm_median": {
                "description": "VIX × 2.272 (QQQ ATM 중앙 배율 1.976 × 1.15)",
                "vix_multiplier": qqq_atm_mult,
                **evaluate_repriced(trades, rep_atm_fit, orig_mae, orig_rmse),
            },
            "scale_app_iv_m_by_1_974": {
                "description": "앱이 실제로 쓴 iv_m(VXN 포함)에 그대로 ×1.974 적용 (VXN 중복 증폭 주의)",
                "ratio_applied_to_iv_m": qqq_itm_ratio,
                **evaluate_repriced(trades, rep_scale_iv_m, orig_mae, orig_rmse),
            },
            "oracle_same_day_0945_real_iv": {
                "description": "당일 09:45 관측 IV를 진입과 청산에 똑같이 적용했다. "
                               "양쪽에서 같은 2.2%p를 빼므로 손익 차이에서 상쇄된다. 장중 IV 하락의 몫은 따로 알 수 없다.",
                "matched_entry_strike_and_time": sum(t["iv_observation_matches_entry"] for t in trades),
                **evaluate_repriced(trades, rep_oracle, orig_mae, orig_rmse),
            },
        },
        "out_of_sample_checks": {
            "leave_one_day_out_iv": lodo_iv_results,
            "leave_one_day_out_trades": {
                "description": "해당 거래일을 제외한 나머지 IV 날짜들로 QQQ ITM 중앙 배율을 적합해 재평가",
                "fitted_mult_range": [round(min(lodo_trade_mults), 4), round(max(lodo_trade_mults), 4)],
                **evaluate_repriced(trades, rep_lodo_trades, orig_mae, orig_rmse),
            },
            "chronological_split": {
                "train_dates_before": split_date,
                "train_iv_days_qqq_itm": len(train_iv_qqq_itm),
                "train_iv_days_qqq_atm": len(train_iv_qqq_atm),
                "train_fitted_vix_mult": {
                    "QQQ_itm": round(train_qqq_itm_mult, 4),
                    "QQQ_atm": round(train_qqq_atm_mult, 4),
                    "SPY_itm": round(train_spy_itm_mult, 4),
                    "SPY_atm": round(train_spy_atm_mult, 4),
                },
                "test_iv_evaluation": {
                    "test_dates_from": split_date,
                    "QQQ_itm_n": len(test_qqq_itm_rows),
                    "QQQ_itm_baseline_mape_pct": round(ts_iv_qqq_base_mape, 2),
                    "QQQ_itm_oos_mape_pct": round(ts_iv_qqq_fit_mape, 2),
                    "SPY_itm_n": len(test_spy_itm_rows),
                    "SPY_itm_baseline_mape_pct": round(ts_iv_spy_base_mape, 2),
                    "SPY_itm_oos_mape_pct": round(ts_iv_spy_fit_mape, 2),
                },
                "test_trades_evaluation": {
                    "test_trade_count": len(test_trades),
                    "test_unique_dates": len({t["d"] for t in test_trades}),
                    "baseline_mean_gap": round(statistics.mean(t["gap"] for t in test_trades), 2),
                    "baseline_median_gap": round(statistics.median(t["gap"] for t in test_trades), 2),
                    "baseline_mae": round(test_orig_mae, 2),
                    "baseline_rmse": round(test_orig_rmse, 2),
                    "oos_repriced": evaluate_repriced(test_trades, rep_ts_trades, test_orig_mae, test_orig_rmse),
                },
            },
            "strict_walk_forward_trades": {
                "description": "거래일 뉴욕 시각 09:30까지 저장소에 있던 전날까지의 IV만 사용했다. "
                               "ITM이 3일 미만이면 ATM을 쓰고, ATM도 3일 미만이면 그 거래를 뺐다.",
                "excluded_trades": wf_excluded,
                "evaluated_trades": len(wf_trades),
                "evaluated_unique_dates": len({t["d"] for t in wf_trades}),
                "fitted_mult_range": [round(min(wf_mults), 4), round(max(wf_mults), 4)],
                "baseline_mae": round(wf_orig_mae, 2),
                "baseline_rmse": round(wf_orig_rmse, 2),
                **evaluate_repriced(wf_trades, wf_repriced, wf_orig_mae, wf_orig_rmse),
            },
            "sample_size_verdict": (
                "표본이 작다(IV 27거래일·5주 단일 레짐, 거래 26건·고유 13거래일, SPY 실거래 0건, "
                "시간 분할 테스트 구간 거래는 10건·고유 8일뿐). "
                "방향성(현재 모델 IV가 실가 대비 약 절반 수준으로 과소추정됨)은 압도적으로 일관되지만, "
                "소수점 둘째 자리 수준의 정밀한 최종 배율을 확정하거나 레짐 변화(저변동성 장세 등)까지 "
                "보장하기에는 표본이 부족하다."
            ),
        },
        "per_trade_details": [
            {
                "d": t["d"],
                "track": t["track"],
                "family": t["family"],
                "tk": t["tk"],
                "side": t["side"],
                "K": t["K"],
                "used_vxn_in_app": t["used_vxn_in_app"],
                "real_p0": t["real_p0"],
                "model_p0": t["model_p0"],
                "lodo_p0": r_lodo["p0"],
                "real_pnl": t["real_pnl"],
                "model_pnl": t["model_pnl"],
                "gap": t["gap"],
                "itm_fit_pnl": r_itm["pnl"],
                "itm_fit_gap": r_itm["gap"],
                "lodo_pnl": r_lodo["pnl"],
                "lodo_gap": r_lodo["gap"],
                "oracle_pnl": r_ora["pnl"],
                "oracle_gap": r_ora["gap"],
            }
            for t, r_itm, r_lodo, r_ora in zip(trades, rep_itm_fit, rep_lodo_trades, rep_oracle)
        ],
    }

    chart_data = {
        "rep_itm_fit": rep_itm_fit,
        "rep_lodo_trades": rep_lodo_trades,
        "rep_oracle": rep_oracle,
    }
    return trade_analysis, sensitivity, chart_data


def make_charts(iv_rows: list[dict], iv_summary: dict, trades: list[dict],
                sensitivity: dict, chart_data: dict) -> list[str]:
    """Section (d): Generate matplotlib PNG charts in charts/."""
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)
    saved = []

    # ── Chart 1: IV Ratio over time per ticker with current multiplier line ──
    fig, axes = plt.subplots(2, 1, figsize=(11.5, 8.0), sharex=True)
    for ax, tk, color_atm, color_itm in [
        (axes[0], "QQQ", "#1f77b4", "#e6550d"),
        (axes[1], "SPY", "#2ca02c", "#9467bd"),
    ]:
        atm = sorted([x for x in iv_rows if x["tk"] == tk and x["kind"] == "atm"], key=lambda x: x["d"])
        itm = sorted([x for x in iv_rows if x["tk"] == tk and x["kind"] == "itm"], key=lambda x: x["d"])
        d_atm = [dt.date.fromisoformat(x["d"]) for x in atm]
        r_atm = [x["ratio"] for x in atm]
        d_itm = [dt.date.fromisoformat(x["d"]) for x in itm]
        r_itm = [x["ratio"] for x in itm]

        g_itm = iv_summary["by_ticker"][tk]["itm"]
        g_atm = iv_summary["by_ticker"][tk]["atm"]
        base_m = CURRENT_VIX_MULT[tk]

        ax.plot(d_atm, r_atm, "-o", color=color_atm, linewidth=1.8, markersize=5.5,
                label=f"ATM (n={g_atm['n']}, 중앙 {g_atm['median']:.2f}배 → VIX×{g_atm['fitted_vix_multiplier_median']:.2f})")
        ax.plot(d_itm, r_itm, "--s", color=color_itm, linewidth=1.8, markersize=5.0,
                label=f"ITM (n={g_itm['n']}, 중앙 {g_itm['median']:.2f}배 → VIX×{g_itm['fitted_vix_multiplier_median']:.2f})")

        # Current model line (ratio = 1.0)
        ax.axhline(1.0, color="#d62728", linestyle=":", linewidth=2.0,
                   label=f"원장의 VIX 기준선 (배율 1.00 = VIX×{base_m:.2f})")

        # Fitted ITM median + 95% CI band
        ci_lo, ci_hi = g_itm["bootstrap_95ci_median"]
        ax.axhline(g_itm["median"], color="#333333", linestyle="-.", linewidth=1.3,
                   label=f"ITM 중앙값 {g_itm['median']:.2f}배 (95% CI {ci_lo:.2f}~{ci_hi:.2f})")
        ax.axhspan(ci_lo, ci_hi, color="#999999", alpha=0.18)

        ax.set_title(f"{tk} — 날짜별 실제 IV ÷ 원장 모델 IV (VIX 시가 × {base_m:.2f})",
                     fontsize=12, fontweight="bold", pad=8)
        ax.set_ylabel("실제 IV ÷ 모델 IV (배)", fontsize=10.5)
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.legend(loc="upper left", fontsize=8.8, framealpha=0.92)
        ax.set_ylim(0.7, max(max(r_atm), max(r_itm)) + 0.35)

    axes[1].set_xlabel("거래일 (2026년)", fontsize=10.5)
    axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%m/%d"))
    axes[1].xaxis.set_major_locator(mdates.DayLocator(interval=3))
    plt.setp(axes[1].xaxis.get_majorticklabels(), rotation=30, ha="right")
    fig.suptitle("로빈후드 0DTE 실제 IV와 원장의 VIX 기준값 (2026-10-27 ~ 2026-12-03)",
                 fontsize=13.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    p1 = CHARTS_DIR / "iv_ratio_over_time.png"
    fig.savefig(p1, dpi=150)
    plt.close(fig)
    saved.append(p1.name)

    # ── Chart 2: IV Ratio vs Derived VIX Open Level ──
    fig, axes = plt.subplots(1, 2, figsize=(11.5, 4.8), sharey=False)
    for ax, tk in zip(axes, ("QQQ", "SPY")):
        atm = [x for x in iv_rows if x["tk"] == tk and x["kind"] == "atm"]
        itm = [x for x in iv_rows if x["tk"] == tk and x["kind"] == "itm"]
        ax.scatter([x["vix_open"] for x in atm], [x["ratio"] for x in atm],
                   color="#1f77b4", alpha=0.82, s=48, label=f"ATM (n={len(atm)})")
        ax.scatter([x["vix_open"] for x in itm], [x["ratio"] for x in itm],
                   color="#e6550d", marker="s", alpha=0.82, s=44, label=f"ITM (n={len(itm)})")

        all_sub = atm + itm
        vx = [x["vix_open"] for x in all_sub]
        vy = [x["ratio"] for x in all_sub]
        fit = ols_fit(vx, vy)
        xs_line = [min(vx), max(vx)]
        ys_line = [fit["intercept"] + fit["slope"] * xv for xv in xs_line]
        rel = iv_summary["by_ticker"][tk]["all"]["relation_to_vix"]
        ax.plot(xs_line, ys_line, color="#333333", linestyle="--", linewidth=1.6,
                label=f"추세선 (r={rel['ratio_vs_vix_pearson_r']:+.2f}, ρ={rel['ratio_vs_vix_spearman_rho']:+.2f})")
        ax.axhline(1.0, color="#d62728", linestyle=":", linewidth=1.6, label="원장의 VIX 기준선 (배율 1.00)")

        ax.set_title(f"{tk}: VIX 시가 수준별 IV 배율 (n={len(all_sub)})", fontsize=11.5, fontweight="bold")
        ax.set_xlabel("VIX 시가 (model_iv에서 역산)", fontsize=10)
        ax.set_ylabel("실제 IV ÷ 모델 IV (배)", fontsize=10)
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.legend(loc="best", fontsize=8.5, framealpha=0.92)

    fig.suptitle("VIX가 높을수록 실제 IV 배율도 더 커지는가?", fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    p2 = CHARTS_DIR / "iv_ratio_vs_vix.png"
    fig.savefig(p2, dpi=150)
    plt.close(fig)
    saved.append(p2.name)

    # ── Chart 3: Real vs Model P&L Scatter with y = x (Before vs After LODO Repricing) ──
    fig, axes = plt.subplots(1, 2, figsize=(12.0, 5.4), sharex=True, sharey=True)
    fam_styles = {
        "3층": ("#1f77b4", "o"),
        "모멘텀": ("#e6550d", "^"),
        "이전갭필": ("#2ca02c", "s"),
    }
    lodo_list = chart_data["rep_lodo_trades"]
    all_vals = (
        [t["real_pnl"] for t in trades]
        + [t["model_pnl"] for t in trades]
        + [r["pnl"] for r in lodo_list]
    )
    lo_lim = min(all_vals) - 12
    hi_lim = max(all_vals) + 12

    panels = [
        (axes[0], [t["model_pnl"] for t in trades], "기존 앱 모델 vs 로빈후드 실가",
         sensitivity["baseline_recorded_model"]),
        (axes[1], [r["pnl"] for r in lodo_list], "보정 배율(LODO, ~VIX×2.27) 모델 vs 로빈후드 실가",
         sensitivity["out_of_sample_checks"]["leave_one_day_out_trades"]),
    ]

    for ax, xs_all, title, stats in panels:
        ax.plot([lo_lim, hi_lim], [lo_lim, hi_lim], color="#d62728", linestyle="--",
                linewidth=1.8, label="완벽 일치선 (y = x)")
        ax.axhline(0, color="#aaaaaa", linewidth=0.9)
        ax.axvline(0, color="#aaaaaa", linewidth=0.9)

        for fam, (col, mk) in fam_styles.items():
            pts_x = [x for t, x in zip(trades, xs_all) if t["family"] == fam]
            pts_y = [t["real_pnl"] for t in trades if t["family"] == fam]
            ax.scatter(pts_x, pts_y, color=col, marker=mk, s=65, alpha=0.88,
                       edgecolors="white", linewidth=0.6, label=f"{fam} (n={len(pts_x)})")

        info = (
            f"평균 오차(실가-모델): {stats['mean_gap']:+.1f}%p\n"
            f"중앙 오차: {stats['median_gap']:+.1f}%p\n"
            f"평균 절대오차(MAE): {stats['mae']:.1f}%p\n"
            f"부호 뒤집힘: {stats['sign_flip_count']}/{stats['n']}건"
        )
        ax.text(0.03, 0.96, info, transform=ax.transAxes, va="top", ha="left", fontsize=9.0,
                bbox=dict(boxstyle="round,pad=0.4", facecolor="#f8f9fa", edgecolor="#cccccc"))

        ax.set_title(title, fontsize=11.5, fontweight="bold")
        ax.set_xlabel("모델 손익률 (%)", fontsize=10)
        ax.set_xlim(lo_lim, hi_lim)
        ax.set_ylim(lo_lim, hi_lim)
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.legend(loc="lower right", fontsize=8.8, framealpha=0.92)

    axes[0].set_ylabel("로빈후드 실가 손익률 (%)", fontsize=10)
    fig.suptitle("QQQ 26건의 손익률 비교 (LODO는 거래일 뒤의 자료도 사용)",
                 fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    p3 = CHARTS_DIR / "pnl_scatter.png"
    fig.savefig(p3, dpi=150)
    plt.close(fig)
    saved.append(p3.name)

    # ── Chart 4: Cumulative P&L Lines (Overall + Per-Track) ──
    fig = plt.figure(figsize=(12.0, 8.2))
    gs = fig.add_gridspec(2, 3, height_ratios=[1.25, 1.0], hspace=0.42, wspace=0.28)
    ax_top = fig.add_subplot(gs[0, :])

    cum_real, cum_model, cum_lodo = [], [], []
    sr = sm = sl = 0.0
    for t, r_lodo in zip(trades, lodo_list):
        sr += t["real_pnl"]
        sm += t["model_pnl"]
        sl += r_lodo["pnl"]
        cum_real.append(sr)
        cum_model.append(sm)
        cum_lodo.append(sl)

    xs_idx = list(range(1, len(trades) + 1))
    ax_top.plot(xs_idx, cum_model, "-o", color="#d62728", linewidth=2.0, markersize=4.5,
                label=f"기존 모델 누적 ({cum_model[-1]:+.1f}%)")
    ax_top.plot(xs_idx, cum_lodo, "--^", color="#1f77b4", linewidth=2.0, markersize=4.5,
                label=f"보정 배율(LODO) 모델 누적 ({cum_lodo[-1]:+.1f}%)")
    ax_top.plot(xs_idx, cum_real, "-s", color="#2ca02c", linewidth=2.4, markersize=5.0,
                label=f"로빈후드 실가 누적 ({cum_real[-1]:+.1f}%)")
    ax_top.axhline(0, color="#888888", linewidth=0.9)
    ax_top.set_title("전체 기록 거래 26건 누적 손익률 합계 (단순 합, 날짜·트랙 순)",
                     fontsize=12, fontweight="bold")
    ax_top.set_xlabel("거래 순번 (날짜 라벨 표시)", fontsize=9.8)
    ax_top.set_ylabel("누적 손익률 합 (%)", fontsize=10)
    ax_top.set_xticks(xs_idx)
    ax_top.set_xticklabels([f"{i}\n({t['d'][5:]})" if i in (1, 3, 10, 17, 22, 24, 26) else str(i)
                            for i, t in enumerate(trades, 1)], fontsize=8.4)
    ax_top.grid(True, linestyle="--", alpha=0.35)
    ax_top.legend(loc="upper left", fontsize=9.5, framealpha=0.92)

    sub_specs = [
        ("3층 (n=6)", lambda t: t["track"] == "3층"),
        ("모멘텀 (n=6)", lambda t: t["track"] == "모멘텀"),
        ("이전갭필 15m|now (n=2)", lambda t: t["track"] == "이전갭필 15m|now"),
    ]
    for idx_sub, (sub_title, pred) in enumerate(sub_specs):
        ax = fig.add_subplot(gs[1, idx_sub])
        sub_pairs = [(t, r) for t, r in zip(trades, lodo_list) if pred(t)]
        cr, cm, cl = [], [], []
        a = b = c = 0.0
        for t, r in sub_pairs:
            a += t["real_pnl"]; b += t["model_pnl"]; c += r["pnl"]
            cr.append(a); cm.append(b); cl.append(c)
        xi = list(range(1, len(sub_pairs) + 1))
        ax.plot(xi, cm, "-o", color="#d62728", linewidth=1.8, markersize=5, label=f"기존 ({cm[-1]:+.1f}%)")
        ax.plot(xi, cl, "--^", color="#1f77b4", linewidth=1.8, markersize=5, label=f"보정 ({cl[-1]:+.1f}%)")
        ax.plot(xi, cr, "-s", color="#2ca02c", linewidth=2.2, markersize=5, label=f"실가 ({cr[-1]:+.1f}%)")
        ax.axhline(0, color="#888888", linewidth=0.8)
        ax.set_title(sub_title, fontsize=10.8, fontweight="bold")
        ax.set_xticks(xi)
        ax.set_xticklabels([t["d"][5:] for t, _ in sub_pairs], rotation=25, ha="right", fontsize=8.5)
        if idx_sub == 0:
            ax.set_ylabel("누적 손익률 합 (%)", fontsize=9.5)
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.legend(loc="best", fontsize=8.2, framealpha=0.92)

    fig.suptitle("누적 손익률 합계 (LODO는 거래일 뒤의 자료도 사용)",
                 fontsize=13.5, fontweight="bold", y=0.98)
    p4 = CHARTS_DIR / "cumulative_pnl.png"
    fig.savefig(p4, dpi=150, bbox_inches="tight")
    plt.close(fig)
    saved.append(p4.name)

    return saved


def main() -> None:
    font_used = configure_korean_font()
    rp, log, cfg = load_repo_inputs()
    odte_idx = build_odte_trade_index(log)

    code_check = verify_code_assumptions(rp, log)
    iv_summary, iv_rows = analyze_iv(rp)
    enriched_trades = enrich_trades(rp, odte_idx, iv_rows)
    trade_analysis, sensitivity, chart_data = analyze_trades_and_sensitivity(
        enriched_trades, iv_rows, iv_summary
    )
    charts_written = make_charts(iv_rows, iv_summary, enriched_trades, sensitivity, chart_data)

    recommended = {}
    for tk in ("QQQ", "SPY"):
        g_itm = iv_summary["by_ticker"][tk]["itm"]
        g_atm = iv_summary["by_ticker"][tk]["atm"]
        g_all = iv_summary["by_ticker"][tk]["all"]
        recommended[tk] = {
            "current_vix_multiplier": CURRENT_VIX_MULT[tk],
            "recommended_itm_vix_multiplier": g_itm["fitted_vix_multiplier_median"],
            "recommended_itm_vix_multiplier_95ci": g_itm["fitted_vix_multiplier_95ci"],
            "itm_ratio_median": g_itm["median"],
            "itm_ratio_95ci": g_itm["bootstrap_95ci_median"],
            "itm_n": g_itm["n"],
            "recommended_atm_vix_multiplier": g_atm["fitted_vix_multiplier_median"],
            "recommended_atm_vix_multiplier_95ci": g_atm["fitted_vix_multiplier_95ci"],
            "atm_ratio_median": g_atm["median"],
            "atm_ratio_95ci": g_atm["bootstrap_95ci_median"],
            "atm_n": g_atm["n"],
            "pooled_all_vix_multiplier": g_all["fitted_vix_multiplier_median"],
            "pooled_all_vix_multiplier_95ci": g_all["fitted_vix_multiplier_95ci"],
            "pooled_all_n": g_all["n"],
            "pooled_all_n_days": g_all["n_days"],
        }

    summary = {
        "meta": {
            "analysis_id": "2026-12-04-realfill",
            "script": "research/analysis/2026-12-04-realfill/analyze.py",
            "inputs_read": [
                "realprice.json",
                "Git history of realprice.json",
                "odte_log.json",
                "config.json",
                "odte.py",
                "research/realprice.py",
            ],
            "config_option_slippage_pct_backtest": cfg.get("option_slippage_pct"),
            "rt_spread_pct_live_and_realprice": BSM_SPREAD,
            "bootstrap_iters": BOOTSTRAP_ITERS,
            "bootstrap_seed": BOOTSTRAP_SEED,
            "chart_font_used": font_used,
            "charts_generated": [f"charts/{name}" for name in charts_written],
        },
        "code_verification": code_check,
        "recommended_multipliers": recommended,
        "iv_analysis": iv_summary,
        "trade_pnl_analysis": trade_analysis,
        "sensitivity_repricing": sensitivity,
    }

    SUMMARY_PATH.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Concise stdout verification summary
    print(f"[OK] Wrote {SUMMARY_PATH.relative_to(REPO_ROOT)}")
    for c in charts_written:
        print(f"[OK] Wrote {(CHARTS_DIR / c).relative_to(REPO_ROOT)}")
    for tk in ("QQQ", "SPY"):
        r = recommended[tk]
        print(
            f"  {tk}: current VIX×{r['current_vix_multiplier']:.2f} -> "
            f"ITM median VIX×{r['recommended_itm_vix_multiplier']:.3f} "
            f"(95% CI {r['recommended_itm_vix_multiplier_95ci'][0]:.3f}~{r['recommended_itm_vix_multiplier_95ci'][1]:.3f}, n={r['itm_n']}) | "
            f"ATM median VIX×{r['recommended_atm_vix_multiplier']:.3f} "
            f"(95% CI {r['recommended_atm_vix_multiplier_95ci'][0]:.3f}~{r['recommended_atm_vix_multiplier_95ci'][1]:.3f}, n={r['atm_n']})"
        )
    base = sensitivity["baseline_recorded_model"]
    lodo = sensitivity["out_of_sample_checks"]["leave_one_day_out_trades"]
    print(
        f"  Trades (n={base['n']} QQQ): baseline MAE {base['mae']:.1f}%p (cum gap {base['cum_gap_sum']:+.1f}%p) "
        f"-> LODO repriced MAE {lodo['mae']:.1f}%p (-{lodo['mae_reduction_pct']:.1f}%, cum gap {lodo['cum_gap_sum']:+.1f}%p)"
    )
    wf = sensitivity["out_of_sample_checks"]["strict_walk_forward_trades"]
    print(f"  Walk-forward (n={wf['n']}): MAE {wf['baseline_mae']:.2f}%p -> {wf['mae']:.2f}%p")


if __name__ == "__main__":
    main()
