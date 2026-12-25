#!/usr/bin/env python3
"""감마 기록 — 매매 판정에는 쓰지 않는다. gex.json에 하루 두 번(09:20대, 09:35대)만 적는다.

야후 옵션 체인의 미결제약정(OI)으로 QQQ·SPY의 감마를 추정한다.
 - 부호: 콜 +, 풋 − (딜러가 콜을 사고 풋을 판다는 통상 가정. 실제 딜러 포지션은 공개되지 않는다)
 - GEX = 감마 × OI × 100 × S² × 1% (지수 1% 움직일 때 헤지 금액, 달러)
 - 콜월/풋월 = 콜/풋 GEX가 가장 큰 행사가, 플립 = 순GEX 부호가 바뀌는 가격
 - all = 35일 안 만기 전부, d0 = 오늘 만기만
"""
import datetime as dt
import json
import math
import os
import sys
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
PATH = "gex.json"
VOL = {"QQQ": "^VXN", "SPY": "^VIX"}
MAX_DAYS = 35
KEEP = 400
SLOTS = (("pre", dt.time(9, 15), dt.time(9, 35)), ("open", dt.time(9, 35), dt.time(9, 45)))


def slot(t):
    return next((n for n, a, b in SLOTS if a <= t < b), None)


def gamma(S, K, T, iv):
    d1 = (math.log(S / K) + iv * iv / 2 * T) / (iv * math.sqrt(T))
    return math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi) / (S * iv * math.sqrt(T))


def net(rows, S):
    return sum(s * oi * gamma(S, K, T, iv) for s, K, oi, T, iv in rows) * S * S      # ×100주 ×1%


def flip(rows, S):
    """현재가에서 가장 가까운 순GEX 부호 전환 가격 (±10% 안). 없으면 None."""
    g = [S * (1 + i / 400) for i in range(-40, 41)]
    v = [net(rows, x) for x in g]
    z = [a + (b - a) * va / (va - vb) for a, b, va, vb in zip(g, g[1:], v, v[1:]) if va * vb < 0]
    return min(z, key=lambda x: abs(x - S)) if z else None


def summary(rows, S):
    """rows: (부호, 행사가, OI, 만기까지 연, IV)"""
    if not rows:
        return None
    by = {1: {}, -1: {}}
    for r in rows:
        by[r[0]][r[1]] = by[r[0]].get(r[1], 0) + r[2] * gamma(S, r[1], r[3], r[4])
    wall = {s: (max(x, key=x.get) if x else None) for s, x in by.items()}
    n, f = net(rows, S), flip(rows, S)
    return dict(net=round(n / 1e6, 1), sign=1 if n > 0 else -1, call_wall=wall[1], put_wall=wall[-1],
                flip=f and round(f, 2), oi_c=sum(r[2] for r in rows if r[0] > 0), oi_p=sum(r[2] for r in rows if r[0] < 0))


def clean_iv(iv, base):
    """개장 전 야후 IV는 호가가 비어 0에 가깝게 나온다 → 지수 변동성에서 크게 벗어난 값은 지수 변동성으로."""
    ok = isinstance(iv, (int, float)) and math.isfinite(iv) and base / 3 <= iv <= base * 3
    return (float(iv), 1) if ok else (base, 0)


def snapshot(tk, now):
    import yfinance as yf
    vol = float(yf.Ticker(VOL[tk]).history(period="5d")["Close"].dropna().iloc[-1]) / 100
    t = yf.Ticker(tk)
    S, rows, used, today = None, {}, [0, 0], now.date()
    for e in t.options:
        d = dt.date.fromisoformat(e)
        if not today <= d <= today + dt.timedelta(days=MAX_DAYS):
            continue
        c = t.option_chain(e)
        if S is None:
            u = c.underlying or {}
            S = float(u.get("preMarketPrice" if now.time() < dt.time(9, 30) else "regularMarketPrice")
                      or u["regularMarketPrice"])
        T = max((dt.datetime.combine(d, dt.time(16), NY) - now).total_seconds(), 1800) / 86400 / 365
        for s, x in ((1, c.calls), (-1, c.puts)):
            for K, oi, iv in zip(x["strike"], x["openInterest"], x["impliedVolatility"]):
                if oi and oi > 0:                       # NaN도 걸러진다
                    v, ok = clean_iv(iv, vol)
                    used[ok] += 1
                    rows.setdefault(e, []).append((s, float(K), int(oi), T, v))
    if not rows:
        raise ValueError("OI가 비어 있음")
    return dict(S=round(S, 2), vol=round(vol, 4), exps=len(rows), iv_ok=round(used[1] / sum(used), 2),
                all=summary([r for x in rows.values() for r in x], S), d0=summary(rows.get(str(today)), S))


def is_session(d):
    try:
        import pandas_market_calendars as mcal
        return len(mcal.get_calendar("XNYS").schedule(start_date=str(d), end_date=str(d))) > 0
    except Exception:
        return d.weekday() < 5


def load():
    try:
        with open(PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:                           # 깨진 파일이면 예외로 멈춘다 — 빈 기록으로 덮어쓰지 않게
        return {"note": "감마 추정 기록 (야후 OI, 콜+ 풋- 가정). 매매에는 쓰지 않음.", "days": {}}


def main(now=None):
    now = now or dt.datetime.now(NY)
    sl, k = slot(now.time()), str(now.date())
    if not sl or not is_session(now.date()):
        return
    j = load()
    rec = j["days"].get(k, {}).get(sl, {})
    new = {}
    for tk in VOL:
        if tk in rec:
            continue
        try:
            new[tk] = dict(at=now.strftime("%H:%M"), **snapshot(tk, now))
            print(f"  [감마] {sl} {tk} {new[tk]}")
        except Exception as e:
            print(f"  [감마] {tk} 실패: {type(e).__name__}: {e}")
    if not new:
        return
    j["days"].setdefault(k, {}).setdefault(sl, {}).update(new)
    j["days"] = dict(sorted(j["days"].items())[-KEEP:])
    with open(PATH + ".tmp", "w", encoding="utf-8") as f:
        json.dump(j, f, ensure_ascii=False, indent=1)
    os.replace(PATH + ".tmp", PATH)


if __name__ == "__main__":
    if "--test" in sys.argv:
        for _t in VOL:
            print(_t, snapshot(_t, dt.datetime.now(NY)))
    else:
        main()
