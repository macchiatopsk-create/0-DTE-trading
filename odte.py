# -*- coding: utf-8 -*-
"""
0DTE Mock Trading — QQQ VWAP 밴드 전략 (모의매매 · 실거래 아님)

전략 v2 (방향 신호 즉시 진입 — 밴드 대기 폐지):
  판단  : 10:00 ET · DTE 점수 = 갭 + EMA9/21 + VWAP위치 + RSI (각 ±1, 합 -4~+4)
  진입  : 점수 >= +3 → CALL / 점수 <= -3 → PUT (즉시 ATM 매수)
  익절  : 프리미엄 +40%
  손절  : 프리미엄 -30%
  마감  : 14:30 ET 강제청산 (세타 급가속 구간 회피)
  백테스트: 강한 롱 71.4% 상승 / 강한 숏 66.7% 하락 (QQQ 60일, 기초자산 기준)

기록: 스트라이크 · 진입/청산 시각 · 프리미엄 · 손익률
주의: 모의매매입니다. 실거래 아님. 검증 전 참고용.
"""
import os, sys, json, math
import datetime as dt
import math, math
from contextlib import contextmanager
from zoneinfo import ZoneInfo

try:
    import yfinance as yf
    import pandas as pd
    import numpy as np
except ImportError:
    print("필요: pip install yfinance pandas"); sys.exit(1)

NY = ZoneInfo("America/New_York")
BASE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(BASE, "odte_log.json")
OUT = os.path.join(BASE, "index.html")

TICKER   = "QQQ"
SCORE_MIN = 3        # |DTE 점수| 이 값 이상일 때만 진입
# 청산은 프리미엄 %가 아니라 기초자산 트리거 (v10 검증 C안)
#   TP1: VWAP 도달 -> 가치 50% 청산 기록 / 러너: +1σ 전량 / 손절: 당일저점 / 14:30 시간청산
# (1계약이라 물리적 분할 불가 -> mock상 0.5*TP1가 + 0.5*최종가로 기록)
CUTOFF   = dt.time(11, 30)   # 세타 방어 — 갭 트랙과 통일 (형님 결정 2026-08-19)
MAX_PER_DAY = 1      # 방향 베팅이라 하루 1회
VERSION_NOTE = "3layer-itm-forward"
VERSION  = "itm-2.0"
MODEL_VERSION = VERSION
IV_CAL_VERSION = "ivcal-2026-12-04"
IV_CAL = {"QQQ": 2.27, "SPY": 1.50}  # 배율의 기준은 두 종목 모두 당일 VIX 시가

# ── ITM 포워드 테스트 (2026-08-14 시작) ──
CAPITAL_START = 3000.0   # mock 자본 (갭 트랙과 동일 조건)
L3_SIZES = [0.30, 0.40, 0.50, 0.60, 0.70]   # 3층도 사이징 병렬 비교
DELTA_LO, DELTA_HI = 0.70, 0.80   # ITM 콜 델타 밴드
ENTRY_BAND_SIG = 1.0     # VWAP -1σ 터치 대기 (v10: 진입대기가 09:30 즉시진입보다 우수)

# ── 갭 전략 (별도 트랙, 포워드 테스트) ─────────────────────
# 근거: 1시간봉 2년 n=151 PF 1.58 (상위2제외 1.48, 반반 1.53/1.62)
#   갭 0.2~1.0% → 갭 메우는 방향. 09:30 즉시진입이 첫봉대기보다 우수.
# 미검증(표본 6~7): 되돌림 진입(R50/HOD)이 손절을 10→2건으로 줄임. 이번 포워드로 확인.
# ── 검증 스펙 (1시간봉 2년 n=87, 승률 62.1% PF 4.01, 대손실 0건) ──
GAP_MIN, GAP_MAX = 0.20, 1.50     # 갭 크기 (%)
GAP_COVER_MIN = 0.40              # 첫봉(09:30~10:30) 갭 커버율 하한
GAP_COVER_MAX = 1.00              # 커버 상한 — 판정 시점에 이미 전일 종가를 지나친 날은 대상 밖 (스펙 [0.40, 1.0))
GAP_ENTRY_GRACE = 4               # '즉시 진입'은 기준 시각 + 이 분(分) 안에서만 실시간 체결.
                                  # 넘기면 '늦은 발견' 스킵 → recon.py가 기준 시각 모델가로 재구성 (1분봉 검증: 09:50 이후 진입은 PF 급락)
GAP_VIX_SKIP = 5.0                # 개장 VIX 변화 |x|>=5% 이면 스킵
GAP_TRAIL = 0.15                  # 갭필 후 트레일링 스탑 (%)
GAP_TIMECUT = dt.time(11, 30)     # 갭필 실패 시 강제청산 (핵심: 세타 방어)
GAP_CUT = dt.time(14, 0)          # 최종 마감 (조기 폐장일은 폐장 30분 전으로 당김 — cut_time())
# 조기 폐장일 (13:00 마감). pandas_market_calendars가 있으면 그걸 쓰고, 설치 실패 시에만 이 표를 쓴다.
EARLY_CLOSE_FALLBACK = {"2026-11-27": dt.time(13, 0), "2026-12-24": dt.time(13, 0)}
_CLOSE_CACHE = {}


def session_close(d):
    """그날 정규장 마감 시각 (ET). 조기 폐장일이면 13:00. 조회 실패 시 표 → 16:00."""
    if hasattr(d, "hour") and hasattr(d, "date"):
        d = d.date()
    k = str(d)
    if k in _CLOSE_CACHE:
        return _CLOSE_CACHE[k]
    t = EARLY_CLOSE_FALLBACK.get(k, dt.time(16, 0))
    try:
        import pandas_market_calendars as mcal
        sch = mcal.get_calendar("XNYS").schedule(start_date=k, end_date=k)
        if len(sch):
            t = sch["market_close"].iloc[0].tz_convert(NY).time()
    except Exception:
        pass
    _CLOSE_CACHE[k] = t
    return t


def _minus(t, minutes):
    m = t.hour * 60 + t.minute - minutes
    return dt.time(m // 60, m % 60)


def cut_time(d):
    """최종 마감 컷: 평소 14:00, 조기 폐장일은 폐장 30분 전 (13:00 폐장 → 12:30)."""
    return min(GAP_CUT, _minus(session_close(d), 30))


def eod_time(d):
    return _minus(session_close(d), 5)
GAP_SIZES = [0.30, 0.40, 0.50, 0.60, 0.70]   # 병렬 비교할 사이징
# 커버 판정 기준선 3종 병렬 (봉 크기별 진입 타이밍 비교)
GAP_TFS = {"5m": 1, "15m": 2, "1h": 11}      # 키: 이름, 값: 5분봉 인덱스(0-base)
GAP_TF_LABEL = {"5m": "5분(09:35)", "15m": "15분(09:45)", "1h": "1시간(10:30)"}
GAP_ENTRIES = {"now": "즉시 진입", "vwap": "VWAP 중간선 대기"}
# 챔피언(15m|now)과 같은 진입·같은 계약, 청산만 다른 병렬 비교 트랙 (2026-11-02 추가).
# 근거: 5분봉 8개월(2/24~10/30) QQQ 22건 PF 2.55 → 메운 순간 청산 4.37, SPY 5.72 → 11.10. 1분봉 4.7년: 1분 트레일 PF 4.27.
GAP_EXTRA = {"take": "메운 순간 청산", "1m": "1분 확인 트레일"}
GAP_EXTRA_BASE = "15m|now"
FAST_CUT = dt.time(14, 6)          # 1분 확인 루프가 도는 마지막 시각 (14:00 최종 컷 + 여유)
GAP_TF_TIME = {"5m": "09:35", "15m": "09:45", "1h": "10:30"}
GAP_CAPITAL = 3000.0              # 갭 트랙 mock 자본 (사이징별 각각 독립 운용)

# ── 옵션 호가 지연 → 실시간 추정 손익 ──
# 야후 옵션 호가는 실시간이 아니다 (2026-10-02 확인: 기록된 프리미엄이 그 시각 내재가치보다 낮거나,
# 10~15분 전 기초가격과 맞아떨어짐). 지연 호가로 찍힌 손익은 "10~15분 전 경로"의 손익이라
# 트레일 청산처럼 직전에 가격이 꺾인 경우 크게 틀린다 (10/2 모멘텀: 기록 +34%, 실제 추정 -4~-10%).
# 그래서 실시간 기초가격으로 계산한 모델가(BSM, IV=VXN 시가)를 같이 기록한다 — recon(소급)과 같은 계산.
# (지연 호가에서 IV를 역산하는 방식은 시차·봉 보간 오차가 그대로 실려서 쓰지 않는다.)
RT_SPREAD = 2.2                   # 왕복 스프레드 마찰 (%) — recon과 동일
VIX_OPEN_LAST = None              # vix_open_chg()가 채움 (IV 기준값 예비)

# ── 모멘텀 트랙 (VIX확인 스킵데이) — orbvix 백테스트 스펙 그대로 ──
# 커버<0.40(못 메움) + VIX 개장변화가 갭 방향 확인(갭업&VIX↓/갭다운&VIX↑)
# → 갭 "방향"으로 진입 (갭필과 반대). 74일 백테스트 PF 3.08/상위2제외 1.90(A모드),
#   D모드 2.28/1.49. 275일 재심 전 mock 검증 트랙.
MOM_TRAIL = 0.30                  # 트레일 (%) — 갭필 0.15보다 넓게 (러너 프로필)
MOM_COVER_MAX = 0.40              # 09:45 커버 < 이 값 = 스킵데이
MOM_ENTRY_LAST = dt.time(9, 50)   # 이후 발견 시 진입 포기 → recon.py가 09:45 모델가로 재구성 (스펙은 09:45 진입)

# ── 통합 계좌: 한 북으로 두 전략 (09:45 한 번 판정) ──
# 커버≥0.40 → 갭필(15m|now 변형) / 커버<0.40+VIX확인 → 모멘텀 / 역행 → 관망.
# 같은 $2,000 북에서 실제 잔고 기준으로 계약수 산정 — 합산표가 아니라 진짜 한 계좌.
COMB_FILL_KEY = "15m|now"         # 통합에 편입되는 갭필 변형 (모멘텀과 같은 09:45 판정)
COMB_ON = False                   # 2026-11-03 형님 결정: 통합 계좌 중단 (원장 log["comb"]은 보관만)

# ── 갭필 v2 (병렬 비교 트랙, 2026-11-03 형님 결정) ─────────────────────
# 진입 조건은 챔피언(15m|now)과 같다: 갭 0.2~1.5%, |VIX 개장변화|<5%, 09:45 커버 [0.40, 1.0), ITM 0.8% 0DTE.
# 다른 점:
#  - 하루 1건. QQQ가 조건에 맞으면 QQQ, 아니면 SPY.
#  - 콜(갭다운)은 rv = 남은거리(09:45가→전일 종가) ÷ 전일 고저폭 < 0.20 일 때만.
#  - 청산: 풋은 메운 것이 보이는 폴링에서 바로(TAKE), 콜은 전일 종가 지정가(LIMIT, 기초가=전일 종가로 계산).
#    미필 11:30 TIMECUT, 14:00 CUT. 트레일 없음.
#  - 북: $3,000 × 계좌 10~70% 사용 (각 북 독립).
# 근거(로빈후드 5분봉 2/24~10/30, 보정 IV): 09:45 23건 +307% 손실합 -16 최악 -8 (지금 챔피언 QQQ 22건 +133% 손실합 -139).
V2_KEY = "gap_v2"
V2_TICKERS = ("QQQ", "SPY")
V2_CALL_RV = 0.20
V2_CAPITAL = 3000.0
V2_SIZES = [0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70]

# ── 규칙 개정 (2026-12-22 형님 결정, 12/23 거래일부터) — 근거: docs/결정-2026-12-22.md ──
# 날짜로 가른다: recon.py가 지난 날을 재구성할 때는 그날 쓰던 규칙을 그대로 쓴다.
#  - 전 트랙 행사가 ITM 1.5%
#  - 갭필: QQQ만, |갭| 0.6% 이상 (SPY 갭필·1시간봉 트랙은 신규 진입 끔, v2 콜 rv 필터 없음)
#  - 모멘텀: 3층 L1(VIX9D/VIX3M 백분위 >= 50)을 통과한 날만
#  - 3층: 당일 갭이 20일 평균선 추세와 반대인 날만
RULES_FROM = dt.date(2026, 12, 23)
RULES_TAG = "2026-12-23"
ITM_OLD, ITM_NEW = 0.008, 0.015
GAP_MIN_NEW = 0.60
GAP_TF_OFF = ("1h",)
TREND_MA = 20


def new_rules(d):
    if isinstance(d, str):
        d = dt.date.fromisoformat(d)
    return d >= RULES_FROM


def model_version(d):
    """그날 규칙의 버전 이름 — 지난 날을 나중에 재구성해도 옛 이름이 붙는다."""
    return "itm-2.2" if rules2(d) else ("itm-2.1" if new_rules(d) else VERSION)


def itm_frac(d):
    return ITM_NEW if new_rules(d) else ITM_OLD


def itm_kw(d):
    return dict(itm=ITM_NEW) if new_rules(d) else {}


def gap_floor(d):
    return GAP_MIN_NEW if new_rules(d) else GAP_MIN


def v2_tickers(d):
    return ("QQQ",) if new_rules(d) else V2_TICKERS


# ── 2차 개정 (2026-12-23 형님 결정, 12/24 거래일부터) — 근거: docs/결정-2026-12-23.md ──
#  - 모멘텀: 당일 갭이 20일 평균선 추세와 같은 방향인 날만 (3층은 반대로 추세를 거스른 날만)
#  - 갭필 미필 정리·3층 시간 정리 11:30 → 12:30 (신규 진입 마감은 11:30 그대로)
#  - 야후에 전 거래일 VIX 종가가 빠져 있으면 Cboe 공식 종가로 채운다
RULES2_FROM = dt.date(2026, 12, 24)
RULES2_TAG = "2026-12-24"
TIMECUT_NEW = dt.time(12, 30)
# 12/28 거래일부터: VIX 개장 봉이 전일 종가 그대로면(아직 새로 계산되지 않은 값) 시가로 쓰지 않는다
# (2026-12-24: 09:30 15.68 = 전일 종가 → 변화 0.0%로 확정됨. 09:31 실제 값은 15.42, -1.7%)
VIX_FRESH_FROM = dt.date(2026, 12, 28)


def vix_stale(day, op, prev_close):
    """day의 VIX 시가 op가 전일 종가를 그대로 찍은 값인가."""
    return day >= VIX_FRESH_FROM and abs(float(op) - float(prev_close)) < 0.005


def first_fresh_open(opens, prev_close):
    """시간순 시가들 중 전일 종가와 달라진 첫 값. 아직 없으면 None."""
    return next((float(x) for x in opens if abs(float(x) - float(prev_close)) >= 0.005), None)


def rules2(d):
    if isinstance(d, str):
        d = dt.date.fromisoformat(d)
    elif hasattr(d, "hour") and hasattr(d, "date"):
        d = d.date()
    return d >= RULES2_FROM


def rules_tag(d):
    return RULES2_TAG if rules2(d) else (RULES_TAG if new_rules(d) else None)


def gap_timecut(d):
    """갭필 미필 정리 시각."""
    return TIMECUT_NEW if rules2(d) else GAP_TIMECUT


def l3_timecut(d):
    """3층 보유 포지션의 시간 정리 시각. 신규 진입 마감은 CUTOFF(11:30)."""
    return TIMECUT_NEW if rules2(d) else CUTOFF


def trend_check(open_px, closes):
    """3층 추세 조건. closes: 전일까지의 공식 종가(오래된 것부터). 갭 방향과 20일 추세가 반대면 ok.
    반환 dict(ok, gap, ma) — 종가가 모자라면 None."""
    c = [float(x) for x in closes][-TREND_MA:]
    if len(c) < TREND_MA or not open_px:
        return None
    gap = (float(open_px) / c[-1] - 1) * 100
    ma = (c[-1] / (sum(c) / len(c)) - 1) * 100
    return dict(ok=(1 if gap > 0 else -1) * ma <= 0, gap=round(gap, 3), ma=round(ma, 2))


def trend_why(tc):
    return f"갭 {tc['gap']:+.2f}% · 20일선 {'위' if tc['ma'] > 0 else '아래'} {abs(tc['ma']):.1f}%"


PAGES_URL = "https://macchiatopsk-create.github.io/0-DTE-trading/"


def notify(title, msg, tags=None, prio=4):
    """휴대폰 알림. 시크릿이 없으면 아무것도 안 한다.
    - PUSH_CONFIG: 앱(웹) 푸시 — 폰에서 앱 화면 '🔔 알림 켜기'가 만든 설정값 (webpush.py)
    - NTFY_TOPIC: ntfy 앱 알림. 토픽 이름은 공개 레포에 쓰지 않는다 — 아는 사람은 누구나 구독할 수 있어서."""
    pc = os.environ.get("PUSH_CONFIG", "").strip()
    if pc:
        try:
            import webpush
            n = webpush.send(pc, title, msg, PAGES_URL)
            print(f"  앱 푸시 {n}대: {title}")
        except Exception as e:
            print(f"  앱 푸시 실패: {type(e).__name__}: {e}")
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return
    try:
        import urllib.request
        body = json.dumps(dict(topic=topic, title=title, message=msg, tags=tags or [],
                               priority=prio, click=PAGES_URL), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request("https://ntfy.sh/", data=body,
                                     headers={"Content-Type": "application/json; charset=utf-8"})
        urllib.request.urlopen(req, timeout=8).read()
        print(f"  알림 전송: {title}")
    except Exception as e:
        print(f"  알림 실패: {type(e).__name__}: {e}")


def comb_state(log):
    return log.setdefault("comb", dict(books={}, trades=[], open_by=None, skips=[]))


def comb_contracts(cb, cost):
    ent = {}
    for f in GAP_SIZES:
        k = str(int(f * 100))
        bk = cb["books"].setdefault(k, dict(cap=GAP_CAPITAL, trades=[]))
        ent[k] = int((bk["cap"] * f) // cost)
    return ent


def comb_settle(cb, rec, per, strat):
    """통합 북 정산: rec['comb']의 계약수로 각 사이징 잔고 갱신 + 통합 원장 기록."""
    for k, nc in rec["comb"].items():
        bk = cb["books"].setdefault(k, dict(cap=GAP_CAPITAL, trades=[]))
        if nc < 1:
            bk["trades"].append(dict(d=rec["date"], nc=0, usd=0.0, pct=0.0, res="SKIP_FUND"))
            continue
        usd = round(per * nc, 2)
        bk["cap"] = round(bk["cap"] + usd, 2)
        bk["trades"].append(dict(d=rec["date"], nc=nc, usd=usd,
                                 pct=rec.get("pnl_pct", 0.0), res=rec.get("res")))
    r2 = dict(rec)
    r2["strat"] = strat
    r2["contracts"] = rec["comb"]
    cb["trades"].append(r2)
    cb["open_by"] = None

# ── 매크로 유사일 브리핑 (참고용, 매매 신호 아님) ──────────
MACRO_FEATS = {"^TNX":"10Y","^TYX":"30Y","^FVX":"5Y","CL=F":"WTI","DX-Y.NYB":"DXY",
               "^VIX":"VIX","GC=F":"GOLD","HG=F":"COPPER","HYG":"HY","TLT":"TLT",
               "EURUSD=X":"EUR","JPY=X":"JPY","^N225":"NIKKEI","^GDAXI":"DAX",
               "ES=F":"ES","NQ=F":"NQ","RTY=F":"RTY"}
MACRO_TOPN = 12
# 갭업 → 풋, 갭다운 → 콜. 델타 0.70~0.80 ITM 1계약.

# ── VIX 기간구조 게이트 ────────────────────────────────────
# 전날 종가 ^VIX9D/^VIX3M 의 252일 rolling 백분위.
# 하위 20% = 콘탱고 과도 = 다음날 안 움직이는 날 -> 0DTE 방향베팅 금지.
# 근거(3년, look-ahead 없음): 하위20 큰날비율 11.9% vs 상위20 72.2%,
#   SPY 레인지 중앙값 0.676% vs 1.442%, 반반검증 통과(12.7/11.1 · 75.5/67.6).
VIX_GATE_ON   = True     # False 로 두면 표시만 하고 진입은 막지 않음
VIX_GATE_PCT  = 50.0     # v9 검증(501일): 이 백분위 이상에서만 엣지 확인됨
VIX_LOOKBACK  = 252
PM_GATE_ON    = True     # 프리마켓 위치 게이트 (v9: pos>0.5 롱만 PF 1.69)
PM_POS_MIN    = 0.5

# ───────────────────────── 데이터 ─────────────────────────
def load_log():
    try:
        with open(LOG, encoding="utf-8") as f:
            j = json.load(f)
        return j if isinstance(j, dict) else {"open": None, "trades": [], "days": {}}
    except Exception:
        return {"open": None, "trades": [], "days": {}}

def save_log(d):
    with open(LOG, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


@contextmanager
def shadow_guard(hook):
    try:
        yield
    except Exception as exc:
        print(f"  보정 계산 건너뜀 ({hook}): {type(exc).__name__}: {exc}")


def record_model_versions(log, dstr):
    return log.setdefault("model_history", {}).setdefault(
        dstr, dict(model_version=model_version(dstr), iv_cal_version=IV_CAL_VERSION))


def _record_shadow_entry(log, pos, when, spot):
    """진입 시점에 확인된 같은 거래일의 VIX 시가만 보정에 사용한다."""
    day = log.get("model_history", {}).get(pos["date"], {})
    with shadow_guard("shadow_entry"):
        pos.update(shadow_entry(pos.get("tk", TICKER), day.get("vix_open"),
                                pos.get("opt_side") or pos["side"], pos["strike"], when, spot))


def ema(vals, n):
    k = 2.0 / (n + 1); e = None
    for v in vals:
        e = v if e is None else v * k + e * (1 - k)
    return e

def _grab_close(tk, tries=4):
    """레이트리밋 대응: 지수 백오프 재시도."""
    import time
    for i in range(tries):
        try:
            s = yf.Ticker(tk).history(period="2y")["Close"].dropna()
            if len(s) >= VIX_LOOKBACK + 5:
                return s
        except Exception:
            pass
        time.sleep(5 * (2 ** i))          # 5, 10, 20, 40초
    return None


def prev_session(d):
    """d 직전 거래일. 달력 조회 실패 시 평일 기준."""
    try:
        import pandas_market_calendars as mcal
        days = mcal.get_calendar("XNYS").valid_days(str(d - dt.timedelta(days=12)), str(d - dt.timedelta(days=1)))
        if len(days):
            return days[-1].date()
    except Exception:
        pass
    p = d - dt.timedelta(days=1)
    while p.weekday() >= 5:
        p -= dt.timedelta(days=1)
    return p


_CBOE_CACHE = {}


def cboe_close(tk):
    """Cboe 공식 일봉 종가 {날짜: 종가}. 실패하면 {}."""
    name = tk.lstrip("^")
    if name in _CBOE_CACHE:
        return _CBOE_CACHE[name]
    try:
        import urllib.request
        u = f"https://cdn.cboe.com/api/global/us_indices/daily_prices/{name}_History.csv"
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
        out = {}
        for ln in urllib.request.urlopen(req, timeout=12).read().decode("utf-8").splitlines()[1:]:
            c = ln.strip().split(",")
            try:
                v = float(c[-1])
                if math.isfinite(v) and v > 0:
                    out[dt.datetime.strptime(c[0], "%m/%d/%Y").date()] = v
            except (ValueError, IndexError):
                continue
        if out:
            _CBOE_CACHE[name] = out
        return out
    except Exception as e:
        print(f"  Cboe {name} 조회 실패: {type(e).__name__}: {e}")
        return {}


def fill_prev_close(s, tk, day):
    """야후 종가 시리즈(s)에 day 직전 거래일이 없으면 Cboe 공식 종가로 채운다. 못 채우면 None.
    (2026-12-23: 야후 ^VIX·^VIX9D·^VIX3M에 12/22가 통째로 없어 12/21 값으로 판정한 일)"""
    p = prev_session(day)
    if any(x.date() == p for x in s.index[-10:]):
        return s
    v = cboe_close(tk).get(p)
    if v is None:
        print(f"  {tk} {p} 종가 없음 (야후·Cboe 모두) — 판정 불가")
        return None
    ts = pd.Timestamp(p)
    if getattr(s.index, "tz", None) is not None:
        ts = ts.tz_localize(s.index.tz)
    print(f"  {tk} {p} 종가를 Cboe 값 {v}로 채움 (야후 누락)")
    return pd.concat([s, pd.Series([v], index=pd.DatetimeIndex([ts]))]).sort_index()


def vix_gate():
    """전날 종가 기준 VIX 기간구조 백분위. 실패하면 ERR (게이트 미적용)."""
    try:
        a = _grab_close("^VIX9D")
        b = _grab_close("^VIX3M")
        if a is None or b is None:
            return dict(state="ERR", msg=f"수집실패 9D={a is not None} 3M={b is not None}",
                        pct=0.0, ratio=0.0, asof="-")
        _today = dt.datetime.now(NY).date()
        if rules2(_today):
            a, b = fill_prev_close(a, "^VIX9D", _today), fill_prev_close(b, "^VIX3M", _today)
            if a is None or b is None:
                return dict(state="ERR", msg="전 거래일 종가 없음", pct=0.0, ratio=0.0, asof="-")
        if len(a) < VIX_LOOKBACK + 5 or len(b) < VIX_LOOKBACK + 5:
            return dict(state="ERR", msg=f"표본부족 VIX9D={len(a)} VIX3M={len(b)}",
                        pct=0.0, ratio=0.0, asof="-")
        for x in (a, b):
            try: x.index = x.index.tz_localize(None)
            except (TypeError, AttributeError): pass
        ts = (a / b.reindex(a.index).ffill()).dropna()
        ts = ts[[x.date() < _today for x in ts.index]]        # 스펙: 전일 종가 (장중에는 오늘 행이 실시간 값으로 붙는다)
        w = ts.tail(VIX_LOOKBACK).values
        cur = float(w[-1])
        pct = float((w[:-1] < cur).sum()) / (len(w) - 1) * 100
        state = "LIVE" if pct >= VIX_GATE_PCT else "DEAD"
        return dict(ratio=round(cur, 4), pct=round(pct, 1), state=state,
                    asof=str(ts.index[-1].date()))
    except Exception as e:
        print(f"  VIX 게이트 조회 실패: {type(e).__name__}: {e}")
        return dict(state="ERR", msg=f"{type(e).__name__}: {e}"[:200],
                    pct=0.0, ratio=0.0, asof="-")


def vix_open_chg(shadow_day=None):
    """당일 VIX 시가 vs 전일 종가 변화 (%). 실패 시 None.
    시가는 1분봉 당일 첫 봉 시가를 먼저 쓴다 — 일봉은 개장 후 한참 뒤에야 당일 행이 생겨서
    09:45에 못 쓰는 날이 있다 (2026-11-05: 10:40에야 도착 → 모멘텀 신호를 '늦은 발견'으로 놓침)."""
    try:
        global VIX_OPEN_LAST
        now_ = dt.datetime.now(NY)
        today_ = now_.date()
        if now_.time() < dt.time(9, 30):
            return None                # 09:30 전 값은 야간 시세 — 정규장 시가가 아님
        daily = yf.Ticker("^VIX").history(period="5d")[["Open", "Close"]]
        with shadow_guard("VIX 일봉 시가"):
            if shadow_day is not None and len(daily) and daily.index[-1].date() == today_:
                day_open = float(daily["Open"].iloc[-1])
                if math.isfinite(day_open) and day_open > 0:
                    shadow_day["vix_open"] = day_open
        h = daily.dropna()
        prev = h[[x.date() < today_ for x in h.index]]
        if not len(prev) and shadow_day is None:
            return None
        op, rth = None, None
        try:
            # VIX는 03:00 ET부터 야간(GTH) 값이 나온다 → 09:30 ET 이후 첫 봉만 시가로 쓴다
            # (2026-11-09: 03:00 첫 봉 25.08 → 변화 -2.18%로 잡힘. 09:30 시가 23.37 기준이면 -8.85%)
            m = yf.Ticker("^VIX").history(period="1d", interval="1m")[["Open"]].dropna()
            if len(m):
                ix = m.index.tz_convert(NY) if m.index.tz is not None else m.index.tz_localize(NY)
                rth = m.set_axis(ix)[(ix.date == today_) & (ix.time >= dt.time(9, 30))]
                if len(rth):
                    op = float(rth["Open"].iloc[0])
                    # 종전 신호는 첫 가용 봉을 사용한다. 보정용 시가는 실제 개장 봉에서만 읽는다.
                    if (shadow_day is not None and rth.index[0].time() == dt.time(9, 30)
                            and math.isfinite(op) and op > 0):
                        shadow_day["vix_open"] = op
        except Exception as e:
            print(f"  VIX 1분봉 조회 실패: {type(e).__name__}: {e}")
        if op is None and len(h) and h.index[-1].date() == today_:
            op = float(h["Open"].iloc[-1])
        if op is None or not len(prev):
            return None                # 오늘 VIX 시가 미도착 — 다음 실행에서 재시도
        pcs = prev["Close"]
        if rules2(today_):
            pcs = fill_prev_close(pcs, "^VIX", today_)
            if pcs is None:
                return None            # 전 거래일 종가를 모르면 변화율도 모른다 — 다음 실행에서 재시도
        pc = float(pcs.iloc[-1])
        if vix_stale(today_, op, pc):
            op = first_fresh_open(rth["Open"], pc) if rth is not None else None
        if shadow_day is not None and vix_stale(today_, shadow_day.get("vix_open", 0), pc):
            shadow_day.pop("vix_open")                 # 일봉 시가만 전일 종가 그대로인 경우도 같이 바로잡는다
            if op is not None:
                shadow_day["vix_open"] = op
        if op is None:
            print("  VIX 시가가 전일 종가 그대로 — 값이 바뀔 때까지 대기")
            return None
        VIX_OPEN_LAST = op
        return round((op / pc - 1) * 100, 2)
    except Exception as e:
        print(f"  VIX 개장변화 조회 실패: {type(e).__name__}: {e}")
        return None


def macro_match():
    """09:30 확정 매크로 지표의 개장 변화율을 z-score 벡터로 만들어
    과거 2년에서 유사일을 찾는다. 방향 예측이 아니라 '어떤 날들과 닮았나' 참고용."""
    try:
        def _nz(d):
            try: d.index = d.index.tz_localize(None)
            except (TypeError, AttributeError): pass
            d.index = pd.to_datetime(d.index).normalize()
            return d[~d.index.duplicated(keep="last")]
        cols = {}
        for tk, nm in MACRO_FEATS.items():
            try:
                d = _nz(yf.Ticker(tk).history(period="2y")[["Open", "Close"]].dropna())
                cols[nm] = (d["Open"] / d["Close"].shift(1) - 1) * 100
            except Exception:
                pass
        if len(cols) < 8: return None
        F = pd.DataFrame(cols)
        cov = F.notna().mean()
        F = F[[c for c in F.columns if cov[c] >= 0.90]]
        Z = ((F - F.mean()) / F.std()).fillna(0.0)

        q = _nz(yf.Ticker(TICKER).history(period="2y")[["Open", "High", "Low", "Close"]].dropna())
        tgt = pd.DataFrame({"ret": (q["Close"] / q["Open"] - 1) * 100,
                            "lo": (q["Low"] / q["Open"] - 1) * 100,
                            "hi": (q["High"] / q["Open"] - 1) * 100,
                            "gap": (q["Open"] / q["Close"].shift(1) - 1) * 100})
        df = Z.join(tgt, how="inner").dropna(subset=["ret", "lo", "hi", "gap"])
        if len(df) < 100: return None
        fc = [c for c in Z.columns if c in df.columns]
        today = df.index[-1]; hist = df.iloc[:-1].copy()
        v0 = df.loc[today, fc].values.astype(float)
        M = hist[fc].values.astype(float)
        hist["dist"] = np.sqrt(((M - v0) ** 2).sum(axis=1))
        hist = hist.sort_values("dist")
        top = hist.head(MACRO_TOPN)

        raw = F.loc[today]
        pcts = {c: float((hist[c] < df.loc[today, c]).mean() * 100) for c in fc}
        ext = sorted(fc, key=lambda c: -abs(pcts[c] - 50))[:4]
        return dict(
            date=str(today.date()), n_hist=len(hist), n_feat=len(fc),
            extremes=[dict(name=c, chg=round(float(raw[c]), 2), pct=round(pcts[c])) for c in ext],
            up=[dict(d=str(i.date()), dist=round(r["dist"], 2), gap=round(r["gap"], 2),
                     ret=round(r["ret"], 2), lo=round(r["lo"], 2), hi=round(r["hi"], 2))
                for i, r in top.iterrows() if r["ret"] > 0],
            dn=[dict(d=str(i.date()), dist=round(r["dist"], 2), gap=round(r["gap"], 2),
                     ret=round(r["ret"], 2), lo=round(r["lo"], 2), hi=round(r["hi"], 2))
                for i, r in top.iterrows() if r["ret"] <= 0],
            rng=round(float((top["hi"] - top["lo"]).mean()), 3),
            base_rng=round(float((hist["hi"] - hist["lo"]).mean()), 3),
            lo_avg=round(float(top["lo"].mean()), 3), hi_avg=round(float(top["hi"].mean()), 3),
            base_up=round(float((hist["ret"] > 0).mean() * 100), 1))
    except Exception as e:
        print(f"  매크로 매칭 실패: {e}")
        return None


def gap_signal(df, st, pcl=None):
    """당일 갭 신호. 09:30 시가 vs 전날 종가. 되돌림 진입 후보도 같이 계산.
    pcl: 전일 종가를 따로 줄 때(갭필 v2는 공식 일봉 종가). 없으면 전날 마지막 5분봉 종가 (챔피언 기존 방식)."""
    try:
        d = df.copy()
        days = sorted(set(d.index.date))
        if len(days) < 2: return dict(state="ERR", msg=f"거래일 {len(days)}일뿐")
        today, prev = days[-1], days[-2]
        pcl = float(pcl) if pcl else float(d[d.index.date == prev]["Close"].iloc[-1])
        rt = d[(d.index.date == today) & (d.index.time >= dt.time(9, 30))
               & (d.index.time < dt.time(16, 0))]
        if len(rt) < 1: return dict(state="ERR", msg=f"{today} 정규장 봉 없음")
        op = float(rt["Open"].iloc[0])
        gp = (op - pcl) / pcl * 100
        if not (GAP_MIN <= abs(gp) < GAP_MAX):
            return dict(state="NO_GAP", gap=round(gp, 3), prev_close=round(pcl, 2),
                        open=round(op, 2))
        now_t = dt.datetime.now(NY).time()
        sgn = 1 if gp > 0 else -1
        gapabs = abs(op - pcl)
        H = [float(x) for x in rt["High"]]; L = [float(x) for x in rt["Low"]]
        C = [float(x) for x in rt["Close"]]
        cur = C[-1]
        # 첫 1시간(09:30~10:30) 종가 기준 커버율 — 5분봉이면 12번째 봉
        # VWAP 중간선 되돌림 터치 (진입 후보 B)
        Vv = [float(x) for x in rt["Volume"]]
        _cv = _cpv = 0.0; Wm = []
        for i in range(len(C)):
            tp = (H[i] + L[i] + C[i]) / 3
            _cv += Vv[i]; _cpv += tp * Vv[i]
            Wm.append(_cpv / _cv if _cv else tp)
        # 3종 기준선 각각의 커버율·진입가
        tfs = {}
        live_day = (today == dt.datetime.now(NY).date())
        for tf, idx in GAP_TFS.items():
            i = min(idx, len(C) - 1)
            cx = C[i]
            cv = ((op - cx) / (op - pcl)) if sgn > 0 else ((cx - op) / abs(op - pcl))
            # 기준 시각 전에는 판정하지 않는다 (진행 중인 봉 값으로 09:40~09:44에 조기 진입하던 문제)
            t_ref = dt.datetime.strptime(GAP_TF_TIME[tf], "%H:%M").time()
            rdy = len(C) > idx and (not live_day or now_t >= t_ref)
            # 기준선 이후 VWAP 중간선 역방향 터치 지점
            vw_px = None
            for j in range(i, len(C)):
                if (H[j] >= Wm[j]) if sgn > 0 else (L[j] <= Wm[j]):
                    vw_px = round(Wm[j], 2); break
            tfs[tf] = dict(cover=round(cv, 2), entry=round(cx, 2), ready=rdy,
                           ok=(rdy and GAP_COVER_MIN <= cv < GAP_COVER_MAX),
                           over=(rdy and cv >= GAP_COVER_MAX),
                           room=round(abs(pcl - cx) / cx * 100, 3),
                           vw_entry=vw_px,
                           vw_room=(round(abs(pcl - vw_px) / vw_px * 100, 3) if vw_px else None))
        idx1h = min(11, len(C) - 1)
        c1h = C[idx1h]
        cover = tfs["1h"]["cover"]
        ready = tfs["1h"]["ready"]
        # 갭필 도달 여부 + 도달 후 극점(트레일링용)
        # (화면 표시용) 09:45 판정 이후 봉부터 본다. 포지션별 판정은 gap_fill_since()가 진입 시각 기준으로 따로 한다.
        gfilled = False; gext = None
        for i in range(min(GAP_TFS["15m"] + 1, len(C) - 1), len(C)):
            if (L[i] <= pcl) if sgn > 0 else (H[i] >= pcl):
                gfilled = True
                gext = min(L[i:]) if sgn > 0 else max(H[i:])
                break
        # 되돌림 진입 후보: 눌림 후 50% 재회복 지점
        ext = min(L) if sgn > 0 else max(H)
        r50 = ext + (op - ext) * 0.5

        # VWAP 밴드 터치 추적 (역방향 밴드 = 되돌림 진입 자리)
        V = [float(x) for x in rt["Volume"]]
        T = [t.strftime("%H:%M") for t in rt.index]
        cpv = cv = cpv2 = 0.0; band_hit = None; band_px = None; band_t = None
        for i in range(len(C)):
            tp = (H[i] + L[i] + C[i]) / 3
            cpv += tp * V[i]; cv += V[i]; cpv2 += tp * tp * V[i]
            w = cpv / cv if cv else tp
            sd = math.sqrt(max(cpv2 / cv - w * w, 0.0)) if cv else 0.0
            if band_hit is None and sd > 1e-9 and i >= 1:
                lvl = w + sd if sgn > 0 else w - sd     # 갭업=숏이면 상단에서 진입
                if (H[i] >= lvl) if sgn > 0 else (L[i] <= lvl):
                    band_hit, band_px, band_t = i, round(lvl, 2), T[i]

        # MFE: 진입(시가) 기준 최대 유리 지점과 그 시각
        best = 0.0; best_t = None; best_px = None
        for i in range(len(C)):
            fav = (op - L[i]) if sgn > 0 else (H[i] - op)
            if fav > best:
                best = fav; best_t = T[i]; best_px = round(L[i] if sgn > 0 else H[i], 2)

        ok = ready and cover >= GAP_COVER_MIN
        trail_px = None
        if gfilled and gext is not None:
            trail_px = round(gext * (1 + GAP_TRAIL/100) if sgn > 0
                             else gext * (1 - GAP_TRAIL/100), 2)
        return dict(date=str(today), orh=round(H[0], 2), orl=round(L[0], 2),
                    state=("ACTIVE" if ok else ("WAIT" if not ready else "LOW_COVER")),
                    gap=round(gp, 3), dir=("숏" if sgn > 0 else "롱"),
                    sgn=sgn, prev_close=round(pcl, 2), open=round(op, 2),
                    entry=round(c1h, 2), target=round(pcl, 2),
                    room=round(abs(pcl - c1h) / c1h * 100, 3),
                    cover=round(cover, 2), r50=round(r50, 2), cur=round(cur, 2),
                    filled=gfilled, trail=trail_px, tfs=tfs,
                    band_px=band_px, band_t=band_t,
                    band_room=(round(abs(pcl - band_px) / band_px * 100, 3) if band_px else None),
                    mfe=round(best / op * 100, 3), mfe_t=best_t, mfe_px=best_px)
    except Exception as e:
        import traceback
        print(f"  갭 신호 계산 실패: {e}")
        return dict(state="ERR", msg=f"{type(e).__name__}: {e}"[:180])


def gap_fill_since(df, today, at_hm, sgn, target):
    """포지션별 갭필 판정: '진입 시각 이후' 5분봉만으로 전일 종가 도달 여부와 트레일 기준가를 계산.
    반환 (filled, trail_px, fill_bar_time). sgn>0 = 갭업(숏/풋, 타깃이 아래)."""
    try:
        m0 = int(at_hm[:2]) * 60 + int(at_hm[3:5])
        m0 = (m0 // 5) * 5 if (m0 % 5) < 2 else (m0 // 5 + 1) * 5     # 진입 직후 봉부터
        t0 = dt.time(m0 // 60, m0 % 60)
        rt = df[(df.index.date == today) & (df.index.time >= t0) & (df.index.time < dt.time(16, 0))]
        H = [float(x) for x in rt["High"]]; L = [float(x) for x in rt["Low"]]
        for i in range(len(H)):
            if (L[i] <= target) if sgn > 0 else (H[i] >= target):
                ext = min(L[i:]) if sgn > 0 else max(H[i:])
                tp = ext * (1 + GAP_TRAIL / 100) if sgn > 0 else ext * (1 - GAP_TRAIL / 100)
                return True, round(tp, 2), rt.index[i].strftime("%H:%M")
    except Exception as e:
        print(f"  갭필 판정 실패: {type(e).__name__}: {e}")
    return False, None, None


def _bsm(fl, S, K, tau, iv, r=0.043):
    if tau <= 0 or iv <= 0:
        return max(0.0, (S - K) if fl == "c" else (K - S))
    from statistics import NormalDist
    nd = NormalDist()
    d1 = (math.log(S / K) + (r + iv * iv / 2) * tau) / (iv * math.sqrt(tau))
    d2 = d1 - iv * math.sqrt(tau)
    if fl == "c":
        return S * nd.cdf(d1) - K * math.exp(-r * tau) * nd.cdf(d2)
    return K * math.exp(-r * tau) * nd.cdf(-d2) - S * nd.cdf(-d1)


def _tau_years(t, lag_min=0):
    h = t.hour + t.minute / 60 + t.second / 3600 - lag_min / 60
    c = session_close(t) if hasattr(t, "date") else dt.time(16, 0)
    return max(c.hour + c.minute / 60 - h, 0.02) / 24 / 365


def base_iv_today(log, dstr):
    """QQQ 0DTE 기준 IV: VXN 시가(하루 1회 조회·캐시). 실패하면 VIX 시가×1.15, 그것도 없으면 20%."""
    c = log.get("iv_base")
    if c and c.get("d") == dstr and c.get("v"):
        return c["v"]
    v, src = None, "VXN"
    today_ = dt.datetime.now(NY).date()
    try:                                   # 1분봉 당일 첫 봉 시가 — 일봉은 개장 15~20분 뒤에야 당일로 떠서 09:45에 못 씀
        m = yf.Ticker("^VXN").history(period="1d", interval="1m")[["Open"]].dropna()
        if len(m) and m.index[0].date() == today_:
            v, src = round(float(m["Open"].iloc[0]) / 100, 4), "VXN(1분 첫 봉)"
    except Exception as e:
        print(f"  VXN 1분봉 조회 실패: {type(e).__name__}: {e}")
    if not v:
        try:
            h = yf.Ticker("^VXN").history(period="5d")[["Open"]].dropna()
            if len(h) and h.index[-1].date() == today_:
                v = round(float(h["Open"].iloc[-1]) / 100, 4)
            elif len(h):
                print(f"  VXN 일봉 마지막 날짜 {h.index[-1].date()} ≠ 오늘 — 대체값 사용")
        except Exception as e:
            print(f"  VXN 조회 실패: {type(e).__name__}: {e}")
    if v:
        log["iv_base"] = dict(d=dstr, v=v, src=src)
        return v
    lvl = (log.get("vixchg") or {}).get("lvl") if (log.get("vixchg") or {}).get("d") == dstr else None
    return round((lvl or 17.4) * 1.15 / 100, 4)             # 캐시하지 않음 — 다음 실행에서 VXN 재시도


def _piv(pos, fallback):
    """포지션의 모델 IV — 진입 때 쓴 값을 끝까지 쓴다 (진입·청산 IV가 달라 손익이 부풀던 문제, 2026-11-02 수정)."""
    return (pos or {}).get("iv_m") or fallback


def rt_premium(side, strike, now, spot_now, base_iv):
    """실시간 기초가격으로 계산한 모델 프리미엄 (야후 호가가 10~15분 지연이라 따로 계산). 실패하면 None."""
    try:
        return round(_bsm("c" if side == "call" else "p", float(spot_now), float(strike),
                          _tau_years(now), base_iv), 2)
    except Exception as e:
        print(f"  실시간 프리미엄 추정 실패: {type(e).__name__}: {e}")
        return None


def _net_settlement(entry, exit_mark):
    pct = round(max((exit_mark / entry - 1) * 100 - RT_SPREAD, -100.0), 1)
    ex = round(entry * (1 + pct / 100), 2)
    return ex, pct, round((ex - entry) * 100, 2)


def settle_prices(pos, quote_now, now, spot_now, base_iv, side=None, tp1=None):
    """청산가·손익. basis='rt' 포지션은 실시간 기초가 모델(스프레드 반영, recon과 같은 식)로,
    그 외(예전 포지션)는 야후 호가로 계산. 반환 (청산 프리미엄, 손익%, 계약당 $, 호가 기준 참고 필드)."""
    p0 = pos["premium"]
    side = side or pos.get("opt_side") or "call"
    q = dict(exit_premium_q=quote_now)
    if pos.get("premium_q") and quote_now and quote_now > 0:
        q["pnl_q"] = round((quote_now / pos["premium_q"] - 1) * 100, 1)
    m = rt_premium(side, pos["strike"], now, spot_now, base_iv) if pos.get("basis") == "rt" else None
    if m is None:
        ex = quote_now if (quote_now and quote_now > 0) else p0
        return ex, round((ex / p0 - 1) * 100, 1), round((ex - p0) * 100, 2), q
    if tp1:
        m = 0.5 * tp1 + 0.5 * m
    ex, pct, per = _net_settlement(p0, m)
    return ex, pct, per, q


def calibrated_iv(symbol, vix_open):
    """VIX 지수 포인트를 연율 IV로 환산한다. 누락된 시가는 대체하지 않는다."""
    if symbol not in IV_CAL or isinstance(vix_open, bool) or not isinstance(vix_open, (int, float)):
        return None
    if not math.isfinite(vix_open) or vix_open <= 0:
        return None
    return vix_open * IV_CAL[symbol] / 100


def shadow_entry(symbol, vix_open, side, strike, when, spot):
    iv = calibrated_iv(symbol, vix_open)
    if iv is None:
        return {}
    premium = rt_premium(side, strike, when, spot, iv)
    if premium is None or not math.isfinite(premium) or premium <= 0:
        return {}
    return dict(cal_iv=iv, cal_premium=premium, cal_version=IV_CAL_VERSION)


def _shadow_mark(pos, when, spot):
    if pos.get("cal_iv") is None:
        return None
    side = pos.get("opt_side") or pos.get("side") or "call"
    mark = rt_premium(side, pos["strike"], when, spot, pos["cal_iv"])
    return mark if mark is not None and math.isfinite(mark) else None


def shadow_tp1(pos, when, spot):
    mark = _shadow_mark(pos, when, spot)
    return {"cal_tp1_prem": mark} if mark is not None else {}


def shadow_exit(pos, when, spot):
    """진입 때 저장한 IV로 같은 청산을 재평가한다. 중간 청산은 실제 발생한 경우만 반영한다."""
    if not pos.get("cal_premium"):
        return {}
    mark = _shadow_mark(pos, when, spot)
    if mark is None:
        return {}
    if pos.get("tp1_prem"):
        tp1 = pos.get("cal_tp1_prem")
        if tp1 is None:
            return {}
        mark = 0.5 * tp1 + 0.5 * mark
    ex, pct, per = _net_settlement(pos["cal_premium"], mark)
    return dict(cal_exit_premium=ex, cal_pnl_pct=pct, cal_per_contract=per)


# ───────────────────────── 놓친 폴링 따라잡기 ─────────────────────────
# 앱이 멈췄다가 다시 깨어났을 때(2026-10-06: 배포 잡이 걸려 26시간 정지, 포지션이 열린 채 다음 날로 넘어감)
# 열려 있던 포지션을 '지금 가격'으로 청산하면 안 된다. 놓친 5분 폴링을 그날 봉으로 재생해서
# 규칙상 청산됐어야 할 시각·가격으로 처리한다 (recon과 같은 5분 폴링 규칙: 폴링가 = 봉 마감가, 옵션가 = 모델가).
CATCH_TAG = "·청산소급"


def _iv_for(log, dstr, now):
    if dstr == str(now.date()):
        return base_iv_today(log, dstr)
    c = log.get("iv_base") or {}
    if c.get("d") == dstr and c.get("v"):
        return c["v"]
    vc = log.get("vixchg") or {}
    if vc.get("d") == dstr and vc.get("lvl"):
        return round(vc["lvl"] * 1.15 / 100, 4)
    return 0.20


def _missed_polls(g, d, start, last_poll, now):
    """d일 5분봉 중 '봉 마감 시각 = 앱이 놓친 폴링 시각'인 것들 [(시각, 봉 마감가)] — 시간순.
    정상 가동 중에는 비어 있다 (직전 폴링 +150초 이후 ~ 지금 -240초 이전에 끝난 봉만 놓친 것으로 본다)."""
    lo = start if (last_poll is None or last_poll < start) else last_poll
    lo = lo + dt.timedelta(seconds=150)
    hi = (now - dt.timedelta(seconds=240)) if d == now.date() \
        else dt.datetime(d.year, d.month, d.day, 16, 0, tzinfo=NY)
    out = []
    day = g[(g.index.date == d) & (g.index.time >= dt.time(9, 30)) & (g.index.time < dt.time(16, 0))]
    for ts, c in zip(day.index, day["Close"]):
        T = ts.to_pydatetime() + dt.timedelta(minutes=5)
        if lo < T <= hi:
            out.append((T, float(c)))
    return out


def _replay_poll(log, kind, tr, pos, g, d, T, cur, iv):
    """놓친 폴링 한 번을 재생. 청산되면 True."""
    hm = T.strftime("%H:%M")
    upto = g[g.index < T]                                    # T까지 끝난 봉만
    if kind == "l3":
        st, _, _ = session_state(upto)
        if st is None:
            return False
        px, w, s_ = st["px"], st["vwap"], st["sd"]
        cm = rt_premium("call", pos["strike"], T, px, iv)
        _mfe = (px / pos["entry_px"] - 1) * 100
        if _mfe > pos.get("mfe", -99):
            pos["mfe"], pos["mfe_t"] = round(_mfe, 3), hm
        if cm and cm > 0:
            _pm = (cm / pos["premium"] - 1) * 100
            if _pm > pos.get("mfe_prem", -99):
                pos["mfe_prem"], pos["mfe_prem_t"] = round(_pm, 1), hm
            if not pos.get("tp1_prem") and px >= w:
                pos["tp1_prem"], pos["tp1_time"] = cm, hm
                with shadow_guard("shadow_tp1"):
                    pos.update(shadow_tp1(pos, T, px))
        reason = None
        if px <= pos.get("stop_px", 0):
            reason = "STOP(당일저점)" if not pos.get("tp1_prem") else "STOP_AFTER_TP1"
        elif pos.get("tp1_prem") and s_ > 1e-9 and px >= w + s_:
            reason = "RUNNER(+1σ)"
        elif T.time() >= l3_timecut(pos["date"]):
            reason = f"CUTOFF({l3_timecut(pos['date']).strftime('%H:%M')})"
        if not reason:
            return False
        reason += CATCH_TAG
        eff, pct, usd, _qf = settle_prices(dict(pos, basis="rt"), None, T, px, iv, side="call",
                                           tp1=pos.get("tp1_prem"))
        _books = log.setdefault("l3_books", {})
        for _k, _nc in (pos.get("contracts") or {}).items():
            if _nc < 1:
                continue
            _bk = _books.setdefault(_k, dict(cap=CAPITAL_START, trades=[]))
            _u = round((eff - pos["premium"]) * 100 * _nc, 2)
            _bk["cap"] = round(_bk["cap"] + _u, 2)
            _bk["trades"].append(dict(d=pos["date"], nc=_nc, usd=_u, pct=pct, res=reason))
        rec = dict(pos)
        rec.update(exit_time=hm, exit_px=round(px, 2), exit_premium=cm, eff_exit=eff,
                   pnl_pct=pct, pnl_usd=usd, reason=reason, catchup=True)
        rec.update(_qf)
        with shadow_guard("shadow_exit"):
            rec.update(shadow_exit(pos, T, px))
        log.setdefault("trades", []).append(rec)
        log["open"] = None
        print(f"  [3층] 따라잡기 청산 {pos['date']} {hm} {reason} {pct:+.1f}%")
        notify(f"3층 종료 QQQ {pos['strike']:.0f}C {pct:+.1f}%", f"{reason} · {hm} (소급)",
               ["white_check_mark" if pct > 0 else "x"])
        return True

    sgn = pos["sgn"]
    long_ = pos.get("opt_side") == "call"
    adv = ((cur - pos["entry"]) if long_ else (pos["entry"] - cur)) / pos["entry"] * 100
    if adv > pos.get("mfe", 0.0):
        pos["mfe"], pos["mfe_t"] = round(adv, 3), hm
    _m = rt_premium(pos["opt_side"], pos["strike"], T, cur, iv)
    if _m and _m > 0:
        _p = (_m / pos["premium"] - 1) * 100
        if _p > pos.get("mfe_prem", -99):
            pos["mfe_prem"], pos["mfe_prem_t"] = round(_p, 1), hm
    res = None
    if kind == "mom":
        et = dt.time(int(pos["at"][:2]), int(pos["at"][3:5]))
        rt2 = upto[(upto.index.date == d) & (upto.index.time >= et)]
        if len(rt2):
            bx = float(rt2["High"].max()) if sgn > 0 else float(rt2["Low"].min())
            pos["ext"] = max(pos["ext"], bx) if sgn > 0 else min(pos["ext"], bx)
        tpx = pos["ext"] * (1 - MOM_TRAIL / 100) if sgn > 0 else pos["ext"] * (1 + MOM_TRAIL / 100)
        pos["trail_px"] = round(tpx, 2)
        if (cur <= pos["or_stop"]) if sgn > 0 else (cur >= pos["or_stop"]):
            res = "STOP(OR)"
        elif (cur <= tpx) if sgn > 0 else (cur >= tpx):
            res = "TRAIL"
        strat = "모멘텀"
    else:
        _gf, _gtrail, _gft = gap_fill_since(upto, d, pos["at"], sgn, pos["target"])
        if not pos["filled"] and _gf:
            pos["filled"], pos["fill_t"] = True, _gft
        if kind == "gap_take" and pos["filled"]:
            res = "TAKE"
        elif not pos["filled"] and T.time() >= gap_timecut(pos["date"]):
            res = "TIMECUT"
        elif pos["filled"] and _gtrail and ((cur >= _gtrail) if sgn > 0 else (cur <= _gtrail)):
            res = "TRAIL"
        strat = "갭필"
    if res is None and T.time() >= cut_time(T):
        res = "CUT"
    if res is None and T.time() >= eod_time(T):
        res = "EOD"
    if not res:
        return False
    res += CATCH_TAG
    ex, pct, per, _qf = settle_prices(dict(pos, basis="rt"), None, T, cur, iv)
    for k, nc in pos["contracts"].items():
        bk = tr["books"].setdefault(k, dict(cap=GAP_CAPITAL, trades=[]))
        if nc < 1:
            bk["trades"].append(dict(d=pos["date"], nc=0, usd=0.0, pct=0.0, res="SKIP_FUND"))
            continue
        usd = round(per * nc, 2)
        bk["cap"] = round(bk["cap"] + usd, 2)
        bk["trades"].append(dict(d=pos["date"], nc=nc, usd=usd, pct=pct, res=res))
    rec = dict(pos)
    rec.update(res=res, exit=round(cur, 2), exit_at=hm, exit_premium=ex, pnl_pct=pct,
               per_contract=per, ux=round(adv, 3), catchup=True)
    rec.update(_qf)
    with shadow_guard("shadow_exit"):
        rec.update(shadow_exit(pos, T, cur))
    if pos.get("comb") is not None:
        comb_settle(comb_state(log), rec, per, strat)
    tr["trades"].append(rec)
    tr["open"] = None
    print(f"  [{strat}] 따라잡기 청산 {pos['date']} {hm} {res} {pct:+.1f}% 기초 {adv:+.3f}%")
    return True


def catch_up(log, df, now):
    """열린 포지션마다 놓친 폴링을 재생. 반환: 따라잡기로 청산한 건수. (df=None이면 필요할 때만 조회)"""
    plist = []
    for tk, tr in (log.get("gap_tracks") or {}).items():
        p = tr.get("open")
        if p and p.get("res") is None:
            plist.append(("gap_take" if tk.endswith("|take") else "gap", tk, tr, p))
    mtr = log.get("mom_track") or {}
    if mtr.get("open") and mtr["open"].get("res") is None:
        plist.append(("mom", "모멘텀", mtr, mtr["open"]))
    if log.get("open"):
        plist.append(("l3", "3층", None, log["open"]))
    nv2 = 0
    try:
        nv2 = v2_catch_up(log, now)
    except Exception as e:
        print(f"  따라잡기 실패(갭v2): {type(e).__name__}: {e}")
    if not plist:
        return nv2
    lp = None
    try:
        lp = dt.datetime.fromisoformat(log["last_poll"])
    except Exception:
        pass
    if df is None:
        df = intraday()
    long_df, n = None, 0
    for kind, key, tr, pos in plist:
        try:
            d = dt.date.fromisoformat(pos["date"])
            g = df
            have = sorted({x for x in g.index.date if x <= d})
            if d not in have or (kind == "l3" and len(have) < 2):   # 3일치 밖 (3층은 전일 봉도 필요)
                if long_df is None:
                    long_df = intraday("60d")
                g = long_df
            hm = pos.get("found_at") or pos.get("at") or pos.get("entry_time")
            start = dt.datetime(d.year, d.month, d.day, int(hm[:2]), int(hm[3:5]), tzinfo=NY)
            polls = _missed_polls(g, d, start, lp, now)
            if not polls:
                continue
            iv = pos.get("iv_m") or _iv_for(log, pos["date"], now)
            print(f"  따라잡기 {key}: {pos['date']} 놓친 폴링 {len(polls)}회 ({polls[0][0].strftime('%H:%M')}~{polls[-1][0].strftime('%H:%M')})")
            for T, cur in polls:
                if _replay_poll(log, kind, tr, pos, g, d, T, cur, iv):
                    n += 1
                    break
        except Exception as e:
            print(f"  따라잡기 실패({key}): {type(e).__name__}: {e}")
    return n + nv2


# ───────────────────────── 병렬 비교 트랙 (15m|take, 15m|1m) ─────────────────────────
# 진입·계약은 챔피언(15m|now)과 같고 청산만 다르다.
#  15m|take: 갭을 메운 것이 보이는 폴링에서 바로 청산 (트레일 없음)
#  15m|1m  : 1분봉으로 필·트레일 판정 — 워크플로가 포지션이 열린 동안 60초마다 --fast로 부른다
def intraday_1m():
    df = yf.Ticker(TICKER).history(period="1d", interval="1m")
    if df is None or df.empty:
        raise ValueError("1분봉 없음")
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
    try:
        df.index = df.index.tz_convert(NY)
    except Exception:
        pass
    return df[(df.index.time >= dt.time(9, 30)) & (df.index.time < dt.time(16, 0))]


def _settle_extra(tr, tk, pos, res, cur, now, iv):
    ex, pct, per, _qf = settle_prices(pos, None, now, cur, iv)
    long_ = pos.get("opt_side") == "call"
    ux = ((cur - pos["entry"]) if long_ else (pos["entry"] - cur)) / pos["entry"] * 100
    for k, nc in pos["contracts"].items():
        bk = tr["books"].setdefault(k, dict(cap=GAP_CAPITAL, trades=[]))
        if nc < 1:
            bk["trades"].append(dict(d=pos["date"], nc=0, usd=0.0, pct=0.0, res="SKIP_FUND"))
            continue
        usd = round(per * nc, 2)
        bk["cap"] = round(bk["cap"] + usd, 2)
        bk["trades"].append(dict(d=pos["date"], nc=nc, usd=usd, pct=pct, res=res))
    rec = dict(pos)
    rec.update(res=res, exit=round(cur, 2), exit_at=now.strftime("%H:%M"), exit_premium=ex,
               pnl_pct=pct, per_contract=per, ux=round(ux, 3))
    rec.update(_qf)
    with shadow_guard("shadow_exit"):
        rec.update(shadow_exit(pos, now, cur))
    tr["trades"].append(rec)
    tr["open"] = None
    print(f"  [갭/{tk}] 청산 {res} {pct:+.1f}% 기초 {ux:+.3f}%")


def manage_extra(log, df, now, base_iv, gsig, nstr, df1m=None, only=None):
    """병렬 트랙 관리. 반환: 청산 건수."""
    tracks = log.get("gap_tracks") or {}
    hm = now.strftime("%H:%M")
    n = 0
    for xem in GAP_EXTRA:
        if only and xem != only:
            continue
        tk = f"15m|{xem}"
        tr = tracks.get(tk) or {}
        pos = tr.get("open")
        if not pos or pos.get("res") is not None or pos.get("date") != nstr:
            continue
        if pos.get("found_at") == hm:
            continue                                   # 진입 직후 같은 실행에서는 판정 보류
        iv = _piv(pos, base_iv)
        sgn = pos["sgn"]
        d0 = dt.date.fromisoformat(pos["date"])
        gtrail = None
        if xem == "take":
            if df is None:
                continue
            cur = (gsig or {}).get("cur") or float(df["Close"].iloc[-1])
            gf, _, gft = gap_fill_since(df, d0, pos["at"], sgn, pos["target"])
        else:
            if df1m is None:
                try:
                    df1m = intraday_1m()
                except Exception as e:
                    print(f"  1분봉 조회 실패: {type(e).__name__}: {e}")
                    continue
            cur = float(df1m["Close"].iloc[-1])
            gf, gtrail, gft = gap_fill_since(df1m, d0, pos["at"], sgn, pos["target"])
        if not pos["filled"] and gf:
            pos["filled"], pos["fill_t"] = True, gft
        long_ = pos.get("opt_side") == "call"
        adv = ((cur - pos["entry"]) if long_ else (pos["entry"] - cur)) / pos["entry"] * 100
        if adv > pos.get("mfe", 0.0):
            pos["mfe"], pos["mfe_t"] = round(adv, 3), hm
        _m = rt_premium(pos["opt_side"], pos["strike"], now, cur, iv)
        if _m and _m > 0 and (_m / pos["premium"] - 1) * 100 > pos.get("mfe_prem", -99):
            pos["mfe_prem"], pos["mfe_prem_t"] = round((_m / pos["premium"] - 1) * 100, 1), hm
        if xem == "1m" and pos["filled"]:
            pos["trail_px"] = gtrail
        res = None
        if xem == "take" and pos["filled"]:
            res = "TAKE"
        elif xem == "1m" and pos["filled"] and gtrail and ((cur >= gtrail) if sgn > 0 else (cur <= gtrail)):
            res = "TRAIL(1분)"
        elif not pos["filled"] and now.time() >= gap_timecut(pos["date"]):
            res = "TIMECUT"
        elif now.time() >= cut_time(now):
            res = "CUT"
        if res is None and now.time() >= eod_time(now):
            res = "EOD"
        if res:
            _settle_extra(tr, tk, pos, res, cur, now, iv)
            n += 1
    return n


def fast_has():
    """1분 확인 루프를 계속 돌릴지: 오늘 연 15m|1m 포지션이 열려 있고 14:06 전."""
    log = load_log()
    now = dt.datetime.now(NY)
    p = ((log.get("gap_tracks") or {}).get("15m|1m") or {}).get("open")
    return bool(p and p.get("res") is None and p.get("date") == str(now.date()) and now.time() < FAST_CUT)


def fast_main():
    now = dt.datetime.now(NY)
    log = load_log()
    n = 0
    try:
        n = manage_extra(log, None, now, (log.get("iv_base") or {}).get("v") or 0.20, None,
                         str(now.date()), only="1m")
        save_log(log)
        print(f"  1분 확인 {now.strftime('%H:%M:%S')} · 청산 {n}건")
    except Exception as e:
        print(f"  1분 확인 실패: {type(e).__name__}: {e}")
    if n:
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(render(log, None))


# ───────────────────────── 갭필 v2 (QQQ 우선 · SPY 보조, 병렬 비교) ─────────────────────────
def v2_state(log):
    return log.setdefault(V2_KEY, dict(open=None, trades=[], books={}, done={}, days={}))


def prev_range(df):
    """전일 정규장 고저폭 (rv 분모)."""
    days = sorted(set(df.index.date))
    if len(days) < 2:
        return None
    p = df[df.index.date == days[-2]]
    return float(p["High"].max()) - float(p["Low"].min())


def v2_check(tk, g, df, vchg, d=None):
    """09:45 판정. 반환 dict(ok, wait, why, gap, cover, rv, side, entry, target)."""
    out = dict(tk=tk, ok=False, wait=False, why="", gap=None, cover=None, rv=None)
    if not g or g.get("state") == "ERR":
        out.update(why="데이터 조회 실패", wait=True); return out
    out["gap"] = g.get("gap")
    if g.get("state") == "NO_GAP":
        out["why"] = f"갭 {g['gap']:+.2f}% — {gap_floor(d) if d else GAP_MIN:.1f}~1.5% 밖"; return out
    if d and g.get("gap") is not None and abs(g["gap"]) < gap_floor(d):
        out["why"] = f"갭 {g['gap']:+.2f}% — {gap_floor(d):.1f}% 미만"; return out
    info = (g.get("tfs") or {}).get("15m") or {}
    out.update(cover=info.get("cover"), entry=info.get("entry"), target=g.get("target"),
               side=("put" if g["sgn"] > 0 else "call"))
    pr = prev_range(df) if df is not None else None
    if pr and info.get("entry"):
        out["rv"] = round(abs(g["target"] - info["entry"]) / pr, 3)
    if not info.get("ready"):
        out.update(why="09:45 판정 대기", wait=True); return out
    if info.get("over"):
        out["why"] = "09:45 전에 이미 메움"; return out
    if not info.get("ok"):
        out["why"] = f"커버 {info['cover']:.2f} — 0.40 미만"; return out
    if vchg is not None and abs(vchg) >= GAP_VIX_SKIP:
        out["why"] = f"VIX 개장변화 {vchg:+.1f}% — 5% 이상"; return out
    if not (d and new_rules(d)) and out["side"] == "call" and (out["rv"] is None or out["rv"] >= V2_CALL_RV):
        out["why"] = f"콜인데 rv {out['rv'] if out['rv'] is not None else '?'} — 0.20 이상"; return out
    out.update(ok=True, why="조건 충족")
    return out


def official_prev_close(log, tk, dstr):
    """공식 전일 종가 (일봉, 배당 조정 없음). 5분봉 마지막 값은 종가 경매가 빠져 수십 센트씩 다를 수 있다
    (2026-10-01 SPY: 5분봉 762.36 vs 공식 762.63 → 메움 판정 시각이 달라짐). 하루 한 번 조회·캐시."""
    c = (log.get(V2_KEY) or {}).get("pc") or {}
    if c.get("d") == dstr and c.get(tk):
        return c[tk]
    try:
        h = yf.Ticker(tk).history(period="5d", interval="1d", auto_adjust=False)[["Close"]].dropna()
        today_ = dt.date.fromisoformat(dstr)
        h = h[[x.date() < today_ for x in h.index]]
        if len(h):
            v = round(float(h["Close"].iloc[-1]), 2)
            st_ = v2_state(log).setdefault("pc", {})
            if st_.get("d") != dstr:
                st_.clear(); st_["d"] = dstr
            st_[tk] = v
            return v
    except Exception as e:
        print(f"  {tk} 공식 종가 조회 실패: {type(e).__name__}: {e}")
    return None


def v2_iv(tk, base_iv, log, dstr):
    if tk == "QQQ":
        return base_iv
    vc = log.get("vixchg") or {}
    if vc.get("d") == dstr and vc.get("lvl"):
        return round(vc["lvl"] / 100, 4)                 # SPY: VIX 시가 × 1.0 (백테스트 스펙)
    return round(base_iv / 1.15, 4)


def v2_settle(tr, pos, res, px, when, iv, catchup=False):
    ex, pct, per, _qf = settle_prices(dict(pos, basis="rt"), None, when, px, iv)
    long_ = pos.get("opt_side") == "call"
    ux = ((px - pos["entry"]) if long_ else (pos["entry"] - px)) / pos["entry"] * 100
    for k, nc in pos["contracts"].items():
        bk = tr["books"].setdefault(k, dict(cap=V2_CAPITAL, trades=[]))
        if nc < 1:
            bk["trades"].append(dict(d=pos["date"], nc=0, usd=0.0, pct=0.0, res="SKIP_FUND"))
            continue
        usd = round(per * nc, 2)
        bk["cap"] = round(bk["cap"] + usd, 2)
        bk["trades"].append(dict(d=pos["date"], nc=nc, usd=usd, pct=pct, res=res))
    rec = dict(pos)
    rec.update(res=res + (CATCH_TAG if catchup else ""), exit=round(px, 2), exit_at=when.strftime("%H:%M"),
               exit_premium=ex, pnl_pct=pct, per_contract=per, ux=round(ux, 3))
    if catchup:
        rec["catchup"] = True
    with shadow_guard("shadow_exit"):
        rec.update(shadow_exit(pos, when, px))
    tr["trades"].append(rec)
    tr["open"] = None
    print(f"  [갭v2/{pos['tk']}] 청산 {rec['res']} {pct:+.1f}% 기초 {ux:+.3f}%")
    ko = {"TAKE": "메움 즉시 청산", "LIMIT": "전일 종가 지정가", "TIMECUT": f"{gap_timecut(pos['date']):%H:%M} 미필 정리",
          "CUT": "14:00 마감", "EOD": "장 마감"}.get(res, res)
    usd = " · ".join(f"{k}% {'+' if per * nc >= 0 else '-'}${abs(per * nc):,.0f}"
                     for k, nc in sorted(pos["contracts"].items(), key=lambda x: int(x[0])) if nc)
    notify(f"갭필 종료 {pos['tk']} {pos['strike']:.0f}{'P' if pos['opt_side'] == 'put' else 'C'} {pct:+.1f}%",
           f"{ko} · {pos['at']}→{when.strftime('%H:%M')}" + (" (소급)" if catchup else "")
           + (f"\n{usd}" if usd else ""),
           ["white_check_mark" if pct > 0 else "x"])


def v2_decide(pos, filled, cur, t):
    """청산 판정. 반환 (res, 청산 기준 기초가) 또는 (None, None)."""
    if filled:
        if pos["opt_side"] == "put":
            return "TAKE", cur
        return "LIMIT", pos["target"]
    if t >= gap_timecut(pos["date"]):
        return "TIMECUT", cur
    d = dt.date.fromisoformat(pos["date"])
    if t >= cut_time(d):
        return "CUT", cur
    if t >= eod_time(d):
        return "EOD", cur
    return None, None


def v2_step(log, now, dstr, nstr, is_today, vchg, base_iv, dfs, gsigs):
    tr = v2_state(log)
    hm = now.strftime("%H:%M")
    # ── 판정·진입 (09:45 + 유예 4분 안에서만) ──
    checks = {tk: v2_check(tk, gsigs.get(tk), dfs.get(tk), vchg, dstr) for tk in v2_tickers(dstr)}
    tr["live"] = dict(d=dstr, at=hm, checks=checks)
    if is_today and tr["open"] is None and tr["done"].get(dstr) is None:
        ref = dt.datetime.strptime(GAP_TF_TIME["15m"], "%H:%M")
        late = (now.hour * 60 + now.minute) - (ref.hour * 60 + ref.minute) > GAP_ENTRY_GRACE
        pick = None
        for tk in v2_tickers(dstr):
            c = checks[tk]
            if c["wait"] and not late:
                break                                   # 우선순위 종목이 아직 판정 전이면 기다린다
            if c["ok"]:
                pick = tk; break
        # 09:45 전에는 확정하지 않는다 — 개장 직후 봉 값이 나중에 고쳐지는 일이 있다
        # (2026-11-05: 09:35에 QQQ 갭 -1.55%로 '범위 밖' 확정, 실제 갭은 -1.28%)
        at_ref = now.time() >= dt.datetime.strptime(GAP_TF_TIME["15m"], "%H:%M").time()
        decided = (at_ref and (pick is not None or all(not checks[t]["wait"] for t in v2_tickers(dstr)))) or late
        if decided:
            day = dict(at=hm, pick=None, **checks)
            if pick and late:
                day["why"] = f"늦은 발견({hm}) — 진입 안 함"
                pick = None
            if pick:
                c = checks[pick]; g = gsigs[pick]
                side = c["side"]; ep = c["entry"]
                iv = v2_iv(pick, base_iv, log, dstr)
                opt = itm_opt(ep, today_expiry(now.date()), side, 1e9, sym=pick, **itm_kw(dstr))
                strike = opt["strike"] if opt else float(round(ep * (1 + itm_frac(dstr) if side == "put" else 1 - itm_frac(dstr))))
                prem = rt_premium(side, strike, now, g["cur"], iv) or (opt or {}).get("premium")
                if prem and prem > 0:
                    cost = prem * 100
                    ent = {}
                    for f in V2_SIZES:
                        k = str(int(round(f * 100)))
                        bk = tr["books"].setdefault(k, dict(cap=V2_CAPITAL, trades=[]))
                        ent[k] = int((bk["cap"] * f) // cost)
                    tr["open"] = dict(date=dstr, tk=pick, dir=g["dir"], sgn=g["sgn"], gap=g["gap"],
                                      cover=c["cover"], rv=c["rv"], entry=ep, target=c["target"],
                                      at=GAP_TF_TIME["15m"], found_at=hm, opt_side=side, strike=strike,
                                      premium=prem, premium_q=(opt or {}).get("premium"), basis="rt",
                                      spot_rt=g["cur"], iv_m=iv, contracts=ent,
                                      exit_rule=("메우면 바로 청산" if side == "put" else "전일 종가 지정가"),
                                      rules=rules_tag(dstr),
                                      filled=False, fill_t=None, mfe=0.0, mfe_t=None,
                                      mfe_prem=-99.0, mfe_prem_t=None, res=None)
                    with shadow_guard("_record_shadow_entry"):
                        _record_shadow_entry(log, tr["open"], now, g["cur"])
                    day["pick"] = pick
                    print(f"  [갭v2] 진입 {pick} {side.upper()} {strike:.0f} @${prem} (커버 {c['cover']} rv {c['rv']})")
                    _ct = " · ".join(f"{k}% {v}" for k, v in sorted(ent.items(), key=lambda x: int(x[0])) if v)
                    notify(f"갭필 진입 {pick} {strike:.0f}{'P' if side == 'put' else 'C'} @${prem:.2f}",
                           f"갭 {g['gap']:+.2f}% · 커버 {c['cover']:.2f} · 목표 {c['target']}\n"
                           f"{tr['open']['exit_rule']} · 못 메우면 {gap_timecut(dstr):%H:%M} 정리"
                           + (f"\n계약 {_ct}" if _ct else ""), ["rocket"], 5)
                else:
                    day["why"] = "옵션가 계산 실패"
            tr["done"][dstr] = True
            tr["days"][dstr] = day
            for _k in sorted(tr["days"])[:-120]:
                tr["days"].pop(_k, None)
    # ── 관리·청산 ──
    pos = tr.get("open")
    if pos and pos.get("res") is None and pos.get("date") == nstr and pos.get("found_at") != hm:
        tk = pos["tk"]; df = dfs.get(tk); g = gsigs.get(tk) or {}
        if df is None:
            return
        cur = g.get("cur") or float(df["Close"].iloc[-1])
        d0 = dt.date.fromisoformat(pos["date"])
        gf, _, gft = gap_fill_since(df, d0, pos["at"], pos["sgn"], pos["target"])
        if gf and not pos["filled"]:
            pos["filled"], pos["fill_t"] = True, gft
        long_ = pos["opt_side"] == "call"
        adv = ((cur - pos["entry"]) if long_ else (pos["entry"] - cur)) / pos["entry"] * 100
        if adv > pos.get("mfe", 0.0):
            pos["mfe"], pos["mfe_t"] = round(adv, 3), hm
        iv = _piv(pos, base_iv)
        _m = rt_premium(pos["opt_side"], pos["strike"], now, cur, iv)
        if _m and _m > 0:
            pos["now_prem"], pos["now_spot"], pos["now_t"] = _m, round(cur, 2), hm
            _p = (_m / pos["premium"] - 1) * 100
            if _p > pos.get("mfe_prem", -99):
                pos["mfe_prem"], pos["mfe_prem_t"] = round(_p, 1), hm
        res, px = v2_decide(pos, pos["filled"], cur, now.time())
        if res:
            v2_settle(tr, pos, res, px, now, iv)


def v2_catch_up(log, now):
    """앱이 멈춘 동안 놓친 폴링을 그날 봉으로 재생해 v2 포지션을 규칙대로 닫는다."""
    tr = log.get(V2_KEY) or {}
    pos = tr.get("open")
    if not pos or pos.get("res") is not None:
        return 0
    try:
        lp = dt.datetime.fromisoformat(log["last_poll"])
    except Exception:
        lp = None
    d = dt.date.fromisoformat(pos["date"])
    g = intraday_t(pos["tk"])
    if d not in set(g.index.date):
        g = intraday_t(pos["tk"], "60d")
    hm0 = pos.get("found_at") or pos["at"]
    start = dt.datetime(d.year, d.month, d.day, int(hm0[:2]), int(hm0[3:5]), tzinfo=NY)
    polls = _missed_polls(g, d, start, lp, now)
    if not polls:
        return 0
    iv = pos.get("iv_m") or 0.20
    print(f"  따라잡기 갭v2/{pos['tk']}: {pos['date']} 놓친 폴링 {len(polls)}회")
    for T, cur in polls:
        upto = g[g.index < T]
        gf, _, gft = gap_fill_since(upto, d, pos["at"], pos["sgn"], pos["target"])
        if gf and not pos["filled"]:
            pos["filled"], pos["fill_t"] = True, gft
        res, px = v2_decide(pos, pos["filled"], cur, T.time())
        if res:
            v2_settle(tr, pos, res, px, T, iv, catchup=True)
            return 1
    return 0


def premarket_pos():
    """프리마켓(04:00~09:30) 레인지 내 09:30 시가 위치. v9 검증: >0.5 롱만 엣지."""
    try:
        df = yf.download(TICKER, period="2d", interval="1h", prepost=True,
                         auto_adjust=False, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.dropna()
        df.index = df.index.tz_convert(NY)
        _days = sorted(set(df.index.date))
        if len(_days) < 1: return None
        today = _days[-1]
        g = df[df.index.date == today]
        pm = g[(g.index.time >= dt.time(4, 0)) & (g.index.time < dt.time(9, 30))]
        rt = g[g.index.time >= dt.time(9, 30)]
        if len(pm) < 3 or len(rt) < 1: return None
        pmh, pml = float(pm["High"].max()), float(pm["Low"].min())
        if pmh <= pml:
            return None
        op = float(rt["Open"].iloc[0])
        pos = (op - pml) / (pmh - pml)
        return dict(pos=round(pos, 3), pm_hi=round(pmh, 2), pm_lo=round(pml, 2),
                    ok=pos > PM_POS_MIN)
    except Exception as e:
        print(f"  프리마켓 조회 실패: {e}")
        return None


def intraday(period="3d"):
    return intraday_t(TICKER, period)


def intraday_t(tk, period="3d"):
    df = yf.Ticker(tk).history(period=period, interval="5m")
    if df is None or df.empty:
        raise ValueError("5분봉 없음")
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
    try:
        df.index = df.index.tz_convert(NY)
    except Exception:
        pass
    df = df[(df.index.time >= dt.time(9, 30)) & (df.index.time < dt.time(16, 0))]
    return df

def session_state(df):
    """오늘 세션의 VWAP/밴드/방향/밴드폭 계산."""
    days = sorted(set(df.index.date))
    if len(days) < 2:
        raise ValueError("전일 데이터 없음")
    today = days[-1]
    day = df[df.index.date == today]
    prev = df[df.index.date == days[-2]]
    if len(day) < 7:
        return None, today, len(day)

    H = [float(x) for x in day["High"]]; L = [float(x) for x in day["Low"]]
    C = [float(x) for x in day["Close"]]; V = [float(x) for x in day["Volume"]]
    O = [float(x) for x in day["Open"]]
    cpv = cv = cpv2 = 0.0
    for i in range(len(C)):
        tp = (H[i] + L[i] + C[i]) / 3
        cpv += tp * V[i]; cv += V[i]; cpv2 += tp * tp * V[i]
    vwap = cpv / cv if cv else C[-1]
    var = max(cpv2 / cv - vwap * vwap, 0.0) if cv else 0.0
    sd = math.sqrt(var)

    gap = (O[0] / float(prev["Close"].iloc[-1]) - 1) * 100
    hist = [float(x) for x in df["Close"]][-61:]
    e9, e21 = ema(hist, 9), ema(hist, 21)
    # RSI(14) on 5m closes
    g = l = 0.0
    for i in range(len(hist) - 14, len(hist)):
        d2 = hist[i] - hist[i-1]
        if d2 > 0: g += d2
        else: l -= d2
    rsi = 100.0 if l == 0 else 100 - 100 / (1 + (g/14) / (l/14))

    bw = (2 * sd / vwap * 100) if vwap else 0.0
    day_lo = min(L)
    px = C[-1]
    dev = (px - vwap) / sd if sd > 1e-9 else 0.0
    score = 0
    score += 1 if gap >= 0.3 else (-1 if gap <= -0.3 else 0)
    score += 1 if e9 > e21 else -1
    score += 1 if px > vwap else -1
    score += 1 if rsi > 60 else (-1 if rsi < 40 else 0)
    direction = 1 if score >= SCORE_MIN else (-1 if score <= -SCORE_MIN else 0)
    return dict(px=px, vwap=vwap, sd=sd, bw=bw, dev=dev, gap=gap, rsi=rsi, score=score, day_lo=day_lo,
                direction=direction, e9=e9, e21=e21,
                band_lo=vwap - sd, band_hi=vwap + sd,
                stop_lo=vwap - 2 * sd, stop_hi=vwap + 2 * sd,
                ts=day.index[-1].strftime("%H:%M")), today, len(day)

# ───────────────────────── 옵션 ─────────────────────────
def opt_premium(strike, side, expiry, tk=TICKER):
    """특정 스트라이크 현재 프리미엄(mid)."""
    try:
        ch = yf.Ticker(tk).option_chain(expiry)
        df = ch.calls if side == "call" else ch.puts
        r = df[df["strike"] == strike]
        if r.empty: return None
        b = float(r["bid"].iloc[0] or 0); a = float(r["ask"].iloc[0] or 0)
        if b > 0 and a > 0: return round((b + a) / 2, 2)
        return round(float(r["lastPrice"].iloc[0] or 0), 2)
    except Exception:
        return None


def itm_opt(spot, expiry, side="call", cap=None, sym=TICKER, itm=ITM_OLD):
    """스팟에서 itm 비율만큼 안쪽 ITM 콜/풋. 콜은 스팟보다 낮은 스트라이크, 풋은 높은 스트라이크."""
    try:
        tk = yf.Ticker(sym)
        ch = tk.option_chain(expiry)
        df = ch.calls if side == "call" else ch.puts
        rows = df[df["strike"] < spot].copy() if side == "call" else df[df["strike"] > spot].copy()
        if rows.empty: return None
        target = spot * (1 - itm if side == "call" else 1 + itm)
        rows["dist"] = (rows["strike"] - target).abs()
        rows = rows.sort_values("dist")
        budget = cap if cap is not None else CAPITAL_START
        for _, r in rows.iterrows():
            b = float(r.get("bid") or 0); a = float(r.get("ask") or 0)
            prem = round((b + a) / 2, 2) if (b > 0 and a > 0) else round(float(r.get("lastPrice") or 0), 2)
            if prem <= 0 or prem * 100 > budget: continue
            return dict(strike=float(r["strike"]), premium=prem, side=side,
                        iv=round(float(r.get("impliedVolatility") or 0), 4),
                        symbol=str(r.get("contractSymbol") or ""))
        return None
    except Exception as e:
        print(f"  ITM {side} 조회 실패: {e}")
        return None


def itm_call(spot, expiry, itm=ITM_OLD):
    """델타 0.70~0.80 최근접 ITM 콜. yfinance 체인의 ITM 콜에서 스팟-스트라이크 거리로 근사 선택
    (yfinance는 그리스 미제공 -> 거리 기반: 델타 0.75 ~= 스팟-0.7%~0.9% 아래 스트라이크)."""
    try:
        tk = yf.Ticker(TICKER)
        ch = tk.option_chain(expiry)
        calls = ch.calls
        rows = calls[calls["strike"] < spot].copy()
        if rows.empty:
            return None
        target = spot * (1 - itm)
        rows["dist"] = (rows["strike"] - target).abs()
        rows = rows.sort_values("dist")
        for _, r in rows.iterrows():
            b = float(r.get("bid") or 0); a = float(r.get("ask") or 0)
            prem = round((b + a) / 2, 2) if (b > 0 and a > 0) else round(float(r.get("lastPrice") or 0), 2)
            if prem <= 0:
                continue
            if prem * 100 > CAPITAL_START:      # 자본 초과 계약은 스킵
                continue
            return dict(strike=float(r["strike"]), premium=prem,
                        iv=round(float(r.get("impliedVolatility") or 0), 4),
                        symbol=str(r.get("contractSymbol") or ""))
        return None
    except Exception as e:
        print(f"  ITM 콜 조회 실패: {e}")
        return None


def atm_option(spot, side, expiry):
    """0DTE ATM 옵션의 현재 프리미엄 (mid) · 스트라이크."""
    try:
        ch = yf.Ticker(TICKER).option_chain(expiry)
        tbl = ch.calls if side == "call" else ch.puts
        tbl = tbl.dropna(subset=["strike"])
        if tbl.empty: return None
        tbl = tbl.assign(_d=(tbl["strike"] - spot).abs()).sort_values("_d")
        r = tbl.iloc[0]
        bid = float(r.get("bid") or 0); ask = float(r.get("ask") or 0)
        last = float(r.get("lastPrice") or 0)
        mid = (bid + ask) / 2 if (bid > 0 and ask > 0) else last
        if mid <= 0: return None
        return dict(strike=float(r["strike"]), premium=round(mid, 2),
                    bid=bid, ask=ask, iv=round(float(r.get("impliedVolatility") or 0) * 100, 1),
                    symbol=str(r.get("contractSymbol", "")))
    except Exception as ex:
        print(f"  옵션 조회 실패: {ex}")
        return None

def today_expiry(d):
    return d.strftime("%Y-%m-%d")

# ───────────────────────── 로직 ─────────────────────────
def l1_today(log, dstr):
    """L1 게이트 당일 캐시. 전일 종가 기준이라 하루 동안 바뀌지 않는다. 조회 실패(ERR)는 캐시하지 않는다."""
    c = log.get("l1_day") or {}
    if c.get("d") == dstr:
        return dict(c["vg"])
    vg = vix_gate()
    if vg and vg.get("state") in ("LIVE", "DEAD"):
        log["l1_day"] = dict(d=dstr, vg=vg)
    return vg


def trend_today(log, df, dstr):
    """추세 조건 당일 캐시 — 3층·모멘텀 공용 (공식 일봉 종가 20개 + 09:30 시가). 실패하면 None."""
    c = log.get("trend") or {}
    if c.get("d") == dstr:
        return c
    try:
        d = dt.date.fromisoformat(dstr)
        h = yf.Ticker(TICKER).history(period="3mo", interval="1d", auto_adjust=False)["Close"].dropna()
        closes = [float(v) for k, v in h.items() if k.date() < d]
        rt = df[(df.index.date == d) & (df.index.time >= dt.time(9, 30))]
        tc = trend_check(float(rt["Open"].iloc[0]), closes)
        if tc:
            log["trend"] = dict(tc, d=dstr)
            return log["trend"]
    except Exception as e:
        print(f"  추세 조건 조회 실패: {type(e).__name__}: {e}")
    return None


def step():
    now = dt.datetime.now(NY)
    log = load_log()
    df = intraday()
    try:                                 # 앱이 멈췄던 구간에 났어야 할 청산을 먼저 처리 (오늘 가격으로 어제 포지션을 닫지 않게)
        catch_up(log, df, now)
    except Exception as e:
        print(f"  따라잡기 실패: {type(e).__name__}: {e}")
    log["last_poll"] = now.isoformat(timespec="seconds")
    st, today, nbars = session_state(df)
    dstr = str(today)
    nstr = str(now.date())               # 포지션 관리는 '오늘 연 포지션'만 (지난 날 포지션은 따라잡기가 그날 봉으로 정산)
    is_today = (today == now.date())     # 개장 전에는 마지막 봉이 어제 것 → 신규 진입 판정 금지
    gsig = gap_signal(df, st)
    log["gap"] = gsig
    shadow_day = None
    if is_today and now.time() >= dt.time(9, 30):
        with shadow_guard("record_model_versions"):
            shadow_day = record_model_versions(log, dstr)
        fp = log.setdefault("first_poll", {})
        fp.setdefault(dstr, now.strftime("%H:%M"))
        for _k in sorted(fp)[:-90]:
            fp.pop(_k, None)
    # VIX 개장변화 — 갭필·모멘텀 공용 (당일 캐시)
    vchg = None
    vc = log.get("vixchg")
    if vc and vc.get("d") == dstr and vc.get("v") is not None:
        vchg = vc["v"]
        with shadow_guard("vix_open_chg"):
            if shadow_day is not None and "vix_open" not in shadow_day:
                vix_open_chg(shadow_day)  # 이전 형식 캐시 또는 개장 봉 지연: 기존 신호는 캐시값 유지
    else:
        vchg = vix_open_chg(shadow_day)
        if vchg is not None:
            log["vixchg"] = dict(d=dstr, v=vchg, lvl=VIX_OPEN_LAST)
    base_iv = base_iv_today(log, dstr) if is_today else 0.20
    if gsig and gsig.get("state") in ("ACTIVE", "WAIT", "LOW_COVER") and gsig.get("tfs"):
        tracks = log.setdefault("gap_tracks", {})
        for tf in GAP_TFS:
          for em in GAP_ENTRIES:
            tk = f"{tf}|{em}"
            tr = tracks.setdefault(tk, dict(open=None, trades=[], books={}, done={}))
            info = gsig["tfs"][tf]
            ep_use = info["entry"] if em == "now" else info.get("vw_entry")
            rm_use = info["room"] if em == "now" else info.get("vw_room")
            gopen = tr["open"]

            # ── 진입 ──
            _ref = dt.datetime.strptime(GAP_TF_TIME[tf], "%H:%M")
            _late_min = (now.hour * 60 + now.minute) - (_ref.hour * 60 + _ref.minute)
            _too_late = (_late_min > GAP_ENTRY_GRACE) if em == "now" else (now.time() >= GAP_TIMECUT)

            def _skip(reason, **kw):
                tr["done"][dstr] = True
                tr.setdefault("skips", []).append(dict(
                    d=dstr, reason=reason, cover=round(info["cover"], 2),
                    gap=gsig["gap"], at=now.strftime("%H:%M"), **kw))
                print(f"  [갭/{tk}] 스킵 — {reason} (커버 {info['cover']:.2f})")

            if new_rules(dstr) and tf in GAP_TF_OFF:
                pass                       # 신규 진입 끔 (기록은 보관)
            elif (gopen is None and tr["done"].get(dstr) is None and is_today
                    and info.get("ready") and info.get("over")):
                _skip("이미 메움(커버≥1.0)")
            elif (gopen is None and tr["done"].get(dstr) is None and is_today
                    and info["ok"] and (ep_use or _too_late)):
                if abs(gsig["gap"]) < gap_floor(dstr):
                    _skip(f"갭 {gap_floor(dstr):.1f}% 미만")
                elif vchg is not None and abs(vchg) >= GAP_VIX_SKIP:
                    # 백테스트 우주 필터: 개장 VIX |변화|>=5% 는 대상 밖.
                    # (조회 실패 시에는 통과 — 일시 장애로 거래를 잃지 않게 fail-open)
                    _skip(f"VIX변화 {vchg:+.1f}%")
                elif _too_late:
                    # 기준 시각을 놓친 발견. 지금 호가로 들어가면 스펙과 다른 거래가 되므로 실시간 진입은 하지 않고,
                    # recon.py가 장 마감 뒤 기준 시각 가격(모델가)으로 재구성한다.
                    if em == "now":
                        _skip("늦은 발견", late=True)
                    else:
                        _skip("11:30까지 진입 자리 없음")
                else:
                    late = False
                    oside = "put" if gsig["sgn"] > 0 else "call"
                    gopt = itm_opt(ep_use, today_expiry(today), oside, 1e9, **itm_kw(dstr))
                    if gopt:
                        prem_q = gopt["premium"]                 # 야후 호가(10~15분 지연) — 참고 기록
                        prem = rt_premium(oside, gopt["strike"], now, gsig["cur"], base_iv) or prem_q   # 북·손익 기준
                        cost = prem * 100
                        ent = {}
                        for f in GAP_SIZES:
                            k = str(int(f * 100))
                            bk = tr["books"].setdefault(k, dict(cap=GAP_CAPITAL, trades=[]))
                            ent[k] = int((bk["cap"] * f) // cost)
                        cent = None
                        if tk == COMB_FILL_KEY and COMB_ON:
                            cb = comb_state(log)
                            if cb.get("open_by") is None:
                                cent = comb_contracts(cb, cost)
                                cb["open_by"] = "갭필"
                            else:
                                cb["skips"].append(dict(d=dstr, strat="갭필",
                                    reason=f"계좌 점유({cb['open_by']})"))
                        tr["done"][dstr] = True
                        tr["open"] = dict(date=dstr, tf=tf, em=em, late=late,
                            comb=cent,
                            dir=gsig["dir"], sgn=gsig["sgn"],
                            gap=gsig["gap"], cover=info["cover"], entry=ep_use,
                            target=gsig["target"], room=rm_use,
                            at=(GAP_TF_TIME[tf] if late else now.strftime("%H:%M")),
                            found_at=now.strftime("%H:%M"),
                            opt_side=oside, strike=gopt["strike"], premium=prem, contracts=ent,
                            spot_rt=gsig["cur"], premium_q=prem_q, basis="rt",
                            prem_src=("소급" if late else "실시간(모델가)"),
                            band_px=None, band_t=None, mfe=0.0, mfe_t=None,
                            mfe_prem=-99.0, mfe_prem_t=None, filled=False, fill_t=None, res=None,
                            iv_m=base_iv, vchg=vchg,
                            rules=rules_tag(dstr))
                        with shadow_guard("_record_shadow_entry"):
                            _record_shadow_entry(log, tr["open"], now, gsig["cur"])
                        print(f"  [갭/{tk}] 진입 커버{info['cover']:.2f} @{ep_use} "
                              f"{oside.upper()} {gopt['strike']:.0f} @${prem}")
                        if tk == GAP_EXTRA_BASE:
                            for xem in GAP_EXTRA:
                                xk = f"15m|{xem}"
                                xt = tracks.setdefault(xk, dict(open=None, trades=[], books={}, done={}))
                                if xt.get("open") is None and xt["done"].get(dstr) is None:
                                    xent = {}
                                    for f in GAP_SIZES:
                                        k = str(int(f * 100))
                                        bk = xt["books"].setdefault(k, dict(cap=GAP_CAPITAL, trades=[]))
                                        xent[k] = int((bk["cap"] * f) // cost)
                                    xp = dict(tr["open"]); xp.update(em=xem, comb=None, contracts=xent)
                                    xt["open"] = xp; xt["done"][dstr] = True
                                    print(f"  [갭/{xk}] 챔피언과 같은 진입 복제")

            # ── 관리·청산 ──
            gopen = tr["open"]
            if gopen and gopen.get("res") is None and gopen.get("date") == nstr:
                sgn = gopen["sgn"]; cur = gsig["cur"]
                # MFE는 전역(시가 기준)이 아니라 이 트랙의 진입 이후로만 측정
                _adv = ((gopen["entry"] - cur) / gopen["entry"] * 100) if sgn > 0 \
                       else ((cur - gopen["entry"]) / gopen["entry"] * 100)
                if _adv > gopen.get("mfe", 0.0):
                    gopen["mfe"], gopen["mfe_t"] = round(_adv, 3), now.strftime("%H:%M")
                if gopen.get("band_px") is None and gsig.get("band_px"):
                    gopen["band_px"] = gsig["band_px"]; gopen["band_t"] = gsig["band_t"]
                _gf, _gtrail, _gft = gap_fill_since(df, today, gopen["at"], sgn, gopen["target"])
                if not gopen["filled"] and _gf:
                    gopen["filled"] = True; gopen["fill_t"] = _gft
                gcur = opt_premium(gopen["strike"], gopen["opt_side"], today_expiry(today))   # 지연 호가 — 참고용
                _gm = (rt_premium(gopen["opt_side"], gopen["strike"], now, cur, _piv(gopen, base_iv))
                       if gopen.get("basis") == "rt" else gcur)
                if _gm and _gm > 0:
                    _p = (_gm / gopen["premium"] - 1) * 100
                    if _p > gopen.get("mfe_prem", -99):
                        gopen["mfe_prem"] = round(_p, 1); gopen["mfe_prem_t"] = now.strftime("%H:%M")
                res = None
                same_tick = (gopen.get("found_at") == now.strftime("%H:%M"))
                if same_tick:
                    pass                       # 진입 직후 같은 실행에서는 청산 판정 보류
                elif not gopen["filled"] and now.time() >= gap_timecut(gopen["date"]):
                    res = "TIMECUT"
                elif gopen["filled"] and _gtrail and ((cur >= _gtrail) if sgn > 0 else (cur <= _gtrail)):
                    res = "TRAIL"
                elif now.time() >= cut_time(now):  # 갭필 후 트레일이 안 걸린 포지션도 14:00(조기 폐장일은 폐장 30분 전)에 닫는다
                    res = "CUT"
                if res is None and not same_tick and now.time() >= eod_time(now):
                    res = "EOD"
                if res:
                    ex, pct, per, _qf = settle_prices(gopen, gcur, now, cur, _piv(gopen, base_iv))
                    ux = ((gopen["entry"] - cur) / gopen["entry"] * 100) if sgn > 0 \
                         else ((cur - gopen["entry"]) / gopen["entry"] * 100)
                    for k, nc in gopen["contracts"].items():
                        bk = tr["books"].setdefault(k, dict(cap=GAP_CAPITAL, trades=[]))
                        if nc < 1:
                            # 프리미엄 > 배정자본 → 실제로 못 산 날. 승률 분모에서 빼되 흔적은 남긴다
                            bk["trades"].append(dict(d=dstr, nc=0, usd=0.0, pct=0.0,
                                                     res="SKIP_FUND"))
                            continue
                        usd = round(per * nc, 2)
                        bk["cap"] = round(bk["cap"] + usd, 2)
                        bk["trades"].append(dict(d=dstr, nc=nc, usd=usd, pct=pct, res=res))
                    rec = dict(gopen); rec.update(res=res, exit=round(cur, 2),
                        exit_at=now.strftime("%H:%M"), exit_premium=ex,
                        pnl_pct=pct, per_contract=per, ux=round(ux, 3))
                    rec.update(_qf)
                    with shadow_guard("shadow_exit"):
                        rec.update(shadow_exit(gopen, now, cur))
                    if gopen.get("comb") is not None:
                        comb_settle(comb_state(log), rec, per, "갭필")
                    tr["trades"].append(rec); tr["open"] = None
                    print(f"  [갭/{tk}] 청산 {res} {pct:+.1f}% 기초 {ux:+.3f}%")

    try:                                   # 병렬 비교 트랙 (15m|take · 15m|1m)
        manage_extra(log, df, now, base_iv, gsig, nstr)
    except Exception as e:
        print(f"  병렬 트랙 관리 실패: {type(e).__name__}: {e}")

    try:                                   # 갭필 v2 (QQQ 우선 · SPY 보조)
        dfs, gsigs = {"QQQ": df}, {}
        try:
            if "SPY" in v2_tickers(dstr):
                dfs["SPY"] = intraday_t("SPY")
        except Exception as e:
            print(f"  SPY 조회 실패: {type(e).__name__}: {e}")
        for _tk, _df in dfs.items():
            gsigs[_tk] = gap_signal(_df, None, pcl=official_prev_close(log, _tk, dstr) if is_today else None)
        v2_step(log, now, dstr, nstr, is_today, vchg, base_iv, dfs, gsigs)
    except Exception as e:
        import traceback; traceback.print_exc()
        print(f"  갭필 v2 실패: {type(e).__name__}: {e}")

    # ── 모멘텀 트랙 (VIX확인 스킵데이 → 갭 방향) ──
    vg = None
    try:
        msig = dict(d=dstr, vchg=vchg, state="OFF", why="")
        if gsig and "sgn" in gsig and gsig.get("tfs"):
            sgn = gsig["sgn"]
            i15 = gsig["tfs"].get("15m", {})
            cov15 = i15.get("cover")
            mtr = log.setdefault("mom_track",
                                 dict(open=None, trades=[], books={}, done={}, skips=[]))
            conf = (vchg is not None
                    and ((sgn > 0 and vchg < 0) or (sgn < 0 and vchg > 0)))
            l1 = mtc = None
            mjudge = is_today and mtr["open"] is None and mtr["done"].get(dstr) is None
            if new_rules(dstr) and mjudge:
                vg = l1 = l1_today(log, dstr)          # 09:45 전 폴링에서 미리 받아 둔다 (당일 불변)
            if rules2(dstr) and mjudge:
                mtc = trend_today(log, df, dstr)
            if not i15.get("ready"):
                msig.update(state="WAIT", why="09:45 대기")
            elif cov15 is None or cov15 >= MOM_COVER_MAX:
                msig.update(state="NO", why=f"커버 {cov15:.2f} ≥ {MOM_COVER_MAX} — 갭필 우주")
            elif vchg is None:
                msig.update(state="WAIT", why="VIX 개장변화 조회 실패 — 재시도")
            elif abs(vchg) >= GAP_VIX_SKIP:
                msig.update(state="NO", why=f"VIX 변화 {vchg:+.1f}% — |{GAP_VIX_SKIP}%| 밖")
            elif not conf:
                msig.update(state="VETO", why=f"VIX역행 (갭 {gsig['gap']:+.2f}% · VIX {vchg:+.1f}%) — 관망")
                if mtr["done"].get(dstr) is None and mtr["open"] is None and is_today:
                    mtr["done"][dstr] = "veto"
                    mtr["skips"].append(dict(d=dstr, reason="VIX역행", gap=gsig["gap"],
                                             vchg=vchg, cover=cov15))
            elif l1 is not None and l1.get("state") == "DEAD":
                msig.update(state="NO", why=f"L1 백분위 {l1['pct']:.0f}% < {VIX_GATE_PCT:.0f} — 모멘텀 안 되는 구간")
                mtr["done"][dstr] = "l1"
                mtr["skips"].append(dict(d=dstr, reason=f"L1 {l1['pct']:.0f}%", gap=gsig["gap"],
                                         vchg=vchg, cover=cov15))
            elif l1 is not None and l1.get("state") != "LIVE" and now.time() <= MOM_ENTRY_LAST:
                msig.update(state="WAIT", why="L1 VIX 조회 실패 — 재시도")
            elif mtr["done"].get(dstr) == "l1":
                msig.update(state="NO", why="L1 미달 — 모멘텀 안 되는 구간")
            elif mtc and mtc["ok"]:                    # ok = 갭이 추세와 반대 (3층 자리) → 모멘텀은 안 함
                msig.update(state="NO", why=f"갭이 추세와 반대 방향 ({trend_why(mtc)})")
                mtr["done"][dstr] = "trend"
                mtr["skips"].append(dict(d=dstr, reason="갭이 추세와 반대", gap=gsig["gap"],
                                         vchg=vchg, cover=cov15))
            elif rules2(dstr) and mjudge and not mtc and now.time() <= MOM_ENTRY_LAST:
                msig.update(state="WAIT", why="추세 조회 실패 — 재시도")
            elif mtr["done"].get(dstr) == "trend":
                msig.update(state="NO", why="갭이 추세와 반대 방향 — 모멘텀 안 함")
            else:
                msig.update(state="GO", why=f"확인 (갭 {gsig['gap']:+.2f}% · VIX {vchg:+.1f}%)")
                if mtr["open"] is None and mtr["done"].get(dstr) is None and is_today:
                    if now.time() > MOM_ENTRY_LAST:
                        mtr["done"][dstr] = "late"
                        mtr["skips"].append(dict(d=dstr, reason="늦은 발견", gap=gsig["gap"],
                                                 vchg=vchg, cover=cov15,
                                                 at=now.strftime("%H:%M")))
                        print(f"  [모멘텀] 스킵 — {MOM_ENTRY_LAST} 이후 발견")
                    else:
                        oside = "call" if sgn > 0 else "put"     # 갭 방향 (갭필과 반대)
                        ep = gsig["cur"]
                        mopt = itm_opt(ep, today_expiry(today), oside, 1e9, **itm_kw(dstr))
                        if mopt:
                            _mq = mopt["premium"]                 # 야후 호가(지연) — 참고 기록
                            _mp = rt_premium(oside, mopt["strike"], now, ep, base_iv) or _mq   # 북·손익 기준
                            cost = _mp * 100
                            ent = {}
                            for f in GAP_SIZES:
                                k = str(int(f * 100))
                                bk = mtr["books"].setdefault(k, dict(cap=GAP_CAPITAL, trades=[]))
                                ent[k] = int((bk["cap"] * f) // cost)
                            cb = comb_state(log)
                            if not COMB_ON:
                                cent = None
                            elif cb.get("open_by") is None:
                                cent = comb_contracts(cb, cost)
                                cb["open_by"] = "모멘텀"
                            else:
                                cent = None
                                cb["skips"].append(dict(d=dstr, strat="모멘텀",
                                    reason=f"계좌 점유({cb['open_by']})"))
                            mtr["done"][dstr] = True
                            mtr["open"] = dict(date=dstr, tf="mom", em="vix",
                                comb=cent,
                                dir=("롱" if sgn > 0 else "숏"), sgn=sgn, gap=gsig["gap"],
                                cover=cov15, vchg=vchg, vlvl=(log.get("vixchg") or {}).get("lvl"),
                                entry=ep, target="러너",
                                room=None, at=now.strftime("%H:%M"),
                                found_at=now.strftime("%H:%M"), opt_side=oside,
                                strike=mopt["strike"], premium=_mp, premium_q=_mq, basis="rt",
                                spot_rt=ep,
                                contracts=ent, prem_src="실시간(모델가)", iv_m=base_iv,
                                rules=rules_tag(dstr),
                                or_stop=(gsig["orl"] if sgn > 0 else gsig["orh"]),
                                ext=ep, mfe=0.0, mfe_t=None,
                                mfe_prem=-99.0, mfe_prem_t=None,
                                filled=False, fill_t=None, res=None)
                            with shadow_guard("_record_shadow_entry"):
                                _record_shadow_entry(log, mtr["open"], now, ep)
                            print(f"  [모멘텀] 진입 커버{cov15:.2f} VIX{vchg:+.1f}% @{ep} "
                                  f"{oside.upper()} {mopt['strike']:.0f} @${mopt['premium']}")
                            _ct = " · ".join(f"{k}% {v}" for k, v in sorted((ent or {}).items(), key=lambda x: int(x[0])) if v)
                            notify(f"모멘텀 진입 QQQ {mopt['strike']:.0f}{'P' if oside == 'put' else 'C'} @${_mp:.2f}",
                                   f"갭 {gsig['gap']:+.2f}% · 커버 {cov15:.2f} · VIX {vchg:+.1f}%\n"
                                   f"트레일 {MOM_TRAIL}% · OR 손절 {mtr['open']['or_stop']} · 14:00 컷"
                                   + (f"\n계약 {_ct}" if _ct else ""), ["rocket"], 5)
            # ── 관리·청산 ──
            mo = mtr.get("open")
            if mo and mo.get("res") is None and mo.get("date") == nstr:
                s2 = mo["sgn"]; cur = gsig["cur"]
                _adv = ((cur - mo["entry"]) / mo["entry"] * 100) if s2 > 0 \
                       else ((mo["entry"] - cur) / mo["entry"] * 100)
                if _adv > mo.get("mfe", 0.0):
                    mo["mfe"], mo["mfe_t"] = round(_adv, 3), now.strftime("%H:%M")
                mcur = opt_premium(mo["strike"], mo["opt_side"], today_expiry(today))   # 지연 호가 — 참고용
                _mm = (rt_premium(mo["opt_side"], mo["strike"], now, cur, _piv(mo, base_iv))
                       if mo.get("basis") == "rt" else mcur)
                if _mm and _mm > 0:
                    _p = (_mm / mo["premium"] - 1) * 100
                    if _p > mo.get("mfe_prem", -99):
                        mo["mfe_prem"] = round(_p, 1)
                        mo["mfe_prem_t"] = now.strftime("%H:%M")
                # 진입 이후 봉 극점으로 ext 갱신 (D모드 재현: 극점=봉 H/L, 판정=현재가)
                try:
                    ent_t = dt.datetime.strptime(mo["at"], "%H:%M").time()
                    rt2 = df[(df.index.date == today)
                             & (df.index.time >= ent_t) & (df.index.time < dt.time(16, 0))]
                    if len(rt2):
                        bx = float(rt2["High"].max()) if s2 > 0 else float(rt2["Low"].min())
                        mo["ext"] = max(mo["ext"], bx) if s2 > 0 else min(mo["ext"], bx)
                except Exception:
                    pass
                mo["ext"] = max(mo["ext"], cur) if s2 > 0 else min(mo["ext"], cur)
                tpx = mo["ext"] * (1 - MOM_TRAIL / 100) if s2 > 0 \
                      else mo["ext"] * (1 + MOM_TRAIL / 100)
                mo["trail_px"] = round(tpx, 2)
                res = None
                if mo.get("found_at") == now.strftime("%H:%M"):
                    pass                     # 진입 직후 같은 실행에서는 판정 보류
                elif (cur <= mo["or_stop"]) if s2 > 0 else (cur >= mo["or_stop"]):
                    res = "STOP(OR)"
                elif (cur <= tpx) if s2 > 0 else (cur >= tpx):
                    res = "TRAIL"
                elif now.time() >= cut_time(now):
                    res = "CUT"
                elif now.time() >= eod_time(now):
                    res = "EOD"
                if res:
                    ex, pct, per, _qf = settle_prices(mo, mcur, now, cur, _piv(mo, base_iv))
                    ux = ((cur - mo["entry"]) / mo["entry"] * 100) if s2 > 0 \
                         else ((mo["entry"] - cur) / mo["entry"] * 100)
                    for k, nc in mo["contracts"].items():
                        bk = mtr["books"].setdefault(k, dict(cap=GAP_CAPITAL, trades=[]))
                        if nc < 1:
                            bk["trades"].append(dict(d=dstr, nc=0, usd=0.0, pct=0.0,
                                                     res="SKIP_FUND"))
                            continue
                        usd = round(per * nc, 2)
                        bk["cap"] = round(bk["cap"] + usd, 2)
                        bk["trades"].append(dict(d=dstr, nc=nc, usd=usd, pct=pct, res=res))
                    rec = dict(mo); rec.update(res=res, exit=round(cur, 2),
                        exit_at=now.strftime("%H:%M"), exit_premium=ex,
                        pnl_pct=pct, per_contract=per, ux=round(ux, 3))
                    rec.update(_qf)
                    with shadow_guard("shadow_exit"):
                        rec.update(shadow_exit(mo, now, cur))
                    if mo.get("comb") is not None:
                        comb_settle(comb_state(log), rec, per, "모멘텀")
                    mtr["trades"].append(rec); mtr["open"] = None
                    print(f"  [모멘텀] 청산 {res} {pct:+.1f}% 기초 {ux:+.3f}%")
                    notify(f"모멘텀 종료 QQQ {mo['strike']:.0f}{'P' if mo['opt_side'] == 'put' else 'C'} {pct:+.1f}%",
                           f"{res} · {mo['at']}→{now.strftime('%H:%M')} · ${mo['premium']}→${ex}",
                           ["white_check_mark" if pct > 0 else "x"])
        log["mom_sig"] = msig
    except Exception as e:
        import traceback
        print(f"  모멘텀 트랙 실패: {e}")
        log["mom_sig"] = dict(d=dstr, state="ERR", why=f"{type(e).__name__}: {e}"[:150])

    # 갭/모멘텀 기록을 먼저 저장 — 아래 3층 로직에서 예외가 나도 방금 한 진입·청산이 사라지지 않게
    save_log(log)
    # 무거운 조회(2년치 × 20종목)는 09:45 판정·진입을 늦추지 않도록 갭/모멘텀 처리 뒤에 한다
    if not vg or vg.get("state") == "ERR":
        vg = l1_today(log, dstr) if (new_rules(dstr) and is_today) else vix_gate()
    pmv = premarket_pos()
    log["macro"] = macro_match()
    log["vix"] = vg                      # early return 경로에서도 화면에 남도록 즉시 저장
    log["pm"] = pmv
    if vg:
        print(f"  VIX게이트 {vg['state']} · 백분위 {vg['pct']:.1f}% · 비율 {vg['ratio']:.4f} (기준일 {vg['asof']})")
    else:
        print("  VIX게이트: 조회 실패 — 미적용")

    if st is None:
        print(f"  10:00 이전 (봉 {nbars}) — 대기")
        log["days"][dstr] = {"status": "WAIT_OPEN", "bars": nbars, "at": now.strftime("%H:%M")}
        save_log(log); return log, None

    open_pos = log.get("open")
    print(f"  {st['ts']} px={st['px']:.2f} vwap={st['vwap']:.2f} 밴드폭={st['bw']:.2f}% "
          f"편차={st['dev']:+.2f}σ 방향={st['direction']}")

    # ── 1) 보유 중이면 청산 체크 ──
    if open_pos and open_pos.get("date") == dstr and is_today:
        side = open_pos["side"]; reason = None
        # 현재 프리미엄 조회 후 손익 기준으로 청산 판단
        cur_prem = None
        try:
            ch = yf.Ticker(TICKER).option_chain(today_expiry(today))
            tbl = ch.calls if side == "call" else ch.puts
            row = tbl[tbl["strike"] == open_pos["strike"]]
            if not row.empty:
                r = row.iloc[0]
                b = float(r.get("bid") or 0); a = float(r.get("ask") or 0)
                cur_prem = round((b + a) / 2 if (b > 0 and a > 0) else float(r.get("lastPrice") or 0), 2)
        except Exception:
            pass
        # ── 기초자산 트리거 (v10 검증 C안) ──
        px = st["px"]; w = st["vwap"]; s_ = st["sd"]
        # 최대 유리 지점(MFE)과 그 시각 — 사후 최적 청산 분석용
        _mfe = (px / open_pos["entry_px"] - 1) * 100
        if _mfe > open_pos.get("mfe", -99):
            open_pos["mfe"] = round(_mfe, 3); open_pos["mfe_t"] = now.strftime("%H:%M")
        _rt = open_pos.get("basis") == "rt"
        _cm = rt_premium("call", open_pos["strike"], now, px, _piv(open_pos, base_iv)) if _rt else cur_prem   # 손익 기준 프리미엄
        if _cm and _cm > 0:
            _pm = (_cm / open_pos["premium"] - 1) * 100
            if _pm > open_pos.get("mfe_prem", -99):
                open_pos["mfe_prem"] = round(_pm, 1); open_pos["mfe_prem_t"] = now.strftime("%H:%M")
        # TP1: VWAP 도달 -> 가치 50% 청산 기록 (1계약 mock)
        if not open_pos.get("tp1_prem") and px >= w and _cm and _cm > 0:
            open_pos["tp1_prem"] = _cm
            open_pos["tp1_prem_q"] = cur_prem
            open_pos["tp1_time"] = now.strftime("%H:%M")
            with shadow_guard("shadow_tp1"):
                open_pos.update(shadow_tp1(open_pos, now, px))
            log["open"] = open_pos
            print(f"  TP1 도달(VWAP {w:.2f}) · 프리미엄 ${_cm} 에서 50% 가치 청산 기록")
        # 러너 목표: +1σ / 손절: 당일저점 이탈 / 시간청산
        runner_hit = px >= w + s_ if s_ > 1e-9 else False
        stop_hit = px <= open_pos.get("stop_px", 0)
        if stop_hit:
            reason = "STOP(당일저점)" if not open_pos.get("tp1_prem") else "STOP_AFTER_TP1"
        elif open_pos.get("tp1_prem") and runner_hit:
            reason = "RUNNER(+1σ)"
        elif now.time() >= l3_timecut(dstr):
            reason = f"CUTOFF({l3_timecut(dstr).strftime('%H:%M')})"
        if reason:
            t1 = open_pos.get("tp1_prem")
            if _rt:
                # 실시간 기초가 모델 기준 (스프레드 반영 — recon과 같은 식). 야후 호가는 참고로만 남긴다.
                exit_prem = _cm
                eff_exit, pnl_pct, pnl_usd, _qf = settle_prices(open_pos, cur_prem, now, px, _piv(open_pos, base_iv), side="call", tp1=t1)
            else:
                exit_prem = cur_prem
                if exit_prem is None or exit_prem <= 0:
                    exit_prem = open_pos["premium"]        # 조회 실패 시 보수적으로 본전 처리
                eff_exit = round(0.5 * t1 + 0.5 * exit_prem, 2) if t1 else exit_prem
                pnl_pct = (eff_exit / open_pos["premium"] - 1) * 100
                pnl_usd = round((eff_exit - open_pos["premium"]) * 100, 2)
                _qf = {}
            _books = log.setdefault("l3_books", {})
            for _k, _nc in (open_pos.get("contracts") or {}).items():
                if _nc < 1: continue
                _bk = _books.setdefault(_k, dict(cap=CAPITAL_START, trades=[]))
                _u = round((eff_exit - open_pos["premium"]) * 100 * _nc, 2)
                _bk["cap"] = round(_bk["cap"] + _u, 2)
                _bk["trades"].append(dict(d=dstr, nc=_nc, usd=_u,
                                          pct=round(pnl_pct, 1), res=reason))
            tr = dict(open_pos)
            tr.update(exit_time=now.strftime("%H:%M"), exit_px=round(px, 2),
                      exit_premium=exit_prem, eff_exit=eff_exit,
                      pnl_pct=round(pnl_pct, 1), pnl_usd=pnl_usd, reason=reason)
            tr.update(_qf)
            with shadow_guard("shadow_exit"):
                tr.update(shadow_exit(open_pos, now, px))
            log.setdefault("trades", []).append(tr)
            log["open"] = None
            print(f"  청산: {reason} 유효단가 {open_pos['premium']}→{eff_exit} ({pnl_pct:+.1f}% / ${pnl_usd:+.2f})")
            notify(f"3층 종료 QQQ {open_pos['strike']:.0f}C {pnl_pct:+.1f}%",
                   f"{reason} · {open_pos.get('entry_time', '')}→{now.strftime('%H:%M')} · ${open_pos['premium']}→${eff_exit}",
                   ["white_check_mark" if pnl_pct > 0 else "x"])
            save_log(log); return log, st
        log["open"] = open_pos
        print("  보유 중 — 조건 미달")
        save_log(log); return log, st

    # ── 2) 신규 진입 체크 ──
    if not is_today:
        print("  오늘 봉 없음(개장 전) — 3층 판정 보류"); save_log(log); return log, st
    if now.time() >= CUTOFF:
        print(f"  {CUTOFF.strftime('%H:%M')} 이후 — 신규 진입 없음"); save_log(log); return log, st
    done_today = sum(1 for t in log.get("trades", []) if t.get("date") == dstr)
    if done_today >= MAX_PER_DAY:
        print(f"  오늘 {done_today}회 완료 (상한 {MAX_PER_DAY}) — 종료"); save_log(log); return log, st

    # 3층 스펙: L1(변동성)·L2(프리마켓 위치) 둘 다 '통과 확인'이어야 L3를 본다.
    # (기존: L1 조회 실패 시 통과, L2는 방향 점수>0일 때만 적용 → 8/18·9/9 진입은 L2 미달인데 들어갔음)
    if VIX_GATE_ON and (not vg or vg.get("state") != "LIVE"):
        if vg and vg.get("state") == "DEAD":
            status = f"NO TRADE · VIX게이트 (백분위 {vg['pct']:.0f}% < {VIX_GATE_PCT:.0f})"
        else:
            status = "NO TRADE · L1 VIX게이트 조회 실패 (판정 불가)"
        print(f"  {status}")
    elif PM_GATE_ON and (not pmv or not pmv["ok"]):
        status = (f"NO TRADE · 프리마켓 위치 {pmv['pos']:.2f} <= {PM_POS_MIN} (롱 엣지 없음)" if pmv
                  else "NO TRADE · L2 프리마켓 조회 실패 (판정 불가)")
        print(f"  {status}")
    elif new_rules(dstr) and not (tc := trend_today(log, df, dstr)):
        status = "NO TRADE · 추세 조건 조회 실패 (판정 불가)"
        print(f"  {status}")
    elif new_rules(dstr) and not tc["ok"]:
        status = f"NO TRADE · 갭이 추세와 같은 방향 ({trend_why(tc)})"
        print(f"  {status}")
    elif st["dev"] > -ENTRY_BAND_SIG:
        _pm_s = f"{pmv['pos']:.2f}" if pmv else "조회실패"
        _vx_s = f"{vg['pct']:.0f}%" if vg else "조회실패"
        status = (f"WAIT · 3층 통과 (VIX {_vx_s} · PM {_pm_s}) "
                  f"· VWAP -1σ 터치 대기 (현재 {st['dev']:+.2f}σ)")
    else:
        cap = CAPITAL_START + sum(t.get("pnl_usd", 0) for t in log.get("trades", []))
        opt = itm_call(st["px"], today_expiry(today), **itm_kw(dstr))
        if not opt:
            status = "진입 조건 충족 · ITM 콜 데이터 없음"
        elif (rt_premium("call", opt["strike"], now, st["px"], base_iv) or opt["premium"]) * 100 > cap:
            status = f"SKIP_FUND · 프리미엄 ${opt['premium']*100:.0f} > 잔고 ${cap:.0f}"
        else:
            _books = log.setdefault("l3_books", {})
            _ent = {}
            _lp = rt_premium("call", opt["strike"], now, st["px"], base_iv) or opt["premium"]   # 북·손익 기준
            for _f in L3_SIZES:
                _k = str(int(_f * 100))
                _bk = _books.setdefault(_k, dict(cap=CAPITAL_START, trades=[]))
                _ent[_k] = int((_bk["cap"] * _f) // (_lp * 100))
            log["open"] = dict(date=dstr, side="call", mfe=-99.0, mfe_t=None,
                               contracts=_ent,
                               mfe_prem=-99.0, mfe_prem_t=None, strike=opt["strike"],
                               premium=_lp, premium_q=opt["premium"], basis="rt",
                               iv=opt["iv"], symbol=opt["symbol"], spot_rt=round(st["px"], 2),
                               entry_time=now.strftime("%H:%M"), entry_px=round(st["px"], 2),
                               score=st["score"], gap=round(st["gap"], 2), rsi=round(st["rsi"], 1),
                               stop_px=round(st.get("day_lo", st["px"]) * 0.9995, 2),
                               version=model_version(dstr), rules=rules_tag(dstr),
                               vix_pct=(vg["pct"] if vg else None),
                               vix_state=(vg["state"] if vg else None),
                               pm_pos=(pmv["pos"] if pmv else None), iv_m=base_iv)
            with shadow_guard("_record_shadow_entry"):
                _record_shadow_entry(log, log["open"], now, st["px"])
            status = f"진입 · BUY CALL {opt['strike']:.0f} @ ${_lp} (잔고 ${cap:.0f})"
            print(f"  {status}")
            _ct = " · ".join(f"{k}% {v}" for k, v in sorted((_ent or {}).items(), key=lambda x: int(x[0])) if v)
            notify(f"3층 진입 QQQ {opt['strike']:.0f}C @${_lp:.2f}",
                   f"VWAP -1σ 터치 · 기초 {st['px']:.2f} · 손절 {log['open']['stop_px']}"
                   + (f"\n계약 {_ct}" if _ct else ""), ["rocket"], 5)
    log["days"][dstr] = dict(status=status, score=st["score"], rsi=round(st["rsi"], 1),
                             direction=st["direction"], gap=round(st["gap"], 2),
                             px=round(st["px"], 2), vwap=round(st["vwap"], 2),
                             at=now.strftime("%H:%M"),
                             vix_pct=(vg["pct"] if vg else None),
                             vix_state=(vg["state"] if vg else None),
                             pm_pos=(pmv["pos"] if pmv else None))
    print(f"  {status}")
    save_log(log); return log, st

# ───────────────────────── 화면 ─────────────────────────
def render(log, st):
    """새 화면(ui.py, 2026-11-03 개편). 실패하면 예전 화면으로 되돌아간다."""
    try:
        import ui
        return ui.render(log, st, sys.modules[__name__])
    except Exception as e:
        import traceback; traceback.print_exc()
        print(f"  새 화면 실패 → 예전 화면: {type(e).__name__}: {e}")
        return render_legacy(log, st)


def render_legacy(log, st):
    vg = log.get("vix"); pmv = log.get("pm"); op = log.get("open")
    trades = log.get("trades", [])
    itm = [t for t in trades if str(t.get("version","")).startswith("itm")]
    n = len(itm)
    wins = sum(1 for t in itm if t["pnl_pct"] > 0)
    wr = round(wins / n * 100, 1) if n else None
    tot_usd = round(sum(t.get("pnl_usd", 0) for t in itm), 2)
    bal = round(CAPITAL_START + tot_usd, 2)
    now = dt.datetime.now(NY).strftime("%Y-%m-%d %H:%M ET")

    # ── L1/L2/L3 게이트 판정 ──
    def lamp(state):  # go / nogo / stby
        return f'<span class="lamp {state}"></span>'
    if vg and vg.get("state") == "LIVE":
        l1, l1s = "go", f'GO&nbsp;&nbsp;&nbsp;· 백분위 {vg["pct"]:.0f}% · TS {vg["ratio"]:.3f}'
    elif vg and vg.get("state") == "DEAD":
        l1, l1s = "nogo", f'NO-GO · 백분위 {vg["pct"]:.0f}% &lt; 50 · 기준 {vg["asof"]}'
    else:
        l1, l1s = "stby", "STANDBY · 데이터 수집 실패 — 게이트 미적용"
    if pmv and pmv.get("ok"):
        l2, l2s = "go", f'GO&nbsp;&nbsp;&nbsp;· PM위치 {pmv["pos"]:.2f} &gt; 0.5 ({pmv["pm_lo"]}~{pmv["pm_hi"]})'
    elif pmv:
        l2, l2s = "nogo", f'NO-GO · PM위치 {pmv["pos"]:.2f} ≤ 0.5 — 롱 엣지 없음'
    else:
        l2, l2s = "stby", "STANDBY · 프리마켓 데이터 없음"
    if st is None:
        l3, l3s = "stby", "STANDBY · 장외 / 세션 준비 중"
    elif op:
        l3, l3s = "go", "ENGAGED · 포지션 보유 중"
    elif st["dev"] <= -ENTRY_BAND_SIG:
        l3, l3s = "go", f'GO&nbsp;&nbsp;&nbsp;· VWAP -1σ 터치 ({st["dev"]:+.2f}σ)'
    else:
        l3, l3s = "stby", f'STANDBY · -1σ 대기 (현재 {st["dev"]:+.2f}σ)'

    if op:
        verdict, vc = "POSITION ACTIVE", "go"
    elif l1 == "nogo" or l2 == "nogo":
        verdict, vc = "HOLD — NO ENTRY TODAY", "nogo"
    elif l1 == "go" and l2 == "go" and l3 == "go":
        verdict, vc = "ENTRY WINDOW OPEN", "go"
    else:
        verdict, vc = "STANDBY — MONITORING", "stby"

    gate = (f'<div class="panel"><div class="ph">MISSION STATUS · 3-LAYER GATE</div>'
            f'<div class="gr">{lamp(l1)}<span class="gl">L1 VOLATILITY</span><span class="gs">{l1s}</span></div>'
            f'<div class="gr">{lamp(l2)}<span class="gl">L2 DIRECTION</span><span class="gs">{l2s}</span></div>'
            f'<div class="gr">{lamp(l3)}<span class="gl">L3 TRIGGER</span><span class="gs">{l3s}</span></div>'
            f'<div class="verdict {vc}">▶ {verdict}</div></div>')

    # ── 포지션 패널 ──
    if op:
        t1 = op.get("tp1_prem")
        pos_html = (f'<div class="panel hot"><div class="ph">ACTIVE POSITION</div>'
                    f'<div class="big">ITM CALL {op["strike"]:.0f} <span class="dim">@ ${op["premium"]}</span></div>'
                    f'<div class="meta">진입 {op["entry_time"]} · 기초 {op["entry_px"]} · 손절(기초) {op.get("stop_px","-")}<br>'
                    f'{("TP1 완료 $" + str(t1) + " (" + str(op.get("tp1_time","")) + ") · 러너 +1σ 추적 중") if t1 else "TP1 대기 — VWAP 도달 시 50% 청산"}</div></div>')
    else:
        d = log.get("days", {}).get(str(dt.datetime.now(NY).date()), {})
        pos_html = (f'<div class="panel"><div class="ph">ACTIVE POSITION</div>'
                    f'<div class="big dim2">NONE</div>'
                    f'<div class="meta">{d.get("status", "세션 대기")}</div></div>')

    # ── 원장 ──
    l3books = log.get("l3_books", {})
    l3size = ""
    for f in L3_SIZES:
        k = str(int(f * 100))
        bk = l3books.get(k, dict(cap=CAPITAL_START, trades=[]))
        cap = bk["cap"]; tl = bk["trades"]; pl = cap - CAPITAL_START
        ww = sum(1 for x in tl if x["usd"] > 0)
        wrs = f"{ww/len(tl)*100:.0f}%" if tl else "—"
        peak = CAPITAL_START; mdd = 0.0; c = CAPITAL_START
        for x in tl:
            c += x["usd"]; peak = max(peak, c); mdd = max(mdd, (peak - c) / peak * 100)
        cls = "pos" if pl > 0 else ("neg" if pl < 0 else "")
        l3size += (f'<tr><td><b>{k}%</b></td><td>${cap:,.0f}</td>'
                   f'<td class="{cls}">{pl:+,.0f}</td><td>{len(tl)}</td>'
                   f'<td>{wrs}</td><td class="rs">{mdd:.1f}%</td></tr>')

    rows = ""
    for i, t in enumerate(reversed(itm[-20:])):
        c = "pos" if t["pnl_pct"] > 0 else "neg"
        mp = t.get("mfe_prem"); mp = None if (mp is None or mp < -90) else mp
        ct = " · ".join(f'{k}%: {v}' for k, v in
                        sorted((t.get("contracts") or {}).items(), key=lambda x: int(x[0])))
        det = (f'<div class="dgrid">'
               f'<div><span class="dk">진입</span><span class="dv">{t["entry_time"]} @ {t.get("entry_px","")}</span></div>'
               f'<div><span class="dk">청산</span><span class="dv">{t["exit_time"]} · {t["reason"]}</span></div>'
               f'<div><span class="dk">계약</span><span class="dv">CALL {t["strike"]:.0f}</span></div>'
               f'<div><span class="dk">프리미엄</span><span class="dv">${t["premium"]}→${t.get("eff_exit", t["exit_premium"])}</span></div>'
               f'<div><span class="dk">TP1</span><span class="dv">{("$"+str(t.get("tp1_prem"))+" @ "+str(t.get("tp1_time",""))) if t.get("tp1_prem") else "미달성"}</span></div>'
               f'<div><span class="dk">손절가(기초)</span><span class="dv">{t.get("stop_px","-")}</span></div>'
               f'<div><span class="dk">옵션 손익</span><span class="dv {c}">{t["pnl_pct"]:+.1f}% (${t.get("pnl_usd",0):+.0f}/계약)</span></div>'
               + (f'<div class="dfull"><span class="dk">야후 호가(지연)</span><span class="dv">${t.get("premium_q")}→${t.get("exit_premium_q")} · {t["pnl_q"]:+.1f}% — 10~15분 늦은 값이라 참고만</span></div>' if t.get("pnl_q") is not None else "") +
               f'<div><span class="dk">최고 지점</span><span class="dv pos">{f"{mp:+.0f}% @ {t.get(chr(39)+chr(39)) or t.get("mfe_prem_t") or ""}" if mp is not None else "—"}</span></div>'
               f'<div class="dfull"><span class="dk">사이징별 계약</span><span class="dv">{ct or "—"}</span></div>'
               f'</div>')
        _rc = '<br><span class="rs">소급</span>' if t.get("recon") else ""
        _rt = f'<br><span class="rs">호가 {t["pnl_q"]:+.0f}%</span>' if t.get("pnl_q") is not None else ""
        rows += (f'<tr class="crow" data-i="L{i}"><td>{t["date"][5:]}{_rc}</td>'
                 f'<td>C{t["strike"]:.0f}</td>'
                 f'<td class="{c}">{t["pnl_pct"]:+.0f}%{_rt}</td>'
                 f'<td class="pos">{f"{mp:+.0f}%" if mp is not None else "—"}</td>'
                 f'<td class="rs">{t["reason"]}</td><td class="rs">▾</td></tr>'
                 f'<tr class="drow" id="dL{i}"><td colspan="6">{det}</td></tr>')
    if not rows:
        rows = '<tr><td colspan="6" class="rs">NO OPERATIONS — 3층 통과 시 자동 개시</td></tr>'
    # 앱이 오전에 못 깨어난 날의 3층 판정(소급) — 왜 들어갔고 왜 안 들어갔는지
    _l3v = log.get("l3_recon") or {}
    l3days = ""
    for _d in sorted(_l3v, reverse=True)[:30]:
        _v = _l3v[_d]
        _vp = f'{_v["vix_pct"]:.0f}%' if _v.get("vix_pct") is not None else "—"
        _pp = f'{_v["pm_pos"]:.2f}' if _v.get("pm_pos") is not None else "—"
        _cl = "pos" if str(_v.get("res", "")).startswith("진입") else "rs"
        l3days += (f'<div class="mrow"><span class="md">{_d[5:]}</span>'
                   f'<span class="mg">L1 {_vp} · L2 {_pp}</span>'
                   f'<span class="mr {_cl}">{_v.get("res", "")}</span></div>')
    l3days_html = (f'<div class="panel"><div class="ph">일자별 3층 판정 · 소급 (앱이 오전에 못 깬 날)</div>{l3days}</div>'
                   if l3days else "")

    # ── 갭 트랙 패널 ──
    gs = log.get("gap")
    tracks = log.get("gap_tracks", {})

    if gs is None:
        gstat, gcls, gdesc = "STANDBY", "stby", "장외 / 데이터 없음"
    elif gs.get("state") == "NO_GAP":
        gstat, gcls = "NO-GO", "nogo"
        gdesc = f'갭 {gs["gap"]:+.2f}% — 대상({GAP_MIN}~{GAP_MAX}%) 밖'
    elif gs.get("state") == "ERR" or "sgn" not in gs:
        gstat, gcls = "STANDBY", "stby"
        gdesc = f'신호 계산 실패: {gs.get("msg", "사유 불명")}'
    else:
        _tf = gs.get("tfs", {})
        anyok = any(v.get("ok") for v in _tf.values())
        _today = gs.get("date") or (log.get("days") and max(log["days"])) or ""
        _open_any = any(tr.get("open") for tr in tracks.values())
        _done_any = any(any(x.get("date") == _today for x in tr.get("trades", []))
                        for tr in tracks.values())
        if _done_any and not _open_any:
            gstat, gcls = "DONE", "stby"
        elif _open_any:
            gstat, gcls = "IN TRADE", "go"
        else:
            gstat, gcls = ("SIGNAL", "go") if anyok else ("WATCH", "stby")
        _a = "BUY PUT" if gs["sgn"] > 0 else "BUY CALL"
        cvs = " · ".join(f'{GAP_TF_LABEL[k].split("(")[0]} {v["cover"]:.2f}'
                         + ("✓" if v.get("ok") else "")
                         for k, v in _tf.items())
        _tail = ("<br>오늘 거래 종료 — 결과는 서브탭 원장 참조" if gstat == "DONE"
                 else (f'<br>갭필 완료 · 트레일 {gs.get("trail")}' if gs.get("filled")
                       else '<br>갭필 대기 · 11:30 미달성 시 청산'))
        gdesc = (f'갭 {gs["gap"]:+.2f}% · <b style="color:var(--amb)">{_a}</b> · '
                 f'타깃까지 {gs.get("room",0):.3f}%<br>커버: {cvs}' + _tail)

    def _sizing_tbl(tr):
        rows = ""
        for f in GAP_SIZES:
            k = str(int(f * 100))
            bk = (tr.get("books") or {}).get(k, dict(cap=GAP_CAPITAL, trades=[]))
            cap = bk["cap"]; pl = cap - GAP_CAPITAL
            _all = bk["trades"]
            tl = [x for x in _all if x.get("res") != "SKIP_FUND"]
            sk = len(_all) - len(tl)
            gw = sum(1 for x in tl if x["usd"] > 0)
            wr = f"{gw/len(tl)*100:.0f}%" if tl else "—"
            peak = GAP_CAPITAL; mdd = 0.0; c = GAP_CAPITAL
            for x in tl:
                c += x["usd"]; peak = max(peak, c); mdd = max(mdd, (peak - c) / peak * 100)
            cls = "pos" if pl > 0 else ("neg" if pl < 0 else "")
            _skmark = f' <span class="rs">+{sk}미매수</span>' if sk else ""
            rows += (f'<tr><td><b>{k}%</b></td><td>${cap:,.0f}</td>'
                     f'<td class="{cls}">{pl:+,.0f}</td>'
                     f'<td>{len(tl)}{_skmark}</td>'
                     f'<td>{wr}</td><td class="rs">{mdd:.1f}%</td></tr>')
        return rows

    def _ledger(tr, tf):
        rows = ""
        for i, t in enumerate(reversed(tr.get("trades", [])[-20:])):
            c = "pos" if (t.get("pnl_pct") or 0) > 0 else "neg"
            _a = (t.get("opt_side") or ("put" if t["sgn"] > 0 else "call")).upper()
            mf = t.get("mfe_prem"); mf = None if (mf is None or mf < -90) else mf
            mfe_str = f"{mf:+.0f}% @ {t.get('mfe_prem_t') or ''}" if mf is not None else "—"
            ct = " · ".join(f'{k}%: {v}' for k, v in
                            sorted((t.get("contracts") or {}).items(), key=lambda x: int(x[0])))
            rid = f"{tf}{i}"
            det = (f'<div class="dgrid">'
                   f'<div><span class="dk">갭 커버</span><span class="dv">{t["cover"]:.2f}</span></div>'
                   f'<div><span class="dk">갭 크기</span><span class="dv">{t["gap"]:+.2f}%</span></div>'
                   f'<div><span class="dk">진입</span><span class="dv">{t["at"]} @ {t["entry"]}</span></div>'
                   f'<div><span class="dk">타깃</span><span class="dv">{t["target"]}</span></div>'
                   f'<div><span class="dk">갭필</span><span class="dv">{t.get("fill_t") or "미달성"}</span></div>'
                   f'<div><span class="dk">청산</span><span class="dv">{t.get("exit_at","")} · {t["res"]}</span></div>'
                   f'<div><span class="dk">계약</span><span class="dv">{_a} {t["strike"]:.0f}</span></div>'
                   f'<div><span class="dk">프리미엄</span><span class="dv">${t["premium"]}→${t.get("exit_premium","")}</span></div>'
                   f'<div><span class="dk">옵션 손익</span><span class="dv {c}">{t.get("pnl_pct",0):+.1f}% (${t.get("per_contract",0):+.0f}/계약)</span></div>'
                   + (f'<div class="dfull"><span class="dk">야후 호가(지연)</span><span class="dv">${t.get("premium_q")}→${t.get("exit_premium_q")} · {t["pnl_q"]:+.1f}% — 10~15분 늦은 값이라 참고만</span></div>' if t.get("pnl_q") is not None else "") +
                   f'<div><span class="dk">기초 손익</span><span class="dv">{t.get("ux",0):+.3f}%</span></div>'
                   f'<div class="dfull"><span class="dk">최고 지점</span><span class="dv pos">{mfe_str}</span></div>'
                   f'<div class="dfull"><span class="dk">사이징별 계약</span><span class="dv">{ct or "—"}</span></div>'
                   f'</div>')
            _sb = (f'<br><span class="rs">{t["strat"]}</span>' if t.get("strat") else "")
            _rc = '<br><span class="rs">소급</span>' if t.get("recon") else ""
            _rt = f'<br><span class="rs">호가 {t["pnl_q"]:+.0f}%</span>' if t.get("pnl_q") is not None else ""
            rows += (f'<tr class="crow" data-i="{rid}"><td>{t["date"][5:]}{_rc}</td><td>{_a}{_sb}</td>'
                     f'<td>{t["gap"]:+.2f}%</td><td>{t["cover"]:.2f}</td>'
                     f'<td class="{c}">{t.get("pnl_pct",0):+.0f}%{_rt}</td>'
                     f'<td class="rs">{t["res"]}</td><td class="rs">▾</td></tr>'
                     f'<tr class="drow" id="d{rid}"><td colspan="7">{det}</td></tr>')
        return rows or '<tr><td colspan="7" class="rs">NO OPERATIONS</td></tr>'

    subtabs = ""; subpanes = ""
    for j, tf in enumerate(GAP_TFS):
        ems = dict(GAP_ENTRIES)
        if tf == "15m":
            ems.update(GAP_EXTRA)
        n_tf = sum(len(tracks.get(f"{tf}|{e}", {}).get("trades", [])) for e in ems)
        subtabs += (f'<button class="stab{" on" if j==0 else ""}" data-s="{tf}">'
                    f'{GAP_TF_LABEL[tf]}<br><span class="rs">{n_tf}건</span></button>')
        inner_t = ""; inner_p = ""
        for m, em in enumerate(ems):
            tk = f"{tf}|{em}"
            tr = tracks.get(tk, {})
            nn = len(tr.get("trades", []))
            inner_t += (f'<button class="etab{" on" if m==0 else ""}" data-e="{tf}_{em}">'
                        f'{ems[em]} <span class="rs">{nn}</span></button>')
            op = tr.get("open")
            oh = ""
            if op:
                oh = (f'<div class="panel hot"><div class="ph">진행 중</div>'
                      f'<div class="big">{"BUY PUT" if op["sgn"]>0 else "BUY CALL"} {op["strike"]:.0f} '
                      f'<span class="dim">@ ${op["premium"]}</span></div>'
                      f'<div class="meta">진입 {op["at"]} @ {op["entry"]} · 커버 {op["cover"]:.2f}'
                      f' · 타깃 {op["target"]}<br>'
                      f'{"갭필 " + str(op["fill_t"]) + " · 트레일 추적" if op["filled"] else ("갭필 대기 · 메우면 즉시 청산 · 11:30 컷" if em == "take" else "갭필 대기 · 11:30 컷")}'
                      f'</div></div>')
            inner_p += (f'<div class="epane{" on" if m==0 else ""}" id="e{tf}_{em}">{oh}'
                        f'<div class="panel"><div class="ph">사이징 · 각 ${GAP_CAPITAL:.0f}</div>'
                        f'<table><tr><th>사이징</th><th>잔고</th><th>P/L</th><th>거래</th>'
                        f'<th>승률</th><th>MDD</th></tr>{_sizing_tbl(tr)}</table></div>'
                        f'<div class="panel"><div class="ph">원장 · 행을 누르면 상세</div>'
                        f'<table class="ltab"><tr><th>DATE</th><th>TYPE</th><th>GAP</th>'
                        f'<th>커버</th><th>P/L</th><th>EXIT</th><th></th></tr>'
                        f'{_ledger(tr, tf + em)}</table></div></div>')
        subpanes += (f'<div class="spane{" on" if j==0 else ""}" id="s{tf}">'
                     f'<div class="etabs">{inner_t}</div>{inner_p}</div>')

    # ── 모멘텀(VIX확인) — 갭필과 분리된 독립 그룹 pane ──
    mtr = log.get("mom_track", {})
    ms = log.get("mom_sig") or {}
    n_mm = len(mtr.get("trades", []))
    _mst = ms.get("state", "OFF")
    _mcl = {"GO": "pos", "VETO": "neg", "ERR": "neg"}.get(_mst, "rs")
    mo = mtr.get("open")
    moh = ""
    if mo:
        moh = (f'<div class="panel hot"><div class="ph">진행 중</div>'
               f'<div class="big">BUY {mo["opt_side"].upper()} {mo["strike"]:.0f} '
               f'<span class="dim">@ ${mo["premium"]}</span></div>'
               f'<div class="meta">진입 {mo["at"]} @ {mo["entry"]} · 커버 {mo["cover"]:.2f}'
               f' · VIX {mo.get("vchg",0):+.1f}%<br>트레일 {MOM_TRAIL}% → '
               f'{mo.get("trail_px","—")} · OR손절 {mo["or_stop"]} · 14:00 컷</div></div>')
    _sk = mtr.get("skips", [])[-3:]
    _skh = "".join(f'<div class="mrow"><span class="md">{x["d"][5:]}</span>'
                   f'<span class="mg">갭 {x.get("gap",0):+.2f} · VIX {x.get("vchg",0) or 0:+.1f}%</span>'
                   f'<span class="mr rs">{x["reason"]}</span></div>' for x in reversed(_sk))
    mom_pane = (
        f'<div class="panel"><div class="ph">조건 — 갭필의 거울 트랙</div>'
        f'<div class="meta">커버&lt;{MOM_COVER_MAX}(못 메움) + VIX 개장변화 갭방향 확인 → '
        f'<b>갭 방향</b> 진입 09:45 · 트레일 {MOM_TRAIL}% · OR극점 손절 · 14:00 컷<br>'
        f'백테스트(74일 n=35): PF 3.08 · 상위2제외 1.90 · VIX역행은 관망<br>'
        f'오늘: <b class="{_mcl}">{_mst}</b> · {ms.get("why","—")}</div></div>'
        f'{moh}'
        f'<div class="panel"><div class="ph">사이징 · 각 ${GAP_CAPITAL:.0f}</div>'
        f'<table><tr><th>사이징</th><th>잔고</th><th>P/L</th><th>거래</th>'
        f'<th>승률</th><th>MDD</th></tr>{_sizing_tbl(mtr)}</table></div>'
        f'<div class="panel"><div class="ph">원장 · 행을 누르면 상세</div>'
        f'<table class="ltab"><tr><th>DATE</th><th>TYPE</th><th>GAP</th>'
        f'<th>커버</th><th>P/L</th><th>EXIT</th><th></th></tr>'
        f'{_ledger(mtr, "momvix")}</table></div>'
        + (f'<div class="panel"><div class="ph">최근 관망 (VIX역행 등)</div>{_skh}</div>'
           if _skh else "")
        )

    # ── 갭 탭 2분할: [갭필·되돌림] vs [모멘텀·추세] ──
    _ms0 = log.get("mom_sig") or {}
    if _ms0.get("state") and _ms0["state"] != "OFF":
        gdesc += (f'<br><span class="rs">모멘텀 트랙: {_ms0["state"]} — '
                  f'{_ms0.get("why", "")}</span>')
    n_fill = sum(len(tr.get("trades", [])) for tr in tracks.values())
    fill_brief = (
        '<div class="brief">'
        '<b>GAP FILL · FORWARD TEST</b> — 갭 0.2~1.5% & 첫봉(10:30) 커버 40%+ → 갭 메우는 방향 진입<br>'
        '갭필 도달 → 트레일 0.15% · <b>11:30까지 갭필 실패 시 청산</b>(세타 방어) · 14:00 최종컷<br>'
        '가격 손절 없음 — 사이징이 손실 상한<br>'
        '<b>2단 서브탭</b> — 위: 커버 판정 기준선 5분(09:35)/15분(09:45)/1시간(10:30), '
        '아래: 진입 방식 즉시/VWAP 중간선 대기. '
        '6개 조합 × 사이징 5종 = 30계좌가 같은 갭을 각각 기록합니다<br>'
        '집행 — <b>전부 매수(BUY)</b>. 갭업 → <b>ITM PUT</b> / 갭다운 → <b>ITM CALL</b> (Δ0.7)<br>'
        '백테스트 — 1시간봉 2년 n=87 · 승률 62.1% · PF 4.01 · 대손실(-50%↓) 0건<br>'
        '사이징별: 30% MDD 26% / 40% MDD 38% / 50% MDD 48% / 최장 5연패 · 최악 1회 -13~31%<br>'
        '※ 11:30 시간컷이 핵심입니다 — 갭필 실패한 날 6시간 끌면서 세타로 프리미엄이 전액 날아갔고, '
        '2시간에 끊자 대손실 4건이 0건이 됐습니다. MFE로 더 나은 청산 시점이 있었는지 계속 검증합니다.'
        '</div>')
    mom_brief = (
        '<div class="brief">'
        '<b>MOMENTUM · FORWARD TEST</b> — 갭필과 <b>반대 발상</b>: 갭을 못 메우는 날은 갭 방향으로<br>'
        f'조건 — 09:45 커버 &lt;{MOM_COVER_MAX} (갭이 버팀) + VIX 개장변화가 갭 방향 확인 '
        '(갭업&amp;VIX↓ / 갭다운&amp;VIX↑)<br>'
        '집행 — <b>전부 매수(BUY)</b>. 갭업 → <b>ITM CALL</b> / 갭다운 → <b>ITM PUT</b> (갭필과 반대)<br>'
        f'청산 — 트레일 {MOM_TRAIL}% (갭필 0.15보다 넓게 = 러너 프로필) · OR극점 재난손절 · 14:00 컷<br>'
        'VIX가 역행하는 날(갭업인데 VIX↑)은 <b>관망</b> — 아래 관망 기록으로 대조<br>'
        '재심(251일, 2024-08~2026-08) — n=119 · A모드 PF 1.94/상위2제외 1.59 · '
        'D모드 1.67/1.41 · 트레일 0.25~0.35 능선 생존 · 확인/역행 분리 유지<br>'
        '<b>판정: 실체 있는 엣지지만 갭필의 절반 체급.</b> 74일 때의 PF 3.08은 레짐 신기루였음. '
        '승률 CI 하한 33% · 단독 MDD 80%+ → <b>mock 전용, 라이브 승격은 mock 30건 후 재론</b><br>'
        '갭필(승률형)과 모멘텀(러너형)은 같은 갭일을 커버·VIX로 나눠 갖는 상호 배타 구조입니다.'
        '</div>')
    # ── 통합 계좌 pane ──
    cb = log.get("comb") or {}
    n_cb = len(cb.get("trades", []))
    cbo = cb.get("open_by")
    _cbsk = (cb.get("skips") or [])[-3:]
    _cbskh = "".join(f'<div class="mrow"><span class="md">{x["d"][5:]}</span>'
                     f'<span class="mg">{x["strat"]}</span>'
                     f'<span class="mr rs">{x["reason"]}</span></div>' for x in reversed(_cbsk))
    comb_pane = (
        f'<div class="panel"><div class="ph">한 계좌 · 09:45 단일 판정</div>'
        f'<div class="meta">커버 ≥{GAP_COVER_MIN} → <b>갭필</b> (갭 반대로) &nbsp;·&nbsp; '
        f'커버 &lt;{MOM_COVER_MAX} + VIX확인 → <b>모멘텀</b> (갭 방향) &nbsp;·&nbsp; '
        f'VIX역행 → 관망<br>'
        f'두 전략이 <b>같은 북</b>을 씁니다 — 계약수는 통합 잔고 기준 · 동시 진입 불가(선착순)<br>'
        f'지금: {("<b class=\"pos\">" + cbo + " 보유 중</b>") if cbo else "대기"}</div></div>'
        f'<div class="panel"><div class="ph">사이징 · 각 ${GAP_CAPITAL:.0f} · 두 전략 합산 아님, 실제 한 북</div>'
        f'<table><tr><th>사이징</th><th>잔고</th><th>P/L</th><th>거래</th>'
        f'<th>승률</th><th>MDD</th></tr>{_sizing_tbl(dict(books=cb.get("books", {})))}</table></div>'
        f'<div class="panel"><div class="ph">통합 원장 · TYPE 아래 전략 표시</div>'
        f'<table class="ltab"><tr><th>DATE</th><th>TYPE</th><th>GAP</th>'
        f'<th>커버</th><th>P/L</th><th>EXIT</th><th></th></tr>'
        f'{_ledger(dict(trades=cb.get("trades", [])), "comb")}</table></div>'
        + (f'<div class="panel"><div class="ph">계좌 점유로 못 들어간 날</div>{_cbskh}</div>'
           if _cbskh else "")
        + '<div class="brief">'
          '<b>COMBINED · FORWARD TEST</b> — 형님 지시: 한 계좌에 두 전략을 실제 적용한 기록<br>'
          '09:45 커버 판정 한 번으로 갈립니다. 갭필과 모멘텀은 조건이 상호 배타라 원칙상 겹치지 않고, '
          '겹치는 예외가 생기면 선착순 + "계좌 점유" 기록<br>'
          '갭필 쪽은 15분(09:45)·즉시 진입 변형이 통합 계좌에 편입됩니다 (모멘텀과 같은 판정 시점)<br>'
          '개별 전략 성적은 옆 탭에서 각자 독립 북으로 계속 기록됩니다'
          '</div>')

    gap_status_html = (
        '<div class="panel"><div class="ph">GAP STATUS</div>'
        f'<div class="gr"><span class="lamp {gcls}"></span><span class="gl">GAP FILL</span>'
        f'<span class="gs">{gstat} · {gdesc}</span></div>'
        f'<div class="verdict {gcls}">▶ {gstat}</div></div>')
    comb_html = f'<div class="gpane on">{comb_pane}</div>'
    fill_html = (gap_status_html + '<div class="gpane on">'
                 f'<div class="stabs">{subtabs}</div>{subpanes}{fill_brief}</div>')

    # ── 매크로 유사일 패널 ──
    mm = log.get("macro")
    if not mm:
        mac_html = ('<div class="panel"><div class="ph">MACRO PATTERN MATCH</div>'
                    '<div class="big dim2">NO DATA</div>'
                    '<div class="meta">매크로 지표 수집 실패 — 다음 실행에서 재시도</div></div>')
    else:
        nu, nd = len(mm["up"]), len(mm["dn"])
        tot = max(nu + nd, 1)
        upct = nu / tot * 100

        chips = ""
        for e in mm["extremes"]:
            hot = "hi" if e["pct"] >= 85 else ("lo" if e["pct"] <= 15 else "")
            chips += (f'<div class="chip {hot}"><div class="cn">{e["name"]}</div>'
                      f'<div class="cv">{e["chg"]:+.2f}%</div>'
                      f'<div class="cp">{e["pct"]:.0f}<span>%tile</span></div></div>')

        def _lst(lst, cls, arrow):
            r = ""
            for x in lst:
                r += (f'<div class="mrow"><span class="md">{x["d"][5:]}</span>'
                      f'<span class="mg">갭 {x["gap"]:+.2f}</span>'
                      f'<span class="mr {cls}">{arrow} {x["ret"]:+.2f}%</span></div>')
            return r or '<div class="mrow"><span class="rs">해당 없음</span></div>'

        mac_html = (
            f'<div class="panel"><div class="ph">오늘 매크로 · 가장 극단인 4개</div>'
            f'<div class="chips">{chips}</div>'
            f'<div class="meta" style="margin-top:10px">과거 {mm["n_hist"]}일 대비 백분위 '
            f'· 지표 {mm["n_feat"]}개로 유사일 검색</div></div>'

            f'<div class="panel hot"><div class="ph">오늘 예상 움직임 폭</div>'
            f'<div class="big">{mm["rng"]:.2f}%</div>'
            f'<div class="meta">유사일 평균 레인지 · 전체 평균 {mm["base_rng"]:.2f}%'
            f'<br>저점 {mm["lo_avg"]:+.2f}% · 고점 {mm["hi_avg"]:+.2f}% (09:30 기준)</div></div>'

            f'<div class="panel"><div class="ph">유사했던 {tot}일의 결말</div>'
            f'<div class="split"><div class="sbar">'
            f'<div class="sup" style="width:{upct:.0f}%"></div>'
            f'<div class="sdn" style="width:{100-upct:.0f}%"></div></div>'
            f'<div class="slab"><span class="pos">▲ {nu}일 상승</span>'
            f'<span class="neg">{nd}일 하락 ▼</span></div></div>'
            f'<div class="mgrid">'
            f'<div class="mcol"><div class="mh pos">▲ 올랐던 날</div>{_lst(mm["up"],"pos","▲")}</div>'
            f'<div class="mcol"><div class="mh neg">▼ 빠졌던 날</div>{_lst(mm["dn"],"neg","▼")}</div>'
            f'</div></div>')

    legacy = len(trades) - n
    return f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>OP ZERO-DAY</title>
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#050807">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="ZERO-DAY">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<link rel="icon" href="icon-192.png" type="image/png">
<link href="https://fonts.googleapis.com/css2?family=Michroma&family=IBM+Plex+Mono:wght@400;500;600&family=Noto+Sans+KR:wght@400;500&display=swap" rel="stylesheet">
<style>
:root{{--bg:#050807;--pn:#0a0f0c;--ln:#1c2822;--amb:#e8b04b;--ambd:#8a6c33;--tx:#cfe0d6;--mut:#5f7268;--red:#e84545;--grn:#49d17c}}
*{{margin:0;padding:0;box-sizing:border-box}}
html{{background:var(--bg)}}
html{{overflow-x:hidden}}
body{{background:
  repeating-linear-gradient(0deg,rgba(255,255,255,.018) 0 1px,transparent 1px 3px),
  radial-gradient(1200px 500px at 50% -10%,rgba(232,176,75,.05),transparent),
  var(--bg);
  color:var(--tx);font-family:'IBM Plex Mono','Noto Sans KR',monospace;
  padding:0 14px 40px;max-width:640px;margin:0 auto;font-size:12px}}
.cls{{background:var(--red);color:#fff;font-size:9.5px;letter-spacing:.28em;text-align:center;
  padding:5px 4px;margin:0 -14px;font-weight:600;text-transform:uppercase}}
.cls.bt{{margin-top:26px}}
header{{display:flex;align-items:baseline;gap:12px;padding:16px 2px 12px;border-bottom:1px solid var(--ln)}}
.op{{font-family:'Michroma',monospace;font-size:15px;letter-spacing:.14em;color:var(--amb);
  text-shadow:0 0 12px rgba(232,176,75,.45)}}
.sub{{font-size:9px;letter-spacing:.2em;color:var(--mut);text-transform:uppercase}}
.ts{{margin-left:auto;font-size:10.5px;color:var(--ambd);text-align:right;line-height:1.6}}
.panel{{position:relative;background:var(--pn);border:1px solid var(--ln);padding:14px 16px;margin:14px 0}}
.panel::before,.panel::after{{content:"";position:absolute;width:12px;height:12px;border:1px solid var(--amb);opacity:.7}}
.panel::before{{top:-1px;left:-1px;border-right:0;border-bottom:0}}
.panel::after{{bottom:-1px;right:-1px;border-left:0;border-top:0}}
.panel.hot{{box-shadow:inset 0 0 30px rgba(232,176,75,.06)}}
.ph{{font-size:9px;letter-spacing:.24em;color:var(--ambd);text-transform:uppercase;margin-bottom:11px}}
.gr{{display:flex;align-items:baseline;gap:10px;padding:7px 0;border-bottom:1px dashed rgba(95,114,104,.25)}}
.gr:last-of-type{{border-bottom:none}}
.lamp{{width:9px;height:9px;border-radius:50%;flex:0 0 9px;position:relative;top:1px}}
.lamp.go{{background:var(--grn);box-shadow:0 0 9px var(--grn)}}
.lamp.nogo{{background:var(--red);box-shadow:0 0 9px var(--red)}}
.lamp.stby{{background:var(--ambd);box-shadow:0 0 7px rgba(232,176,75,.5)}}
.gl{{font-size:11px;letter-spacing:.1em;color:var(--tx);width:112px;flex:0 0 112px}}
.gs{{font-size:10.5px;color:var(--mut);line-height:1.55}}
.verdict{{margin-top:12px;padding:9px 12px;font-size:12px;letter-spacing:.14em;border:1px solid}}
.verdict.go{{color:var(--grn);border-color:rgba(73,209,124,.4);background:rgba(73,209,124,.06);text-shadow:0 0 10px rgba(73,209,124,.5)}}
.verdict.nogo{{color:var(--red);border-color:rgba(232,69,69,.4);background:rgba(232,69,69,.06)}}
.verdict.stby{{color:var(--amb);border-color:rgba(232,176,75,.35);background:rgba(232,176,75,.05)}}
.big{{font-size:19px;font-weight:600;letter-spacing:.03em;color:var(--amb);text-shadow:0 0 14px rgba(232,176,75,.35)}}
.big.dim2{{color:var(--mut);text-shadow:none}}
.dim{{color:var(--mut);font-weight:400;font-size:14px}}
.meta{{margin-top:8px;font-size:10.5px;color:var(--mut);line-height:1.8}}
.stats{{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin:14px 0}}
.st{{background:var(--pn);border:1px solid var(--ln);padding:10px 8px;text-align:center}}
.st .k{{font-size:8.5px;letter-spacing:.16em;color:var(--mut)}}
.st .v{{font-size:15px;font-weight:600;margin-top:5px;color:var(--tx)}}
.pos{{color:var(--grn)}}.neg{{color:var(--red)}}
table{{width:100%;border-collapse:collapse;background:var(--pn);border:1px solid var(--ln)}}
th{{font-size:8.5px;letter-spacing:.12em;color:var(--ambd);text-align:left;padding:8px 7px;
  border-bottom:1px solid var(--ln);text-transform:uppercase}}
td{{font-size:11px;padding:8px 7px;border-bottom:1px solid rgba(28,40,34,.6)}}
tr:last-child td{{border-bottom:none}}
.rs{{color:var(--mut);font-size:10px}}
.brief{{font-size:10.5px;color:var(--mut);line-height:1.9;margin-top:16px;padding:12px 14px;
  border:1px dashed var(--ln);word-break:keep-all;overflow-wrap:anywhere}}
.tabs{{display:flex;gap:0;margin:14px 0 0;border-bottom:1px solid var(--ln)}}
.tab{{flex:1;padding:11px 8px;text-align:center;font-size:10.5px;letter-spacing:.14em;
  color:var(--mut);cursor:pointer;border:1px solid transparent;border-bottom:none;
  text-transform:uppercase;background:transparent;font-family:'IBM Plex Mono',monospace}}
.tab.on{{color:var(--amb);border-color:var(--ln);background:var(--pn);
  text-shadow:0 0 10px rgba(232,176,75,.4)}}
.track{{display:flex;overflow-x:auto;scroll-snap-type:x mandatory;scroll-padding:0 14px;
  -webkit-overflow-scrolling:touch;scrollbar-width:none;margin:0 -14px;padding:0 14px;gap:28px}}
.track::-webkit-scrollbar{{display:none}}
.tabpane{{flex:0 0 100%;scroll-snap-align:start;min-width:0}}
.dots{{display:flex;justify-content:center;gap:7px;margin:16px 0 4px}}
.dot{{width:6px;height:6px;border-radius:50%;background:var(--ln);transition:all .25s}}
.dot.on{{background:var(--amb);width:20px;border-radius:3px;box-shadow:0 0 8px rgba(232,176,75,.5)}}
.chips{{display:grid;grid-template-columns:repeat(4,1fr);gap:7px}}
.chip{{background:rgba(255,255,255,.02);border:1px solid var(--ln);padding:9px 6px;text-align:center}}
.chip.hi{{border-color:rgba(232,69,69,.45);background:rgba(232,69,69,.07)}}
.chip.lo{{border-color:rgba(73,209,124,.4);background:rgba(73,209,124,.06)}}
.chip .cn{{font-size:9px;letter-spacing:.1em;color:var(--mut)}}
.chip .cv{{font-size:13px;font-weight:600;margin:4px 0 2px;color:var(--tx)}}
.chip .cp{{font-size:10px;color:var(--ambd)}}
.chip .cp span{{font-size:8px;opacity:.7}}
.split{{margin:2px 0 14px}}
.sbar{{display:flex;height:9px;border:1px solid var(--ln);overflow:hidden}}
.sup{{background:var(--grn);opacity:.75}}
.sdn{{background:var(--red);opacity:.75}}
.slab{{display:flex;justify-content:space-between;font-size:10.5px;margin-top:6px}}
.stabs{{display:flex;gap:6px;margin:14px 0 12px}}
.etabs{{display:flex;gap:6px;margin:0 0 12px}}
.etab{{flex:1;padding:8px 4px;font-size:9.5px;letter-spacing:.04em;background:transparent;
  border:1px dashed var(--ln);color:var(--mut);cursor:pointer;
  font-family:'IBM Plex Mono',monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.etab.on{{color:var(--amb);border-style:solid;border-color:var(--amb)}}
.epane{{display:none}}
.epane.on{{display:block}}
.stab{{flex:1;min-width:0;overflow:hidden;padding:9px 2px;font-size:9.5px;line-height:1.5;
  letter-spacing:.02em;white-space:nowrap;text-overflow:ellipsis;
  background:var(--pn);border:1px solid var(--ln);color:var(--mut);cursor:pointer;
  font-family:'IBM Plex Mono',monospace;text-align:center}}
.stab.on{{color:var(--amb);border-color:var(--amb);background:rgba(232,176,75,.07)}}
.spane{{display:none}}
.spane.on{{display:block}}
.gtabs{{display:flex;gap:8px;margin:14px 0 12px}}
.gtab{{flex:1;min-width:0;overflow:hidden;padding:11px 6px;font-size:11px;line-height:1.7;
  letter-spacing:.04em;background:var(--pn);border:1px solid var(--ln);color:var(--mut);
  cursor:pointer;font-family:'IBM Plex Mono',monospace;text-align:center}}
.gtab .gsub{{display:block;font-size:8.5px;opacity:.75;letter-spacing:0;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.gtab.on{{color:var(--amb);border-color:var(--amb);background:rgba(232,176,75,.07)}}
.gpane{{display:none}}
.gpane.on{{display:block}}
.ltab .crow{{cursor:pointer}}
.ltab .crow:active{{background:rgba(232,176,75,.06)}}
.ltab .drow{{display:none}}
.ltab .drow.on{{display:table-row}}
.ltab .drow td{{background:rgba(255,255,255,.02);padding:12px 10px}}
.dgrid{{display:grid;grid-template-columns:1fr 1fr;gap:8px 14px}}
.dgrid>div{{display:flex;justify-content:space-between;gap:8px;
  border-bottom:1px dashed rgba(95,114,104,.2);padding-bottom:5px}}
.dgrid .dfull{{grid-column:1/-1}}
.dk{{font-size:9.5px;color:var(--mut);letter-spacing:.06em}}
.dv{{font-size:11px;color:var(--tx);text-align:right}}
@media (max-width:520px){{.dgrid{{grid-template-columns:1fr}}}}
.mgrid{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
.mcol{{min-width:0}}
.mh{{font-size:10px;letter-spacing:.12em;padding:0 0 8px;text-transform:uppercase;
  border-bottom:1px dashed rgba(95,114,104,.3);margin-bottom:6px}}
.mrow{{display:flex;justify-content:space-between;align-items:baseline;gap:4px;
  padding:5px 0;font-size:11px;border-bottom:1px solid rgba(28,40,34,.5)}}
.mrow:last-child{{border-bottom:none}}
.md{{color:var(--tx);flex:0 0 auto}}
.mg{{color:var(--mut);font-size:9.5px}}
.mr{{font-weight:600;flex:0 0 auto}}
@media (max-width:520px){{.mgrid{{grid-template-columns:1fr;gap:16px}}
  .chips{{grid-template-columns:repeat(2,1fr)}}}}
.brief b{{color:var(--ambd)}}
@media (prefers-reduced-motion:no-preference){{
  .lamp.go,.verdict.go{{animation:pulse 2.6s ease-in-out infinite}}
  @keyframes pulse{{50%{{opacity:.72}}}}
}}
</style></head><body>
<div class="cls">Mock Simulation // Training Use Only // Not Investment Advice</div>
<header><div><div class="op">OP&nbsp;ZERO-DAY</div><div class="sub">QQQ 0DTE · 3-Layer System</div></div>
<div class="ts">{now}<br>SYS {VERSION} · UPLINK 15MIN</div></header>
<div class="tabs">
  <button class="tab on" data-i="0">3-LAYER · ITM</button>
  <button class="tab" data-i="1">통합</button>
  <button class="tab" data-i="2">갭필</button>
  <button class="tab" data-i="3">모멘텀</button>
  <button class="tab" data-i="4">MACRO</button>
</div>
<div class="track" id="track">
<div class="tabpane">
{gate}
{pos_html}
<div class="panel"><div class="ph">사이징 · 각 ${CAPITAL_START:.0f}</div>
<table><tr><th>사이징</th><th>잔고</th><th>P/L</th><th>거래</th><th>승률</th><th>MDD</th></tr>{l3size}</table>
</div>
<div class="panel"><div class="ph">원장 · 행을 누르면 상세</div>
<table class="ltab"><tr><th>DATE</th><th>계약</th><th>P/L</th><th>MFE</th><th>EXIT</th><th></th></tr>{rows}</table>
</div>
{l3days_html}
<div class="brief">
<b>3-LAYER · ITM</b><br>
L1 VIX9D/VIX3M 백분위 ≥50 · L2 프리마켓 위치 &gt;0.5 · L3 VWAP −1σ 터치<br>
→ <b>ITM CALL 매수</b> (Δ0.7) · 롱 온리, 숏 봉인 · 옵션 매도 전략 아님<br>
사이징 30/40/50/60/70% 다섯 계좌 각 ${CAPITAL_START:.0f} 병렬<br>
EXIT — TP1 VWAP(50%) → 러너 +1σ · 손절 당일저점 · 14:30 강제청산 · 1회/일<br>
백테스트 — v9 1시간봉 501일: 승률 63.1% · PF 1.69 · 반반 1.63/1.76<br>
<b>⚠ 15분봉 60일 재검증(n=15)에서는 옵션 환산 PF 0.42로 부진</b>. 보유 24분으로 TP1이
너무 가깝고, 최근 구간이 이 전략에 불리했을 수 있음 — 라이브로 확인 중<br>
LEGACY {legacy}건은 구버전 기록으로 통계 제외 · 프리미엄은 지연 mid 기준
</div>
</div>
<div class="tabpane">
{comb_html}
</div>
<div class="tabpane">
{fill_html}
</div>
<div class="tabpane">
{mom_pane}
{mom_brief}
</div>
<div class="tabpane">
{mac_html}
<div class="brief">
<b>참고용 · 매매 신호 아님</b><br>
09:30에 확정된 금리·유가·달러·VIX·금·환율·해외지수·선물 17개를 z-score로 묶어
과거 2년에서 가장 닮은 날을 찾습니다.<br>
방향 적중은 48~60%로 <b>동전 던지기와 구별되지 않습니다.</b> 그래서 확률 하나로 뭉개지 않고
올랐던 날과 빠졌던 날을 그대로 보여줍니다 — 형님이 그날들을 보고 판단하시라고.<br>
실제로 쓸모 있는 건 <b>레인지</b>입니다. 방향이 아니라 "오늘 얼마나 움직일 장인가"요.
</div>
</div>
</div>
<div class="dots"><i class="dot on"></i><i class="dot"></i><i class="dot"></i><i class="dot"></i><i class="dot"></i></div>
<div class="cls bt">Mock Simulation // Forward Test Since 2026-08-14 // OP Zero-Day</div>
<script>
if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(function(){{}});
(function(){{
  var tr=document.getElementById('track');
  var tabs=[].slice.call(document.querySelectorAll('.tab'));
  var dots=[].slice.call(document.querySelectorAll('.dot'));
  var panes=[].slice.call(tr.children);
  function mark(i){{
    tabs.forEach(function(t,k){{t.classList.toggle('on',k===i)}});
    dots.forEach(function(d,k){{d.classList.toggle('on',k===i)}});
  }}
  tabs.forEach(function(b){{
    b.addEventListener('click',function(){{
      var i=+b.dataset.i;
      tr.scrollTo({{left:panes[i].offsetLeft-tr.offsetLeft,behavior:'smooth'}});
      mark(i);
    }});
  }});
  var tmr;
  tr.addEventListener('scroll',function(){{
    clearTimeout(tmr);
    tmr=setTimeout(function(){{
      var i=Math.round(tr.scrollLeft/tr.clientWidth);
      if(i<0)i=0; if(i>panes.length-1)i=panes.length-1;
      mark(i);
    }},90);
  }},{{passive:true}});
}})();
(function(){{
  document.querySelectorAll('.gtab').forEach(function(b){{
    b.addEventListener('click',function(){{
      document.querySelectorAll('.gtab').forEach(function(x){{x.classList.remove('on')}});
      document.querySelectorAll('.gpane').forEach(function(x){{x.classList.remove('on')}});
      b.classList.add('on');
      var p=document.getElementById('g'+b.dataset.g); if(p) p.classList.add('on');
    }});
  }});
  document.querySelectorAll('.stab').forEach(function(b){{
    b.addEventListener('click',function(){{
      document.querySelectorAll('.stab').forEach(function(x){{x.classList.remove('on')}});
      document.querySelectorAll('.spane').forEach(function(x){{x.classList.remove('on')}});
      b.classList.add('on');
      var p=document.getElementById('s'+b.dataset.s); if(p) p.classList.add('on');
    }});
  }});
  document.querySelectorAll('.etab').forEach(function(b){{
    b.addEventListener('click',function(){{
      var pane=b.closest('.spane') || document;
      pane.querySelectorAll('.etab').forEach(function(x){{x.classList.remove('on')}});
      pane.querySelectorAll('.epane').forEach(function(x){{x.classList.remove('on')}});
      b.classList.add('on');
      var p=document.getElementById('e'+b.dataset.e); if(p) p.classList.add('on');
    }});
  }});
  document.querySelectorAll('.ltab .crow').forEach(function(r){{
    r.addEventListener('click',function(){{
      var d=document.getElementById('d'+r.dataset.i);
      if(!d) return;
      var on=d.classList.toggle('on');
      var c=r.querySelector('td:last-child');
      if(c) c.textContent = on ? '\u25b4' : '\u25be';
    }});
  }});
}})();
(function(){{
  var f=new Intl.DateTimeFormat("en-US",{{timeZone:"America/New_York",hour:"2-digit",minute:"2-digit",weekday:"short",hour12:false}});
  function live(){{var o={{}};f.formatToParts(new Date()).forEach(function(p){{o[p.type]=p.value}});
    if(o.weekday==="Sat"||o.weekday==="Sun")return false;
    var m=parseInt(o.hour,10)*60+parseInt(o.minute,10);return m>=570&&m<=960;}}
  if(live()) setTimeout(function(){{location.reload()}},300000);
}})();
</script>
</body></html>"""

def write_pwa():
    """홈 화면 설치용 매니페스트 + 아이콘 (SMC 대시보드와 동일 방식)."""
    icon = ("""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192">
<rect width="192" height="192" rx="34" fill="#06090d"/>
<circle cx="96" cy="96" r="62" fill="none" stroke="#dba642" stroke-width="6"/>
<path d="M34 118 L70 92 L104 108 L158 62" fill="none" stroke="#34c77b" stroke-width="9"
      stroke-linecap="round" stroke-linejoin="round"/>
<line x1="34" y1="96" x2="158" y2="96" stroke="#2a3648" stroke-width="3" stroke-dasharray="7 7"/>
<text x="96" y="166" text-anchor="middle" fill="#dba642"
      font-family="monospace" font-size="26" font-weight="bold">0DTE</text></svg>""")
    with open(os.path.join(BASE, "icon.svg"), "w", encoding="utf-8") as f:
        f.write(icon)
    manifest = {
        "name": "0DTE 갭필 엔진 (모의매매)", "short_name": "0DTE",
        "start_url": ".", "scope": ".", "display": "standalone",
        "background_color": "#f4f6ff", "theme_color": "#f4f6ff",
        "description": "QQQ·SPY 0DTE 갭필·모멘텀·3층 모의매매 기록",
        "icons": [
            {"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    with open(os.path.join(BASE, "manifest.webmanifest"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    # 서비스워커: 네트워크 우선·오프라인 캐시 + 앱 푸시(webpush.py) 수신. 이 함수가 매 실행 sw.js를 다시 쓰므로
    # sw.js를 바꿀 땐 여기를 고칠 것 (2026-11-18~23: 파일만 고쳐서 다음 실행에 푸시 핸들러가 지워졌음)
    sw = """self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => self.clients.claim());
self.addEventListener('fetch', e => {
  e.respondWith(
    fetch(e.request).then(r => {
      const c = r.clone();
      caches.open('odte-v1.1').then(k => k.put(e.request, c)).catch(()=>{});
      return r;
    }).catch(() => caches.match(e.request))
  );
});
// 앱 푸시 (서버: webpush.py) — 화면이 닫혀 있어도 알림을 띄우고, 누르면 앱을 연다
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { body: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.registration.showNotification(d.title || '0DTE', {
    body: d.body || '', icon: 'icon-192.png', badge: 'badge-96.png',
    tag: d.tag || undefined, renotify: !!d.tag, data: { url: d.url || './' }
  }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || './';
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(ws => {
    for (const w of ws) { if ('focus' in w) return w.focus(); }
    return self.clients.openWindow(url);
  }));
});"""
    with open(os.path.join(BASE, "sw.js"), "w", encoding="utf-8") as f:
        f.write(sw)

def main():
    print(f"0DTE Mock — {dt.datetime.now(NY).strftime('%Y-%m-%d %H:%M ET')}")
    log, st = None, None
    try:
        log, st = step()
    except Exception as ex:
        print(f"  오류: {type(ex).__name__}: {ex}")
        log = load_log()
    write_pwa()
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(render(log, st))
    print(f"  생성: {OUT} · 누적 {len(log.get('trades', []))}건")

if __name__ == "__main__":
    if "--has-fast" in sys.argv:
        sys.exit(0 if fast_has() else 1)
    elif "--fast" in sys.argv:
        fast_main()
    else:
        main()
