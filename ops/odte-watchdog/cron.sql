-- odte-watchdog Supabase SQL. 세 구역을 README의 배포 순서대로 '따로' 실행한다 (한 번에 전부 실행 금지).
-- <ANON_KEY> = 프로젝트 legacy anon 키 (게이트웨이 통과용). 시크릿 값은 저장소에 넣지 말 것.

-- ════ [1] 기존 스케줄 중지 — 배포 맨 처음 (구버전 함수는 헤더 검사 없이 취소·재발사하므로 먼저 끈다) ════
-- pg_cron이 아직 없는 새 데이터베이스에서도 실패하지 않게: 확장(cron.job)이 있을 때만, 동적 SQL로 중지
do $$
begin
  if to_regclass('cron.job') is not null then
    if exists (select 1 from pg_extension where extname = 'pg_cron') then
      execute $q$select cron.unschedule(jobid) from cron.job where jobname = 'odte-watchdog'$q$;
    end if;
  end if;
end $$;

-- ════ [2] 확장·테이블·함수 — 시크릿/Vault 설정 뒤, 함수 배포 전 ════
-- Vault에 크론 시크릿 저장 (값은 Edge Function의 WATCHDOG_CRON_SECRET과 동일):
--   select vault.create_secret('<랜덤 시크릿>', 'watchdog_cron_secret');
create extension if not exists pg_cron;
create extension if not exists pg_net;

-- (a) 상호 배제 임대: dispatch가 필요할 때만 180초로 잡고, 호출이 끝나면 소유자(owner)가 바로 해제한다.
--     시간 예산: GitHub 요청 1건 ≤ 8초, 조회는 시작 후 75초·발사는 105초까지만 시작 → 응답 ~115초 안.
--     그래서 아래 pg_net 제한은 120초, 임대 180초 > 핸들러 최대 소요라 만료 뒤 겹침 없음.
create table if not exists public.watchdog_lease(
  name text primary key,
  until timestamptz not null
);
alter table public.watchdog_lease add column if not exists owner text;
drop function if exists public.watchdog_try_lease(text, int); -- 이전 버전(소유자 없음)
create or replace function public.watchdog_try_lease(p_name text, p_ttl_s int, p_owner text) returns boolean
language plpgsql security definer set search_path = public as $$
declare got text;
begin
  insert into public.watchdog_lease(name, until, owner) values (p_name, now() + make_interval(secs => p_ttl_s), p_owner)
  on conflict (name) do update set until = excluded.until, owner = excluded.owner
    where public.watchdog_lease.until < now()
  returning name into got;
  return got is not null;
end $$;
create or replace function public.watchdog_release_lease(p_name text, p_owner text) returns void
language sql security definer set search_path = public as $$
  delete from public.watchdog_lease where name = p_name and owner = p_owner;
$$;

-- (b) 발사 쿨다운: 마지막 dispatch 시각. 임대와 분리 (자동 취소는 없음)
create table if not exists public.watchdog_action(
  name text primary key,   -- 'dispatch'
  at timestamptz not null
);
delete from public.watchdog_action where name <> 'dispatch';
create or replace function public.watchdog_mark_action(p_name text) returns void
language sql security definer set search_path = public as $$
  insert into public.watchdog_action(name, at) values (p_name, now())
  on conflict (name) do update set at = excluded.at;
$$;
-- 항상 dispatch 필드를 넣어 돌려준다 (기록 없으면 명시적 null)
create or replace function public.watchdog_action_ages() returns jsonb
language sql security definer set search_path = public as $$
  select jsonb_build_object('dispatch',
    (select extract(epoch from now() - at)::float8 from public.watchdog_action where name = 'dispatch'));
$$;

-- (c) 경보 상태(한 줄): 현재 경보 key와 마지막 전송 시각
--     claim: key가 바뀌었거나, 전송 기록이 없거나(실패로 release됨), 30분이 지났을 때만 원자적으로 전송권을 얻음
--     release: 전송 실패 → 다음 호출이 재시도. reset: 정상(wait)·발사 성공 → 복구 뒤 재발은 새 경보
drop function if exists public.watchdog_alert_due(text, int);
drop function if exists public.watchdog_alert_sent(text);
drop table if exists public.watchdog_alert;
create table if not exists public.watchdog_alert_state(
  name text primary key,
  key text,
  sent_at timestamptz
);
create or replace function public.watchdog_alert_claim(p_key text, p_every_s int) returns boolean
language sql security definer set search_path = public as $$
  with c as (
    insert into public.watchdog_alert_state(name, key, sent_at) values ('odte', p_key, now())
    on conflict (name) do update set key = excluded.key, sent_at = excluded.sent_at
      where public.watchdog_alert_state.key is distinct from excluded.key
         or public.watchdog_alert_state.sent_at is null
         or public.watchdog_alert_state.sent_at < now() - make_interval(secs => p_every_s)
    returning 1)
  select exists (select 1 from c);
$$;
create or replace function public.watchdog_alert_release(p_key text) returns void
language sql security definer set search_path = public as $$
  update public.watchdog_alert_state set sent_at = null where name = 'odte' and key = p_key;
$$;
create or replace function public.watchdog_alert_reset() returns void
language sql security definer set search_path = public as $$
  update public.watchdog_alert_state set key = null, sent_at = null where name = 'odte' and key is not null;
$$;

-- (d) 크론 호출 결과 점검: net.http_post는 요청 id만 돌려주므로(응답은 비동기) 그 id를 기록해 net._http_response와 대조
create table if not exists public.watchdog_cron_request(
  request_id bigint primary key,
  at timestamptz not null default now()
);
create or replace view public.watchdog_cron_health as
  select q.at, q.request_id, r.status_code, r.timed_out, r.error_msg, left(r.content, 300) as body,
    case when r.id is null and q.at < now() - interval '3 minutes' then 'no_response'
         when r.id is null then 'pending'
         when r.timed_out then 'timeout'
         when r.status_code is null then 'error'
         when r.status_code not between 200 and 299 then 'http_' || r.status_code
         else 'ok' end as verdict
  from public.watchdog_cron_request q left join net._http_response r on r.id = q.request_id
  union all
  -- 요청 자체가 없음: 예정 시간대(UTC 평일 13~21시, 스케줄과 같음)인데 최근 5분 안에 기록된 요청이 하나도 없으면 비정상
  --   (스케줄이 꺼졌거나, 크론 SQL 오류로 INSERT가 롤백됐거나, pg_cron이 멈춤)
  select now(), null, null, null, null,
    'last request: ' || coalesce((select max(at)::text from public.watchdog_cron_request), 'never'), 'no_request'
  where extract(isodow from now() at time zone 'UTC') between 1 and 5
    and extract(hour from now() at time zone 'UTC') between 13 and 21
    and coalesce((select max(at) from public.watchdog_cron_request), '-infinity'::timestamptz) < now() - interval '5 minutes';
-- 오너 점검 (최근 30분의 비정상 호출 — 비어 있어야 정상):
--   select * from public.watchdog_cron_health where at > now() - interval '30 minutes' and verdict not in ('ok','pending') order by at desc;
--   예정 시간대에 요청이 끊기면 'no_request' 한 줄이 나온다 (행이 없는 것 = 정상, 요청 누락도 행으로 드러남)
--   (net._http_response는 기본 6시간 보관 — 그보다 오래된 요청은 no_response로 보일 수 있음)

-- service_role 전용 (점검 뷰는 SQL Editor에서 오너가 조회)
alter table public.watchdog_lease enable row level security;
alter table public.watchdog_action enable row level security;
alter table public.watchdog_alert_state enable row level security;
alter table public.watchdog_cron_request enable row level security;
revoke all on table public.watchdog_lease, public.watchdog_action, public.watchdog_alert_state,
  public.watchdog_cron_request, public.watchdog_cron_health from anon, authenticated;
revoke execute on function public.watchdog_try_lease(text, int, text), public.watchdog_release_lease(text, text),
  public.watchdog_mark_action(text), public.watchdog_action_ages(),
  public.watchdog_alert_claim(text, int), public.watchdog_alert_release(text), public.watchdog_alert_reset()
  from public, anon, authenticated;
grant execute on function public.watchdog_try_lease(text, int, text), public.watchdog_release_lease(text, text),
  public.watchdog_mark_action(text), public.watchdog_action_ages(),
  public.watchdog_alert_claim(text, int), public.watchdog_alert_release(text), public.watchdog_alert_reset()
  to service_role;

-- ════ [3] 스케줄 등록 — 새 함수 배포 + 401/dry 확인을 마친 뒤에만 ════
select cron.unschedule('odte-watchdog') where exists (select 1 from cron.job where jobname='odte-watchdog');
select cron.schedule('odte-watchdog', '* 13-21 * * 1-5', $$
  delete from public.watchdog_cron_request where at < now() - interval '2 days';
  insert into public.watchdog_cron_request(request_id)
  select net.http_post(
    url := 'https://nutfgkxaddvidqrcnvyj.supabase.co/functions/v1/odte-watchdog',
    headers := jsonb_build_object('Content-Type','application/json','Authorization','Bearer <ANON_KEY>',
      'x-watchdog-secret', (select decrypted_secret from vault.decrypted_secrets where name='watchdog_cron_secret')),
    body := '{}'::jsonb,
    timeout_milliseconds := 120000
  );
$$);
-- 끄기: select cron.unschedule('odte-watchdog');
