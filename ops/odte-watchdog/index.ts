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
const LEASE_S = 240;          // 임대: 이 안에서 다른 호출은 GitHub를 바꾸지 못함 (변경 뒤 쿨다운 역할도 함)
const DEADLINE_MS = 90_000;   // 핸들러 시작 후 이 시간이 지나면 GitHub 요청·변경 안 함 (진행 중 1건 ≤ 8초 + 알림 ≤ 8초 → 응답 ~110초 안, cron 제한 120초)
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
    if (Date.now() - start > DEADLINE_MS) return Promise.reject(new Error(`시간 초과(${DEADLINE_MS / 1000}초) — GitHub 요청 생략`));
    return fetch(`https://api.github.com/repos/${REPO}${path}`, {
      ...init,
      headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", ...(init.headers || {}) },
      signal: AbortSignal.timeout(REQ_MS),
    });
  };
  // 알림 전송: 채널이 없거나(NTFY_TOPIC 미설정) 전송 실패면 false — alert은 이때 502로 끝난다(조용한 성공 금지)
  const notify = async (msg: string) => {
    const topic = Deno.env.get("NTFY_TOPIC");
    if (!topic) return false;
    try {
      const r = await fetch(`https://ntfy.sh/${topic}`, { method: "POST", body: msg, signal: AbortSignal.timeout(REQ_MS) });
      return r.ok;
    } catch { return false; }
  };

  // 상태 수집: 실패는 throw하지 않고 errors에 담아 decide가 alert하게 한다
  async function gather(): Promise<Snapshot> {
    const errors: string[] = [];
    const snap: Snapshot = { logAgeS: null, runs: [], listComplete: false, errors,
      allowCancel: Deno.env.get("WATCHDOG_ALLOW_CANCEL") === "1" };
    try {
      const c = await gh(`/commits?sha=main&path=odte_log.json&per_page=1`);
      if (!c.ok) throw new Error(`commits ${c.status}`);
      const last = Date.parse((await c.json())?.[0]?.commit?.committer?.date ?? "");
      if (!Number.isFinite(last)) throw new Error("커밋 정보 없음");
      snap.logAgeS = Math.round((Date.now() - last) / 1000);
    } catch (e) { errors.push(errMsg(e)); return snap; }
    if (snap.logAgeS <= STALE_S) { snap.listComplete = true; return snap; } // 정상: 실행 조회 불필요

    // 미완료 실행: 상태별 조회 + 페이지네이션 (모든 브랜치 — concurrency 그룹이 공용)
    const byId = new Map<number, Run>();
    let complete = true;
    try {
      for (const st of STATUSES) {
        for (let page = 1; ; page++) {
          if (page > MAX_PAGES) { complete = false; break; }
          const r = await gh(`/actions/workflows/${WF}/runs?status=${st}&per_page=100&page=${page}`);
          if (!r.ok) throw new Error(`runs(${st}) ${r.status}`);
          const body = await r.json();
          const items: any[] = body?.workflow_runs;
          if (!Array.isArray(items)) throw new Error(`runs(${st}) 형식 이상`);
          for (const x of items) {
            if (x.status === "completed") continue; // 조회 사이에 끝난 실행
            byId.set(x.id, { id: x.id, attempt: x.run_attempt ?? 1, branch: x.head_branch ?? "", status: x.status ?? st,
              created_at: x.created_at, run_started_at: x.run_started_at, updated_at: x.updated_at });
          }
          // total_count가 없으면 다음 쪽이 있는지 알 수 없음 → 목록 불완전(alert)
          if (typeof body.total_count !== "number") { complete = false; break; }
          if (items.length < 100 || page * 100 >= body.total_count) break;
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
    return snap;
  }
  const brief = (s: Snapshot) => ({ logAgeS: s.logAgeS, listComplete: s.listComplete, errors: s.errors,
    runs: s.runs.map((r) => ({ id: r.id, branch: r.branch, status: r.status, attempt: r.attempt })) });

  let snap = await gather();
  let d: Action = decide(snap, Date.now());
  if (dry) return out({ ok: true, dry: true, decision: d, snapshot: brief(snap) });

  const finish = async (a: Action, s: Snapshot) => {
    if (a.act === "wait") return out({ ok: true, ...a, snapshot: brief(s) });
    // alert: 조회 실패에서 나왔거나 알림 채널이 없/실패하면 502 (cron 응답 감시에 실패로 남게)
    const sent = await notify(`odte 워치독 경보: ${a.reason}`);
    const failed = (s.errors?.length ?? 0) > 0 || !sent;
    return out({ ok: !failed, ...a, notified: sent, snapshot: brief(s) }, failed ? 502 : 200);
  };
  if (d.act === "wait" || d.act === "alert") return finish(d, snap);

  // 변경이 필요해 보임 → 임대를 잡고 상태를 다시 읽어 다시 판단 (동시 호출 직렬화)
  try {
    const sb = Deno.env.get("SUPABASE_URL"), key = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
    if (!sb || !key) return out({ ok: false, error: "SUPABASE_URL/SERVICE_ROLE_KEY 없음" }, 503);
    const l = await fetch(`${sb}/rest/v1/rpc/watchdog_try_lease`, {
      method: "POST",
      headers: { apikey: key, Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: JSON.stringify({ p_name: "odte-watchdog", p_ttl_s: LEASE_S }),
      signal: AbortSignal.timeout(REQ_MS),
    });
    if (!l.ok) return out({ ok: false, error: `lease ${l.status}` }, 502);
    if ((await l.json()) !== true) return out({ ok: true, act: "leased_elsewhere", decision: d });
  } catch (e) { return out({ ok: false, error: `lease 요청 실패: ${errMsg(e)}` }, 502); }

  snap = await gather();
  d = decide(snap, Date.now());
  if (d.act === "wait" || d.act === "alert") return finish(d, snap);
  if (Date.now() - start > DEADLINE_MS) {
    const reason = `시간 초과(${Math.round((Date.now() - start) / 1000)}초) — ${d.act} 생략. 판단: ${d.reason}`;
    await notify(`odte 워치독 경보: ${reason}`);
    return out({ ok: false, act: "alert", reason }, 502);
  }

  // 동작 하나만 실행
  let status = 0, error = "";
  try {
    const r = d.act === "dispatch"
      ? await gh(`/actions/workflows/${WF}/dispatches`, { method: "POST", body: JSON.stringify({ ref: "main" }) })
      : await gh(`/actions/runs/${d.runId}/cancel`, { method: "POST" });
    status = r.status;
  } catch (e) { error = errMsg(e); }
  const okStatus = d.act === "dispatch" ? status === 204 : status === 202 || status === 409; // 409 = 이미 끝난 실행
  const what = d.act === "dispatch" ? "재발사" : `실행 #${d.runId} 취소 요청`;
  const msg = `odte 워치독: ${d.reason} → ${what} ${okStatus ? "OK" : `실패(${status || error})`}`;
  const sent = await notify(msg);
  return out({ ok: okStatus, ...d, status, error: error || undefined, notified: sent, msg }, okStatus ? 200 : 502);
});
