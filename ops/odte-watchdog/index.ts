// odte 연쇄 감시 (Supabase Edge Function, pg_cron이 장중 1분마다 호출)
// 왜: GitHub Actions 연쇄는 다음 실행이 러너를 못 받으면 백업 cron 말고는 살릴 수단이 없다.
//   2026-11-09 2h25m, 11-11 45분(startup_failure), 11-16 67분·40분(러너 대기) 공백.
// 범위(세 차례 Codex 리뷰 뒤 축소): 감지 + 알림이 본업. 되돌릴 수 없는 동작은 명백할 때만.
//   - dispatch: 원장 7분 넘게 묵음 + 모든 브랜치에 odte.yml 미완료 실행이 없을 때만
//   - cancel: 기본 꺼짐(WATCHDOG_ALLOW_CANCEL=1로 켬). 켜도 decide.ts의 좁은 조건에서만
//   - 판단은 전부 decide.ts의 순수 함수 decide(). 이 파일은 인증·장중 확인·임대·상태 수집·동작 1개 실행만 한다.
//   - 한 호출에 동작 하나. 취소 뒤 확인·재발사 같은 연쇄 동작은 없다 — 다음 분 호출이 상태를 새로 읽고 다시 판단.
// 필요한 시크릿: GH_WATCHDOG_TOKEN (fine-grained PAT, 이 저장소만, Actions: Read and write)
//   WATCHDOG_CRON_SECRET (cron의 Vault 'watchdog_cron_secret'과 같은 값)
//   NTFY_TOPIC (알림 — 없으면 alert이 502), 선택: WATCHDOG_ALLOW_CANCEL=1 (취소 허용). SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY는 자동 제공
// @ts-ignore -- Deno/Node 모두 확장자를 붙인 상대 경로가 필요 (tsc의 allowImportingTsExtensions 경고만 무시)
import { type Action, type Job, type Run, type Snapshot, decide, STALE_S } from "./decide.ts";

const REPO = "macchiatopsk-create/0-dte-trading";
const WF = "odte.yml";
const LEASE_S = 180;          // 상호 배제 임대: 핸들러 최대 소요(~130초)보다 길게. 호출이 끝나면 바로 해제 (쿨다운은 별도)
const ALERT_EVERY_S = 30 * 60; // 같은 경보의 재통지 간격
// 시간 예산 (요청 1건 ≤ 8초): 조회는 시작 후 75초까지만 시작, 변경 요청은 105초까지만 시작.
//   최악: 조회 끝 83초 → 쿨다운 기록 91 → 변경 99 → 알림 107 → 임대 해제 115초 < cron 제한 120초 < 임대 180초
const DEADLINE_MS = 75_000;
const MUTATE_DEADLINE_MS = 105_000;
const REQ_MS = 8_000;
const MAX_PAGES = 5;          // 상태당 100건 × 5쪽. 넘으면 목록 불완전 → alert
const JOB_LOOKUP_MAX = 3;     // 미완료 실행이 이보다 많으면 잡 조회 생략 (어차피 decide가 alert)
// 생명주기 앞쪽부터 조회: 조회 사이에 상태가 앞으로 넘어간 실행은 뒤 조회에서 다시 잡힌다
const STATUSES = ["requested", "pending", "waiting", "queued", "in_progress"];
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

// 상수 시간 비교 (해시 후 XOR — 길이 누설 방지)
async function safeEq(a: string, b: string) {
  const h = async (x: string) => new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(x)));
  const [x, y] = [await h(a), await h(b)];
  let d = 0;
  for (let i = 0; i < x.length; i++) d |= x[i] ^ y[i];
  return d === 0;
}

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

Deno.serve(async (req: Request) => {
  const start = Date.now();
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

  const gh = (path: string, init: RequestInit = {}) => {
    // 기한이 지나면 새 GitHub 요청을 보내지 않음 → 조회는 errors로 남아 alert, 변경은 일어나지 않음
    const limit = init.method === "POST" ? MUTATE_DEADLINE_MS : DEADLINE_MS;
    if (Date.now() - start > limit) return Promise.reject(new Error(`시간 초과(${limit / 1000}초) — GitHub 요청 생략`));
    return fetch(`https://api.github.com/repos/${REPO}${path}`, {
      ...init,
      headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", ...(init.headers || {}) },
      signal: AbortSignal.timeout(REQ_MS),
    });
  };
  // 알림 전송: 채널이 없거나(NTFY_TOPIC 미설정) 전송 실패면 false — alert은 이때 502로 끝난다(조용한 성공 금지)
  const topic = Deno.env.get("NTFY_TOPIC");
  const notify = async (msg: string) => {
    if (!topic) return false;
    try {
      const r = await fetch(`https://ntfy.sh/${topic}`, { method: "POST", body: msg, signal: AbortSignal.timeout(REQ_MS) });
      return r.ok;
    } catch { return false; }
  };
  // Supabase RPC (service_role). 임대·쿨다운·경보 중복 억제 저장소
  const sbUrl = Deno.env.get("SUPABASE_URL"), sbKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  async function rpc(fn: string, args: Record<string, unknown>): Promise<unknown> {
    if (!sbUrl || !sbKey) throw new Error("SUPABASE_URL/SERVICE_ROLE_KEY 없음");
    const r = await fetch(`${sbUrl}/rest/v1/rpc/${fn}`, {
      method: "POST",
      headers: { apikey: sbKey, Authorization: `Bearer ${sbKey}`, "Content-Type": "application/json" },
      body: JSON.stringify(args), signal: AbortSignal.timeout(REQ_MS),
    });
    if (!r.ok) throw new Error(`${fn} ${r.status}`);
    const t = await r.text();
    return t ? JSON.parse(t) : null;
  }

  // 원장 마지막 커밋 (시각 문자열 + 나이)
  async function readLog() {
    const c = await gh(`/commits?sha=main&path=odte_log.json&per_page=1`);
    if (!c.ok) throw new Error(`commits ${c.status}`);
    const at = (await c.json())?.[0]?.commit?.committer?.date;
    const t = Date.parse(at ?? "");
    if (typeof at !== "string" || !Number.isFinite(t)) throw new Error("커밋 정보 없음");
    return { at, ageS: Math.round((Date.now() - t) / 1000) };
  }

  // 상태 수집: 실패는 throw하지 않고 errors에 담아 decide가 alert하게 한다
  type Gathered = Snapshot & { logAt?: string };
  async function gather(): Promise<Gathered> {
    const errors: string[] = [];
    const snap: Gathered = { logAgeS: null, runs: [], listComplete: false, errors,
      allowCancel: Deno.env.get("WATCHDOG_ALLOW_CANCEL") === "1" };
    try {
      const l = await readLog();
      snap.logAgeS = l.ageS; snap.logAt = l.at;
    } catch (e) { errors.push(errMsg(e)); return snap; }
    if (snap.logAgeS <= STALE_S) { snap.listComplete = true; return snap; } // 정상: 실행 조회 불필요

    // 미완료 실행: 상태별 조회 + 페이지네이션 (모든 브랜치 — concurrency 그룹이 공용)
    const byId = new Map<number, Run>();
    let complete = true;
    try {
      for (const st of STATUSES) {
        let got = 0;
        for (let page = 1; ; page++) {
          if (page > MAX_PAGES) { complete = false; break; }
          const r = await gh(`/actions/workflows/${WF}/runs?status=${st}&per_page=100&page=${page}`);
          if (!r.ok) throw new Error(`runs(${st}) ${r.status}`);
          const body = await r.json();
          const items: any[] = body?.workflow_runs;
          if (!Array.isArray(items)) throw new Error(`runs(${st}) 형식 이상`);
          got += items.length;
          for (const x of items) {
            if (x.status === "completed") continue; // 조회 사이에 끝난 실행
            byId.set(x.id, { id: x.id, attempt: Number.isInteger(x.run_attempt) ? x.run_attempt : null,
              branch: x.head_branch ?? "", status: x.status ?? st,
              created_at: x.created_at, run_started_at: x.run_started_at, updated_at: x.updated_at });
          }
          // total_count가 없으면 다음 쪽이 있는지 알 수 없음 → 목록 불완전(alert)
          if (typeof body.total_count !== "number") { complete = false; break; }
          if (items.length < 100 || got >= body.total_count) {
            if (got < body.total_count) complete = false; // 짧은 쪽에서 끝났는데 보고된 건수보다 적음
            break;
          }
        }
      }
    } catch (e) { errors.push(errMsg(e)); return snap; }
    snap.runs = [...byId.values()];
    snap.listComplete = complete;
    if (snap.runs.length <= JOB_LOOKUP_MAX) {
      for (const run of snap.runs) {
        try {
          const j = await gh(`/actions/runs/${run.id}/jobs?filter=latest&per_page=100`);
          if (!j.ok) throw new Error(`jobs(#${run.id}) ${j.status}`);
          const jobs = (await j.json())?.jobs;
          if (!Array.isArray(jobs)) throw new Error(`jobs(#${run.id}) 형식 이상`);
          run.jobs = jobs as Job[];
        } catch (e) { errors.push(errMsg(e)); }
      }
    }
    // 동작별 쿨다운 (DB 시각 기준 경과 초). 못 읽으면 errors → alert
    try {
      const a = await rpc("watchdog_action_ages", {}) as any;
      if (!a || typeof a !== "object") throw new Error("watchdog_action_ages 형식 이상");
      const num = (x: unknown) => (typeof x === "number" && Number.isFinite(x) ? x : null);
      snap.sinceDispatchS = num(a.dispatch); snap.sinceCancelS = num(a.cancel);
    } catch (e) { errors.push(errMsg(e)); }
    return snap;
  }
  const brief = (s: Snapshot) => ({ logAgeS: s.logAgeS, listComplete: s.listComplete, errors: s.errors,
    sinceDispatchS: s.sinceDispatchS, sinceCancelS: s.sinceCancelS,
    runs: s.runs.map((r) => ({ id: r.id, branch: r.branch, status: r.status, attempt: r.attempt })) });

  // 경보: 같은 key(원인+실행+원장 커밋)는 처음과 바뀔 때 보내고, 계속되면 30분에 한 번만. 저장소 장애면 그냥 보냄.
  //   알림 채널이 없거나 전송 실패, 조회 실패·장애에서 나온 경보는 502
  async function raise(reason: string, key: string, s: Snapshot | null, fail: boolean) {
    const fullKey = `${key}|log:${(s as Gathered | null)?.logAt ?? "?"}`;
    let due = true, dedupe = "due";
    if (topic) {
      try { due = (await rpc("watchdog_alert_due", { p_key: fullKey, p_every_s: ALERT_EVERY_S })) !== false; if (!due) dedupe = "suppressed"; }
      catch { dedupe = "store_error"; }
    }
    let sent = false;
    if (due) {
      sent = await notify(`odte 워치독 경보: ${reason}`);
      if (sent) await rpc("watchdog_alert_sent", { p_key: fullKey }).catch(() => {});
    }
    const failed = fail || !topic || (due && !sent);
    return out({ ok: !failed, act: "alert", reason, key: fullKey, notified: sent, dedupe, snapshot: s ? brief(s) : undefined },
      failed ? 502 : 200);
  }
  const finish = (a: Action, s: Snapshot) => {
    if (a.act === "alert") return raise(a.reason, a.key, s, (s.errors?.length ?? 0) > 0);
    return out({ ok: true, ...a, snapshot: brief(s) });
  };

  let snap = await gather();
  let d: Action = decide(snap, Date.now());
  if (dry) return out({ ok: true, dry: true, decision: d, snapshot: brief(snap) });
  if (d.act === "wait" || d.act === "alert") return finish(d, snap);

  // 변경이 필요해 보임 → 상호 배제 임대(짧게, 끝나면 해제)를 잡고 상태를 다시 읽어 다시 판단
  const owner = crypto.randomUUID();
  try {
    const got = await rpc("watchdog_try_lease", { p_name: "odte-watchdog", p_ttl_s: LEASE_S, p_owner: owner });
    if (got !== true) return out({ ok: true, act: "leased_elsewhere", decision: d });
  } catch (e) {
    // 임대 경합(false)과 달리 RPC 장애는 복구를 막으므로 운영자에게 알림
    return raise(`임대 RPC 장애로 ${d.act} 못 함: ${errMsg(e)} (판단: ${d.reason})`, "lease-error", snap, true);
  }
  try {
    const g = await gather();
    d = decide(g, Date.now());
    if (d.act === "wait" || d.act === "alert") return await finish(d, g);
    if (Date.now() - start > DEADLINE_MS) {
      return await raise(`시간 초과(${Math.round((Date.now() - start) / 1000)}초) — ${d.act} 생략. 판단: ${d.reason}`, "deadline", g, true);
    }
    // 마지막 목록 조회 뒤 원장을 한 번 더 확인 — 그 사이 갱신됐으면 아무것도 안 함
    let again: { at: string; ageS: number };
    try { again = await readLog(); } catch (e) {
      return await raise(`변경 직전 원장 재확인 실패: ${errMsg(e)} — ${d.act} 생략`, "log-recheck", g, true);
    }
    if (again.at !== g.logAt || again.ageS <= STALE_S) {
      return out({ ok: true, act: "wait", reason: `변경 직전 원장 갱신 확인(${again.ageS}초 전) — ${d.act} 생략` });
    }
    // 쿨다운을 먼저 기록 (기록 못 하면 동작하지 않음 — 다음 호출이 같은 동작을 반복할 수 있으므로)
    try { await rpc("watchdog_mark_action", { p_name: d.act }); } catch (e) {
      return await raise(`쿨다운 기록 실패: ${errMsg(e)} — ${d.act} 생략`, "mark-error", g, true);
    }

    // 동작 하나만 실행
    let status = 0, error = "", note = "";
    try {
      const r = d.act === "dispatch"
        ? await gh(`/actions/workflows/${WF}/dispatches`, { method: "POST", body: JSON.stringify({ ref: "main" }) })
        : await gh(`/actions/runs/${d.runId}/cancel`, { method: "POST" });
      status = r.status;
    } catch (e) { error = errMsg(e); }
    let okStatus = d.act === "dispatch" ? status === 204 : status === 202;
    // 409: 이미 끝났을 수도, 큐 진입 전이라 거부됐을 수도 있음 → 끝난 상태가 확인될 때만 성공
    if (d.act === "cancel" && status === 409) {
      try {
        const x = await gh(`/actions/runs/${d.runId}`);
        const st = x.ok ? (await x.json())?.status : `조회 ${x.status}`;
        if (st === "completed") { okStatus = true; note = "이미 끝난 실행"; } else note = `409 충돌(상태 ${st})`;
      } catch (e) { note = `409 충돌(상태 조회 실패: ${errMsg(e)})`; }
    }
    const what = d.act === "dispatch" ? "재발사" : `실행 #${d.runId} 취소 요청`;
    const msg = `odte 워치독: ${d.reason} → ${what} ${okStatus ? "OK" : `실패(${status || error})`}${note ? ` — ${note}` : ""}`;
    const sent = await notify(msg);
    return out({ ok: okStatus, ...d, status, note: note || undefined, error: error || undefined, notified: sent, msg }, okStatus ? 200 : 502);
  } finally {
    await rpc("watchdog_release_lease", { p_name: "odte-watchdog", p_owner: owner }).catch(() => {});
  }
});
