# odte-watchdog

GitHub Actions 연쇄(`odte.yml`)가 끊겼을 때(러너 대기·startup_failure) 밖에서 **감지하고 알리는** 감시.
Supabase 프로젝트 `nutfgkxaddvidqrcnvyj`의 Edge Function `odte-watchdog`으로 배포, pg_cron이 장중 매분 호출.

## 범위 (축소됨)

- **감지 + 알림이 본업.** `odte_log.json` 마지막 커밋(심장박동)이 7분 넘게 묵었는데 상황이 애매하면 `NTFY_TOPIC`으로 알림만 보낸다.
- **dispatch는 명백할 때만:** 원장 7분 넘게 묵음 + **모든 브랜치**에 `odte.yml` 미완료 실행이 하나도 없음
  (concurrency 그룹 `odte`는 브랜치 공용이라 다른 브랜치 실행도 슬롯을 쥔다).
- **cancel은 기본 꺼짐.** `WATCHDOG_ALLOW_CANCEL=1`일 때만, 그것도 아래를 모두 만족할 때만 취소 요청 1건:
  미완료 실행이 딱 하나 · main · 첫 시도(`run_attempt=1`) · 잡 정보 있음 · 1분 확인 루프 단계 진행 중 아님 ·
  원장 15분 넘게 묵음 · 실행/잡/단계의 모든 시각이 15분 넘게 지남. 하나라도 어긋나면 alert.
- **한 호출에 동작 하나.** 취소 후 확인·force-cancel·재발사 같은 연쇄 동작은 없다. 다음 분 호출이 상태를 새로 읽고 다시 판단한다
  (취소가 먹혀 실행이 사라졌으면 그때 dispatch, 남아 있으면 alert).

### 왜 줄였나

Codex 리뷰 세 차례(`pr64` 6건 → `pr64-recheck` 9건 → `pr64-recheck2` 8건)마다 취소→폴링→강제 취소→재발사 흐름에서
새 경합 경로가 나왔다(취소 후 후속 실행, 같은 ID의 새 시도, 임대 만료, 1분 루프 오판, 100건 밖 실행, 다른 브랜치 슬롯 등).
지적마다 덧대는 대신, 판단을 입출력 없는 순수 함수 하나로 모으고 되돌릴 수 없는 동작을 명백한 상태로만 좁혔다.
잘못 취소하면 아직 푸시 안 한 계산을 잃고, 잘못 발사해도 슬롯 뒤에 줄만 선다 — 그래서 취소는 opt-in, 나머지는 사람에게 알린다.

## 구조

| 파일 | 역할 |
|---|---|
| `decide.ts` | `decide(snapshot, now)` 순수 함수. 결과는 `wait` / `alert` / `dispatch` / `cancel{runId, attempt}` 중 하나 |
| `index.ts` | 인증(`x-watchdog-secret`, GitHub 호출 전, 미설정 503·불일치 401) → 장중 확인 → 상태 수집 → `decide` → 동작 1개 실행 |
| `cron.sql` | 세 구역: [1] 기존 스케줄 중지 · [2] 임대/쿨다운/경보 억제 테이블·함수(service_role 전용) · [3] 매분 스케줄(pg_net 제한 120초) |
| `test.mjs` | `decide()` 시나리오 표(리뷰 지적별 출처 표기) + 핸들러 테스트 |

`decide()` 규칙 (위에서부터 처음 맞는 것):

| 조건 | 결과 |
|---|---|
| 조회 실패(errors) / 원장 시각 모름 | alert (cron 응답 502) |
| 원장 ≤ 7분 | wait |
| 실행 목록 불완전(상태당 500건 초과, `total_count` 없음, 받은 건수 < `total_count`) | alert |
| 미완료 실행 없음 + 쿨다운 기록 못 읽음 | alert |
| 미완료 실행 없음 + 마지막 dispatch 5분 안 | wait (발사한 실행이 목록에 늦게 보일 수 있음) |
| 미완료 실행 없음(모든 브랜치) | dispatch |
| 시각 형식 이상 | alert |
| 원장 ≤ 15분이고 어떤 실행/잡/단계 시각이 4분 안 | wait |
| 취소 꺼짐 | alert |
| 실행 여럿 / 다른 브랜치 / 시도 번호가 1이 아니거나 없음 / 잡 없음·단계 누락(러너 대기 queued 잡만 예외) / 진행 중 잡·단계의 시작 시각 없음 / 1분 루프 진행 중 / 원장 ≤ 15분 / 15분 안 활동 흔적 / 마지막 cancel 10분 안 | alert |
| 그 외 (하나뿐인 main 첫 시도 실행이 15분 넘게 완전히 정지) | cancel |

상태 수집: 원장 커밋 시각 → (7분 넘게 묵었을 때만) `odte.yml` 실행을 `status=requested→pending→waiting→queued→in_progress`
순서로 상태별·페이지별 조회(생명주기 앞쪽부터라 조회 사이에 앞으로 넘어간 실행도 뒤 조회에서 잡힘) → 실행이 3개 이하면 잡/단계 조회.
어떤 조회라도 실패하면 decide가 alert을 내고 아무것도 바꾸지 않는다.

변경(dispatch/cancel)이 필요해 보이면:
1. **상호 배제 임대**(`watchdog_try_lease`, 180초, 소유자 토큰)를 잡는다. 경합(`false`)이면 아무것도 안 함. RPC 오류·타임아웃이면 **알림 + 502**.
2. 상태를 다시 수집·판단(쿨다운 포함). 3. 마지막 목록 조회 **뒤** 원장 커밋을 한 번 더 읽어 바뀌었으면 wait.
4. 동작별 **쿨다운**(`watchdog_mark_action`)을 먼저 기록(못 하면 동작 안 함) → 동작 1개 실행. 5. 호출이 끝나면 임대를 바로 해제.
임대(동시 실행 방지)와 쿨다운(같은 동작 반복 방지)이 분리돼 있어, 취소한 실행이 사라지면 다음 분 호출이 바로 dispatch할 수 있다.

시간 예산: 요청 1건 8초 제한, 조회는 시작 후 75초·변경은 105초까지만 시작 → 응답 ~115초 안(cron 제한 120초, 임대 180초).
cancel은 202만 성공. 409는 실행이 `completed`로 확인될 때만 성공, 아니면 충돌로 502. dispatch/cancel 실패는 502.
alert은 같은 key(원인 코드 + 실행 id·시도 + 원장 커밋)면 처음과 바뀔 때 보내고, 계속되면 30분마다 한 번만(`watchdog_alert_due/sent`,
ntfy.sh 무인증 하루 250건 한도 보호). 억제 저장소가 장애면 그냥 보낸다. 알림 채널이 없거나(`NTFY_TOPIC` 미설정) 전송이 실패하면 502(조용한 성공 금지).

## 시크릿·환경변수 (Supabase → Edge Functions → Secrets)

- `GH_WATCHDOG_TOKEN`: fine-grained PAT (이 저장소만, Actions: Read and write). 없으면 503.
- `WATCHDOG_CRON_SECRET`: 임의의 긴 랜덤 문자열. 같은 값을 Vault에 `watchdog_cron_secret`으로 저장
  (`select vault.create_secret('<값>', 'watchdog_cron_secret');`).
- `NTFY_TOPIC`(알림 — 사실상 필수: 없으면 alert마다 502), `WATCHDOG_ALLOW_CANCEL=1`(취소 허용 — 기본은 끔).
- `SUPABASE_URL` / `SUPABASE_SERVICE_ROLE_KEY`는 자동 제공.

## 배포 (오너가 직접 — 이 커밋만으로는 반영되지 않음)

구버전 함수는 `x-watchdog-secret`을 검사하지 않고 취소·재발사까지 하므로, **스케줄을 먼저 끄고 마지막에 켠다.**

1. `cron.sql` 구역 **[1]**만 실행 — 기존 `odte-watchdog` 스케줄 중지.
2. 시크릿 설정: Edge Function 시크릿(`GH_WATCHDOG_TOKEN`, `WATCHDOG_CRON_SECRET`, `NTFY_TOPIC`) + Vault(`watchdog_cron_secret`).
3. `cron.sql` 구역 **[2]** 실행 — 임대(소유자·해제)/쿨다운/경보 억제 테이블·함수, service_role 전용 권한.
4. Edge Function 배포: `index.ts`와 `decide.ts`를 **함께** (예: 두 파일을 함수 폴더에 두고 `supabase functions deploy odte-watchdog`).
5. 확인: ① 헤더 없이 호출 → **401** ② 아래 점검 명령(`?dry=1`, 두 헤더)으로 `decision`이 예상과 같은지.
6. 그다음에만 `cron.sql` 구역 **[3]** 실행 — 스케줄 등록(`<ANON_KEY>`는 직접 채움).
7. 취소를 켜려면 며칠 alert을 지켜본 뒤 `WATCHDOG_ALLOW_CANCEL=1`.

## 점검

```sh
curl -s 'https://nutfgkxaddvidqrcnvyj.supabase.co/functions/v1/odte-watchdog?dry=1' \
  -H 'Authorization: Bearer <ANON_KEY>' \
  -H 'x-watchdog-secret: <WATCHDOG_CRON_SECRET>'
```

`Authorization`은 Supabase 게이트웨이용(`verify_jwt` 기본값이면 없을 때 게이트웨이가 401 — 시크릿 불일치 401과 다름).
dry는 임대·변경·알림 없이 실제 호출과 같은 `decision`과 수집한 `snapshot`을 돌려준다. 장외에는 `장외`만 반환.

## 테스트

`node ops/odte-watchdog/test.mjs` — Node 22.6+ (22.18+는 그대로, 22.6~22.17은 스스로 `--experimental-strip-types`로 한 번만 재실행), 의존성 없음.
GitHub·Supabase·ntfy·시계를 가짜로 돌려 실제 호출·대기 없음. 통과/실패 요약을 찍고 실패가 있으면 종료 코드 1.

## 남은 한계

- 1분 확인 루프는 원장을 안 바꾸고도 정상으로 오래 돌 수 있어, 포지션이 열린 동안 원장이 7분 넘게 그대로면 alert이 매분 온다
  (생존 신호가 없어서 취소 판단에서 제외). 근본 해결은 `odte.yml`이 확인마다 갱신하는 별도 심장박동 — 이 PR 범위 밖.
- **중복 dispatch 창(수용):** 방금 만들어져 아직 목록 API에 안 보이는 실행(chain·백업 예약이 몇 초 전에 만든 것)이 있으면
  '실행 없음'으로 보고 dispatch할 수 있다. 같은 concurrency 그룹 `odte`에서 pending은 하나만 남으므로 실행이 둘로 늘지 않고 합쳐진다. 받아들임.
- **취소 직전 재실행(취소 켰을 때만):** 수집 뒤·취소 요청 전 몇 초 사이에 그 실행이 끝나고 재실행되면, cancel API는 시도 번호를 받지 않으므로
  새 시도가 취소될 수 있다. 그래서 취소는 기본 꺼짐.
- 휴장일 목록은 `index.ts`의 HOLIDAYS/EARLY(2027년까지). **2028년 휴장일·조기 마감일은 2027년 말까지 추가해야 한다** — 없으면 2028 휴장일에도 장중으로 판단해 경보·발사가 난다.
