# odte-watchdog

GitHub Actions 연쇄가 끊겼을 때(러너 대기·startup_failure) 밖에서 살리는 감시.
Supabase 프로젝트 `nutfgkxaddvidqrcnvyj`의 Edge Function `odte-watchdog`으로 배포, pg_cron이 장중 매분 호출.

- 판단: 뉴욕 09:28~16:02(조기 마감일 13:02), 휴장일 제외. `odte_log.json` 마지막 커밋이 7분 넘게 묵으면
  main의 점유 실행(in_progress)과 대기 실행(queued 등)을 따로 판단: 점유 실행이 4분 안에 활동했으면(updated_at/잡 started_at) 손대지 않음,
  멈췄으면 취소(슬롯 해제를 ~20초 확인, 안 풀리면 force-cancel) 후 대기 실행이 있으면 그것이 승계, 없으면 `odte.yml`을 dispatch.
  막 발사된(4분 안) 대기 실행만 있으면 기다림. 변경 전에 DB 임대(`watchdog_try_lease`, 120초)로 동시 호출을 직렬화.
  dispatch/취소 실패는 502로 응답.
- 시크릿(Supabase → Edge Functions → Secrets): `GH_WATCHDOG_TOKEN` = fine-grained PAT
  (Repository access: 이 저장소만, Permissions: Actions Read and write). 없으면 503만 내고 아무것도 안 함.
  `WATCHDOG_CRON_SECRET` = 임의의 긴 랜덤 문자열. Edge Function 시크릿에 넣고, 같은 값을 Vault에 `watchdog_cron_secret`으로 저장
  (`select vault.create_secret('<값>', 'watchdog_cron_secret');`). 요청 헤더 `x-watchdog-secret`이 다르면 401, 미설정이면 503
  (dry 포함 모든 요청, GitHub 호출 전에 검사). `SUPABASE_URL`/`SUPABASE_SERVICE_ROLE_KEY`는 자동 제공.
  선택: `NTFY_TOPIC` (살렸을 때 알림).
- 적용 순서: ① 시크릿 두 곳 설정 ② `ops/odte-watchdog/cron.sql` 재적용(임대 테이블/함수 + 헤더가 추가된 cron 재등록)
  ③ **Edge Function 재배포 필요** (이 커밋만으로는 반영되지 않음). 순서가 어긋나면 401/503으로 안전하게 멈춤.
- 점검: `.../functions/v1/odte-watchdog?dry=1` (헤더 `x-watchdog-secret` 필요) 은 취소·발사 없이 판단만 돌려줌.
- 휴장일 목록은 index.ts의 HOLIDAYS/EARLY — 2028년분은 연말에 추가.
- cron 정의: `ops/odte-watchdog/cron.sql`
