-- Supabase SQL (재적용 필요: 시크릿/임대 + cron 제한 120초). <ANON_KEY> = 프로젝트 legacy anon 키 (게이트웨이 통과용)
-- 먼저 Vault에 크론 시크릿 저장 (값은 Edge Function의 WATCHDOG_CRON_SECRET과 동일하게; 저장소에 넣지 말 것):
--   select vault.create_secret('<랜덤 시크릿>', 'watchdog_cron_secret');
create extension if not exists pg_cron;
create extension if not exists pg_net;

-- 동시 실행 직렬화용 만료 임대. 함수는 변경(dispatch/cancel)이 필요할 때만 240초 임대를 받는다.
-- 시간 예산: GitHub 요청 1건 ≤ 8초, 핸들러 시작 후 90초가 지나면 변경하지 않음 → 응답은 ~110초 안.
--   그래서 아래 pg_net 제한은 120초(이전 60초는 응답 전에 끊겼음), 임대 240초 > 핸들러 최대 소요라 만료 뒤 겹침 없음.
create table if not exists public.watchdog_lease(
  name text primary key,
  until timestamptz not null
);
alter table public.watchdog_lease enable row level security;
create or replace function public.watchdog_try_lease(p_name text, p_ttl_s int) returns boolean
language plpgsql security definer set search_path = public as $$
declare got text;
begin
  insert into public.watchdog_lease(name, until) values (p_name, now() + make_interval(secs => p_ttl_s))
  on conflict (name) do update set until = excluded.until where public.watchdog_lease.until < now()
  returning name into got;
  return got is not null;
end $$;
revoke execute on function public.watchdog_try_lease(text, int) from public, anon, authenticated;
grant execute on function public.watchdog_try_lease(text, int) to service_role;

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
