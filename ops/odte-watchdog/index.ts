// odte 연쇄 감시 (Supabase Edge Function, pg_cron이 장중 1분마다 호출)
// 왜: GitHub Actions 연쇄는 다음 실행이 러너를 못 받으면 백업 cron 말고는 살릴 수단이 없다.
//   2026-11-09 2h25m, 11-11 45분(startup_failure), 11-16 67분·40분(러너 대기) 공백.
// 하는 일: 장중(뉴욕 09:28~16:02, 휴장일 제외)에 odte_log.json 마지막 커밋이 7분 넘게 묵었으면
//   ① 그룹 슬롯을 쥔 실행(in_progress/queued/waiting)이 4분 넘게 아무 진척(실행·잡·단계 시각)이 없을 때만 취소
//   ② 취소 뒤 상태를 다시 읽어 후속 실행이 없을 때만 workflow_dispatch로 새 실행 발사.
// 판단 근거: 원장 커밋(심장박동) + 실행/잡/단계 시각. 1분 확인 루프는 매분 커밋하므로 원장이 7분 묵었으면 멈춘 것,
//   chain 잡의 self-chain 단계(경계까지 잠 + dispatch 재시도)는 시작 후 11분까지 정상으로 본다. 애매하면 취소하지 않는다.
// 보호막: ① x-watchdog-secret 헤더 검증(없으면 GitHub 호출 전에 거절) ② DB 임대(lease, 120초)로 동시 실행 직렬화,
//   변경(취소·강제취소·발사)은 임대 후 100초 안에서만 ③ 취소 뒤 슬롯 해제 확인 — '아직 실행 중'을 성공적으로 확인했을 때만 force-cancel
// 필요한 시크릿: GH_WATCHDOG_TOKEN (fine-grained PAT, 이 저장소만, Actions: Read and write)
//   WATCHDOG_CRON_SECRET (cron의 Vault 'watchdog_cron_secret'과 같은 값)
//   선택: NTFY_TOPIC (살렸을 때 휴대폰 알림). SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY는 자동 제공
const REPO = "macchiatopsk-create/0-dte-trading";
const WF = "odte.yml";
const STALE_S = 7 * 60;
const FRESH_S = 4 * 60;
const CHAIN_S = 11 * 60;
const LEASE_S = 120, BUDGET_MS = 100_000;
// 그룹 슬롯을 쥐는 상태 (pending/requested는 슬롯을 기다리는 쪽)
const HOLD = new Set(["in_progress", "queued", "waiting"]);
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
  }).formatToParts(new Date(Date.now())).map((x) => [x.type, x.value]));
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

Deno.serve(async (req: Request) => {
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
  const ts = (s?: string | null) => (s ? Date.parse(s) || 0 : 0);
  const recent = (...xs: (string | null | undefined)[]) => Date.now() - Math.max(0, ...xs.map(ts)) < FRESH_S * 1000;
  const nums = (rs: any[]) => rs.map((r) => r.run_number);
  const fail = (e: unknown, extra = {}) => out({ ok: false, ...extra, error: String(e instanceof Error ? e.message : e) }, 502);

  // 상태 읽기: 로그 나이 + main의 미완료 실행. 한 번의 목록 조회에서 상태를 분류(상태별 조회 사이 전이 누락 방지)
  async function snapshot() {
    const c = await gh(`/commits?sha=main&path=odte_log.json&per_page=1`);
    if (!c.ok) throw new Error(`commits ${c.status}`);
    // 커밋 정보가 없으면 '묵음'으로 오판하지 말고 중단 (0으로 취급하면 무조건 재발사됨)
    const last = ts((await c.json())[0]?.commit?.committer?.date);
    if (!last) throw new Error("no commit info");
    const age = Math.round((Date.now() - last) / 1000);
    if (age <= STALE_S) return { age, runs: [] as any[] };
    const r = await gh(`/actions/workflows/${WF}/runs?branch=main&per_page=100&exclude_pull_requests=true`);
    if (!r.ok) throw new Error(`runs ${r.status}`);
    const runs = ((await r.json()).workflow_runs ?? []).filter((x: any) => x.head_branch === "main" && x.status !== "completed");
    return { age, runs: runs as any[] };
  }

  // 진척 증거: 실행 생성/현재 시도 시작/갱신 시각(재실행 포함), 잡·단계의 생성/시작/완료 시각 중 하나라도 4분 안쪽.
  //   self-chain 단계는 한 단계가 길게(잠+재시도) 돌므로 시작 후 CHAIN_S까지 정상
  async function active(r: any) {
    if (recent(r.created_at, r.run_started_at, r.updated_at)) return true;
    const j = await gh(`/actions/runs/${r.id}/jobs?filter=latest&per_page=100`);
    if (!j.ok) throw new Error(`jobs(#${r.run_number}) ${j.status}`);
    return ((await j.json()).jobs ?? []).some((x: any) => {
      const st: any[] = x.steps ?? [];
      return recent(x.created_at, x.started_at, x.completed_at, ...st.flatMap((s) => [s.started_at, s.completed_at])) ||
        st.some((s) => s.status === "in_progress" && /self-chain/.test(s.name ?? "") && Date.now() - ts(s.started_at) < CHAIN_S * 1000);
    });
  }
  // 판단(dry와 실제 호출이 같은 결과를 씀): cancel = 취소할 실행, dispatch = 취소 뒤(후속 없으면) 발사 예정
  async function decide(runs: any[]) {
    const holders = runs.filter((r) => HOLD.has(r.status)), waiters = runs.filter((r) => !HOLD.has(r.status));
    const base = { holders: nums(holders), waiters: nums(waiters) };
    if (holders.length) {
      const stuck: any[] = [];
      for (const h of holders) if (!(await active(h))) stuck.push(h);
      // 하나라도 활동 중이면 손대지 않음 (새 pending 존재 여부와 무관하게 점유자 기준)
      if (stuck.length < holders.length) return { ...base, act: "점유 실행 활동 중(손대지 않음)", cancel: [] as any[], dispatch: false };
      return { ...base, act: "멈춘 점유 실행 취소", cancel: stuck, dispatch: !waiters.length };
    }
    if (waiters.some((r) => recent(r.created_at, r.run_started_at, r.updated_at))) {
      return { ...base, act: "대기(막 발사된 실행 있음)", cancel: [] as any[], dispatch: false };
    }
    return { ...base, act: waiters.length ? "죽은 대기 실행 취소 후 재발사" : "재발사", cancel: waiters, dispatch: true };
  }

  let snap: { age: number; runs: any[] };
  try { snap = await snapshot(); } catch (e) { return fail(e); }
  if (snap.age <= STALE_S) return out({ ok: true, act: "정상", age: snap.age });

  if (dry) {
    try {
      const d = await decide(snap.runs);
      return out({ ok: true, act: "dry", plan: d.act, age: snap.age, holders: d.holders, waiters: d.waiters,
        cancel: nums(d.cancel), dispatch: d.dispatch });
    } catch (e) { return fail(e); }
  }

  // 임대: 동시 호출 직렬화. 못 얻으면 GitHub를 건드리지 않고 종료
  try {
    const sb = Deno.env.get("SUPABASE_URL"), key = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
    if (!sb || !key) return out({ ok: false, error: "SUPABASE_URL/SERVICE_ROLE_KEY 없음" }, 503);
    const l = await fetch(`${sb}/rest/v1/rpc/watchdog_try_lease`, {
      method: "POST",
      headers: { apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: JSON.stringify({ p_name: "odte-watchdog", p_ttl_s: LEASE_S }),
      signal: AbortSignal.timeout(10000),
    });
    if (!l.ok) return out({ ok: false, error: `lease ${l.status}` }, 502);
    if ((await l.json()) !== true) return out({ ok: true, act: "leased_elsewhere" });
  } catch (e) { return fail(`lease 요청 실패: ${e}`); }
  // 변경 요청은 임대 만료 전에 끝나야 함 (요청 1건 최대 10초 → 100초 넘으면 새 변경 금지)
  const until = Date.now() + BUDGET_MS;
  const guard = (what: string) => { if (Date.now() > until) throw new Error(`임대 시간 초과 — ${what} 생략`); };

  // 임대를 쥔 상태에서 상태를 다시 읽는다 (앞선 호출이 이미 고쳤을 수 있음)
  try { snap = await snapshot(); } catch (e) { return fail(e); }
  const age = snap.age;
  if (age <= STALE_S) return out({ ok: true, act: "정상", age });
  let d: Awaited<ReturnType<typeof decide>>;
  try { d = await decide(snap.runs); } catch (e) { return fail(e); }
  if (!d.cancel.length && !d.dispatch) return out({ ok: true, act: d.act, age, holders: d.holders, waiters: d.waiters });

  // 실행 상태: 조회 실패는 2번 더 시도 후 throw (실패를 '아직 실행 중'으로 보지 않음)
  async function finished(r: any) {
    for (let i = 0; ; i++) {
      try {
        const x = await gh(`/actions/runs/${r.id}`);
        if (x.ok) return (await x.json()).status === "completed";
        if (i >= 2) throw new Error(`run #${r.run_number} 상태 조회 ${x.status}`);
      } catch (e) { if (i >= 2) throw e; }
      await sleep(1000);
    }
  }
  // 취소 → 슬롯 해제 확인(약 20초) → '아직 실행 중'이 확인되면 force-cancel. chain 잡(if: always())이 붙잡고 있을 수 있어서
  async function release(r: any) {
    guard(`cancel #${r.run_number}`);
    const x = await gh(`/actions/runs/${r.id}/cancel`, { method: "POST" });
    if (!x.ok && x.status !== 409) throw new Error(`cancel #${r.run_number} ${x.status}`);
    for (const s of [3, 5, 5, 7]) { await sleep(s * 1000); if (await finished(r)) return; }
    guard(`force-cancel #${r.run_number}`);
    const f = await gh(`/actions/runs/${r.id}/force-cancel`, { method: "POST" });
    if (!f.ok && f.status !== 409) throw new Error(`force-cancel #${r.run_number} ${f.status}`);
    await sleep(3000);
    if (!(await finished(r))) throw new Error(`#${r.run_number} 취소 후에도 슬롯 점유`);
  }
  const notify = async (msg: string) => {
    const topic = Deno.env.get("NTFY_TOPIC");
    if (topic) await fetch(`https://ntfy.sh/${topic}`, { method: "POST", body: msg }).catch(() => {});
  };
  const head = `odte 연쇄 끊김 감지(마지막 커밋 ${Math.round(age / 60)}분 전)`;
  const cancelled: number[] = [];
  for (const r of d.cancel) {
    try { await release(r); cancelled.push(r.run_number); } catch (e) {
      // 취소 실패 → 재발사 금지 (붙잡힌 concurrency 그룹에 쌓기만 함)
      const msg = `${head} → 취소 ${cancelled.join(",") || "없음"}, 실패: ${e instanceof Error ? e.message : e}`;
      if (cancelled.length) await notify(msg);
      return fail(e, { act: "cancel_failed", age, cancelled, msg });
    }
  }
  // 취소 뒤 다시 읽고 결정: 그 사이 chain 잡·백업 예약이 만든 후속 실행이 있으면 발사하지 않음
  if (cancelled.length) {
    try { snap = await snapshot(); } catch (e) { return fail(e, { act: "recheck_failed", age, cancelled }); }
    const next = snap.runs.filter((r) => !cancelled.includes(r.run_number));
    if (snap.age <= STALE_S || next.length) {
      const msg = `${head} → 취소 ${cancelled.join(",")}, ${snap.age <= STALE_S ? "원장 갱신됨" : `후속 실행 ${nums(next).join(",")}이 승계`}`;
      await notify(msg);
      return out({ ok: true, act: "취소 후 승계", age, cancelled, successors: nums(next), msg });
    }
  }
  let dispatch: number | string = "예외";
  const errors: string[] = [];
  try {
    guard("dispatch");
    const r = await gh(`/actions/workflows/${WF}/dispatches`, { method: "POST", body: JSON.stringify({ ref: "main" }) });
    dispatch = r.status;
    if (r.status !== 204) errors.push(`dispatch ${r.status}`);
  } catch (e) {
    errors.push(`dispatch 예외: ${e instanceof Error ? e.message : e}`);
  }
  const msg = `${head} → 취소 ${cancelled.join(",") || "없음"}, 재발사 ${dispatch === 204 ? "OK" : "실패 " + dispatch}`;
  await notify(msg);
  return out({ ok: dispatch === 204, act: "재발사", age, cancelled, dispatch, errors, msg }, dispatch === 204 ? 200 : 502);
});
