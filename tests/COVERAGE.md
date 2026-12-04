# 0DTE 테스트 범위

기준은 `main`의 `9adb3d4c`다. 지정한 Python 파일 11개에는 기존 자동 테스트가 없었다. 이번 pytest 결과는 **54개 통과, 예상 실패 1개**다. 워치독의 기존 Node 테스트는 **107개 모두 통과**했다.

## 금액에 영향을 주는 검증

| 영역 | 고정한 동작 |
| --- | --- |
| 옵션 프리미엄 | 같은 가격·만기·IV를 넣었을 때 라이브, 소급 계산, 실가 연구 코드의 콜·풋 가격을 각각 고정했다. 만기 또는 IV가 0일 때의 내재가치, 행사가 아래의 콜·풋 가격 차이, IV 역산, 진입 IV 유지도 확인한다. |
| 청산 손익 | 모델 청산은 왕복 스프레드 **2.2%p**를 한 번 차감하고 손실을 −100%로 제한한다. 3층 진입가 2, TP1 가격 5, 잔량 청산가 3이면 절반씩 반영해 +97.8%, 유효 청산가 3.96, 계약당 +196달러다. 호가만 있는 과거 포지션과 모델 계산 실패 시의 대체 가격도 고정했다. |
| 실거래 표본 | 2026-11-11·18·30의 3층 거래를 날짜와 트랙으로 찾는다. `odte_log.json`의 체결가로 다시 계산한 수익률은 +9.9%, −17.1%, +7.3%다. 계약당 손익과 독립된 30% 북 잔고를 확인하고, 같은 날 `realprice.json`의 실가 손익 및 모델과의 차이까지 대조한다. 두 원본은 읽기 전용이고 재기록은 임시 원장에만 한다. |
| 계좌 재구축과 저장 | 같은 날짜의 거래를 뒤섞어 넣고 진입 시각순 복리, 계약 수 내림, 자금 부족 행의 기록·생략, 가격 없는 행 제외, 재실행 결과를 확인한다. 원장 누락·깨진 JSON·과거 목록 형식의 기본값과 한글·음수 손익 저장 후 재조회도 검증한다. |
| 거래 시간과 갭필 | NYSE 정상장·단축장·추수감사절, 달력 패키지가 없을 때의 단축장 표, 봄·가을 서머타임 전후의 UTC 개장 시각을 확인한다. 09:45 봉 준비, 커버율 0.40·1.00, 갭 1.50%, VIX 변화 절댓값 5%, 콜 잔여거리 비율 0.20의 경계를 검증한다. 진입 전 터치 제외, 풋의 관측가 청산과 콜의 지정가 청산, 11:30 동시 도달 우선순위도 포함한다. |
| 백테스트 손익 | 한 봉이 손절·목표가를 모두 건드리면 손절을 먼저 쓴다. 양방향 슬리피지와 수수료, 시간 청산, 최종 잔고, 달러 낙폭과 백분율 낙폭의 서로 다른 고점을 검증한다. |

## 남은 위험 상위 5개

1. **실제 진입 계약과 3층 정산 연결.** `itm_opt`, `itm_call`, `step`이 오래되거나 비어 있는 호가에서 어떤 계약·IV를 원장에 남기는지, 실제 청산 때 TP1을 정확히 한 번 넘기는지는 미검증이다. 계약이나 분할 비중이 다르면 같은 기초가격에서도 계약당 손익이 달라진다.
2. **단축장 소급 청산 시각.** 2026-11-27에 이미 갭을 메우고 트레일에 걸리지 않은 포지션을 재생하면 `recon._manage_gap`은 마지막 봉 이후인 **14:00**을 기록한다. 라이브 마감 컷은 **12:30**, 거래소 폐장은 13:00이다. 이 차이를 `strict xfail` 1개로 남겼다. 소급 가격 계산의 `recon._tau`도 16:00을 기준으로 하므로 단축장 시간가치가 달라질 수 있다.
3. **중단 뒤 재생과 이중 정산.** `catch_up`, `_replay_poll`, `v2_catch_up`과 `recon.main`을 재시작·재호출하는 경로는 미검증이다. 같은 포지션을 두 번 닫거나 누락하면 다음 거래의 가용 잔고와 계약 수까지 달라진다.
4. **원장 쓰기 중단·동시 쓰기.** 정상 왕복과 읽기 실패 시의 기본값은 검증했다. 저장 중 중단되거나 두 실행이 겹친 뒤에도 기존 거래를 보존하는지는 미검증이다. 깨진 JSON을 빈 원장으로 읽은 뒤 다시 저장하면 거래 이력을 잃을 수 있다.
5. **거래일 판정과 감시 공백.** Python의 `session_close`는 휴장일에도 16:00을 돌려준다. 이 값만으로 거래 가능 여부를 판정할 수 없다. 워치독의 휴장·단축장 날짜표 전체와 DST 전환 주간의 실제 감시 시작·종료, SQL 임대의 동시성도 미검증이다. 장중 감시 누락이나 중복 실행은 포지션 청산을 늦출 수 있다.

## 함수별 목록

**직접**은 테스트에서 함수를 호출하고 결과 또는 원장 변화를 확인한 경우다. **간접**은 상위 함수의 결과로 동작 일부를 확인한 경우다. **미검증**은 해당 함수의 결과를 확인하는 자동 사례가 없다는 뜻이다. 모듈을 불러오면서 실행된 정의문은 함수 검증으로 세지 않았다. 아래 표는 금액 계산과 정산부터 읽도록 배치했다.

### 가격·계좌·거래 판단

| 파일과 우선순위 | 직접 | 간접 | 미검증 |
| --- | --- | --- | --- |
| `odte.py` 가격·잔고 | `_bsm`, `rt_premium`, `_tau_years`, `_piv`, `settle_prices` | — | `opt_premium`, `itm_opt`, `itm_call`, `atm_option`, `base_iv_today`, `_iv_for`, `v2_iv`, `comb_state`, `comb_contracts`, `comb_settle`, `_settle_extra`, `v2_settle` |
| `recon.py` 소급 가격·북 | `bsm`, `_option_leg`, `rebuild_books` | `_strike`, `_tau`, `_hours` | `to_rt_basis`와 내부 `model`, `_spot` |
| `research/apply_real.py` | `patch`의 3층 TP1 거래 | — | 같은 함수의 v2·모멘텀·이전 갭필 경로 |
| `research/realprice.py` | `bsm`, `implied`, `add_trade`, `load`, `save` | `ncdf` | `add_iv`, `summary` |
| `backtest_0dte.py` 체결·통계 | `simulate_trade`, `max_drawdown`, `summarize` | `parse_hhmm` | `choose_contract`, `candidate_strikes`, `occ_option_ticker`, `first_bar_at_or_after`, `find_opening_range_trigger`, `run_ticker_backtest` |
| `odte.py` 거래일·갭·원장 | `session_close`, `cut_time`, `eod_time`, `gap_signal`, `gap_fill_since`, `v2_check`, `v2_decide`, `load_log`, `save_log` | `_minus`, `prev_range` | `today_expiry`, `_missed_polls`, `_replay_poll`, `catch_up`, `manage_extra`, `fast_has`, `fast_main`, `v2_state`, `v2_step`, `v2_catch_up`, `official_prev_close`, `session_state`, `step`와 내부 `_skip` |
| `recon.py` 거래 판단·복구 | `recon_gap`의 즉시 진입·트레일, `_manage_gap`의 단축장 예상 실패 | `_manage_gap`의 정상 트레일, `_hm` | `recon_mom`, `recon_l3`, `_is_late`, `_missed`, `_norm`, `load_market`, `main`과 내부 `_skip`. `recon_gap`의 VWAP 대기 진입도 미검증 |
| `backtest_0dte.py` 시간·데이터 | `regular_session` | `minute_of_day` | `resample_to_5m`, `add_session_vwap`, `Config.from_file`, `MassiveClient.__init__`, `MassiveClient._cache_path`, `MassiveClient._wait`, `MassiveClient.get`, `MassiveClient.aggregate_bars` |

### 시세 수집·연구·표시

다음 함수에는 이번 작업 전후 모두 자동 검증 사례가 없다. 데이터 클래스가 자동 생성한 메서드는 목록에서 제외했다.

| 파일 | 미검증 함수 |
| --- | --- |
| `odte.py` 시세·신호 | `ema`, `_grab_close`, `vix_gate`, `vix_open_chg`, `macro_match`와 내부 `_nz`, `premarket_pos`, `intraday`, `intraday_t`, `intraday_1m` |
| `research/gapbt.py` | `ncdf`, `bsm`, `hm`, `fmt`, `hrs_left`, `days`, `prevday`, `setup`, `strike_for`, `sim`, `stats`, `run`, `half`, `money` |
| `research/gapbt_load.py` | 이름 있는 함수가 없다. 파일 최상위에서 시세를 읽고 캐시를 쓰는 변환 과정은 미검증이다. |
| `research/replay.py` | `FakeDT.now`, `frame`, `ncdf`, `bsm`, `Ticker.__init__`, `Ticker.history`, `Ticker.option_chain`, `run_day` |
| `research/robust.py` | `daily`, `boot_sum`, `sr` |
| `ui.py` 계좌·거래 표시 | `book_rows`, `contracts_table`, `contracts_hrow`, `books_html`, `stat_tiles`, `trade_list`, `_pf`, `vix_band_table`, `_pos_card`, `_done_card`, `_tick_tile` |
| `ui.py` 화면·서식 | `_pc`, `_pc1`, `_cls`, `_money`, `_tbl`, `_res_ko`, `gap_tab`, `legacy_gap`, `mom_tab`, `l3_tab`와 내부 `lamp`, `macro_tab`과 내부 `lst`, `today_brief`와 내부 `lab`, `render` |
| `webpush.py` | `b64u`, `unb64u`, `_pub_raw`, `_hkdf`, `encrypt`, `vapid_header`, `parse_config`, `send`. 기존 `push-test.yml`은 설정된 수신처로 실제 발송하는 수동 점검이다. |
| `odte.py` 알림·출력 | `notify`, `render`, `render_legacy`와 내부 `lamp`, `_sizing_tbl`, `_ledger`, `_lst`, `write_pwa`, `main` |
| `backtest_0dte.py` 보고·실행 | `equity_svg`, `make_report`, `resolve_period`, `write_outputs`, `main` |

### 기존 워치독

`node ops/odte-watchdog/test.mjs` 결과는 판단표 **48개**, 핸들러 묶음 **59개**, 합계 **107/107 통과**다. 핸들러 묶음에는 SQL·문서의 문구 확인도 포함된다.

| 파일 | 기존 테스트가 확인하는 함수 | 남은 범위 |
| --- | --- | --- |
| `decide.ts` | `decide` 직접. 입력 실행·작업 시각 판정과 경보 결과를 통해 `stamps`, `label`, `ids`, `alert` 간접 | 실제 GitHub 응답은 모의 데이터로 대체한다. |
| `index.ts` | 등록된 `Deno.serve` 핸들러 직접. `nyNow`, `marketOpen`, `safeEq`와 내부 `h`, `errMsg`, `out`, `budget`, `gh`, `notify`, `rpc`, `readLog`, `gather`, `brief`, `raise`, `resetAlert`, `finish`는 핸들러 결과·호출 기록으로 간접 검증 | 주말과 단축장 종료 직전 재확인은 포함한다. 전체 휴장일표, DST 전환 주간의 모든 경계와 실제 서비스 연결은 미검증이다. |
| `cron.sql` | RPC 호출 순서와 일부 SQL 문구 확인 | `watchdog_try_lease`, `watchdog_release_lease`, `watchdog_mark_action`, `watchdog_action_ages`, `watchdog_alert_claim`, `watchdog_alert_release`, `watchdog_alert_reset`의 DB 실행·경합은 미검증이다. |

## 실행과 측정값

저장소 루트에서 가상환경을 만들고 활성화한 뒤 실행한다. Windows에서는 활성화 스크립트가 `.\.venv\Scripts\Activate.ps1`이고 macOS·Linux에서는 `source .venv/bin/activate`다.

```sh
python -m venv .venv
# 위 방법으로 .venv 활성화
python -m pip install -r tests/requirements.txt
python -m pytest tests -q
```

커버리지 측정 전에 PowerShell에서는 `$env:COVERAGE_RCFILE = 'tests/.coveragerc'`, macOS·Linux에서는 `export COVERAGE_RCFILE=tests/.coveragerc`로 측정 설정을 지정한다.

```sh
coverage run -m pytest
coverage report
node ops/odte-watchdog/test.mjs
```

Python 3.12.14, pytest 9.2.0, coverage 7.18.0, Node 24.23.0에서 측정했다. `coverage run -m pytest`도 **54개 통과, 예상 실패 1개**였다. 시간 간격 처리의 지원 중단 예정 경고가 65회 출력됐다. 아래는 `coverage report`의 실행문 기준 수치다. 테스트 파일과 Node는 집계에서 제외하고, 불러오지 않은 대상 Python 모듈도 분모에 포함했다. 예상 실패를 재현할 때 실행된 문장도 집계된다.

| 파일 | 실행문 | 미실행 | 실행률 |
| --- | ---: | ---: | ---: |
| backtest_0dte.py | 395 | 222 | 43.8% |
| odte.py | 1,631 | 1,335 | 18.1% |
| recon.py | 471 | 357 | 24.2% |
| research/apply_real.py | 50 | 20 | 60.0% |
| research/gapbt.py | 109 | 109 | 0.0% |
| research/gapbt_load.py | 29 | 29 | 0.0% |
| research/realprice.py | 64 | 31 | 51.6% |
| research/replay.py | 89 | 89 | 0.0% |
| research/robust.py | 62 | 62 | 0.0% |
| ui.py | 398 | 398 | 0.0% |
| webpush.py | 60 | 60 | 0.0% |
| **합계** | **3,358** | **2,712** | **19.2%** |
