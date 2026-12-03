// odte 연쇄 감시 (Supabase Edge Function, pg_cron이 장중 1분마다 호출)
// 왜: GitHub Actions 연쇄는 다음 실행이 러너를 못 받으면 백업 cron 말고는 살릴 수단이 없다.
//   2026-11-09 2h25m, 11-11 45분(startup_failure), 11-16 67분·40분(러너 대기) 공백.
// 하는 일: 장중(뉴욕 09:28~16:02, 휴장일 제외)에 odte_log.json 마지막 커밋이 7분 넘게 묵었으면
//   ① 4분 넘게 묵은 main의 odte 실행을 취소(러너 대기에 걸린 실행이 concurrency 그룹을 붙잡고 있으므로)
//   ② 대기 실행이 슬롯을 이어받지 못할 때만 workflow_dispatch로 새 실행 발사.
// 보호막: ① x-watchdog-secret 헤더 검증(없으면 GitHub 호출 전에 거절) ② DB 임대(lease)로 동시 실행 직렬화
//   ③ 점유 실행(in_progress)과 대기 실행(queued 등)을 따로 판단, 취소 뒤 슬롯이 풀렸는지 확인(안 풀리면 force-cancel)
// 필요한 시크릿: GH_WATCHDOG_TOKEN (fine-grained PAT, 이 저장소만, Actions: Read and write)
//   WATCHDOG_CRON_SECRET (cron의 Vault 'watchdog_cron_secret'과 같은 값)
//   선택: NTFY_TOPIC (살렸을 때 휴대폰 알림). SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY는 자동 제공
const REPO = "macchiatopsk-create/0-dte-trading";
const WF = "odte.yml";
const STALE_S = 7 * 60;
const FRESH_S = 4 * 60;
// NYSE 휴장일 / 13:00 조기 마감
const HOLIDAYS = new Set([
  "2026-11-26", "2026-12-25",
  "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
  "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
]);
const EARLY = new Set(["2026-11-27", "2026-12-24", "2027-11-26"]);

function nyNow() {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", weekday: "short", hour12: false,
  }).formatToParts(new Date()).map((x) => [x.type, x.value]));
  return { date: `${p.year}-${p.month}-${p.day}`, hm: Number(p.hour) % 24 * 100 + Number(p.minute), wd: p.weekday };
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// 상수 시간 비교 (해시 후 XOR — 길이 누설 방지)
async function safeEq(a: string, b: string) {
  const h = async (x: string) => new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(x)));
  const [x, y] = [await h(a), await h(b)];
  let d = 0;
  for (let i = 0; i < x.length; i++) d |= x[i] ^ y[i];
  return d === 0;
}

Deno.serve(async (req) => {
  const out = (o: unknown, status = 200) =>
    new Response(JSON.stringify(o), { status, headers: { "content-type": "application/json" } });
  // 인증: 어떤 GitHub 호출(dry 포함)보다 먼저. 시크릿 미설정이면 fail-closed
  const secret = Deno.env.get("WATCHDOG_CRON_SECRET");
  if (!secret) return out({ ok: false, error: "WATCHDOG_CRON_SECRET 미설정" }, 503);
  if (!(await safeEq(req.headers.get("x-watchdog-secret") ?? "", secret))) return out({ ok: false, error: "unauthorized" }, 401);
  const token = Deno.env.get("GH_WATCHDOG_TOKEN");
  if (!token) return out({ ok: false, error: "GH_WATCHDOG_TOKEN 미설정" }, 503);
  const dry = new URL(req.url).searchParams.get("dry") === "1";
  const ny = nyNow();
  const end = EARLY.has(ny.date) ? 1302 : 1602;
  if (["Sat", "Sun"].includes(ny.wd) || HOLIDAYS.has(ny.date) || ny.hm < 928 || ny.hm > end) {
    return out({ ok: true, act: "장외", ny });
  }
  const gh = (path: string, init: RequestInit = {}) =>
    fetch(`https://api.github.com/repos/${REPO}${path}`, {
      ...init,
      headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", ...(init.headers || {}) },
      signal: AbortSignal.timeout(10000),
    });
  const ageS = (t: string) => (Date.now() - Date.parse(t)) / 1000;

  // 상태 읽기: 로그 나이 + main 실행 목록. 실패하면 불완전한 판단 대신 throw (호출부가 502)
  async function snapshot() {
    const c = await gh(`/commits?sha=main&path=odte_log.json&per_page=1`);
    if (!c.ok) throw new Error(`commits ${c.status}`);
    // 커밋 정보가 없으면 '묵음'으로 오판하지 말고 중단 (0으로 취급하면 무조건 재발사됨)
    const cd = (await c.json())[0]?.commit?.committer?.date;
    const last = cd ? Date.parse(cd) : NaN;
    if (Number.isNaN(last)) throw new Error("no commit info");
    const age = Math.round((Date.now() - last) / 1000);
    if (age <= STALE_S) return { age, runs: [] as any[] };
    const runs: any[] = [];
    for (const st of ["in_progress", "queued", "waiting", "pending", "requested"]) {
      const r = await gh(`/actions/workflows/${WF}/runs?branch=main&status=${st}&per_page=20`);
      if (!r.ok) throw new Error(`runs(${st}) ${r.status}`);
      runs.push(...((await r.json()).workflow_runs ?? []).filter((x: any) => x.head_branch === "main"));
    }
    return { age, runs };
  }
  const fail = (e: unknown) => out({ ok: false, error: String(e instanceof Error ? e.message : e) }, 502);

  let snap: { age: number; runs: any[] };
  try { snap = await snapshot(); } catch (e) { return fail(e); }
  if (snap.age <= STALE_S) return out({ ok: true, act: "정상", age: snap.age });

  // 점유 실행이 최근 활동 중인가: run.updated_at 또는 실행 중 잡의 started_at이 4분 안쪽
  async function active(r: any) {
    if (ageS(r.updated_at) < FRESH_S) return true;
    const j = await gh(`/actions/runs/${r.id}/jobs?per_page=100`);
    if (!j.ok) throw new Error(`jobs(#${r.run_number}) ${j.status}`);
    return ((await j.json()).jobs ?? []).some((x: any) =>
      x.status === "in_progress" && x.started_at && ageS(x.started_at) < FRESH_S);
  }
  const plan = async (runs: any[]) => {
    const holders = runs.filter((r) => r.status === "in_progress");
    const waiters = runs.filter((r) => r.status !== "in_progress");
    const stuck: any[] = [];
    for (const h of holders) if (!(await active(h))) stuck.push(h);
    return { holders, waiters, stuck, freshWait: waiters.some((r) => ageS(r.created_at) < FRESH_S) };
  };

  if (dry) {
    try {
      const p = await plan(snap.runs);
      return out({ ok: true, act: "dry", age: snap.age, holders: p.holders.map((r) => r.run_number),
        stuck: p.stuck.map((r) => r.run_number), waiters: p.waiters.map((r) => r.run_number) });
    } catch (e) { return fail(e); }
  }

  // 임대: 동시 호출 직렬화. 못 얻으면 GitHub를 건드리지 않고 종료
  try {
    const sb = Deno.env.get("SUPABASE_URL"), key = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
    if (!sb || !key) return out({ ok: false, error: "SUPABASE_URL/SERVICE_ROLE_KEY 없음" }, 503);
    const l = await fetch(`${sb}/rest/v1/rpc/watchdog_try_lease`, {
      method: "POST",
      headers: { apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: JSON.stringify({ p_name: "odte-watchdog", p_ttl_s: 120 }),
      signal: AbortSignal.timeout(10000),
    });
    if (!l.ok) return out({ ok: false, error: `lease ${l.status}` }, 502);
    if ((await l.json()) !== true) return out({ ok: true, act: "leased_elsewhere" });
  } catch (e) { return fail(`lease 요청 실패: ${e}`); }

  // 임대를 쥔 상태에서 상태를 다시 읽는다 (앞선 호출이 이미 고쳤을 수 있음)
  try { snap = await snapshot(); } catch (e) { return fail(e); }
  const age = snap.age;
  if (age <= STALE_S) return out({ ok: true, act: "정상", age });
  let p: Awaited<ReturnType<typeof plan>>;
  try { p = await plan(snap.runs); } catch (e) { return fail(e); }
  if (p.holders.length && !p.stuck.length) {
    return out({ ok: true, act: "점유 실행 활동 중(손대지 않음)", age, holders: p.holders.map((r) => r.run_number) });
  }
  if (!p.holders.length && p.freshWait) {
    return out({ ok: true, act: "대기(막 발사된 실행 있음)", age, waiters: p.waiters.map((r) => r.run_number) });
  }

  // 취소 → 슬롯 해제 확인(최대 약 20초) → 안 풀리면 force-cancel. chain 잡(if: always())이 붙잡고 있을 수 있어서
  const done = async (r: any) => {
    const x = await gh(`/actions/runs/${r.id}`);
    return x.ok && (await x.json()).status === "completed";
  };
  async function release(r: any): Promise<string> {
    const x = await gh(`/actions/runs/${r.id}/cancel`, { method: "POST" });
    if (!x.ok && x.status !== 409) return `cancel #${r.run_number} ${x.status}`;
    for (const s of [3, 5, 5, 7]) { await sleep(s * 1000); if (await done(r)) return ""; }
    const f = await gh(`/actions/runs/${r.id}/force-cancel`, { method: "POST" });
    if (!f.ok && f.status !== 409) return `force-cancel #${r.run_number} ${f.status}`;
    await sleep(3000);
    return (await done(r)) ? "" : `#${r.run_number} 취소 후에도 슬롯 점유`;
  }
  const cancelled: number[] = [];
  const errors: string[] = [];
  for (const r of p.holders.length ? p.stuck : p.waiters) {
    try {
      const e = await release(r);
      if (e) errors.push(e); else cancelled.push(r.run_number);
    } catch (e) { errors.push(`cancel #${r.run_number} 예외: ${e}`); }
  }
  // 취소 실패 → 재발사 금지 (붙잡힌 concurrency 그룹에 쌓기만 함)
  if (errors.length) return out({ ok: false, act: "cancel_failed", age, cancelled, errors }, 502);
  // 대기 실행이 있으면 점유자가 사라진 슬롯을 그 실행이 이어받는다 → 발사 안 함
  if (p.holders.length && p.waiters.length) {
    return out({ ok: true, act: "점유 실행 취소, 대기 실행이 승계", age, cancelled });
  }
  let dispatch: number | string = "예외";
  try {
    const d = await gh(`/actions/workflows/${WF}/dispatches`, { method: "POST", body: JSON.stringify({ ref: "main" }) });
    dispatch = d.status;
    if (d.status !== 204) errors.push(`dispatch ${d.status}`);
  } catch (e) {
    errors.push(`dispatch 예외: ${e}`);
  }
  const msg = `odte 연쇄 끊김 감지(마지막 커밋 ${Math.round(age / 60)}분 전) → 취소 ${cancelled.join(",") || "없음"}, 재발사 ${dispatch === 204 ? "OK" : "실패 " + dispatch}`;
  const topic = Deno.env.get("NTFY_TOPIC");
  if (topic) await fetch(`https://ntfy.sh/${topic}`, { method: "POST", body: msg }).catch(() => {});
  return out({ ok: dispatch === 204, act: "재발사", age, cancelled, dispatch, errors, msg }, dispatch === 204 ? 200 : 502);
});
