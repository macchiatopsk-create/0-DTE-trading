# -*- coding: utf-8 -*-
"""0DTE 모의매매 화면 (2026-11-03 개편).

odte.render()가 이 모듈의 render(log, st, A)를 부른다. A = odte 모듈(상수·시간대).
여기서 예외가 나면 odte는 예전 화면(render_legacy)으로 되돌아간다.
"""
import html
import datetime as dt

E = html.escape


# ───────────────────────── 공통 조각 ─────────────────────────
def _pc(x, nd=0, sign=True):
    if x is None:
        return "—"
    return f"{x:+.{nd}f}%" if sign else f"{x:.{nd}f}%"


def _cls(x):
    return "up" if (x or 0) > 0 else ("dn" if (x or 0) < 0 else "")


def _calibrated_line(trade):
    pnl = trade.get("cal_pnl_pct")
    if pnl is None:
        return ""
    return f'<small class="mut">보정 추정 손익(시험) {_pc(pnl, 1)}</small>'


def _money(x, sign=False):
    if x is None:
        return "—"
    return f"{'+' if sign and x > 0 else ''}{'-' if x < 0 else ''}${abs(x):,.0f}"


def book_rows(books, sizes, cap0):
    """사용 비율별 북 요약 → dict 목록"""
    out = []
    for f in sizes:
        k = str(int(round(f * 100)))
        bk = (books or {}).get(k) or dict(cap=cap0, trades=[])
        tl = bk.get("trades", [])
        real = [x for x in tl if x.get("res") != "SKIP_FUND" and x.get("nc", 1) > 0]
        c = cap0; peak = cap0; mdd = 0.0; lo = cap0; hist = []
        for x in tl:
            if x.get("res") != "SKIP_FUND" and x.get("nc", 1) > 0:
                c += x.get("usd", 0.0); peak = max(peak, c); lo = min(lo, c)
                mdd = max(mdd, (peak - c) / peak * 100)
            hist.append(dict(x, bal=c))
        cap = bk.get("cap", cap0)
        out.append(dict(k=k, cap=cap, pl=cap - cap0, ret=(cap / cap0 - 1) * 100, n=len(real),
                        w=sum(1 for x in real if x.get("usd", 0) > 0), sk=len(tl) - len(real), mdd=mdd,
                        peak=peak, lo=lo, hist=hist,
                        best=max([x.get("usd", 0) for x in real] + [0]), worst=min([x.get("usd", 0) for x in real] + [0])))
    return out


def _tbl(head, rows, cls=""):
    th = "".join(f"<th>{h}</th>" for h in head)
    tr = "".join("<tr>" + "".join(f"<td{(' class=' + chr(34) + c + chr(34)) if c else ''}>{v}</td>" for v, c in r) + "</tr>"
                 for r in rows)
    return f'<div class="tblw"><table class="tbl {cls}"><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'


def contracts_table(contracts, per=None):
    """비율별 계약 표. per = 계약당 손익($)이면 손익 열도 붙인다."""
    rows = []
    for a, b in sorted((contracts or {}).items(), key=lambda x: int(x[0])):
        if per is None:
            rows.append([(f"{a}%", ""), (f"{b}계약" if b else "못 삼", "" if b else "mut")])
        else:
            u = per * b if b else None
            rows.append([(f"{a}%", ""), (f"{b}계약" if b else "못 삼", "" if b else "mut"),
                         (_money(u, True) if u is not None else "—", _cls(u))])
    if not rows:
        return ""
    return _tbl(["비율", "계약"] + (["손익"] if per is not None else []), rows, "mini")


def contracts_hrow(contracts):
    """보유 카드용 가로 표: 비율 → 계약 수."""
    items = sorted((contracts or {}).items(), key=lambda x: int(x[0]))
    if not items:
        return ""
    head = "".join(f"<th>{a}%</th>" for a, _ in items)
    row = "".join(f'<td class="{"" if b else "mut"}">{b if b else "–"}</td>' for _, b in items)
    return f'<div class="tblw"><table class="tbl hrow"><thead><tr>{head}</tr></thead><tbody><tr>{row}</tr></tbody></table></div>'


def books_html(books, sizes, cap0, note="", trades=None, uid="b"):
    rows = book_rows(books, sizes, cap0)
    mx = max([abs(r["pl"]) for r in rows] + [1])
    bydate = {}
    for t in trades or []:
        bydate.setdefault(t.get("date"), t)
    h = ""
    for i, r in enumerate(rows):
        k, n, sk = r["k"], r["n"], r["sk"]
        if n == 0 and sk > 0:
            sub = f"계약값이 커서 못 삼 {sk}회"
        elif n == 0:
            sub = "아직 거래 없음"
        else:
            sub = f"{n}건 · 승률 {r['w'] / n * 100:.0f}% · 낙폭 {r['mdd']:.0f}%" + (f" · 못 삼 {sk}" if sk else "")
        bw = abs(r["pl"]) / mx * 100
        # 펼침: 요약 + 거래별 잔고 표
        stats = [("시작", f"${cap0:,.0f}"), ("지금", f"${r['cap']:,.0f}"),
                 ("총수익률", f'<b class="{_cls(r["ret"])}">{r["ret"]:+.1f}%</b>'), ("손익", _money(r["pl"], True)),
                 ("승률", f"{r['w']}/{n}" if n else "—"), ("최대낙폭", f"{r['mdd']:.1f}%"),
                 ("최고 잔고", f"${r['peak']:,.0f}"), ("최저 잔고", f"${r['lo']:,.0f}"),
                 ("최고 거래", _money(r["best"], True)), ("최악 거래", _money(r["worst"], True)),
                 ("한 번에 쓰는 돈", f"잔고의 {k}%"), ("못 산 날", f"{sk}회")]
        sg = "".join(f'<div><span>{a}</span><b>{b}</b></div>' for a, b in stats)
        hr = []
        for x in reversed(r["hist"][-30:]):
            t = bydate.get(x.get("d")) or {}
            nm = (t.get("tk") or "QQQ") + (" " + ("P" if (t.get("opt_side") or t.get("side")) == "put" else "C") if t else "")
            if x.get("res") == "SKIP_FUND" or not x.get("nc"):
                hr.append([(x.get("d", "")[5:].replace("-", "/"), ""), (nm, ""), ("못 삼", "mut"), ("—", "mut"), (f"${x['bal']:,.0f}", "")])
            else:
                hr.append([(x.get("d", "")[5:].replace("-", "/"), ""), (nm, ""), (f"{x['nc']}", ""),
                           (_money(x.get("usd"), True), _cls(x.get("usd"))), (f"${x['bal']:,.0f}", "")])
        tb = _tbl(["날짜", "종목", "계약", "손익", "잔고"], hr) if hr else '<div class="empty">거래가 생기면 여기에 쌓입니다</div>'
        h += (f'<details class="bx"><summary class="brow"><div class="bpill">{k}%</div>'
              f'<div class="bmid"><div class="bcap">${r["cap"]:,.0f} <i class="{_cls(r["ret"])}">{r["ret"]:+.1f}%</i></div>'
              f'<div class="bsub">{sub}</div>'
              f'<div class="bbar"><i class="{_cls(r["pl"])}" style="width:{bw:.0f}%"></i></div></div>'
              f'<div class="bpl {_cls(r["pl"])}">{_money(r["pl"], True)}</div><div class="arr" aria-hidden="true">›</div></summary>'
              f'<div class="bdet"><div class="sgrid">{sg}</div>{tb}</div></details>')
    return (f'<div class="card"><div class="ch"><span>계좌 ${cap0:,.0f} · 사용 비율별</span>'
            f'<span class="mut">{note} · 누르면 상세</span></div>{h}</div>')


def stat_tiles(trades, books=None, sizes=None, cap0=None):
    tl = [t for t in trades if t.get("pnl_pct") is not None]
    n = len(tl)
    w = sum(1 for t in tl if t["pnl_pct"] > 0)
    tot = sum(t["pnl_pct"] for t in tl)
    worst = min([t["pnl_pct"] for t in tl] + [0])
    loss = sum(t["pnl_pct"] for t in tl if t["pnl_pct"] < 0)
    avg = tot / n if n else 0
    out = (f'<div class="tiles">'
           f'<div class="tile"><b>{n}</b><span>거래</span></div>'
           f'<div class="tile"><b>{(w / n * 100 if n else 0):.0f}%</b><span>승률</span></div>'
           f'<div class="tile"><b class="{_cls(avg)}">{avg:+.1f}%</b><span>거래당 평균</span></div>'
           f'<div class="tile"><b class="{_cls(worst)}">{worst:.0f}%</b><span>최악</span></div>'
           f'</div>')
    if books is not None and sizes:
        rr = book_rows(books, sizes, cap0)
        out += _tbl(["계좌 사용", "잔고", "총수익률", "손익"],
                    [[(f"{r['k']}%", ""), (f"${r['cap']:,.0f}", ""), (f"{r['ret']:+.1f}%", _cls(r["ret"])),
                      (_money(r["pl"], True), _cls(r["pl"]))] for r in rr], "ret")
    gain = sum(t["pnl_pct"] for t in tl if t["pnl_pct"] > 0)
    pf = (gain / -loss) if loss < 0 else None
    run_ = mx = 0
    for t in tl:
        run_ = run_ + 1 if t["pnl_pct"] < 0 else 0
        mx = max(mx, run_)
    out += (f'<div class="mut sm">옵션 손익 % 합계 {tot:+.0f}% · 손실 난 거래 합계 {loss:.0f}% · '
            f'손익비(PF) {"—" if pf is None else f"{pf:.2f}"} · 최대 연속 손실 {mx}건</div>')
    return out


RES_KO = {"TAKE": "메움 즉시 청산", "LIMIT": "전일 종가 지정가", "TIMECUT": "시간 정리(못 메움)",
          "CUT": "14:00 마감", "EOD": "장 마감", "TRAIL": "트레일 청산", "TRAIL(1분)": "1분 트레일",
          "STOP(OR)": "OR 손절"}


def _res_ko(r):
    r = str(r or "")
    base = r.split("·")[0]
    tag = " · 소급" if ("소급" in r) else ""
    return RES_KO.get(base, base) + tag


def trade_list(trades, uid, limit=40, show_tk=True):
    """기록 목록 — 행을 누르면 상세가 펼쳐진다."""
    h = ""
    for i, t in enumerate(reversed(trades[-limit:])):
        side = t.get("opt_side") or t.get("side") or "call"
        put = side == "put"
        tk = t.get("tk") or "QQQ"
        k = t.get("strike")
        pnl = t.get("pnl_pct")
        at = t.get("at") or t.get("entry_time") or ""
        ex = t.get("exit_at") or t.get("exit_time") or ""
        res = t.get("res") or t.get("reason") or ""
        mp = t.get("mfe_prem")
        mp = None if (mp is None or mp < -90) else mp
        ct = " · ".join(f"{a}% {b}계약" for a, b in sorted((t.get("contracts") or {}).items(),
                                                          key=lambda x: int(x[0])) if b)
        det = [("진입", f"{at} · 기초 {t.get('entry', t.get('entry_px', '—'))}"),
               ("청산", f"{ex} · {E(_res_ko(res))}"),
               ("옵션가", f"${t.get('premium', '—')} → ${t.get('exit_premium', t.get('eff_exit', '—'))}"),
               ("계약당", _money(t.get("per_contract", t.get("pnl_usd")), True))]
        if t.get("gap") is not None:
            det.append(("갭 · 커버", f"{t['gap']:+.2f}% · {t.get('cover', 0) or 0:.2f}"))
        if t.get("rv") is not None:
            det.append(("rv", f"{t['rv']:.2f}"))
        if t.get("vlvl") is not None or t.get("vchg") is not None:
            _vl = f"{t['vlvl']:.1f}" if t.get("vlvl") is not None else "—"
            _vc = f"{t['vchg']:+.1f}%" if t.get("vchg") is not None else "—"
            det.append(("VIX 시가 · 개장변화", f"{_vl} · {_vc}"))
        if t.get("vix_note"):
            det.append(("VIX 확인", E(t["vix_note"])))
        if t.get("target") not in (None, "러너"):
            det.append(("목표(전일 종가)", f"{t['target']}"))
        if t.get("fill_t"):
            det.append(("메운 시각", t["fill_t"]))
        if mp is not None:
            det.append(("옵션 최고", f"{mp:+.0f}% @ {t.get('mfe_prem_t') or ''}"))
        if t.get("model_pnl_pct") is not None:
            det.append(("모델가였을 때", f"${t.get('model_premium')} → ${t.get('model_exit_premium')} · {t['model_pnl_pct']:+.1f}%"))
        if t.get("pnl_q") is not None:
            det.append(("야후 호가(지연)", f"{t['pnl_q']:+.1f}% — 참고"))
        dh = "".join(f'<div><span>{a}</span><b>{b}</b></div>' for a, b in det)
        if ct:
            dh += f'<div class="full"><span>비율별 계약 · 손익</span>{contracts_table(t.get("contracts"), t.get("per_contract", t.get("pnl_usd")))}</div>'

        tag = '<em>소급</em>' if (t.get("recon") or t.get("catchup")) else ""
        if t.get("price_src"):
            tag += '<em class="rp">실가</em>'
        h += (f'<details class="tx"><summary class="trow">'
              f'<div class="ico {"p" if put else "c"}">{"↘" if put else "↗"}</div>'
              f'<div class="tmid"><div class="tt">{t.get("date", "")[5:].replace("-", "/")} · '
              f'{(tk + " ") if show_tk else ""}{(f"{k:.0f}" if isinstance(k, (int, float)) else "")}'
              f'{"P" if put else "C"} {tag}</div>'
              f'<div class="ts">{E(_res_ko(res))} · {at}→{ex}</div>{_calibrated_line(t)}</div>'
              f'<div class="tpl {_cls(pnl)}">{_pc(pnl)}</div><div class="arr" aria-hidden="true">›</div></summary>'
              f'<div class="tdet">{dh}</div></details>')
    return h or '<div class="empty">아직 기록이 없습니다</div>'


def _pos_card(p, A, title='<span class="live"><i></i>LIVE</span> 거래 진행 중'):
    put = p.get("opt_side") == "put"
    tk = p.get("tk") or "QQQ"
    spot = p.get("now_spot") or p.get("spot_rt") or p.get("entry")
    prem_now = p.get("now_prem")
    live = None
    if prem_now and p.get("premium"):
        live = (prem_now / p["premium"] - 1) * 100 - A.RT_SPREAD
    prog = None
    try:
        tgt = float(p["target"]); ent = float(p["entry"])
        prog = max(0.0, min(1.0, (ent - spot) / (ent - tgt))) if ent != tgt else 1.0
    except Exception:
        pass
    rule = p.get("exit_rule") or "규칙대로 청산"
    fill = f'메움 {p["fill_t"]}' if p.get("filled") else f"메우기 전 · {A.gap_timecut(p['date']):%H:%M}까지 못 메우면 정리"
    bar = (f'<div class="prog"><div class="pbar"><i style="width:{prog * 100:.0f}%"></i></div>'
           f'<div class="plab"><span>진입 {p["entry"]}</span><span>지금 {spot}</span>'
           f'<span>목표 {p["target"]}</span></div></div>') if prog is not None else ""
    ct = " · ".join(f"{a}% {b}" for a, b in sorted((p.get("contracts") or {}).items(),
                                                   key=lambda x: int(x[0])) if b)
    return (f'<div class="card hero liveC"><div class="ch"><span>{title}</span>'
            f'<span class="chip">{E(rule)}</span></div>'
            f'<div class="pos-h"><div><div class="big">{tk} {p["strike"]:.0f}{"P" if put else "C"}</div>'
            f'<div class="mut">{p.get("at", "")} 진입 · ${p["premium"]} · 갭 {p.get("gap", 0):+.2f}%</div></div>'
            f'<div class="big {_cls(live)}">{_pc(live, 1) if live is not None else "—"}</div></div>'
            f'{bar}<div class="mut sm">{fill}</div>'
            + (f'<div class="sub">비율별 계약 수 <span class="mut">– 는 못 삼</span></div>{contracts_hrow(p.get("contracts"))}' if ct else "")
            + '</div>')


def _done_card(t, A):
    """오늘 거래가 끝났을 때 맨 위에 보이는 결과 카드."""
    put = (t.get("opt_side") or "call") == "put"
    pnl = t.get("pnl_pct") or 0
    per = t.get("per_contract") or 0
    items = sorted((t.get("contracts") or {}).items(), key=lambda x: int(x[0]))
    head = "".join(f"<th>{a}%</th>" for a, _ in items)
    row = "".join(f'<td class="{_cls(per * b) if b else "mut"}">{_money(per * b, True) if b else "–"}</td>' for _, b in items)
    tbl = (f'<div class="sub">계좌 비율별 손익</div><div class="tblw"><table class="tbl hrow money"><thead><tr>{head}</tr></thead>'
           f'<tbody><tr>{row}</tr></tbody></table></div>') if items else ""
    return (f'<div class="card hero doneC {"win" if pnl > 0 else "loss"}"><div class="ch">'
            f'<span><span class="donebadge">✓ 거래 종료</span></span><span class="chip">{E(_res_ko(t.get("res")))}</span></div>'
            f'<div class="pos-h"><div><div class="big">{t.get("tk", "QQQ")} {t["strike"]:.0f}{"P" if put else "C"}</div>'
            f'<div class="mut">{t.get("at", "")} 진입 → {t.get("exit_at", "")} 청산 · ${t.get("premium")} → ${t.get("exit_premium")}</div></div>'
            f'<div class="big {_cls(pnl)}">{pnl:+.1f}%</div></div>{_calibrated_line(t)}{tbl}'
            f'<div class="mut sm">오늘은 하루 1건 규칙이라 더 진입하지 않습니다 · 다음 판정은 다음 거래일 09:45</div></div>')


def _tick_tile(c, picked, today_done):
    tk = c.get("tk")
    ok = c.get("ok"); wait = c.get("wait")
    st = "진입" if picked else ("대기" if wait and not today_done else ("조건 충족" if ok else "스킵"))
    cl = "go" if picked else ("wait" if st == "대기" else ("ok" if ok else "no"))
    g = c.get("gap"); cv = c.get("cover"); rv = c.get("rv")
    side = c.get("side")
    sd = ("갭업 → 풋" if side == "put" else "갭다운 → 콜") if side else ""
    return (f'<div class="tk {cl}"><div class="tk-h"><div class="tk-ic">{tk[0]}</div>'
            f'<span class="tk-st">{st}</span></div>'
            f'<div class="tk-n">{tk}</div><div class="tk-s">{sd}</div>'
            f'<div class="tk-kv"><span>갭</span><b>{_pc(g, 2)}</b></div>'
            f'<div class="tk-kv"><span>커버</span><b>{"—" if cv is None else f"{cv:.2f}"}</b></div>'
            f'<div class="tk-kv"><span>rv</span><b>{"—" if rv is None else f"{rv:.2f}"}</b></div>'
            f'<div class="tk-w">{E(c.get("why") or "")}</div></div>')


# ───────────────────────── 탭: 갭필 ─────────────────────────
def gap_tab(log, A, now):
    tr = log.get(A.V2_KEY) or {}
    today = str(now.date())
    trades = tr.get("trades", [])
    day = (tr.get("days") or {}).get(today)
    live = tr.get("live") or {}
    pos = tr.get("open")
    # 오늘 판정 카드
    checks = (day and {t: day.get(t) for t in A.v2_tickers(today)}) or \
             (live.get("checks") if live.get("d") == today else None)
    pick = (day or {}).get("pick")
    if checks:
        tiles = "".join(_tick_tile(dict(checks.get(t) or {}, tk=t), pick == t, day is not None)
                        for t in A.v2_tickers(today))
        why = (day or {}).get("why")
        decided = (f'{day.get("at")} 판정 · ' + (f"{pick} 진입" if pick else "진입 없음")) if day else \
            f'{live.get("at", "")} 기준 · 09:45에 판정'
        today_html = (f'<div class="card"><div class="ch"><span>오늘 판정</span><span class="mut">{decided}</span></div>'
                      f'<div class="tks">{tiles}</div>'
                      + (f'<div class="mut sm">{E(why)}</div>' if why else "")
                      + '<div class="mut sm">QQQ만 · 갭 0.6% 이상 · 하루 1건</div></div>')
    else:
        today_html = ('<div class="card"><div class="ch"><span>오늘 판정</span></div>'
                      '<div class="empty">장 전 · 09:45에 QQQ를 판정합니다</div></div>')
    pos_html = _pos_card(pos, A) if (pos and pos.get("res") is None) else ""
    done_t = next((t for t in reversed(trades) if t.get("date") == today), None)
    if done_t and not pos_html:
        pos_html = _done_card(done_t, A)
    # 일자별 판정 기록
    jr = ""
    for d in sorted(tr.get("days") or {}, reverse=True)[:30]:
        v = tr["days"][d]
        pk = v.get("pick")
        tt = next((t for t in reversed(trades) if t.get("date") == d), None)
        rt = (f'<b class="{_cls(tt["pnl_pct"])}">{_pc(tt["pnl_pct"])}</b>' if tt else
              ('<b>보유</b>' if pk else '<b class="mut">—</b>'))
        q = (v.get("QQQ") or {}).get("why", ""); s = (v.get("SPY") or {}).get("why", "")
        jr += (f'<div class="jrow"><span class="jd">{d[5:].replace("-", "/")}</span>'
               f'<span class="jm">{"<i>" + pk + "</i> " if pk else ""}QQQ {E(q)}{("<br>SPY " + E(s)) if s else ""}'
               f'{("<br>" + E(v["why"])) if v.get("why") else ""}</span>{rt}</div>')
    journal = (f'<details class="card fold"><summary>일자별 판정 기록 <span class="mut">왜 들어갔고 왜 안 들어갔는지</span></summary>'
               f'{jr or "<div class=empty>기록은 11/4부터 쌓입니다</div>"}</details>')
    rules = ('<details class="card fold"><summary>규칙 보기</summary><div class="rules">'
             '<p><b>진입</b> 09:45 · 갭 0.6~1.5% · VIX 개장변화 5% 미만 · 커버 0.40~1.0 · ITM 1.5% 0DTE</p>'
             '<p><b>방향</b> 갭업 → 풋 / 갭다운 → 콜</p>'
             '<p><b>청산</b> 풋은 메우는 순간 · 콜은 전일 종가 지정가 · 못 메우면 12:30 정리</p>'
             '<p><b>종목</b> QQQ만 · 하루 1건</p>'
             '<p class="mut">12:30 정리는 12/24부터(그 전 11:30). 나머지는 12/23부터. 더 옛 기록은 갭 0.2% 이상 · ITM 0.8% · SPY 포함 규칙</p>'
             '</div></details>')
    old = legacy_gap(log, A)
    return (pos_html + today_html
            + books_html(tr.get("books"), A.V2_SIZES, A.V2_CAPITAL, "각 비율 독립", trades, "bv")
            + f'<div class="card"><div class="ch"><span>성과</span><span class="mut">11/3 시작 · 모델가</span></div>'
            + stat_tiles(trades, tr.get("books"), A.V2_SIZES, A.V2_CAPITAL) + '</div>'
            + f'<div class="card"><div class="ch"><span>거래 기록</span><span class="mut">누르면 상세</span></div>'
            + trade_list(trades, "v") + '</div>'
            + journal + rules + old)


def _pf(trs):
    w = sum(t["pnl_pct"] for t in trs if t.get("pnl_pct", 0) > 0)
    l = -sum(t["pnl_pct"] for t in trs if t.get("pnl_pct", 0) < 0)
    return (w / l) if l else None


def legacy_gap(log, A):
    """이전 갭필(챔피언 15m|now와 비교 트랙들) — 접어두고 눌러야 보인다."""
    tracks = log.get("gap_tracks") or {}
    names = {"15m|now": "챔피언 · 15분 즉시 · 트레일", "15m|take": "15분 · 메운 순간 청산",
             "15m|1m": "15분 · 1분 확인 트레일", "15m|vwap": "15분 · VWAP 대기",
             "5m|now": "5분 즉시", "5m|vwap": "5분 · VWAP 대기", "1h|now": "1시간 즉시", "1h|vwap": "1시간 · VWAP 대기"}
    order = ["15m|now", "15m|take", "15m|1m", "15m|vwap", "5m|now", "5m|vwap", "1h|now", "1h|vwap"]
    rows = ""
    for k in order:
        tl = (tracks.get(k) or {}).get("trades", [])
        n = len(tl); w = sum(1 for t in tl if t.get("pnl_pct", 0) > 0)
        s = sum(t.get("pnl_pct", 0) for t in tl); pf = _pf(tl)
        op = (tracks.get(k) or {}).get("open")
        rows += (f'<div class="lrow"><span>{names.get(k, k)}{" <i>보유</i>" if op else ""}</span>'
                 f'<span>{n}건 · {(w / n * 100 if n else 0):.0f}%</span>'
                 f'<span class="{_cls(s)}">{s:+.0f}%</span><span>PF {"—" if pf is None else f"{pf:.2f}"}</span></div>')
    ch = tracks.get("15m|now") or {}
    cpos = ch.get("open")
    inner = ((_pos_card(cpos, A, "챔피언 보유 중") if (cpos and cpos.get("res") is None) else "")
             + f'<div class="sub">트랙 비교 <span class="mut">진입은 같고 청산·타이밍만 다름</span></div>{rows}'
             + books_html(ch.get("books"), A.GAP_SIZES, A.GAP_CAPITAL, "챔피언", ch.get("trades"), "bo")
             + f'<div class="sub">챔피언 기록</div>' + trade_list(ch.get("trades", []), "o", show_tk=False))
    return (f'<details class="card fold old"><summary>이전 갭필 <span class="mut">챔피언 15분·트레일과 비교 트랙 '
            f'{sum(len((tracks.get(k) or {}).get("trades", [])) for k in order)}건</span></summary>{inner}</details>')


# ───────────────────────── 탭: 모멘텀 ─────────────────────────
VIX_BANDS = ((None, 17), (17, 20), (20, None))


def vix_band_table(trades):
    """VIX 시가 구간별 성과 (실전 기록만, 판단용 참고)."""
    rows = []
    for lo, hi in VIX_BANDS:
        sel = [t for t in trades if t.get("pnl_pct") is not None and t.get("vlvl") is not None
               and (lo is None or t["vlvl"] >= lo) and (hi is None or t["vlvl"] < hi)]
        n = len(sel); w = sum(1 for t in sel if t["pnl_pct"] > 0)
        s = sum(t["pnl_pct"] for t in sel); pf = _pf(sel)
        lab = f"VIX &lt; {hi}" if lo is None else (f"VIX ≥ {lo}" if hi is None else f"VIX {lo}~{hi}")
        rows.append([(lab, ""), (f"{n}", ""), (f"{(w / n * 100 if n else 0):.0f}%", ""),
                     (f"{s:+.0f}%", _cls(s)), ("—" if pf is None else f"{pf:.2f}", "")])
    miss = sum(1 for t in trades if t.get("vlvl") is None)
    note = f'<div class="mut sm">VIX 시가 = 09:30 정규장 시가. 건수 15건 미만은 방향만 참고.{f" VIX 미기록 {miss}건." if miss else ""}</div>'
    return _tbl(["VIX 시가", "거래", "승률", "합계", "PF"], rows, "ret") + note


def mom_tab(log, A, now):
    mtr = log.get("mom_track") or {}
    ms = log.get("mom_sig") or {}
    today = str(now.date())
    st = ms.get("state") if ms.get("d") == today else None
    lab = {"GO": "진입 조건", "VETO": "VIX 역행 · 관망", "NO": "대상 아님", "WAIT": "대기", "ERR": "오류", "OFF": "갭 없음"}
    sig = (f'<div class="card"><div class="ch"><span>오늘 신호</span><span class="chip">{lab.get(st, "장 전")}</span></div>'
           f'<div class="mut">{E(ms.get("why") or "09:45에 판정 — 커버 0.40 미만 + VIX가 갭 방향을 확인 + L1 백분위 50 이상 + 갭이 20일 추세와 같은 방향이면 진입")}</div></div>')
    pos = mtr.get("open")
    ph = ""
    if pos and pos.get("res") is None:
        p2 = dict(pos); p2["target"] = pos.get("trail_px") or pos.get("entry")
        ph = (f'<div class="card hero"><div class="ch"><span>보유 중</span><span class="chip">트레일 0.30%</span></div>'
              f'<div class="big">QQQ {pos["strike"]:.0f}{"P" if pos.get("opt_side") == "put" else "C"}</div>'
              f'<div class="mut">{pos.get("at")} 진입 · ${pos["premium"]} · OR 손절 {pos.get("or_stop")} · 트레일 {pos.get("trail_px", "—")}</div></div>')
    tl = mtr.get("trades", [])
    return (sig + ph + books_html(mtr.get("books"), A.GAP_SIZES, A.GAP_CAPITAL, "보관 트랙", tl, "bm")
            + f'<div class="card"><div class="ch"><span>성과</span></div>{stat_tiles(tl, mtr.get("books"), A.GAP_SIZES, A.GAP_CAPITAL)}</div>'
            + f'<div class="card"><div class="ch"><span>VIX 구간별</span><span class="mut">진입일 VIX 시가</span></div>{vix_band_table(tl)}</div>'
            + f'<div class="card"><div class="ch"><span>거래 기록</span><span class="mut">누르면 상세</span></div>'
            + trade_list(tl, "m", show_tk=False) + '</div>')


# ───────────────────────── 탭: 3층 ─────────────────────────
def l3_tab(log, A, st, now):
    vg = log.get("vix") or {}; pmv = log.get("pm"); op = log.get("open")

    def lamp(c, name, txt):
        return f'<div class="gate"><i class="{c}"></i><b>{name}</b><span>{txt}</span></div>'
    if vg.get("state") == "LIVE":
        l1 = lamp("go", "L1 변동성", f'통과 · 백분위 {vg["pct"]:.0f}%')
    elif vg.get("state") == "DEAD":
        l1 = lamp("no", "L1 변동성", f'미달 · 백분위 {vg["pct"]:.0f}% &lt; 50')
    else:
        l1 = lamp("wait", "L1 변동성", "조회 실패")
    if pmv and pmv.get("ok"):
        l2 = lamp("go", "L2 프리마켓", f'통과 · 위치 {pmv["pos"]:.2f}')
    elif pmv:
        l2 = lamp("no", "L2 프리마켓", f'미달 · 위치 {pmv["pos"]:.2f} ≤ 0.5')
    else:
        l2 = lamp("wait", "L2 프리마켓", "데이터 없음")
    if op:
        l3 = lamp("go", "L3 트리거", "보유 중")
    elif st and st.get("dev") is not None and st["dev"] <= -A.ENTRY_BAND_SIG:
        l3 = lamp("go", "L3 트리거", f'VWAP -1σ 터치 ({st["dev"]:+.2f}σ)')
    elif st:
        l3 = lamp("wait", "L3 트리거", f'-1σ 대기 (지금 {st["dev"]:+.2f}σ)')
    else:
        l3 = lamp("wait", "L3 트리거", "장외")
    d = (log.get("days") or {}).get(str(now.date()), {})
    gate = (f'<div class="card"><div class="ch"><span>3층 게이트</span></div>{l1}{l2}{l3}'
            f'<div class="mut sm">{E(d.get("status", "세션 대기"))}</div></div>')
    ph = ""
    if op:
        ph = (f'<div class="card hero"><div class="ch"><span>보유 중</span></div>'
              f'<div class="big">QQQ {op["strike"]:.0f}C</div>'
              f'<div class="mut">{op.get("entry_time")} 진입 · ${op["premium"]} · 손절(기초) {op.get("stop_px", "—")}</div></div>')
    itm = [t for t in log.get("trades", []) if str(t.get("version", "")).startswith("itm")]
    return (gate + ph + books_html(log.get("l3_books"), A.L3_SIZES, A.CAPITAL_START, "보관 트랙", itm, "bl")
            + f'<div class="card"><div class="ch"><span>성과</span></div>{stat_tiles(itm, log.get("l3_books"), A.L3_SIZES, A.CAPITAL_START)}</div>'
            + f'<div class="card"><div class="ch"><span>거래 기록</span><span class="mut">누르면 상세</span></div>'
            + trade_list(itm, "l", show_tk=False) + '</div>')


# ───────────────────────── 탭: 매크로 ─────────────────────────
def gamma_card():
    """감마 추정 기록(gex.json) — 보기만 하고 매매 판정에는 쓰지 않는다. 파일이 없거나 깨지면 빈 문자열."""
    try:
        import gex
        d, rec = sorted(gex.load()["days"].items())[-1]
        sl = rec.get("open") or rec["pre"]
        rows = ""
        for tk, x in sl.items():
            a = x["all"]
            fl = f'{a["flip"]:.0f}' if a.get("flip") else "없음"
            rows += (f'<div class="jrow"><span class="jd">{E(tk)}</span><span class="jm">풋월 {a["put_wall"] or 0:.0f} · '
                     f'플립 {fl} · 콜월 {a["call_wall"] or 0:.0f} · 당시 {x["S"]:.1f}</span>'
                     f'<b>{"양감마" if a["sign"] > 0 else "음감마"}</b></div>')
        at = next(iter(sl.values()))["at"]
        return (f'<div class="card"><div class="ch"><span>감마 추정 · {d[5:].replace("-", "/")} {E(at)}</span></div>{rows}'
                '<div class="mut sm">야후 미결제약정으로 계산한 추정치 · 기록만 하고 매매 판정에는 쓰지 않음</div></div>')
    except Exception:
        return ""


def macro_tab(log):
    mm = log.get("macro")
    if not mm:
        return '<div class="card"><div class="empty">매크로 유사일 데이터 없음 (장중 갱신)</div></div>'
    chips = "".join(f'<span class="chip">{E(x["name"])} {x["chg"]:+.2f}% · {x["pct"]}백분위</span>'
                    for x in mm.get("extremes", []))
    nu, nd = len(mm.get("up", [])), len(mm.get("dn", []))
    tot = max(nu + nd, 1)

    def lst(xs, cl):
        return "".join(f'<div class="jrow"><span class="jd">{x["d"][2:].replace("-", "/")}</span>'
                       f'<span class="jm">갭 {x["gap"]:+.2f}%</span><b class="{cl}">{x["ret"]:+.2f}%</b></div>'
                       for x in xs) or '<div class="empty">없음</div>'
    return (f'<div class="card"><div class="ch"><span>오늘 매크로 · 가장 극단인 4개</span></div>'
            f'<div class="chips">{chips}</div><div class="mut sm">과거 {mm["n_hist"]}일 · 지표 {mm["n_feat"]}개로 유사일 검색 · 참고용</div></div>'
            f'<div class="card"><div class="ch"><span>유사일 평균 움직임 폭</span></div>'
            f'<div class="big">{mm["rng"]:.2f}%</div><div class="mut">전체 평균 {mm["base_rng"]:.2f}% · '
            f'저점 {mm["lo_avg"]:+.2f}% · 고점 {mm["hi_avg"]:+.2f}%</div></div>'
            f'<div class="card"><div class="ch"><span>유사했던 {nu + nd}일의 결말</span></div>'
            f'<div class="split"><i class="up" style="width:{nu / tot * 100:.0f}%"></i><i class="dn" style="width:{nd / tot * 100:.0f}%"></i></div>'
            f'<div class="plab"><span class="up">상승 {nu}일</span><span class="dn">하락 {nd}일</span></div>'
            f'<div class="sub">올랐던 날</div>{lst(mm.get("up", []), "up")}'
            f'<div class="sub">빠졌던 날</div>{lst(mm.get("dn", []), "dn")}</div>')


# ───────────────────────── 페이지 ─────────────────────────
CSS = """
:root{--bg:#f4f6ff;--card:rgba(255,255,255,.66);--edge:rgba(255,255,255,.9);--line:rgba(15,23,42,.07);
--tx:#0b1020;--mut:#667085;--acc:linear-gradient(120deg,#22d3ee 0%,#818cf8 48%,#e879f9 100%);
--up:#059669;--dn:#e11d48;--wait:#d97706;--ink:#0b1020;--num:'Space Grotesk','Pretendard',system-ui,sans-serif}
*{margin:0;padding:0;box-sizing:border-box}
html{background:var(--bg)}
body{min-height:100vh;color:var(--tx);font:15px/1.5 'Pretendard','Noto Sans KR',system-ui,-apple-system,sans-serif;
background:var(--bg);-webkit-font-smoothing:antialiased;overflow-x:hidden}
body:before{content:'';position:fixed;inset:-20vmax;z-index:-1;pointer-events:none;
background:radial-gradient(38vmax 30vmax at 12% 8%,rgba(103,232,249,.55),transparent 62%),
radial-gradient(36vmax 32vmax at 92% 4%,rgba(167,139,250,.55),transparent 62%),
radial-gradient(40vmax 30vmax at 80% 62%,rgba(244,114,182,.28),transparent 65%),
radial-gradient(34vmax 28vmax at 5% 78%,rgba(129,140,248,.25),transparent 65%);
filter:saturate(1.1);animation:drift 26s ease-in-out infinite alternate}
@keyframes drift{to{transform:translate3d(-3vmax,2vmax,0) rotate(6deg)}}
.wrap{max-width:560px;margin:0 auto;padding:18px 16px 64px}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:22px}
.brand{display:flex;align-items:center;gap:10px;font:600 13px/1 var(--num);letter-spacing:.08em;text-transform:uppercase}
.brand i{width:8px;height:8px;border-radius:50%;background:var(--acc);box-shadow:0 0 10px rgba(129,140,248,.9)}
.pill{padding:7px 12px;border-radius:999px;background:var(--card);border:1px solid var(--edge);font-size:12px;color:var(--mut);
backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px)}
.pill b{color:var(--tx);font-weight:600}
.hero-top{display:flex;align-items:center;gap:16px;margin:0 0 20px}
.orb{position:relative;flex:0 0 72px;height:72px;border-radius:50%}
.orb:before,.orb:after{content:'';position:absolute;inset:0;border-radius:50%}
.orb:before{background:conic-gradient(from 0deg,#22d3ee,#818cf8,#e879f9,#fbcfe8,#22d3ee);filter:blur(1px);animation:spin 9s linear infinite}
.orb:after{inset:8px;background:radial-gradient(circle at 35% 30%,#fff 0,rgba(255,255,255,.85) 22%,rgba(255,255,255,.15) 60%,transparent 70%);
backdrop-filter:blur(6px)}
.orb span{position:absolute;inset:-10px;border-radius:50%;background:var(--acc);filter:blur(22px);opacity:.45;animation:pulse 3.2s ease-in-out infinite}
.orb.wait:before{background:conic-gradient(from 0deg,#fde68a,#fb923c,#f9a8d4,#fde68a)}
.orb.wait span{background:linear-gradient(120deg,#fde68a,#fb923c)}
.orb.idle:before{background:conic-gradient(from 0deg,#cbd5e1,#a5b4fc,#e2e8f0,#cbd5e1);animation-duration:22s}
.orb.idle span{opacity:.2;animation:none}
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes pulse{50%{opacity:.75;transform:scale(1.08)}}
@media (prefers-reduced-motion:reduce){.orb:before,.orb span,body:before{animation:none}}
h1{font-size:27px;line-height:1.18;font-weight:750;letter-spacing:-.025em}
h1 em{font-style:normal;background:var(--acc);-webkit-background-clip:text;background-clip:text;color:transparent}
.when{color:var(--mut);font:500 12.5px/1.4 var(--num);letter-spacing:.02em;margin-bottom:6px}
.tabs{position:relative;display:flex;gap:4px;padding:4px;margin:0 0 16px;border-radius:999px;background:var(--card);border:1px solid var(--edge);
backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);box-shadow:0 6px 24px rgba(79,70,229,.08)}
.tab{position:relative;z-index:1;flex:1;padding:10px 6px;border-radius:999px;border:0;background:transparent;color:var(--mut);font:600 14px/1 inherit;cursor:pointer;transition:color .25s}
.tab[aria-selected="true"]{color:#fff}
.tind{position:absolute;z-index:0;top:4px;bottom:4px;left:0;border-radius:999px;background:var(--ink);box-shadow:0 6px 18px rgba(11,16,32,.25);will-change:transform,width}
.panes{display:flex;align-items:flex-start;overflow-x:auto;overflow-y:hidden;scroll-snap-type:x mandatory;-webkit-overflow-scrolling:touch;
overscroll-behavior-x:contain;scrollbar-width:none;margin:0 -16px;transition:height .3s ease}
.panes::-webkit-scrollbar{display:none}
.pane{flex:0 0 100%;min-width:0;padding:0 16px;scroll-snap-align:start;scroll-snap-stop:always;transition:opacity .25s}
.panes.moving .pane{opacity:.92}
@keyframes fade{from{opacity:0;transform:translateY(4px)}}
.card{background:var(--card);border:1px solid var(--edge);border-radius:24px;padding:16px;margin-bottom:12px;
backdrop-filter:blur(18px) saturate(1.2);-webkit-backdrop-filter:blur(18px) saturate(1.2);box-shadow:0 10px 30px rgba(79,70,229,.07)}
.card.hero{border:1.5px solid transparent;background:linear-gradient(rgba(255,255,255,.82),rgba(255,255,255,.82)) padding-box,var(--acc) border-box;
box-shadow:0 14px 40px rgba(129,140,248,.22)}
.ch{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:12px;font-weight:650;font-size:14px}
.mut{color:var(--mut);font-weight:400;font-size:12.5px}
.sm{margin-top:10px;font-size:12px}
.chip{display:inline-block;padding:4px 10px;border-radius:999px;background:rgba(129,140,248,.12);color:#4338ca;font-size:12px;font-weight:600;margin:0 6px 6px 0}
.chips{margin-bottom:4px}
.big{font:700 28px/1.15 var(--num);letter-spacing:-.02em}
.up{color:var(--up)}.dn{color:var(--dn)}
.empty{color:var(--mut);font-size:13px;padding:10px 2px}
.tks{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.tk{border-radius:20px;padding:12px;background:rgba(255,255,255,.55);border:1px solid var(--line)}
.tk.go{border:1.5px solid transparent;background:linear-gradient(#fff,#fff) padding-box,var(--acc) border-box;box-shadow:0 8px 26px rgba(129,140,248,.25)}
.tk-h{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}
.tk-ic{width:32px;height:32px;border-radius:11px;background:var(--ink);color:#fff;display:grid;place-items:center;font:700 13px/1 var(--num)}
.tk.go .tk-ic{background:var(--acc)}
.tk-st{font-size:11.5px;font-weight:600;padding:4px 9px;border-radius:999px;background:rgba(15,23,42,.05);color:var(--mut)}
.tk.go .tk-st{background:var(--ink);color:#fff}.tk.ok .tk-st{color:var(--up)}.tk.wait .tk-st{color:var(--wait)}
.tk-n{font:700 18px/1.2 var(--num)}.tk-s{color:var(--mut);font-size:12px;margin-bottom:8px;min-height:18px}
.tk-kv{display:flex;justify-content:space-between;font-size:13px;padding:2px 0}.tk-kv span{color:var(--mut)}.tk-kv b{font-family:var(--num)}
.tk-w{margin-top:8px;font-size:12px;color:#334155;line-height:1.4}
.pos-h{display:flex;justify-content:space-between;align-items:flex-end;gap:8px}
.prog{margin-top:14px}.pbar{height:8px;border-radius:99px;background:rgba(15,23,42,.06);overflow:hidden}
.pbar i{display:block;height:100%;border-radius:99px;background:var(--acc);box-shadow:0 0 12px rgba(129,140,248,.6)}
.plab{display:flex;justify-content:space-between;font:500 11.5px/1.3 var(--num);color:var(--mut);margin-top:6px}
.brow{display:flex;align-items:center;gap:12px;padding:10px 0;border-top:1px solid var(--line)}
.bx:first-of-type>.brow{border-top:0}
.bpill{flex:0 0 54px;text-align:center;padding:9px 0;border-radius:14px;background:rgba(15,23,42,.045);font:700 14px/1 var(--num)}
.bmid{flex:1;min-width:0}.bcap{font:600 15px/1.3 var(--num)}.bsub{font-size:12px;color:var(--mut)}
.bbar{height:4px;border-radius:9px;background:rgba(15,23,42,.06);margin-top:6px;overflow:hidden}
.bbar i{display:block;height:100%;background:var(--acc)}.bbar i.dn{background:var(--dn)}
.bpl{font:700 15px/1 var(--num);min-width:70px;text-align:right}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.tile{background:rgba(255,255,255,.6);border:1px solid var(--line);border-radius:18px;padding:11px 6px;text-align:center}
.tile b{display:block;font:700 19px/1.2 var(--num)}.tile span{font-size:11px;color:var(--mut)}
.trow{display:flex;align-items:center;gap:12px;padding:11px 12px;margin:0 -4px 8px;border-radius:18px;
background:rgba(255,255,255,.6);border:1px solid var(--line);cursor:pointer;transition:.15s}
.trow:active{transform:scale(.99);background:#fff}
.ico{flex:0 0 36px;height:36px;border-radius:12px;display:grid;place-items:center;font-weight:700}
.ico.p{background:rgba(225,29,72,.09);color:var(--dn)}.ico.c{background:rgba(5,150,105,.1);color:var(--up)}
.tmid{flex:1;min-width:0}.tt{font:600 14px/1.35 var(--num)}.tt em{font-style:normal;font-size:11px;color:var(--wait);margin-left:4px}.tt em.rp{color:var(--up)}
.ts{font-size:12px;color:var(--mut);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tpl{font:700 15px/1 var(--num)}.arr{color:var(--mut);font-size:18px;transition:transform .2s}
details[open]>summary .arr{transform:rotate(90deg)}
summary{list-style:none;cursor:pointer}summary::-webkit-details-marker{display:none}
summary:focus-visible,.tab:focus-visible{outline:2px solid var(--ink);outline-offset:2px}
.tdet{display:grid;grid-template-columns:1fr 1fr;gap:8px 12px;padding:4px 10px 14px;font-size:12.5px}
.tdet span{display:block;color:var(--mut);font-size:11px}.tdet b{font-weight:500}
.fold summary{list-style:none;cursor:pointer;font-weight:650;font-size:14px;display:flex;justify-content:space-between;align-items:center;gap:8px}
.fold summary::-webkit-details-marker{display:none}
.fold summary:after{content:'›';color:var(--mut);font-size:20px;transition:transform .2s}
.fold[open] summary:after{transform:rotate(90deg)}
.fold[open] summary{margin-bottom:12px}
.fold.old{background:rgba(255,255,255,.45)}
.fold .card{background:rgba(255,255,255,.55);box-shadow:none}
.jrow{display:flex;gap:12px;align-items:flex-start;padding:9px 0;border-top:1px solid var(--line);font-size:12.5px}
.jd{flex:0 0 42px;color:var(--mut);font-family:var(--num)}.jm{flex:1;color:#334155;line-height:1.45}
.jm i{font-style:normal;font-weight:700;background:var(--acc);-webkit-background-clip:text;background-clip:text;color:transparent}
.jrow b{font-family:var(--num)}
.lrow{display:grid;grid-template-columns:1fr auto auto auto;gap:10px;font-size:12.5px;padding:8px 0;border-top:1px solid var(--line)}
.lrow span:not(:first-child){font-family:var(--num)}
.lrow i{font-style:normal;color:var(--wait)}
.sub{font-weight:650;font-size:13px;margin:14px 0 8px}
.rules p{font-size:13px;margin-bottom:8px;color:#334155}.rules b{color:var(--tx);margin-right:6px}
.gate{display:flex;align-items:center;gap:10px;padding:9px 0;border-top:1px solid var(--line);font-size:13px}
.gate:first-of-type{border-top:0}.gate i{width:10px;height:10px;border-radius:50%;background:#cbd5e1}
.gate i.go{background:var(--up);box-shadow:0 0 10px rgba(5,150,105,.6)}.gate i.no{background:var(--dn)}.gate i.wait{background:var(--wait)}
.gate b{flex:0 0 92px}.gate span{color:var(--mut)}
.split{display:flex;height:10px;border-radius:99px;overflow:hidden;margin:4px 0}
.split i.up{background:var(--up)}.split i.dn{background:var(--dn)}
.brow{cursor:pointer}.brow .arr{margin-left:-4px}
.bcap i{font-style:normal;font-size:12.5px;font-weight:700;margin-left:6px}
.bdet{padding:4px 0 14px}
.sgrid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:12px}
.sgrid div{background:rgba(255,255,255,.6);border:1px solid var(--line);border-radius:14px;padding:8px 10px}
.sgrid span{display:block;font-size:11px;color:var(--mut)}.sgrid b{font:600 13.5px/1.3 var(--num)}
.tblw{overflow-x:auto;border-radius:14px;border:1px solid var(--line);background:rgba(255,255,255,.55);margin-top:8px}
.tbl{width:100%;border-collapse:collapse;font-size:12.5px}
.tbl th{font-weight:600;font-size:11px;color:var(--mut);text-align:right;padding:8px 10px;border-bottom:1px solid var(--line);background:rgba(15,23,42,.025)}
.tbl td{text-align:right;padding:7px 10px;border-top:1px solid var(--line);font-family:var(--num)}
.tbl th:first-child,.tbl td:first-child{text-align:left}
.tbl tr:first-child td{border-top:0}
.tbl td.mut{color:var(--mut);font-family:inherit}
.tbl.mini{font-size:12px}
.tbl.hrow th,.tbl.hrow td{text-align:center;padding:8px 4px}.tbl.hrow td{font-weight:700;font-size:14px}.tbl.ret td{font-weight:600}
.tdet .full{grid-column:1/-1}
.topr{display:flex;gap:8px;align-items:center}
.pdlg{margin:auto;border:0;border-radius:22px;padding:20px;max-width:min(420px,calc(100vw - 32px));background:#fff;color:var(--ink);box-shadow:0 20px 60px rgba(11,16,32,.25)}
.pdlg::backdrop{background:rgba(11,16,32,.35)}
.pdlg h3{margin:0 0 8px;font-size:17px}.pdlg ol{padding-left:20px;margin:10px 0;font-size:13.5px;line-height:1.7}
.pdlg textarea{width:100%;box-sizing:border-box;font:11px/1.4 var(--num);border:1px solid var(--line);border-radius:12px;padding:8px;word-break:break-all}
.pdbtns{display:flex;gap:8px;justify-content:flex-end;margin-top:10px}
.pdb{border:1px solid var(--line);background:#fff;border-radius:999px;padding:6px 12px;font:600 12px/1 inherit;cursor:pointer}
.bell{white-space:nowrap;border:0;border-radius:999px;padding:7px 12px;font:600 12px/1 inherit;color:#fff;background:var(--ink);cursor:pointer}
.live{display:inline-flex;align-items:center;gap:6px;margin-right:6px;padding:3px 9px 3px 7px;border-radius:999px;background:#e11d48;color:#fff;font:700 11px/1.2 var(--num);letter-spacing:.06em}
.live i{width:7px;height:7px;border-radius:50%;background:#fff;animation:blink 1.2s ease-in-out infinite}
@keyframes blink{50%{opacity:.25}}
.liveC{box-shadow:0 0 0 4px rgba(225,29,72,.10),0 14px 40px rgba(225,29,72,.18)}
.donebadge{display:inline-block;padding:4px 10px;border-radius:999px;background:var(--ink);color:#fff;font-size:12px;font-weight:700}
.doneC.win .donebadge{background:var(--up)}.doneC.loss .donebadge{background:var(--dn)}
.tbl.money td{font-size:12.5px}
.flash{animation:flash 1.2s ease-out 3}
@keyframes flash{0%{transform:scale(1)}30%{transform:scale(1.02);box-shadow:0 0 0 8px rgba(129,140,248,.35)}100%{transform:scale(1)}}
@media (prefers-reduced-motion:reduce){.live i,.flash{animation:none}}
.foot{text-align:center;color:var(--mut);font-size:11.5px;margin-top:24px;line-height:1.7}
.today{display:flex;flex-wrap:wrap;gap:6px;margin:-6px 0 18px}
.tchip{display:inline-flex;align-items:center;gap:6px;padding:6px 11px;border-radius:999px;background:var(--card);border:1px solid var(--edge);
font:600 12.5px/1.2 var(--num);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px)}
.tchip i{font-style:normal;color:var(--mut);font-weight:500}
.tchip.up b{color:var(--up)}.tchip.dn b{color:var(--dn)}.tchip.wait b{color:var(--wait)}
.tchip.live{border-color:rgba(225,29,72,.35)}.tchip.live b{color:var(--dn)}
.tchip.old{opacity:.7}
/* ── 다크 테마 (html[data-theme=dark]) ── */
html[data-theme=dark]{color-scheme:dark;--bg:#070a14;--card:rgba(20,24,46,.62);--edge:rgba(255,255,255,.09);--line:rgba(255,255,255,.08);
--tx:#e8ebff;--mut:#8f97bd;--up:#34d399;--dn:#fb7185;--wait:#fbbf24;--ink:#e8ebff;--surf:rgba(255,255,255,.045);--surf2:rgba(255,255,255,.07)}
html[data-theme=dark] body:before{opacity:.32}
html[data-theme=dark] .card{box-shadow:0 10px 30px rgba(0,0,0,.35)}
html[data-theme=dark] .card.hero{background:linear-gradient(rgba(14,18,38,.92),rgba(14,18,38,.92)) padding-box,var(--acc) border-box;box-shadow:0 14px 40px rgba(129,140,248,.25)}
html[data-theme=dark] .tk,html[data-theme=dark] .tile,html[data-theme=dark] .trow,html[data-theme=dark] .sgrid div,
html[data-theme=dark] .tblw,html[data-theme=dark] .fold.old,html[data-theme=dark] .fold .card{background:var(--surf)}
html[data-theme=dark] .tk.go{background:linear-gradient(#11152d,#11152d) padding-box,var(--acc) border-box}
html[data-theme=dark] .trow:active{background:var(--surf2)}
html[data-theme=dark] .tk-st,html[data-theme=dark] .bpill,html[data-theme=dark] .pbar,html[data-theme=dark] .bbar,html[data-theme=dark] .tbl th{background:var(--surf2)}
html[data-theme=dark] .chip{background:rgba(129,140,248,.18);color:#c7d2fe}
html[data-theme=dark] .tk-w,html[data-theme=dark] .jm,html[data-theme=dark] .rules p{color:#b6bddc}
html[data-theme=dark] .tind{background:var(--acc);box-shadow:0 6px 22px rgba(129,140,248,.45)}
html[data-theme=dark] .tab[aria-selected="true"]{color:#070a14}
html[data-theme=dark] .bell,html[data-theme=dark] .tk.go .tk-st{background:var(--acc);color:#070a14}
html[data-theme=dark] .tk-ic{background:#1f2547;color:var(--tx)}
html[data-theme=dark] .donebadge{background:#2a3160}
html[data-theme=dark] .gate i{background:#3b4266}
html[data-theme=dark] .orb:after{inset:6px;background:radial-gradient(circle at 35% 30%,rgba(255,255,255,.55) 0,rgba(20,24,46,.55) 30%,#0b0f22 68%)}
html[data-theme=dark] .pdlg{background:#12162b;color:var(--tx)}
html[data-theme=dark] .pdb{background:#1b2040;color:var(--tx)}
html[data-theme=dark] .pdlg textarea{background:#0b0f20;color:var(--tx)}
.thm{flex:0 0 34px;height:34px;border-radius:50%;border:1px solid var(--edge);background:var(--card);color:var(--tx);font-size:16px;line-height:1;cursor:pointer;
backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px)}
.toast{position:fixed;left:50%;bottom:28px;transform:translate(-50%,20px);opacity:0;padding:9px 16px;border-radius:999px;background:var(--ink);color:var(--bg);
font:600 13px/1 inherit;transition:.25s;pointer-events:none;z-index:9}
.toast.on{opacity:1;transform:translate(-50%,0)}
"""

THEME_HEAD = """<script>(function(){var m='auto';try{m=localStorage.getItem('odte_theme')||'auto'}catch(e){}
var h=new Date().getHours(),t=(m==='light'||m==='dark')?m:((h>=19||h<7)?'dark':'light');
document.documentElement.setAttribute('data-theme',t);document.documentElement.setAttribute('data-mode',m)})();</script>"""

JS = """
(function(){
  var tabs=[].slice.call(document.querySelectorAll('.tab')),panes=[].slice.call(document.querySelectorAll('.pane'));
  var box=document.querySelector('.panes'),ind=document.querySelector('.tind'),cur=0,raf=0,tmr=0;
  var reduce=window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches;
  function place(f){  // f = 0..n-1 (소수점 = 스와이프 중간)
    var a=Math.max(0,Math.min(tabs.length-1,Math.floor(f))),b=Math.min(tabs.length-1,a+1),t=f-a;
    var A=tabs[a],B=tabs[b],x=A.offsetLeft+(B.offsetLeft-A.offsetLeft)*t,w=A.offsetWidth+(B.offsetWidth-A.offsetWidth)*t;
    ind.style.width=w+'px';ind.style.transform='translateX('+x+'px)'}
  function fit(i){if(panes[i])box.style.height=panes[i].offsetHeight+'px'}
  function mark(i){cur=i;tabs.forEach(function(t,k){t.setAttribute('aria-selected',k===i?'true':'false');t.tabIndex=k===i?0:-1});fit(i);
    try{localStorage.setItem('odte_tab',i)}catch(e){}}
  function go(i,smooth){box.scrollTo({left:i*box.clientWidth,behavior:(smooth&&!reduce)?'smooth':'auto'});mark(i);place(i)}
  tabs.forEach(function(t,i){t.addEventListener('click',function(){
    if(i!==cur&&window.scrollY>box.offsetTop-80)window.scrollTo({top:Math.max(0,box.offsetTop-90),behavior:reduce?'auto':'smooth'});
    go(i,true)});
    t.addEventListener('keydown',function(e){var d=e.key==='ArrowRight'?1:e.key==='ArrowLeft'?-1:0;
      var j=e.key==='Home'?0:e.key==='End'?tabs.length-1:d?(i+d+tabs.length)%tabs.length:-1;
      if(j<0)return;e.preventDefault();go(j,true);tabs[j].focus()})});
  var snapEv=('onscrollsnapchange' in window);
  if(snapEv)box.addEventListener('scrollsnapchange',function(e){var i=panes.indexOf(e.snapTargetInline);if(i>=0&&i!==cur)mark(i)});
  box.addEventListener('scroll',function(){
    cancelAnimationFrame(raf);raf=requestAnimationFrame(function(){place(box.scrollLeft/box.clientWidth)});
    box.classList.add('moving');clearTimeout(tmr);tmr=setTimeout(function(){box.classList.remove('moving');
      var i=Math.round(box.scrollLeft/box.clientWidth);if(!snapEv&&i!==cur)mark(i);else fit(cur)},90)},{passive:true});
  // 펼침·접힘으로 높이가 바뀌면 다시 맞춘다
  if('ResizeObserver' in window){var ro=new ResizeObserver(function(){fit(cur)});panes.forEach(function(p){ro.observe(p)})}
  window.addEventListener('resize',function(){go(cur,false)});
  // ── 테마: 자동(19~07시 다크) · 라이트 · 다크 ──
  var R=document.documentElement,thm=document.getElementById('thm'),MODES=['auto','light','dark'],
      ICON={auto:'🕘',light:'☀️',dark:'🌙'},NAME={auto:'자동 (저녁 7시~아침 7시 다크)',light:'라이트',dark:'다크'};
  function effT(m){var h=new Date().getHours();return (m==='light'||m==='dark')?m:((h>=19||h<7)?'dark':'light')}
  function applyT(m){var t=effT(m);R.setAttribute('data-theme',t);R.setAttribute('data-mode',m);if(thm){thm.textContent=ICON[m];thm.title='테마: '+NAME[m]}
    var mc=document.querySelector('meta[name=theme-color]');if(mc)mc.setAttribute('content',t==='dark'?'#070a14':'#f4f6ff')}
  function toast(t){var d=document.getElementById('toast');if(!d){d=document.createElement('div');d.id='toast';d.className='toast';d.setAttribute('role','status');document.body.appendChild(d)}
    d.textContent=t;d.classList.add('on');clearTimeout(d._t);d._t=setTimeout(function(){d.classList.remove('on')},1600)}
  var mode=R.getAttribute('data-mode')||'auto';applyT(mode);
  if(thm)thm.onclick=function(){mode=MODES[(MODES.indexOf(mode)+1)%3];try{localStorage.setItem('odte_theme',mode)}catch(e){}applyT(mode);toast('테마: '+NAME[mode])};
  setInterval(function(){if(mode==='auto')applyT(mode)},60000);
  var s0=0;try{var s=+localStorage.getItem('odte_tab');if(s>=0&&s<tabs.length)s0=s}catch(e){}
  go(s0,false);
  if('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(function(){});
  var b=document.body,sig=b.getAttribute('data-sig')||'',bell=document.getElementById('bell');
  var canN=('Notification' in window);
  // ── 앱 푸시 설정: 이 기기에서 키를 만들고 구독 → 설정 코드를 GitHub 시크릿 PUSH_CONFIG에 붙여넣는다 ──
  var pushCode=null;try{pushCode=localStorage.getItem('odte_push')}catch(e){}
  var dlg=document.getElementById('pushdlg'),$=function(i){return document.getElementById(i)};
  var ios=/iP(hone|ad|od)/.test(navigator.userAgent),standalone=(window.matchMedia&&matchMedia('(display-mode: standalone)').matches)||navigator.standalone;
  function showCode(c){$('pdcode').value=c;$('pdcode').hidden=false;$('pdsteps').hidden=false;$('pdgo').textContent='새로 만들기'}
  function msg(t){$('pdmsg').textContent=t}
  if(bell&&dlg&&dlg.showModal){bell.hidden=false;bell.textContent=pushCode?'🔔 켜짐':'🔔 알림';
    bell.onclick=function(){msg(pushCode?'이 기기는 설정 코드가 만들어져 있습니다. GitHub에 등록했으면 끝입니다.':
      (ios&&!standalone?'iPhone은 Safari 공유 버튼 → "홈 화면에 추가" 후, 홈 화면 아이콘으로 열어서 눌러주세요.':'아래 버튼을 누르고 알림을 허용해주세요.'));
      if(pushCode)showCode(pushCode);dlg.showModal()}}
  if($('pdgo'))$('pdgo').onclick=function(){
    if(!('serviceWorker' in navigator)||!('PushManager' in window)||!canN){
      msg(ios&&!standalone?'iPhone은 Safari 공유 버튼 → "홈 화면에 추가" 후, 홈 화면 아이콘으로 열어서 다시 눌러주세요.':'이 브라우저는 앱 알림을 지원하지 않습니다.');return}
    var go=$('pdgo');go.disabled=true;var stepN='';
    function st(n,t){stepN=n;msg(n+' '+t)}
    function tmo(p,ms){return Promise.race([p,new Promise(function(_,rj){setTimeout(function(){rj(new Error('응답 없음 ('+ms/1000+'초)'))},ms)})])}
    function perm(){return new Promise(function(ok){var r=Notification.requestPermission(ok);if(r&&r.then)r.then(ok)})}
    function swReg(){return navigator.serviceWorker.getRegistration().then(function(r){return r||navigator.serviceWorker.register('sw.js')})
      .then(function(r){return r.active?r:tmo(navigator.serviceWorker.ready,15000)})}
    var kp,pub,d,reg;st('1/4','알림 권한 요청…');
    perm().then(function(p){
      if(p!=='granted')throw new Error('알림 권한이 꺼져 있습니다 ('+p+'). 폰 설정에서 이 앱 알림을 허용한 뒤 다시 눌러주세요.');
      st('2/4','서비스워커 준비…');return tmo(swReg(),20000)})
    .then(function(r){reg=r;st('3/4','키 만드는 중…');return crypto.subtle.generateKey({name:'ECDSA',namedCurve:'P-256'},true,['sign'])})
    .then(function(k){kp=k;return crypto.subtle.exportKey('raw',k.publicKey)}).then(function(r){pub=new Uint8Array(r);return crypto.subtle.exportKey('jwk',kp.privateKey)})
    .then(function(j){d=j.d;return reg.pushManager.getSubscription()}).then(function(o){return o?o.unsubscribe():null})
    .then(function(){st('4/4','푸시 구독 중… (최대 30초)');return tmo(reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:pub}),30000)})
    .then(function(sub){var c=btoa(JSON.stringify({s:sub.toJSON(),k:d}));pushCode=c;try{localStorage.setItem('odte_push',c)}catch(e){}
      bell.textContent='🔔 켜짐';showCode(c);msg('설정 코드가 만들어졌습니다. 아래 순서대로 GitHub에 한 번만 등록하면 끝입니다.')})
    .catch(function(e){msg('실패 ['+stepN+'] '+(e&&e.message||e)+' — 화면을 새로고침한 뒤 다시 눌러주세요. 계속 안 되면 이 문구를 알려주세요.')})
    .then(function(){go.disabled=false})};
  if($('pdcopy'))$('pdcopy').onclick=function(){var t=$('pdcode');
    (navigator.clipboard?navigator.clipboard.writeText(t.value):Promise.reject()).then(function(){$('pdcopy').textContent='복사됨'})
    .catch(function(){t.select();try{document.execCommand('copy');$('pdcopy').textContent='복사됨'}catch(e){}})};
  function pop(t,body){try{if(pushCode||!canN||Notification.permission!=='granted')return;
    var o={body:body,icon:'icon-192.png',badge:'badge-96.png',tag:sig};
    if(navigator.serviceWorker&&navigator.serviceWorker.ready){navigator.serviceWorker.ready.then(function(r){r.showNotification(t,o)}).catch(function(){new Notification(t,o)})}
    else new Notification(t,o)}catch(e){}}
  var last=null;try{last=localStorage.getItem('odte_sig')}catch(e){}
  if(sig&&last!==null&&sig!==last){pop(b.getAttribute('data-nt'),b.getAttribute('data-nb'));
    var c=document.querySelector('.liveC,.doneC');if(c)c.classList.add('flash')}
  try{localStorage.setItem('odte_sig',sig)}catch(e){}
  setTimeout(function(){location.reload()},150000);
})();
"""

WD = "월화수목금토일"


PUSH_DLG = (
    '<dialog id="pushdlg" class="pdlg" aria-labelledby="pdh"><form method="dialog">'
    '<h3 id="pdh">폰 알림 켜기</h3><p id="pdmsg" class="mut"></p>'
    '<ol id="pdsteps" hidden><li>아래 설정 코드를 복사 <button type="button" id="pdcopy" class="pdb">복사</button></li>'
    '<li><a href="https://github.com/macchiatopsk-create/0-DTE-trading/settings/secrets/actions/new" target="_blank" rel="noopener">GitHub 시크릿 등록</a>'
    ' — 이름 <b>PUSH_CONFIG</b>, 값에 붙여넣기</li><li>끝. 다음 거래부터 진입·종료 때 이 앱으로 알림이 옵니다</li></ol>'
    '<textarea id="pdcode" readonly hidden rows="4" aria-label="설정 코드"></textarea>'
    '<p class="mut sm">설정 코드는 이 기기에서 만든 비밀값입니다. GitHub 시크릿에만 넣고 다른 곳에 붙이지 마세요.</p>'
    '<div class="pdbtns"><button type="button" id="pdgo" class="bell">이 기기에서 알림 켜기</button>'
    '<button value="close" class="pdb">닫기</button></div></form></dialog>')


def _pc1(x):
    return f"{x:+.1f}%" if isinstance(x, (int, float)) else "—"


def today_brief(log, A, now):
    """맨 위 한 줄 요약 — 갭필 v2·모멘텀·3층 오늘 상황을 다 본다 (예전엔 갭필 v2만 봐서 다른 트랙이 거래해도 '진입 없음')."""
    today = str(now.date())
    tr = log.get(A.V2_KEY) or {}
    mtr = log.get("mom_track") or {}
    ms = log.get("mom_sig") or {}
    l3d = (log.get("days") or {}).get(today) or {}
    l3st = str(l3d.get("status", ""))
    opens, dones, chips = [], [], []

    def lab(t, tk="QQQ"):
        side = t.get("opt_side") or t.get("side") or "call"
        k = t.get("strike")
        return f'{t.get("tk", tk)} {k:.0f}{"P" if side == "put" else "C"}' if isinstance(k, (int, float)) else t.get("tk", tk)

    # 갭필 v2
    p = tr.get("open")
    d = next((t for t in reversed(tr.get("trades", [])) if t.get("date") == today), None)
    vday = (tr.get("days") or {}).get(today)
    if p and p.get("res") is None and p.get("date") == today:
        opens.append(("갭필", lab(p))); chips.append(("갭필", "보유 " + lab(p), "live"))
    elif d:
        dones.append(("갭필", lab(d), d.get("pnl_pct"))); chips.append(("갭필", _pc1(d.get("pnl_pct")), _cls(d.get("pnl_pct"))))
    elif vday:
        chips.append(("갭필", "스킵", ""))
    else:
        chips.append(("갭필", "09:45 판정", "wait"))
    # 모멘텀
    p = mtr.get("open")
    d = next((t for t in reversed(mtr.get("trades", [])) if t.get("date") == today), None)
    if p and p.get("res") is None and p.get("date") == today:
        opens.append(("모멘텀", lab(p))); chips.append(("모멘텀", "보유 " + lab(p), "live"))
    elif d:
        dones.append(("모멘텀", lab(d), d.get("pnl_pct"))); chips.append(("모멘텀", _pc1(d.get("pnl_pct")), _cls(d.get("pnl_pct"))))
    elif ms.get("d") == today:
        chips.append(("모멘텀", {"VETO": "VIX 역행", "WAIT": "대기", "GO": "조건 충족", "ERR": "오류"}.get(ms.get("state"), "대상 아님"),
                      "wait" if ms.get("state") == "WAIT" else ""))
    else:
        chips.append(("모멘텀", "09:45 판정", "wait"))
    # 3층
    p = log.get("open")
    d = next((t for t in reversed(log.get("trades", [])) if t.get("date") == today and str(t.get("version", "")).startswith("itm")), None)
    l3wait = l3st.startswith("WAIT") and now.time() < dt.time(11, 30)
    if p and p.get("date") == today:
        opens.append(("3층", lab(p))); chips.append(("3층", "보유 " + lab(p), "live"))
    elif d:
        dones.append(("3층", lab(d), d.get("pnl_pct"))); chips.append(("3층", _pc1(d.get("pnl_pct")), _cls(d.get("pnl_pct"))))
    elif l3wait:
        chips.append(("3층", "-1σ 대기", "wait"))
    elif l3st:
        chips.append(("3층", "미통과" if ("NO" in l3st and "GO" in l3st) or "NO TRADE" in l3st else "진입 없음", ""))
    else:
        chips.append(("3층", "10:05~", "wait"))

    wk = now.weekday() >= 5
    pre = not wk and now.time() < dt.time(9, 45)
    orb = "idle"
    if opens:
        orb = ""
        head = (f'<em>{opens[0][0]} {opens[0][1]}</em><br>보유 중' if len(opens) == 1
                else f'<em>{len(opens)}건</em> 보유 중<br>' + " · ".join(n for n, _ in opens))
    elif dones:
        if len(dones) == 1:
            n, l, x = dones[0]
            head = f'오늘 {n} {l}<br><em>{_pc1(x)}</em>'
        else:
            w = sum(1 for *_, x in dones if isinstance(x, (int, float)) and x > 0)
            head = f'오늘 거래 <em>{len(dones)}건</em><br>{w}승 {len(dones) - w}패'
        if l3wait:
            orb = "wait"
    elif wk:
        head = '주말<br><em>월요일 09:45</em> 판정'
    elif pre:
        head, orb = '<em>09:45</em> 판정<br>대기 중', "wait"
    elif l3wait:
        head, orb = '3층 <em>대기 중</em><br>11:25까지 -1σ 터치', "wait"
    old = sum(1 for g in (log.get("gap_tracks") or {}).values() for t in g.get("trades", []) if t.get("date") == today)
    if opens or dones or wk or pre or l3wait:
        pass
    elif old:
        head = f'이전 갭필만 <em>{old}건</em><br>주력 트랙은 진입 없음'
    elif vday or ms.get("d") == today or l3st:
        head = '오늘은<br><em>진입 없음</em>'
    else:
        head = '판정 기록<br><em>없음</em>'
    strip = "" if wk else ('<div class="today">' + "".join(
        f'<span class="tchip {c}"><i>{n}</i><b>{E(v)}</b></span>' for n, v, c in chips)
        + (f'<span class="tchip old"><i>이전 갭필</i><b>{old}건</b></span>' if old else "") + '</div>')
    return orb, head, strip


def render(log, st, A):
    now = dt.datetime.now(A.NY)
    tr = log.get(A.V2_KEY) or {}
    today = str(now.date())
    pos = tr.get("open")
    done_today = next((t for t in reversed(tr.get("trades", [])) if t.get("date") == today), None)
    orb, head_html, strip_html = today_brief(log, A, now)
    tabs = [("갭필", gap_tab(log, A, now)), ("모멘텀", mom_tab(log, A, now)),
            ("3층", l3_tab(log, A, st, now)), ("매크로", gamma_card() + macro_tab(log))]
    tb = "".join(f'<button type="button" class="tab" role="tab" id="tab{i}" aria-selected="{"true" if i == 0 else "false"}"'
                 f' tabindex="{0 if i == 0 else -1}">{n}</button>' for i, (n, _) in enumerate(tabs))
    pn = "".join(f'<section class="pane" role="tabpanel" aria-labelledby="tab{i}">{h}</section>' for i, (_, h) in enumerate(tabs))
    lp = log.get("last_poll", "")
    sig = ntitle = nbody = ""
    if pos and pos.get("res") is None and pos.get("date") == today:
        sig = f'open|{today}|{pos.get("tk")}{pos.get("strike")}'
        ntitle = f'갭필 진입 · {pos.get("tk", "QQQ")} {pos["strike"]:.0f}{"P" if pos.get("opt_side") == "put" else "C"}'
        nbody = f'{pos.get("at", "")} 진입 · ${pos.get("premium")} · {pos.get("exit_rule", "")}'
    elif done_today:
        sig = f'done|{today}|{done_today.get("tk")}|{done_today.get("pnl_pct")}'
        ntitle = f'갭필 종료 · {done_today.get("tk", "QQQ")} {done_today["pnl_pct"]:+.1f}%'
        nbody = f'{_res_ko(done_today.get("res"))} · {done_today.get("at", "")}→{done_today.get("exit_at", "")}'
    return f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">{THEME_HEAD}
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>0DTE 갭필</title>
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#f4f6ff">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="0DTE">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<link rel="icon" href="icon-192.png" type="image/png">
<meta name="referrer" content="strict-origin-when-cross-origin">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/static/pretendard.min.css" integrity="sha384-ei/b2Mz3F5J8nqTvpKS89CkzDCuD7Cc+/F+OsaPUKItzHgLNKnGq3rjtYq/B7RnO" crossorigin="anonymous" referrerpolicy="no-referrer">
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;600;700&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body data-sig="{E(sig)}" data-nt="{E(ntitle)}" data-nb="{E(nbody)}"><div class="wrap">
<div class="top"><div class="brand"><i></i>0DTE · Gap Engine</div><div class="topr"><button type="button" class="thm" id="thm" aria-label="테마 바꾸기">🕘</button><button class="bell" id="bell" hidden>🔔 알림 켜기</button><div class="pill"><b>모의매매</b> · 실거래 아님</div></div></div>
<div class="hero-top"><div class="orb {orb}"><span></span></div><div>
<div class="when">{now.month}월 {now.day}일 {WD[now.weekday()]}요일 · {now.strftime('%H:%M')} ET</div><h1>{head_html}</h1></div></div>
{strip_html}
<div class="tabs" role="tablist" aria-label="트랙"><i class="tind" aria-hidden="true"></i>{tb}</div>
<div class="panes">{pn}</div>
<div class="foot">마지막 실행 {E(str(lp)[:16].replace('T', ' '))} ET · 손익은 모델가(BSM)<br>모의매매 · 투자 권유 아님</div>
</div>{PUSH_DLG}<script>{JS}</script></body></html>"""
