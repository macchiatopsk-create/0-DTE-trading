-- odte-watchdog Supabase SQL. 세 구역을 README의 배포 순서대로 '따로' 실행한다 (한 번에 전부 실행 금지).
-- <ANON_KEY> = 프로젝트 legacy anon 키 (게이트웨이 통과용). 시크릿 값은 저장소에 넣지 말 것.

-- ════ [1] 기존 스케줄 중지 — 배포 맨 처음 (구버전 함수는 헤더 검사 없이 취소·재발사하므로 먼저 끈다) ════
select cron.unschedule('odte-watchdog') where exists (select 1 from cron.job where jobname='odte-watchdog');

-- ════ [2] 확장·테이블·함수 — 시크릿/Vault 설정 뒤, 함수 배포 전 ════
-- Vault에 크론 시크릿 저장 (값은 Edge Function의 WATCHDOG_CRON_SECRET과 동일):
--   select vault.create_secret('<랜덤 시크릿>', 'watchdog_cron_secret');
create extension if not exists pg_cron;
create extension if not exists pg_net;

-- (a) 상호 배제 임대: 변경이 필요할 때만 180초로 잡고, 호출이 끝나면 소유자(owner)가 바로 해제한다.
--     시간 예산: GitHub 요청 1건 ≤ 8초, 조회는 시작 후 75초·변경은 105초까지만 시작 → 응답 ~115초 안.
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

-- (b) 동작별 쿨다운: 마지막 dispatch/cancel 시각. 임대와 분리 — 취소된 실행이 사라지면 다음 분에 dispatch 가능
create table if not exists public.watchdog_action(
  name text primary key,   -- 'dispatch' | 'cancel'
  at timestamptz not null
);
create or replace function public.watchdog_mark_action(p_name text) returns void
language sql security definer set search_path = public as $$
  insert into public.watchdog_action(name, at) values (p_name, now())
  on conflict (name) do update set at = excluded.at;
$$;
create or replace function public.watchdog_action_ages() returns jsonb
language sql security definer set search_path = public as $$
  select jsonb_build_object(
    'dispatch', (select extract(epoch from now() - at) from public.watchdog_action where name = 'dispatch'),
    'cancel',   (select extract(epoch from now() - at) from public.watchdog_action where name = 'cancel'));
$$;

-- (c) 경보 중복 억제: 같은 key(원인+실행+원장 커밋)는 처음과 바뀔 때, 계속되면 p_every_s(30분)마다 한 번
create table if not exists public.watchdog_alert(
  key text primary key,
  sent_at timestamptz not null
);
create or replace function public.watchdog_alert_due(p_key text, p_every_s int) returns boolean
language sql security definer set search_path = public as $$
  select not exists (select 1 from public.watchdog_alert
                     where key = p_key and sent_at > now() - make_interval(secs => p_every_s));
$$;
create or replace function public.watchdog_alert_sent(p_key text) returns void
language sql security definer set search_path = public as $$
  delete from public.watchdog_alert where sent_at < now() - interval '2 days';
  insert into public.watchdog_alert(key, sent_at) values (p_key, now())
  on conflict (key) do update set sent_at = excluded.sent_at;
$$;

-- service_role 전용
alter table public.watchdog_lease enable row level security;
alter table public.watchdog_action enable row level security;
alter table public.watchdog_alert enable row level security;
revoke all on table public.watchdog_lease, public.watchdog_action, public.watchdog_alert from anon, authenticated;
revoke execute on function public.watchdog_try_lease(text, int, text), public.watchdog_release_lease(text, text),
  public.watchdog_mark_action(text), public.watchdog_action_ages(),
  public.watchdog_alert_due(text, int), public.watchdog_alert_sent(text) from public, anon, authenticated;
grant execute on function public.watchdog_try_lease(text, int, text), public.watchdog_release_lease(text, text),
  public.watchdog_mark_action(text), public.watchdog_action_ages(),
  public.watchdog_alert_due(text, int), public.watchdog_alert_sent(text) to service_role;

-- ════ [3] 스케줄 등록 — 새 함수 배포 + 401/dry 확인을 마친 뒤에만 ════
select cron.unschedule('odte-watchdog') where exists (select 1 from cron.job where jobname='odte-watchdog');
select cron.schedule('odte-watchdog', '* 13-21 * * 1-5', $$
  select net.http_post(
    url := 'https://nutfgkxaddvidqrcnvyj.supabase.co/functions/v1/odte-watchdog',
    headers := jsonb_build_object('Content-Type','application/json','Authorization','Bearer <ANON_KEY>',
      'x-watchdog-secret', (select decrypted_secret from vault.decrypted_secrets where name='watchdog_cron_secret')),
    body := '{}'::jsonb,
    timeout_milliseconds := 120000
  );
$$);
-- 끄기: select cron.unschedule('odte-watchdog');
