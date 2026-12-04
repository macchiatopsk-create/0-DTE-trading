// odte 연쇄 감시 (Supabase Edge Function, pg_cron이 장중 1분마다 호출)
// 왜: GitHub Actions 연쇄는 다음 실행이 러너를 못 받으면 백업 cron 말고는 살릴 수단이 없다.
//   2026-11-09 2h25m, 11-11 45분(startup_failure), 11-16 67분·40분(러너 대기) 공백.
// 범위(다섯 차례 Codex 리뷰 뒤 축소): 감지 + 알림. 자동 취소 없음 — 멈춘 실행 취소는 경보를 받은 사람이 GitHub에서.
//   - 유일한 자동 동작: 원장 7분 넘게 묵음 + 모든 브랜치에 odte.yml 미완료 실행이 없을 때 dispatch
//   - 판단은 전부 decide.ts의 순수 함수 decide(). 이 파일은 인증·장중 확인·임대·상태 수집·동작 1개 실행·알림만 한다.
// 필요한 시크릿: GH_WATCHDOG_TOKEN (fine-grained PAT, 이 저장소만, Actions: Read and write)
//   WATCHDOG_CRON_SECRET (cron의 Vault 'watchdog_cron_secret'과 같은 값)
//   NTFY_TOPIC (알림 — 없으면 alert이 502). SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY는 자동 제공
// @ts-ignore -- Deno/Node 모두 확장자를 붙인 상대 경로가 필요 (tsc의 allowImportingTsExtensions 경고만 무시)
import { type Action, type Job, type Run, type Snapshot, decide, RUN_URL, STALE_S } from "./decide.ts";

const REPO = "macchiatopsk-create/0-dte-trading";
const WF = "odte.yml";
const LEASE_S = 180;          // 상호 배제 임대: 핸들러 최대 소요(~115초)보다 길게. 호출이 끝나면 바로 해제 (발사 쿨다운은 별도)
const ALERT_EVERY_S = 30 * 60; // 같은 상태가 이어질 때 경보 재통지 간격
// 시간 예산: 모든 요청(GitHub·RPC·ntfy)의 제한 = min(8초, 응답 마감 115초까지 남은 시간) — 마감 뒤엔 요청을 보내지 않는다.
//   조회는 시작 후 60초까지만 시작, 발사 POST는 80초까지만 시작 → 후처리(경보 상태·알림·임대 해제 ≤ 3×8초) 몫을 앞에서 남겨 둠.
//   최악: 조회 끝 68초 → 쿨다운 기록 76 → 발사 88 → 경보 초기화 96 → 알림 104 → 임대 해제 112초 < 마감 115 < cron 제한 120 < 임대 180
const DEADLINE_MS = 60_000;
const MUTATE_DEADLINE_MS = 80_000;
const HARD_MS = 115_000;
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

// 감시 시간대: 뉴욕 09:28~16:02 (조기 마감일 13:02), 주말·휴장일 제외
function marketOpen() {
  const ny = nyNow();
  const end = EARLY.has(ny.date) ? 1302 : 1602;
  return { open: !(["Sat", "Sun"].includes(ny.wd) || HOLIDAYS.has(ny.date) || ny.hm < 928 || ny.hm > end), ny };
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
  const mk = marketOpen();
  if (!mk.open) return out({ ok: true, act: "장외", ny: mk.ny });

  // 요청 제한 시간: 8초와 응답 마감까지 남은 시간 중 작은 쪽. 남은 시간이 없으면 요청하지 않음(throw)
  const budget = () => {
    const left = start + HARD_MS - Date.now();
    if (left < 250) throw new Error("응답 시간 예산 소진 — 요청 생략");
    return AbortSignal.timeout(Math.min(REQ_MS, left));
  };
  const gh = (path: string, init: RequestInit = {}) => {
    // 기한이 지나면 새 GitHub 요청을 보내지 않음 → 조회는 errors로 남아 alert, 변경은 일어나지 않음
    const limit = init.method === "POST" ? MUTATE_DEADLINE_MS : DEADLINE_MS;
    if (Date.now() - start > limit) return Promise.reject(new Error(`시간 초과(${limit / 1000}초) — GitHub 요청 생략`));
    let signal: AbortSignal;
    try { signal = budget(); } catch (e) { return Promise.reject(e); }
    return fetch(`https://api.github.com/repos/${REPO}${path}`, {
      ...init,
      headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", ...(init.headers || {}) },
      signal,
    });
  };
  // 알림 전송: 채널이 없거나(NTFY_TOPIC 미설정) 전송 실패면 false — alert은 이때 502로 끝난다(조용한 성공 금지)
  const topic = Deno.env.get("NTFY_TOPIC");
  const notify = async (msg: string) => {
    if (!topic) return false;
    try {
      const r = await fetch(`https://ntfy.sh/${topic}`, { method: "POST", body: msg, signal: budget() });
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
      body: JSON.stringify(args), signal: budget(),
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
    const snap: Gathered = { logAgeS: null, runs: [], listComplete: false, errors };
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
            byId.set(x.id, { id: x.id, number: Number.isInteger(x.run_number) ? x.run_number : null, attempt: Number.isInteger(x.run_attempt) ? x.run_attempt : null,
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
    // 발사 쿨다운 (DB 시각 기준 경과 초). 필드가 있고 유한한 숫자 또는 명시적 null일 때만 인정, 아니면 errors → alert
    try {
      const a = await rpc("watchdog_action_ages", {}) as any;
      if (!a || typeof a !== "object" || !("dispatch" in a)) throw new Error("watchdog_action_ages 응답에 dispatch 없음");
      const v = a.dispatch;
      if (!(v === null || (typeof v === "number" && Number.isFinite(v)))) throw new Error("watchdog_action_ages dispatch 형식 이상");
      snap.sinceDispatchS = v;
    } catch (e) { errors.push(errMsg(e)); }
    return snap;
  }
  const brief = (s: Snapshot) => ({ logAgeS: s.logAgeS, listComplete: s.listComplete, errors: s.errors,
    sinceDispatchS: s.sinceDispatchS,
    runs: s.runs.map((r) => ({ id: r.id, number: r.number, url: `${RUN_URL}${r.id}`, branch: r.branch, status: r.status, attempt: r.attempt })) });

  // 경보 중복 억제 (DB 한 줄에 '현재 경보 상태'를 둔다):
  //   - 전송권을 원자적으로 확보(claim)한 호출만 보낸다 — key가 바뀌었거나, 같은 key라도 30분이 지났을 때
  //   - 전송 실패면 전송권을 놓아(release) 다음 호출이 다시 보낸다
  //   - wait(정상·진행 중)나 dispatch 성공이면 상태를 지운다(reset) → 복구 뒤 재발하면 같은 원인이라도 새로 알림
  //   - 저장소 장애면 그냥 보낸다. 알림 채널이 없거나 전송 실패, 조회 실패·장애에서 나온 경보는 502
  async function raise(reason: string, key: string, s: Snapshot | null, fail: boolean) {
    let claim = true, dedupe = "claimed";
    if (topic) {
      try {
        claim = (await rpc("watchdog_alert_claim", { p_key: key, p_every_s: ALERT_EVERY_S })) === true;
        if (!claim) dedupe = "suppressed";
      } catch { dedupe = "store_error"; }
    }
    let sent = false;
    if (claim) {
      sent = await notify(`odte 워치독 경보: ${reason}`);
      if (!sent && dedupe === "claimed") await rpc("watchdog_alert_release", { p_key: key }).catch(() => {});
    }
    const failed = fail || !topic || (claim && !sent);
    return out({ ok: !failed, act: "alert", reason, key, notified: sent, dedupe, snapshot: s ? brief(s) : undefined },
      failed ? 502 : 200);
  }
  const resetAlert = () => rpc("watchdog_alert_reset", {}).catch(() => {});
  const finish = async (a: Action, s: Snapshot) => {
    if (a.act === "alert") return raise(a.reason, a.key, s, (s.errors?.length ?? 0) > 0);
    // 정상·진행 중 확인이면 경보 상태를 지움 (복구 뒤 재발은 새 경보). 발사 쿨다운 대기는 복구가 아니므로 유지
    if (!(a.act === "wait" && a.keepAlert)) await resetAlert();
    return out({ ok: true, ...a, snapshot: brief(s) });
  };

  const snap = await gather();
  let d: Action = decide(snap, Date.now());
  if (dry) return out({ ok: true, dry: true, decision: d, snapshot: brief(snap) });
  if (d.act !== "dispatch") return finish(d, snap);

  // dispatch가 필요해 보임 → 상호 배제 임대(짧게, 끝나면 해제)를 잡고 상태를 다시 읽어 다시 판단
  const owner = crypto.randomUUID();
  try {
    const got = await rpc("watchdog_try_lease", { p_name: "odte-watchdog", p_ttl_s: LEASE_S, p_owner: owner });
    if (got !== true) return out({ ok: true, act: "leased_elsewhere", decision: d });
  } catch (e) {
    // 임대 경합(false)과 달리 RPC 장애는 복구를 막으므로 운영자에게 알림
    return raise(`임대 RPC 장애로 dispatch 못 함: ${errMsg(e)} (판단: ${d.reason})`, "lease-error", snap, true);
  }
  try {
    const g = await gather();
    d = decide(g, Date.now());
    if (d.act !== "dispatch") return await finish(d, g);
    if (Date.now() - start > DEADLINE_MS) {
      return await raise(`시간 초과(${Math.round((Date.now() - start) / 1000)}초) — dispatch 생략. 판단: ${d.reason}`, "deadline", g, true);
    }
    // 마지막 목록 조회 뒤 원장을 한 번 더 확인 — 그 사이 갱신됐으면 아무것도 안 함
    let again: { at: string; ageS: number };
    try { again = await readLog(); } catch (e) {
      return await raise(`변경 직전 원장 재확인 실패: ${errMsg(e)} — dispatch 생략`, "log-recheck", g, true);
    }
    if (again.at !== g.logAt || again.ageS <= STALE_S) {
      await resetAlert(); // 새 심장박동 확인 = 복구
      return out({ ok: true, act: "wait", reason: `변경 직전 원장 갱신 확인(${again.ageS}초 전) — dispatch 생략` });
    }
    // 처리하는 동안 감시 시간대가 끝났으면 아무것도 안 함 (16:02 / 조기 마감 13:02 경계)
    const mk2 = marketOpen();
    if (!mk2.open) return out({ ok: true, act: "장외", reason: "처리 중 감시 시간대 종료 — dispatch 생략", ny: mk2.ny });
    // 쿨다운을 먼저 기록 (기록 못 하면 동작하지 않음 — 다음 호출이 반복 발사할 수 있으므로)
    try { await rpc("watchdog_mark_action", { p_name: "dispatch" }); } catch (e) {
      return await raise(`쿨다운 기록 실패: ${errMsg(e)} — dispatch 생략`, "mark-error", g, true);
    }

    // 쿨다운 기록에 걸린 시간 동안 감시 시간대가 끝났을 수 있으므로 POST 바로 앞에서 한 번 더
    const mk3 = marketOpen();
    if (!mk3.open) return out({ ok: true, act: "장외", reason: "쿨다운 기록 중 감시 시간대 종료 — dispatch 생략", ny: mk3.ny });

    let status = 0, error = "";
    try {
      const r = await gh(`/actions/workflows/${WF}/dispatches`, { method: "POST", body: JSON.stringify({ ref: "main" }) });
      status = r.status;
    } catch (e) { error = errMsg(e); }
    const dispatched = status === 204;
    const msg = `odte 워치독: ${d.reason} → 재발사 ${dispatched ? "OK" : `실패(${status || error})`}`;
    if (!dispatched) return await raise(msg, `dispatch-failed:${status || "error"}`, g, true);
    await resetAlert();
    const sent = await notify(msg);
    // 발사는 됐지만 알림이 안 갔으면 502로 남긴다 (발사는 반복하지 않음 — 쿨다운 기록됨; cron 점검 뷰에 비정상으로 보임)
    return out({ ok: sent, act: "dispatch", reason: d.reason, dispatched: true, notified: sent, msg,
      retry: sent ? undefined : "notify" }, sent ? 200 : 502);
  } finally {
    await rpc("watchdog_release_lease", { p_name: "odte-watchdog", p_owner: owner }).catch(() => {});
  }
});
