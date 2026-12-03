# odte-watchdog

GitHub Actions 연쇄가 끊겼을 때(러너 대기·startup_failure) 밖에서 살리는 감시.
Supabase 프로젝트 `nutfgkxaddvidqrcnvyj`의 Edge Function `odte-watchdog`으로 배포, pg_cron이 장중 매분 호출.

- 판단: 뉴욕 09:28~16:02(조기 마감일 13:02), 휴장일 제외. `odte_log.json` 마지막 커밋(심장박동)이 7분 넘게 묵으면
  main의 미완료 실행을 한 번에 조회해 슬롯을 쥔 실행(in_progress/queued/waiting)과 기다리는 실행(pending/requested)으로 나눔.
  - 쥔 실행: 실행 생성/현재 시도 시작(`run_started_at`, 재실행 포함)/갱신 시각, 잡·단계의 생성/시작/완료 시각 중 하나라도 4분 안이면 활동 중 → 손대지 않음.
    chain 잡의 `self-chain` 단계(경계까지 잠 + dispatch 재시도)는 시작 후 11분까지 정상. 1분 확인 루프는 매분 커밋하므로 원장이 7분 묵으면 멈춘 것으로 봄.
  - 쥔 실행이 모두 멈췄으면 취소 → 슬롯 해제 확인(~20초; 상태 조회 실패는 2번 재시도 후 502) → '아직 실행 중'이 확인된 경우에만 force-cancel.
  - 쥔 실행이 없으면: 4분 안에 생긴(또는 재시도된) 대기 실행이 있으면 기다림, 아니면 그 대기 실행을 취소.
  - 취소 뒤 상태를 다시 읽어 후속 실행(chain·백업 예약이 만든 것 포함)이 있으면 그것이 승계, 없을 때만 `odte.yml`을 dispatch.
  변경 전에 DB 임대(`watchdog_try_lease`, 120초)로 동시 호출을 직렬화하고, 취소·force-cancel·dispatch는 임대 후 100초 안에서만 보냄.
  취소·재확인·dispatch 실패는 502. 취소/재발사로 살렸으면(승계 포함) `NTFY_TOPIC`으로 알림.
- 시크릿(Supabase → Edge Functions → Secrets): `GH_WATCHDOG_TOKEN` = fine-grained PAT
  (Repository access: 이 저장소만, Permissions: Actions Read and write). 없으면 503만 내고 아무것도 안 함.
  `WATCHDOG_CRON_SECRET` = 임의의 긴 랜덤 문자열. Edge Function 시크릿에 넣고, 같은 값을 Vault에 `watchdog_cron_secret`으로 저장
  (`select vault.create_secret('<값>', 'watchdog_cron_secret');`). 요청 헤더 `x-watchdog-secret`이 다르면 401, 미설정이면 503
  (dry 포함 모든 요청, GitHub 호출 전에 검사). `SUPABASE_URL`/`SUPABASE_SERVICE_ROLE_KEY`는 자동 제공.
  선택: `NTFY_TOPIC` (살렸을 때 알림).
- 적용 순서: ① 시크릿 두 곳 설정 ② `ops/odte-watchdog/cron.sql` 재적용(임대 테이블/함수 + 헤더가 추가된 cron 재등록)
  ③ **Edge Function 재배포 필요** (이 커밋만으로는 반영되지 않음). 순서가 어긋나면 401/503으로 안전하게 멈춤.
- 점검: `.../functions/v1/odte-watchdog?dry=1` (헤더 `x-watchdog-secret` 필요) 은 취소·발사 없이 실제 호출과 같은 판단(`plan`, 취소 대상 `cancel`, 발사 예정 `dispatch`)을 돌려줌.
- 테스트: `node ops/odte-watchdog/test.mjs` (Node 22+, 의존성 없음. GitHub·Supabase·시계를 가짜로 돌려 실제 호출·대기 없음)
- 휴장일 목록은 index.ts의 HOLIDAYS/EARLY — 2028년분은 연말에 추가.
- cron 정의: `ops/odte-watchdog/cron.sql`
