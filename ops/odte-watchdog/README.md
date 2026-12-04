# odte-watchdog

GitHub Actions 연쇄(`odte.yml`)가 끊겼을 때(러너 대기·startup_failure) 밖에서 **감지하고 알리는** 감시.
Supabase 프로젝트 `nutfgkxaddvidqrcnvyj`의 Edge Function `odte-watchdog`으로 배포, pg_cron이 장중 매분 호출.

## 범위 (축소됨)

- **감지 + 알림이 본업.** `odte_log.json` 마지막 커밋(심장박동)이 7분 넘게 묵었는데 실행이 남아 있으면 `NTFY_TOPIC`으로 알림만 보낸다.
  모든 시각이 15분 넘게 멈춘 실행은 경보에 "멈춤 의심 — 수동 취소 검토"로 표시한다.
- **유일한 자동 동작은 dispatch, 명백할 때만:** 원장 7분 넘게 묵음 + **모든 브랜치**에 `odte.yml` 미완료 실행이 하나도 없음
  (concurrency 그룹 `odte`는 브랜치 공용이라 다른 브랜치 실행도 슬롯을 쥔다) + 직전 발사 뒤 5분 지남.
- **자동 취소는 없다.** 멈춘 실행 취소는 경보를 받은 사람이 한다(아래 "수동 취소"). `WATCHDOG_ALLOW_CANCEL`은 없어졌고 설정돼 있어도 무시된다.
- **한 호출에 동작 하나.** 사람이 취소해 실행이 사라지면 다음 분 호출이 상태를 새로 읽고 dispatch한다.

### 왜 줄였나

Codex 리뷰 다섯 차례(`pr64` 6건 → `recheck` 9 → `recheck2` 8 → `recheck3` 9 → `recheck4` 9)에서 새 경합이 대부분
자동 취소 경로에서 나왔다(취소 후 후속 실행, 같은 ID의 새 시도, 임대 만료, 1분 루프 오판, 취소 직전 잡 시작, 이름 없는 단계 등).
GitHub 상태는 읽은 순간부터 바뀌고 cancel API는 시도 번호를 받지 않아, "멈춘 실행만 취소"를 원자적으로 보장할 수 없다.
잘못 취소하면 아직 푸시 안 한 계산을 잃지만, 잘못 발사해도 슬롯 뒤에 줄만 선다 — 그래서 취소는 사람에게 맡기고 발사만 자동으로 남겼다.

## 구조

| 파일 | 역할 |
|---|---|
| `decide.ts` | `decide(snapshot, now)` 순수 함수. 결과는 `wait` / `alert{key}` / `dispatch` 중 하나 |
| `index.ts` | 인증(`x-watchdog-secret`, GitHub 호출 전, 미설정 503·불일치 401) → 장중 확인 → 상태 수집 → `decide` → 동작 1개 → 알림 |
| `cron.sql` | 세 구역: [1] 기존 스케줄 중지 · [2] 임대/발사 쿨다운/경보 상태 테이블·함수(service_role 전용) + 크론 응답 점검 뷰 · [3] 매분 스케줄 |
| `test.mjs` | `decide()` 시나리오 표(리뷰 지적별 출처 표기) + 핸들러 테스트 |

`decide()` 규칙 (위에서부터 처음 맞는 것):

| 조건 | 결과 |
|---|---|
| 조회 실패(errors) / 원장 시각 모름 | alert (cron 응답 502) |
| 원장 ≤ 7분 | wait |
| 실행 목록 불완전(상태당 500건 초과, `total_count` 없음, 받은 건수 < `total_count`) | alert |
| 미완료 실행 없음 + 발사 쿨다운 값이 없거나 형식 이상 | alert |
| 미완료 실행 없음 + 마지막 dispatch 5분 안 | wait (발사한 실행이 목록에 늦게 보일 수 있음) |
| 미완료 실행 없음(모든 브랜치) | dispatch |
| 시각 형식 이상 | alert |
| 원장 ≤ 15분이고 어떤 실행/잡/단계 시각이 4분 안 | wait |
| 모든 시각이 15분 넘은 실행 있음 | alert `stuck` (수동 취소 검토 안내) |
| 그 외 실행 있음(다른 브랜치 포함) | alert |

상태 수집: 원장 커밋 시각 → (7분 넘게 묵었을 때만) `odte.yml` 실행을 `status=requested→pending→waiting→queued→in_progress`
순서로 상태별·페이지별 조회(생명주기 앞쪽부터라 조회 사이에 앞으로 넘어간 실행도 뒤 조회에서 잡힘) → 실행이 3개 이하면 잡/단계 조회
→ 발사 쿨다운(`watchdog_action_ages`: `dispatch` 필드가 유한한 숫자 또는 명시적 `null`일 때만 인정).
어떤 조회라도 실패하면 decide가 alert을 내고 아무것도 바꾸지 않는다.

dispatch가 필요해 보이면:
1. **상호 배제 임대**(`watchdog_try_lease`, 180초, 소유자 토큰)를 잡는다. 경합(`false`)이면 아무것도 안 함. RPC 오류·타임아웃이면 **알림 + 502**.
2. 상태를 다시 수집·판단. 3. 마지막 목록 조회 **뒤** 원장 커밋을 한 번 더 읽어 바뀌었으면 wait.
   새 커밋이 보이면 복구로 보고 경보 상태도 지운다.
4. 뉴욕 시각을 다시 확인해 감시 시간대(16:02, 조기 마감일 13:02)가 끝났으면 아무것도 안 함.
5. **발사 쿨다운**(`watchdog_mark_action`)을 먼저 기록(못 하면 발사 안 함) → **POST 바로 앞에서 시간대를 한 번 더 확인** → dispatch.
6. 호출이 끝나면 임대를 바로 해제.

시간 예산: 모든 요청(GitHub·RPC·ntfy)의 제한은 min(8초, 응답 마감 115초까지 남은 시간)이고 마감 뒤엔 요청하지 않는다.
조회는 시작 후 60초·발사 POST는 80초까지만 시작해 후처리(경보 상태·알림·임대 해제) 몫을 남겨 둔다 → 응답은 115초 안(cron 제한 120초, 임대 180초).
dispatch 실패는 경보 + 502. dispatch는 됐는데 알림이 실패하면 `dispatched:true, notified:false, retry:"notify"`로 **502** —
발사는 쿨다운 때문에 반복되지 않고, 크론 점검 뷰에 비정상 응답으로 남는다.

### 경보 중복 억제 (ntfy.sh 무인증 하루 250건 한도 보호)

DB 한 줄(`watchdog_alert_state`)에 현재 경보 key(원인 코드 + 실행 id·시도)와 마지막 전송 시각을 둔다.
- `watchdog_alert_claim`: key가 바뀌었거나, 전송 기록이 없거나, 30분이 지났을 때만 **원자적으로** 전송권을 얻는다 → 동시 호출이 같은 경보를 두 번 보내지 않음.
- 전송 실패면 `watchdog_alert_release` → 다음 호출이 다시 보낸다.
- 정상(원장 신선·진척 확인·마지막 재확인에서 새 커밋)·발사 성공이면 `watchdog_alert_reset` → 복구 뒤 재발한 장애는 같은 원인이라도 새로 알린다.
  **발사 쿨다운 대기(wait)는 복구가 아니므로 지우지 않는다** — 발사가 계속 거절돼도 같은 경보는 30분에 한 번.
- 저장소 장애면 그냥 보낸다. 알림 채널이 없거나(`NTFY_TOPIC` 미설정) 전송이 실패하면 502(조용한 성공 금지).

## 수동 취소 (경보를 받았을 때)

1. 경보에 적힌 링크(`https://github.com/macchiatopsk-create/0-DTE-trading/actions/runs/<id>`)를 연다.
   경보의 `#번호`는 Actions 목록에 보이는 `run_number`다(링크의 `<id>`와 다름).
2. 잡·단계가 정말 멈췄는지 본다(진행 중 단계의 로그가 계속 늘고 있으면 그대로 둔다 — 1분 확인 루프는 원장을 안 바꾸고도 정상일 수 있음).
3. 멈췄으면 오른쪽 위 **Cancel workflow**. 안 풀리면 몇 분 뒤 한 번 더(또는 `gh run cancel <id>`; 그래도 남으면 GitHub UI의 강제 취소/`force-cancel` API).
4. 실행이 사라지면 다음 분에 워치독이 자동으로 dispatch한다(따로 발사할 필요 없음).

## 시크릿·환경변수 (Supabase → Edge Functions → Secrets)

- `GH_WATCHDOG_TOKEN`: fine-grained PAT (이 저장소만, Actions: Read and write — dispatch에 필요). 없으면 503.
- `WATCHDOG_CRON_SECRET`: 임의의 긴 랜덤 문자열. 같은 값을 Vault에 `watchdog_cron_secret`으로 저장
  (`select vault.create_secret('<값>', 'watchdog_cron_secret');`).
- `NTFY_TOPIC`(알림 — 사실상 필수: 없으면 alert마다 502).
- `SUPABASE_URL` / `SUPABASE_SERVICE_ROLE_KEY`는 자동 제공. 예전 `WATCHDOG_ALLOW_CANCEL`은 지워도 된다(무시됨).

## 배포 (오너가 직접 — 이 커밋만으로는 반영되지 않음)

구버전 함수는 `x-watchdog-secret`을 검사하지 않고 취소·재발사까지 하므로, **스케줄을 먼저 끄고 마지막에 켠다.**

1. `cron.sql` 구역 **[1]**만 실행 — 기존 `odte-watchdog` 스케줄 중지 (pg_cron이 아직 없는 DB에서도 그냥 지나감).
2. 시크릿 설정: Edge Function 시크릿(`GH_WATCHDOG_TOKEN`, `WATCHDOG_CRON_SECRET`, `NTFY_TOPIC`) + Vault(`watchdog_cron_secret`).
3. `cron.sql` 구역 **[2]** 실행 — 임대/발사 쿨다운/경보 상태 테이블·함수, 크론 응답 점검 뷰, service_role 전용 권한.
4. Edge Function 배포: `index.ts`와 `decide.ts`를 **함께** (예: 두 파일을 함수 폴더에 두고 `supabase functions deploy odte-watchdog`).
5. 확인 ① **함수 자체의 401**: 게이트웨이를 통과하도록 `Authorization: Bearer <ANON_KEY>`는 유지하고 `x-watchdog-secret`만 빼서 호출 →
   HTTP 401 + 본문 `{"ok":false,"error":"unauthorized"}`. (헤더를 모두 빼면 게이트웨이가 401을 내므로 함수 검사를 확인할 수 없다.)
   ```sh
   curl -s -i 'https://nutfgkxaddvidqrcnvyj.supabase.co/functions/v1/odte-watchdog?dry=1' -H 'Authorization: Bearer <ANON_KEY>'
   ```
   ② 아래 점검 명령(`?dry=1`, 두 헤더)으로 `decision`이 예상과 같은지.
6. 그다음에만 `cron.sql` 구역 **[3]** 실행 — 스케줄 등록(`<ANON_KEY>`는 직접 채움).
7. 몇 분 뒤 크론 응답 점검(아래)이 비어 있는지 확인.

## 점검

```sh
curl -s 'https://nutfgkxaddvidqrcnvyj.supabase.co/functions/v1/odte-watchdog?dry=1' \
  -H 'Authorization: Bearer <ANON_KEY>' \
  -H 'x-watchdog-secret: <WATCHDOG_CRON_SECRET>'
```

dry는 임대·변경·알림 없이 실제 호출과 같은 `decision`과 수집한 `snapshot`을 돌려준다. 장외에는 `장외`만 반환.

**크론 응답 점검** — `cron.job_run_details`는 `net.http_post`가 요청을 등록만 해도 성공으로 남으므로(응답은 비동기),
스케줄이 요청 id를 `watchdog_cron_request`에 기록하고 `watchdog_cron_health` 뷰가 `net._http_response`와 대조한다.
SQL Editor에서 (비어 있어야 정상):

```sql
select * from public.watchdog_cron_health
where at > now() - interval '30 minutes' and verdict not in ('ok', 'pending') order by at desc;
```

`verdict`: `no_request`(예정 시간대인데 최근 5분 요청 기록 없음 — 스케줄 꺼짐·크론 SQL 오류), `http_401`(Vault 시크릿 불일치), `http_502`(조회 실패·알림 실패 등 — `body` 참고), `timeout`, `no_response`(3분 넘게 응답 없음), `error`.
`net._http_response`는 기본 6시간 보관이라 그보다 오래된 요청은 `no_response`로 보일 수 있다. 장중에 하루 한 번 이 쿼리를 보면 워치독 자체의 고장을 잡는다.

## 테스트

`node ops/odte-watchdog/test.mjs` — Node 22.6+ (22.18+는 그대로, 22.6~22.17은 스스로 `--experimental-strip-types`로 한 번만 재실행), 의존성 없음.
GitHub·Supabase·ntfy·시계를 가짜로 돌려 실제 호출·대기 없음. 통과/실패 요약을 찍고 실패가 있으면 종료 코드 1.

## 남은 한계

- 1분 확인 루프는 원장을 안 바꾸고도 정상으로 오래 돌 수 있어, 포지션이 열린 동안 원장이 7분 넘게 그대로면 경보가 온다(같은 상태면 30분에 한 번).
  근본 해결은 `odte.yml`이 확인마다 갱신하는 별도 심장박동 — 이 PR 범위 밖.
- **중복 dispatch 창(수용):** 방금 만들어져 아직 목록 API에 안 보이는 실행(chain·백업 예약이 몇 초 전에 만든 것)이 있으면
  '실행 없음'으로 보고 dispatch할 수 있다. 같은 concurrency 그룹 `odte`에서 pending은 하나만 남으므로 실행이 둘로 늘지 않고 합쳐진다. 받아들임.
- 발사 알림만 실패한 경우 알림 자체를 다시 보내지는 않는다(502 + 크론 점검 뷰로 드러남).
- 휴장일 목록은 `index.ts`의 HOLIDAYS/EARLY(2027년까지). **2028년 휴장일·조기 마감일은 2027년 말까지 추가해야 한다** — 없으면 2028 휴장일에도 장중으로 판단해 경보·발사가 난다.
