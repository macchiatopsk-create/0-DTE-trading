// odte-watchdog 회귀 테스트 (Node >= 22, 의존성 없음)
// 실행: node ops/odte-watchdog/test.mjs   (스스로 --experimental-strip-types를 붙여 index.ts를 바로 불러옴)
// Deno(env, serve)와 fetch(GitHub·PostgREST·ntfy)를 가짜로 바꾸고, 시계(Date.now)와 setTimeout을 가상 시간으로 돌린다(실제 대기 없음).
import { spawnSync } from "node:child_process";
import { copyFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

if (!process.features?.typescript) {
  const r = spawnSync(process.execPath, ["--experimental-strip-types", "--no-warnings", fileURLToPath(import.meta.url)], { stdio: "inherit" });
  process.exit(r.status ?? 1);
}

// ── 가상 시간 ──
const T0 = Date.parse("2026-12-02T15:00:00Z"); // 수요일 10:00 ET (장중)
let clock = T0;
Date.now = () => clock;
globalThis.setTimeout = (f, ms = 0) => { clock += ms; Promise.resolve().then(f); return 0; };
const ago = (s) => new Date(clock - s * 1000).toISOString();

// ── 가짜 Deno ──
let env = {};
let handler;
globalThis.Deno = { env: { get: (k) => env[k] }, serve: (h) => { handler = h; } };

// ── 가짜 세계 ──
let W;
const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { "content-type": "application/json" } });
function run(n, status, { c = 600, s, u, attempt = 1, branch = "main", jobs = [] } = {}) {
  return { id: 1000 + n, run_number: n, status, head_branch: branch, run_attempt: attempt,
    created_at: ago(c), run_started_at: ago(s ?? c), updated_at: ago(u ?? s ?? c), jobs };
}
const job = (name, status, { c = 600, s, done, steps = [] } = {}) =>
  ({ name, status, created_at: ago(c), started_at: s == null ? null : ago(s), completed_at: done == null ? null : ago(done), steps });
const step = (name, status, s, done) => ({ name, status, started_at: s == null ? null : ago(s), completed_at: done == null ? null : ago(done) });

function world(o = {}) {
  clock = T0;
  W = { logDate: o.logAge == null ? ago(600) : (o.logAge === "none" ? null : ago(o.logAge)), runs: o.runs ?? [], calls: [],
    lease: o.lease ?? true, leaseStatus: o.leaseStatus ?? 200, lat: o.lat ?? 0, dispatchStatus: o.dispatchStatus ?? 204,
    cancelStatus: o.cancelStatus ?? 202, onCancel: o.onCancel, onForce: o.onForce, getFail: o.getFail ?? false, ntfy: [] };
}
globalThis.fetch = async (url, init = {}) => {
  url = String(url);
  const method = init.method ?? "GET";
  clock += W.lat * 1000;
  if (url.startsWith("https://ntfy.sh/")) { W.ntfy.push(init.body); return new Response("ok"); }
  if (url.includes("/rest/v1/rpc/watchdog_try_lease")) { W.calls.push({ method, path: "LEASE" }); return json(W.lease, W.leaseStatus); }
  const path = url.replace("https://api.github.com/repos/macchiatopsk-create/0-dte-trading", "");
  W.calls.push({ method, path });
  const byId = (id) => W.runs.find((r) => r.id === Number(id));
  let m;
  if (path.startsWith("/commits")) return json(W.logDate ? [{ commit: { committer: { date: W.logDate } } }] : []);
  if (path.startsWith("/actions/workflows/odte.yml/runs")) return json({ workflow_runs: W.runs.map(({ jobs, ...r }) => r) });
  if ((m = path.match(/^\/actions\/runs\/(\d+)\/jobs/))) return json({ jobs: byId(m[1])?.jobs ?? [] });
  if ((m = path.match(/^\/actions\/runs\/(\d+)\/cancel$/))) {
    if (W.cancelStatus >= 300) return json({}, W.cancelStatus);
    const r = byId(m[1]); (W.onCancel ?? ((r) => { r.status = "completed"; }))(r, W); return json({}, 202);
  }
  if ((m = path.match(/^\/actions\/runs\/(\d+)\/force-cancel$/))) {
    const r = byId(m[1]); (W.onForce ?? ((r) => { r.status = "completed"; }))(r, W); return json({}, 202);
  }
  if ((m = path.match(/^\/actions\/runs\/(\d+)$/))) {
    if (W.getFail) return json({}, 503);
    return json({ status: byId(m[1])?.status ?? "completed" });
  }
  if (path.endsWith("/dispatches")) return new Response(null, { status: W.dispatchStatus });
  return json({ message: "not found" }, 404);
};

// ── index.ts 불러오기 ──
const here = dirname(fileURLToPath(import.meta.url));
const tmp = mkdtempSync(join(tmpdir(), "odte-wd-"));
copyFileSync(join(here, "index.ts"), join(tmp, "index.ts"));
await import(pathToFileURL(join(tmp, "index.ts")).href);
if (typeof handler !== "function") { console.error("Deno.serve 핸들러를 못 잡음"); process.exit(1); }

const BASE_ENV = { WATCHDOG_CRON_SECRET: "s3cret", GH_WATCHDOG_TOKEN: "gh-fake", SUPABASE_URL: "https://sb.example", SUPABASE_SERVICE_ROLE_KEY: "sr-fake" };
async function call({ dry = false, secret = "s3cret", envOver = {} } = {}) {
  clock = T0;
  env = { ...BASE_ENV, ...envOver };
  for (const k of Object.keys(env)) if (env[k] === undefined) delete env[k];
  const res = await handler(new Request(`https://x/functions/v1/odte-watchdog${dry ? "?dry=1" : ""}`, { headers: secret == null ? {} : { "x-watchdog-secret": secret } }));
  const body = await res.json();
  clock = T0;
  return { status: res.status, body };
}
const has = (re, method) => W.calls.some((c) => re.test(c.path) && (!method || c.method === method));
const muts = () => W.calls.filter((c) => c.method === "POST" && c.path !== "LEASE").map((c) => c.path);
const cancels = () => W.calls.filter((c) => /\/(cancel|force-cancel)$/.test(c.path)).map((c) => c.path);

// ── 시나리오 ──
const T = [];
const t = (name, fn) => T.push({ name, fn });
const eq = (a, b, msg) => { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(`${msg}: ${JSON.stringify(a)} != ${JSON.stringify(b)}`); };
const ok = (c, msg) => { if (!c) throw new Error(msg); };
const stuckJobs = () => [job("run", "in_progress", { c: 900, s: 890, steps: [step("python odte.py", "in_progress", 800)] })];

// 이전 회차 (pr64-20261203)
t("인증: 시크릿 미설정 → 503, GitHub 호출 없음", async () => {
  world(); const r = await call({ envOver: { WATCHDOG_CRON_SECRET: undefined } });
  eq(r.status, 503, "status"); eq(W.calls.length, 0, "calls");
});
t("인증: 헤더 불일치 → 401, GitHub 호출 없음 (dry 포함)", async () => {
  world(); let r = await call({ secret: "wrong" }); eq(r.status, 401, "status");
  r = await call({ secret: null, dry: true }); eq(r.status, 401, "dry status"); eq(W.calls.length, 0, "calls");
});
t("토큰 미설정 → 503", async () => { world(); eq((await call({ envOver: { GH_WATCHDOG_TOKEN: undefined } })).status, 503, "status"); eq(W.calls.length, 0, "calls"); });
t("원장 신선 → 정상, 실행 조회 없음", async () => {
  world({ logAge: 120 }); const r = await call(); eq(r.body.act, "정상", "act"); ok(!has(/runs/), "runs 조회함");
});
t("커밋 정보 없음 → 502", async () => { world({ logAge: "none" }); eq((await call()).status, 502, "status"); eq(muts().length, 0, "muts"); });
t("점유 실행 활동 중 → 손대지 않음", async () => {
  world({ runs: [run(1, "in_progress", { c: 900, u: 60 })] }); const r = await call();
  eq(r.status, 200, "status"); eq(muts().length, 0, "muts"); ok(/활동 중/.test(r.body.act), r.body.act);
});
t("8분 전 생성·30초 전 시작한 점유 실행 → 손대지 않음, 발사 없음", async () => {
  world({ runs: [run(1, "in_progress", { c: 480, s: 30 })] }); await call(); eq(muts().length, 0, "muts");
});
t("멈춘 점유 + 대기 → 점유만 취소, 대기가 승계(발사 없음)", async () => {
  world({ runs: [run(1, "in_progress", { jobs: stuckJobs() }), run(2, "pending", { c: 30 })] });
  const r = await call(); eq(r.status, 200, "status"); eq(cancels(), ["/actions/runs/1001/cancel"], "cancels");
  ok(!has(/dispatches/), "dispatch함"); eq(r.body.successors, [2], "successors");
});
t("실행 없음 → dispatch 204", async () => {
  world(); const r = await call(); eq(r.status, 200, "status"); eq(r.body.dispatch, 204, "dispatch"); eq(muts(), ["/actions/workflows/odte.yml/dispatches"], "muts");
});
t("dispatch 503 → 502", async () => { world({ dispatchStatus: 503 }); const r = await call(); eq(r.status, 502, "status"); eq(r.body.ok, false, "ok"); });
t("임대 못 얻음 → 변경 없음", async () => {
  world({ lease: false, runs: [run(1, "in_progress", { jobs: stuckJobs() })] }); const r = await call();
  eq(r.body.act, "leased_elsewhere", "act"); eq(muts().length, 0, "muts");
});
t("임대 요청 500 → 502, 변경 없음", async () => { world({ leaseStatus: 500 }); eq((await call()).status, 502, "status"); eq(muts().length, 0, "muts"); });
t("일반 취소로 안 풀림 → force-cancel 후 발사", async () => {
  world({ runs: [run(1, "in_progress", { jobs: stuckJobs() })], onCancel: () => {} });
  const r = await call(); eq(cancels(), ["/actions/runs/1001/cancel", "/actions/runs/1001/force-cancel"], "cancels");
  eq(r.status, 200, "status"); eq(r.body.dispatch, 204, "dispatch");
});
t("force-cancel 뒤에도 점유 → 502, 발사 없음", async () => {
  world({ runs: [run(1, "in_progress", { jobs: stuckJobs() })], onCancel: () => {}, onForce: () => {} });
  const r = await call(); eq(r.status, 502, "status"); ok(!has(/dispatches/), "dispatch함");
});
t("취소 실패(500) → 502, 발사 없음", async () => {
  world({ runs: [run(1, "in_progress", { jobs: stuckJobs() })], cancelStatus: 500 });
  const r = await call(); eq(r.status, 502, "status"); ok(!has(/dispatches/), "dispatch함");
});
t("dry → 임대·변경 없음", async () => {
  world({ runs: [run(1, "in_progress", { jobs: stuckJobs() })] }); const r = await call({ dry: true });
  eq(r.body.act, "dry", "act"); eq(r.body.cancel, [1], "cancel plan"); ok(!has(/^LEASE$/), "lease 호출"); eq(muts().length, 0, "muts");
});
t("다른 브랜치 실행은 무시, 조회는 branch=main", async () => {
  world({ runs: [run(9, "in_progress", { branch: "test", jobs: stuckJobs() })] }); const r = await call();
  ok(W.calls.filter((c) => /workflows\/odte.yml\/runs/.test(c.path)).every((c) => c.path.includes("branch=main")), "branch=main 아님");
  eq(cancels(), [], "cancels"); eq(r.body.dispatch, 204, "dispatch");
});
t("장외 → GitHub 호출 없음", async () => {
  world(); env = {}; clock = Date.parse("2026-12-02T23:00:00Z");
  env = { ...BASE_ENV }; const res = await handler(new Request("https://x/f", { headers: { "x-watchdog-secret": "s3cret" } }));
  const b = await res.json(); clock = T0;
  eq(b.act, "장외", "act"); eq(W.calls.length, 0, "calls");
});

// 재검토 (pr64-recheck-20261203)
t("P1① 잡 시작 5분+ 지났지만 6초 전 새 단계 진입 → 취소 안 함", async () => {
  world({ runs: [run(1, "in_progress", { c: 400, jobs: [job("run", "in_progress", { c: 400, s: 330,
    steps: [step("pip install", "completed", 330, 6), step("align", "in_progress", 6)] })] })] });
  const r = await call(); eq(muts().length, 0, "muts"); ok(/활동 중/.test(r.body.act), r.body.act);
});
t("P1① chain 잡 self-chain 단계가 8분째(잠+재시도) → 취소 안 함", async () => {
  world({ runs: [run(1, "in_progress", { c: 1200, jobs: [job("run", "completed", { c: 1200, s: 1190, done: 500 }),
    job("chain", "in_progress", { c: 500, s: 480, steps: [step("Set up job", "completed", 480, 478), step("self-chain", "in_progress", 478)] })] })] });
  await call(); eq(muts().length, 0, "muts");
});
t("P1① 원장 7분+ 묵고 1분 루프 단계가 오래 진척 없음 → 멈춘 것으로 취소", async () => {
  world({ runs: [run(1, "in_progress", { c: 3600, jobs: [job("run", "in_progress", { c: 3600, s: 3590,
    steps: [step("persist", "completed", 3400, 3390), step("1분 확인 루프", "in_progress", 3380)] })] })] });
  const r = await call(); eq(cancels(), ["/actions/runs/1001/cancel"], "cancels"); eq(r.body.dispatch, 204, "dispatch");
});
t("P1② 15분 된 queued + 50초 된 pending → queued 취소, pending 승계", async () => {
  world({ runs: [run(1, "queued", { c: 900, jobs: [job("run", "queued", { c: 900 })] }), run(2, "pending", { c: 50 })],
    onCancel: (r, w) => { r.status = "completed"; w.runs.find((x) => x.run_number === 2).status = "queued"; } });
  const r = await call(); eq(cancels(), ["/actions/runs/1001/cancel"], "cancels"); ok(!has(/dispatches/), "dispatch함");
  eq(r.body.successors, [2], "successors");
});
t("P2③ 취소 중 chain이 후속 실행을 만들면 발사하지 않음", async () => {
  world({ runs: [run(1, "in_progress", { jobs: stuckJobs() })],
    onCancel: (r, w) => { r.status = "completed"; w.runs.push(run(3, "queued", { c: 0 })); } });
  const r = await call(); ok(!has(/dispatches/), "중복 dispatch"); eq(r.body.successors, [3], "successors");
});
t("P2③ 취소 중 기존 대기 실행이 사라지면 발사함", async () => {
  world({ runs: [run(1, "in_progress", { jobs: stuckJobs() }), run(2, "pending", { c: 30 })],
    onCancel: (r, w) => { r.status = "completed"; w.runs = w.runs.filter((x) => x.run_number !== 2).concat(r); } });
  const r = await call(); eq(r.body.dispatch, 204, "dispatch"); eq(r.status, 200, "status");
});
t("P2④ 실행 목록은 상태별이 아닌 한 번 조회(전이 누락 없음)", async () => {
  world({ runs: [run(1, "in_progress", { c: 20 })] }); await call();
  const q = W.calls.filter((c) => /workflows\/odte.yml\/runs/.test(c.path));
  eq(q.length, 2, "조회 수(임대 전후 1회씩)"); ok(q.every((c) => !c.path.includes("status=")), "status= 필터 사용"); eq(muts().length, 0, "muts");
});
t("P2⑤ 임대 시간(100초 예산) 넘으면 force-cancel·발사 안 함", async () => {
  world({ lat: 12, runs: [run(1, "in_progress", { jobs: stuckJobs() })], onCancel: () => {} });
  const r = await call(); eq(r.status, 502, "status"); ok(!has(/force-cancel/), "force-cancel 보냄"); ok(!has(/dispatches/), "dispatch함");
  ok(/임대 시간 초과/.test(r.body.error), r.body.error);
});
t("P2⑥ 40분 전 생성·15초 전 2차 시도 시작한 queued → 취소 안 함", async () => {
  world({ runs: [run(1, "queued", { c: 2400, s: 15, attempt: 2, jobs: [job("run", "queued", { c: 15 })] })] });
  const r = await call(); eq(muts().length, 0, "muts"); ok(/활동 중/.test(r.body.act), r.body.act);
});
t("P2⑦ 취소 후 상태 조회가 계속 503 → force-cancel 없이 502", async () => {
  world({ runs: [run(1, "in_progress", { jobs: stuckJobs() })], getFail: true });
  const r = await call(); eq(r.status, 502, "status"); ok(!has(/force-cancel/), "force-cancel 보냄"); ok(!has(/dispatches/), "dispatch함");
});
t("P3① dry: 대기 실행 3분 → 기다림, 5분 → 취소·재발사 계획", async () => {
  world({ runs: [run(2, "pending", { c: 180 })] }); let r = await call({ dry: true });
  eq([r.body.cancel, r.body.dispatch], [[], false], "3분"); ok(/대기/.test(r.body.plan), r.body.plan);
  world({ runs: [run(2, "pending", { c: 300 })] }); r = await call({ dry: true });
  eq([r.body.cancel, r.body.dispatch], [[2], true], "5분");
  world({ runs: [run(2, "queued", { c: 300, jobs: [job("run", "queued", { c: 300 })] })] }); r = await call({ dry: true });
  eq(r.body.cancel, [2], "queued 5분"); eq(muts().length, 0, "dry muts");
});
t("P3① 실제 호출도 dry와 같은 판단(5분 대기 실행 취소 후 발사)", async () => {
  world({ runs: [run(2, "pending", { c: 300 })] }); const r = await call();
  eq(cancels(), ["/actions/runs/1002/cancel"], "cancels"); eq(r.body.dispatch, 204, "dispatch");
});
t("P3② 대기 실행 승계 경로도 알림", async () => {
  world({ runs: [run(1, "in_progress", { jobs: stuckJobs() }), run(2, "pending", { c: 30 })] });
  await call({ envOver: { NTFY_TOPIC: "topic-fake" } }); eq(W.ntfy.length, 1, "ntfy"); ok(/승계/.test(W.ntfy[0]), W.ntfy[0]);
});

let pass = 0;
for (const { name, fn } of T) {
  try { await fn(); pass++; console.log(`ok   ${name}`); } catch (e) { console.log(`FAIL ${name}\n     ${e.message}`); }
}
console.log(`\n${pass}/${T.length} 통과`);
process.exit(pass === T.length ? 0 : 1);
