// odte-watchdog 회귀 테스트 (Node 22.6+, 의존성 없음)
// 실행: node ops/odte-watchdog/test.mjs
//   ① decide() 시나리오 표 — 세 차례 Codex 리뷰가 재현한 경로를 행마다 출처와 함께 적음
//   ② 핸들러 테스트 — Deno(env, serve)·fetch(GitHub·PostgREST·ntfy)·시계를 가짜로 돌림 (실제 네트워크·대기 없음)
// TypeScript 불러오기: 22.18+는 기본 지원. 22.6~22.17은 --experimental-strip-types를 붙여 '한 번만' 자신을 다시 실행
//   (환경변수로 재실행 여부를 표시 — process.features.typescript가 없는 22.6~22.9에서도 무한 재실행 안 함). 22.6 미만은 명확한 오류.
import { spawnSync } from "node:child_process";
import { copyFileSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const [MAJ, MIN] = process.versions.node.split(".").map(Number);
if (MAJ < 22 || (MAJ === 22 && MIN < 6)) {
  console.error(`Node ${process.versions.node}: TypeScript 타입 제거 기능이 없음 — Node 22.6 이상에서 실행하세요`);
  process.exit(1);
}
// .ts를 ESM으로 확실히 읽히도록 package.json(type: module)이 있는 임시 폴더에 복사
const here = dirname(fileURLToPath(import.meta.url));
const tmp = mkdtempSync(join(tmpdir(), "odte-wd-"));
writeFileSync(join(tmp, "package.json"), '{"type":"module"}');
process.on("exit", () => { try { rmSync(tmp, { recursive: true, force: true }); } catch {} });
for (const f of ["decide.ts", "index.ts"]) copyFileSync(join(here, f), join(tmp, f));
const CHILD = "ODTE_WD_TEST_REEXEC";
let D;
try {
  D = await import(pathToFileURL(join(tmp, "decide.ts")).href);
} catch (e) {
  if (e?.code !== "ERR_UNKNOWN_FILE_EXTENSION" || process.env[CHILD]) {
    console.error(`decide.ts를 불러오지 못함 (Node ${process.versions.node}):`, e?.message ?? e);
    process.exit(1);
  }
  const r = spawnSync(process.execPath, ["--experimental-strip-types", "--no-warnings", fileURLToPath(import.meta.url)],
    { stdio: "inherit", env: { ...process.env, [CHILD]: "1" } });
  process.exit(r.status ?? 1);
}
const { decide } = D;

// ── 가상 시간 ──
const T0 = Date.parse("2026-12-02T15:00:00Z"); // 수요일 10:00 ET (장중)
const realNow = Date.now;
let clock = T0;
Date.now = () => clock;
const ago = (s) => (s == null ? null : new Date(clock - s * 1000).toISOString());
const M = 60; // 분 → 초

// 스냅숏용 실행·잡·단계 (시각은 '몇 초 전')
const R = (id, status, { c = 30 * M, s, u, attempt = 1, branch = "main", jobs } = {}) => ({
  id, attempt, branch, status, created_at: ago(c), run_started_at: ago(s ?? c), updated_at: ago(u ?? s ?? c), jobs,
});
const J = ({ c = 30 * M, s, done, status = "in_progress", steps = [] } = {}) =>
  ({ status, created_at: ago(c), started_at: ago(s ?? c), completed_at: ago(done), steps });
const S = (name, status, s, done) => ({ name, status, started_at: ago(s), completed_at: ago(done) });
const snap = (logAgeS, runs = [], o = {}) =>
  ({ logAgeS, runs, listComplete: true, errors: [], sinceDispatchS: null, ...o });
const ON = {}; // (예전 '취소 허용' 행 표시 — 자동 취소가 없어져 판단에 영향 없음)
// 30분째 멈춘 main 실행 (모든 시각 30분 전)
const stuck = (id = 1, o = {}) => R(id, "in_progress", { jobs: [J({ steps: [S("python odte.py", "in_progress", 30 * M)] })], ...o });

// ── ① decide() 시나리오 표 ──
// src: 출처(리뷰 파일·지적) / want: 기대 동작. 자동 취소는 없으므로 예전 cancel 기대 행은 모두 "멈춘 실행 → alert"로 바뀜
const TABLE = [
  // 기본 규칙
  ["기본", "원장 2분 전 갱신 → wait", snap(120), "wait"],
  ["기본", "원장 시각 모름 → alert", snap(null), "alert"],
  ["기본", "원장 7분 이하(경계 420초) → wait", snap(420, [], ON), "wait"],
  ["기본", "원장 8분 묵음 + 미완료 실행 없음 → dispatch", snap(8 * M), "dispatch"],
  ["recheck4 범위 축소", "하나뿐인 main 실행 전부 30분 정지 + 원장 20분 → alert:stuck(예전 cancel, 이제 수동 취소 안내)", snap(20 * M, [stuck(7)]), "alert:stuck"],
  ["기본", "원장 10분(15분 미만) + 멈춘 실행 → alert(취소 안 함)", snap(10 * M, [stuck()], ON), "alert"],
  ["기본", "잡 정보 없음(조회 생략) → alert", snap(20 * M, [R(1, "in_progress")], ON), "alert"],
  ["기본", "시각 형식 깨짐 → alert", snap(20 * M, [{ ...stuck(), updated_at: "garbage" }], ON), "alert"],
  ["기본", "단계 시각 하나만 14분 전(나머지 30분) → alert(취소 안 함)",
    snap(20 * M, [R(1, "in_progress", { jobs: [J({ steps: [S("python odte.py", "completed", 30 * M, 14 * M)] })] })], ON), "alert"],

  // pr64-20261203 (1차)
  ["pr64 P2 브랜치 범위", "원장 20분 + test 브랜치의 멈춘 실행 하나 → alert(다른 브랜치 취소 안 함)",
    snap(20 * M, [stuck(3, { branch: "test" })], ON), "alert"],
  ["pr64 P2 브랜치 범위", "원장 8분 + test 브랜치 새 실행(1분 전) → wait(main 재발사 안 함)",
    snap(8 * M, [R(3, "pending", { c: 60, branch: "test" })]), "wait"],
  ["pr64 P2 브랜치 범위", "원장 20분 + test 브랜치 실행이 슬롯 점유 → alert(dispatch 안 함)",
    snap(20 * M, [R(3, "in_progress", { c: 60, branch: "test" })], ON), "alert"],
  ["pr64 P2 점유/대기", "멈춘 점유 + 새 pending 백업, 원장 20분 → alert(무한 대기도 취소도 아님)",
    snap(20 * M, [stuck(1), R(2, "pending", { c: 60 })], ON), "alert"],
  ["pr64 P2 점유/대기", "8분 전 생성·30초 전 시작한 실행, 원장 8분 → wait(재발사 안 함)",
    snap(8 * M, [R(1, "in_progress", { c: 8 * M, s: 30 })], ON), "wait"],
  ["pr64 P2 취소 202≠해제", "취소 요청 뒤에도 실행이 미완료(취소로 updated 1분 전), 원장 17분 → alert(재발사·재취소 안 함)",
    snap(17 * M, [stuck(1, { u: 60 })], ON), "alert"],
  ["pr64 P2 직렬화", "앞선 호출의 dispatch가 보임(pending 30초 전), 원장 9분 → wait(중복 발사 안 함)",
    snap(9 * M, [R(9, "pending", { c: 30 })]), "wait"],

  // pr64-recheck-20261203 (2차)
  ["recheck P1 단계 진척", "잡 5분 전 시작·새 단계 6초 전 진입, 원장 8분 → wait",
    snap(8 * M, [R(1, "in_progress", { c: 6 * M, jobs: [J({ c: 5 * M, steps: [S("python odte.py", "in_progress", 6)] })] })], ON), "wait"],
  ["recheck P1 단계 진척", "같은 실행, 원장 20분 → alert(진행 중 잡 취소 안 함)",
    snap(20 * M, [R(1, "in_progress", { c: 6 * M, jobs: [J({ c: 5 * M, steps: [S("python odte.py", "in_progress", 6)] })] })], ON), "alert"],
  ["recheck P1 pending이 queued 가림", "15분 된 queued + 50초 된 pending, 원장 10분 → wait",
    snap(10 * M, [R(1, "queued", { c: 15 * M, jobs: [] }), R(2, "pending", { c: 50 })], ON), "wait"],
  ["recheck P1 pending이 queued 가림", "같은 상황, 원장 20분 → alert(가려지지 않고 알림)",
    snap(20 * M, [R(1, "queued", { c: 25 * M, jobs: [] }), R(2, "pending", { c: 50 })], ON), "alert"],
  ["recheck P2 취소 후 후속", "취소 뒤 chain이 만든 후속 pending(20초 전), 원장 16분 → alert(dispatch 안 함)",
    snap(16 * M, [R(2, "pending", { c: 20, jobs: [] })], ON), "alert"],
  ["recheck P2 취소 후 후속", "취소 뒤 남은 실행 없음, 원장 16분 → dispatch(다음 분 호출에서)", snap(16 * M, [], ON), "dispatch"],
  ["recheck P2 재실행 시도", "40분 전 생성·15초 전 2번째 시도 queued, 원장 8분 → wait",
    snap(8 * M, [R(1, "queued", { c: 40 * M, s: 15, attempt: 2, jobs: [] })], ON), "wait"],
  ["recheck P2 재실행 시도", "같은 실행, 원장 20분 → alert(재실행은 취소 안 함)",
    snap(20 * M, [R(1, "queued", { c: 40 * M, s: 15, attempt: 2, jobs: [] })], ON), "alert"],
  ["recheck P2 조회 실패", "실행 상태 조회 503 → alert(실패를 '실행 중'으로 보고 취소하지 않음)",
    snap(20 * M, [stuck()], { ...ON, errors: ["jobs(#1) 503"] }), "alert"],

  // pr64-recheck2-20261203 (3차)
  ["recheck2 P1 취소 직전 커밋", "마지막 커밋 직후 다음 호출: 원장 1분, 실행 없음 → wait", snap(60, [], ON), "wait"],
  ["recheck2 P1 취소 직전 커밋", "그 뒤 원장이 다시 8분 묵고 실행 없음 → dispatch(감시 공백 안 남김)", snap(8 * M, [], ON), "dispatch"],
  ["recheck2 P1 1분 루프", "1분 확인 루프 단계 40분째 진행(원장 불변), 원장 20분 → alert(취소 안 함)",
    snap(20 * M, [R(1, "in_progress", { c: 45 * M, jobs: [J({ c: 45 * M, steps: [S("python odte.py", "completed", 44 * M, 41 * M), S("1분 확인 루프", "in_progress", 40 * M)] })] })], ON), "alert"],
  ["recheck2 P2 같은 ID 새 시도", "모든 시각 20분 전인 2번째 시도, 원장 20분 → alert",
    snap(20 * M, [stuck(1, { attempt: 2, c: 60 * M, s: 20 * M })], ON), "alert"],
  ["recheck2 P2 100건 밖", "목록 불완전(페이지 상한 초과) → alert(실행 없다고 보고 발사하지 않음)",
    snap(20 * M, [], { ...ON, listComplete: false }), "alert"],
  ["recheck2 P2 다른 브랜치 슬롯", "feature 브랜치가 슬롯 점유 + main pending 10분, 원장 20분 → alert",
    snap(20 * M, [stuck(5, { branch: "feature" }), R(6, "pending", { c: 10 * M, jobs: [] })], ON), "alert"],

  // 898557ff 독립 검증
  ["verify P2 잡·단계 누락", "잡 목록이 빈 배열 + 40분 정지 → alert(1분 루프 확인 불가)",
    snap(20 * M, [R(1, "in_progress", { c: 40 * M, jobs: [] })], ON), "alert"],
  ["verify P2 잡·단계 누락", "잡에 steps 필드 없음 + 40분 정지 → alert",
    snap(20 * M, [R(1, "in_progress", { c: 40 * M, jobs: [{ status: "in_progress", created_at: ago(40 * M), started_at: ago(40 * M) }] })], ON), "alert"],
  ["verify P2 잡·단계 누락", "in_progress 잡인데 steps 빈 배열 + 40분 정지 → alert",
    snap(20 * M, [R(1, "in_progress", { c: 40 * M, jobs: [J({ c: 40 * M, steps: [] })] })], ON), "alert"],
  ["verify P2 잡·단계 누락", "잡 둘 중 하나만 steps 누락 → alert",
    snap(20 * M, [R(1, "in_progress", { c: 40 * M, jobs: [J({ c: 40 * M, steps: [S("python odte.py", "in_progress", 40 * M)] }), { status: "in_progress", created_at: ago(40 * M) }] })], ON), "alert"],
  ["verify P2 잡·단계 누락", "러너 대기 queued 잡(단계 아직 없음) 40분 정지 → alert:stuck(예전 cancel)",
    snap(20 * M, [R(4, "queued", { c: 40 * M, jobs: [J({ c: 40 * M, status: "queued", steps: [] })] })], ON), "alert:stuck"],
  ["verify P3 생성 직후 미반영", "막 생성돼 아직 목록에 안 보이는 실행 → 실행 없음으로 보여 dispatch(알려진 잔여, README 참고)",
    snap(8 * M, []), "dispatch"],

  // pr64-recheck3-20261203 (4차)
  ["recheck3 P2 시도 번호 없음", "run_attempt 누락(null) + 30분 정지 → alert(첫 시도로 가정 안 함)",
    snap(20 * M, [stuck(1, { attempt: null })], ON), "alert"],
  ["recheck3 P2 진행 단계 시작 시각 없음", "오래된 잡 안 in_progress 단계 started_at=null → alert",
    snap(20 * M, [R(1, "in_progress", { jobs: [J({ steps: [S("python odte.py", "completed", 30 * M, 29 * M), S("Run python odte.py", "in_progress", null)] })] })], ON), "alert"],
  ["recheck3 P2 진행 단계 시작 시각 없음", "in_progress 잡 started_at=null → alert",
    snap(20 * M, [R(1, "in_progress", { jobs: [{ status: "in_progress", created_at: ago(30 * M), started_at: null, steps: [S("python odte.py", "completed", 30 * M, 29 * M)] }] })], ON), "alert"],
  ["recheck3 P2 임대/쿨다운 분리", "사람이 취소해 실행이 사라짐(발사 기록 없음) → dispatch",
    snap(16 * M, []), "dispatch"],
  ["recheck3 P2 임대/쿨다운 분리", "발사 60초 뒤 실행이 아직 목록에 없음 → wait(발사 쿨다운 5분)",
    snap(9 * M, [], { sinceDispatchS: 60 }), "wait"],
  ["recheck3 P2 임대/쿨다운 분리", "발사 6분 뒤에도 실행 없음 → dispatch(쿨다운 지남)",
    snap(14 * M, [], { sinceDispatchS: 6 * M }), "dispatch"],
  ["recheck3 P2 임대/쿨다운 분리", "쿨다운 기록을 못 읽음(undefined) → dispatch 대신 alert",
    snap(9 * M, [], { sinceDispatchS: undefined }), "alert"],

  // pr64-recheck4-20261203 (5차) — 자동 취소 제거로 P1(취소 직전 잡 시작)·P2(단계 이름 null)는 경로 자체가 없어짐
  ["recheck4 P1 취소 직전 잡 시작", "러너 대기 잡이 방금 시작(5초 전), 원장 20분 → alert(어떤 경우에도 cancel 없음)",
    snap(20 * M, [R(1, "in_progress", { c: 40 * M, jobs: [J({ c: 40 * M, s: 5, steps: [S("Set up job", "in_progress", 5)] })] })]), "alert"],
  ["recheck4 P2 단계 이름 null", "진행 중 단계 name=null + 모든 시각 30분 전, 원장 30분 → alert:stuck(cancel 없음)",
    snap(30 * M, [R(1, "in_progress", { jobs: [J({ steps: [S(null, "in_progress", 30 * M)] })] })]), "alert:stuck"],
  ["recheck4 P2 쿨다운 필드", "발사 쿨다운 값이 숫자·null이 아님(NaN) → alert(dispatch 안 함)",
    snap(9 * M, [], { sinceDispatchS: NaN }), "alert"],
  ["recheck4 범위 축소", "다른 브랜치 실행만 30분 정지 → alert:stuck (어느 브랜치든 자동 조치 없음)",
    snap(30 * M, [stuck(3, { branch: "feature" })]), "alert:stuck"],
];

let pass = 0, fail = 0;
const report = (ok, name, why = "") => {
  if (ok) pass++; else fail++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok ? "" : `  — ${why}`}`);
};
console.log("── decide() 시나리오 표 ──");
for (const [src, name, s, want] of TABLE) {
  clock = T0;
  const a = decide(s, T0);
  const got = a.act === "alert" && want.startsWith("alert:") ? `alert:${a.key.split("|")[0]}` : a.act;
  report(got === want, `[${src}] ${name}`, `기대 ${want}, 실제 ${got} (${a.reason})`);
}

// ── ② 핸들러 테스트 ──
let env = {};
let handler;
globalThis.Deno = { env: { get: (k) => env[k] }, serve: (h) => { handler = h; } };

let W;
const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { "content-type": "application/json" } });
// GitHub 쪽 실행 (API 모양)
const ghRun = (id, status, { c = 30 * M, s, u, attempt = 1, branch = "main", jobs = [], number = 4000 + id } = {}) => ({
  id, run_number: number, run_attempt: attempt, head_branch: branch, status, created_at: ago(c), run_started_at: ago(s ?? c), updated_at: ago(u ?? s ?? c), jobs,
});
const stuckJobs = () => [{ status: "in_progress", created_at: ago(30 * M), started_at: ago(30 * M), completed_at: null,
  steps: [{ name: "python odte.py", status: "in_progress", started_at: ago(30 * M), completed_at: null }] }];
function world(o = {}) {
  clock = T0;
  W = { logAt: o.logAge === null ? null : T0 - (o.logAge === undefined ? 10 * M : o.logAge) * 1000, runs: o.runs ?? [], calls: [], ntfy: [],
    lease: o.lease ?? true, leaseStatus: o.leaseStatus ?? 200, onLease: o.onLease, lat: o.lat ?? 0, holder: null,
    actions: o.actions ?? {}, alertState: null, agesBody: o.agesBody, rpcFail: o.rpcFail, rpcThrow: o.rpcThrow,
    dispatchStatus: o.dispatchStatus ?? 204, dispatchThrow: o.dispatchThrow ?? false,
    fail: o.fail, onList: o.onList, ntfyStatus: o.ntfyStatus ?? 200, noTotal: o.noTotal ?? false,
    totalOver: o.totalOver ?? 0, rpcLat: o.rpcLat, ntfyLat: o.ntfyLat, onFetch: o.onFetch };
}
// 가짜 Supabase RPC (임대·쿨다운·경보 저장소)
function fakeRpc(fn, a) {
  if (W.rpcThrow && W.rpcThrow.test(fn)) throw new TypeError(`${fn} timeout`);
  if (W.rpcFail && W.rpcFail.test(fn)) return json({ message: "rpc down" }, 503);
  switch (fn) {
    case "watchdog_try_lease": {
      if (W.onLease) W.onLease(W);
      if (W.leaseStatus !== 200) return json({}, W.leaseStatus);
      if (W.lease === false || (W.holder && W.holder.until > clock)) return json(false);
      W.holder = { owner: a.p_owner, until: clock + a.p_ttl_s * 1000 }; W.leased = true; return json(true);
    }
    case "watchdog_release_lease": if (W.holder?.owner === a.p_owner) W.holder = null; return new Response(null, { status: 204 });
    case "watchdog_mark_action": W.actions[a.p_name] = clock; return new Response(null, { status: 204 });
    case "watchdog_action_ages": {
      const age = (k) => (W.actions[k] == null ? null : (clock - W.actions[k]) / 1000);
      return json(W.agesBody ?? { dispatch: age("dispatch") });
    }
    case "watchdog_alert_claim": { // cron.sql과 같은 규칙: key가 다르거나, 전송 기록 없거나, 간격 지남 → 원자적으로 확보
      const st = W.alertState;
      if (st && st.key === a.p_key && st.sentAt != null && st.sentAt >= clock - a.p_every_s * 1000) return json(false);
      W.alertState = { key: a.p_key, sentAt: clock }; return json(true);
    }
    case "watchdog_alert_release":
      if (W.alertState?.key === a.p_key) W.alertState.sentAt = null; return new Response(null, { status: 204 });
    case "watchdog_alert_reset": if (W.alertState?.key != null) W.alertState = { key: null, sentAt: null }; return new Response(null, { status: 204 });
  }
  return json({ message: "no fn" }, 404);
}
globalThis.fetch = async (url, init = {}) => {
  url = String(url);
  const method = init.method ?? "GET";
  // 가상 지연: 요청 제한 시간(AbortSignal.timeout으로 받은 ms)보다 길면 그 시간만큼 지난 뒤 시간 초과
  const fnName = (url.match(/\/rest\/v1\/rpc\/(\w+)$/) || [])[1];
  const lat = ((fnName && (W.rpcLat?.[fnName] ?? W.rpcLat?.all)) ?? (url.startsWith("https://ntfy.sh/") ? W.ntfyLat : undefined) ?? W.lat) * 1000, lim = init.signal?.__ms ?? Infinity;
  if (lat > lim) { clock += lim; throw new DOMException("signal timed out", "TimeoutError"); }
  clock += lat;
  if (W.onFetch) W.onFetch(url, W);
  if (url.startsWith("https://ntfy.sh/")) { W.ntfy.push(String(init.body)); return new Response("ok", { status: W.ntfyStatus }); }
  let m;
  if ((m = url.match(/\/rest\/v1\/rpc\/(\w+)$/))) {
    W.calls.push({ method, path: m[1] === "watchdog_try_lease" ? "LEASE" : `RPC:${m[1]}` });
    return fakeRpc(m[1], JSON.parse(String(init.body ?? "{}")));
  }
  const path = url.replace("https://api.github.com/repos/macchiatopsk-create/0-dte-trading", "");
  W.calls.push({ method, path });
  if (W.fail && W.fail.test(path)) return json({ message: "boom" }, 500);
  if (path.startsWith("/commits")) return json(W.logAt == null ? [] : [{ commit: { committer: { date: new Date(W.logAt).toISOString() } } }]);
  if ((m = path.match(/^\/actions\/workflows\/odte\.yml\/runs\?status=(\w+)&per_page=100&page=(\d+)$/))) {
    const [st, page] = [m[1], Number(m[2])];
    if (W.onList) W.onList(st, W);
    const all = W.runs.filter((r) => r.status === st && !r.hidden); // hidden: 생성됐지만 아직 목록 API에 안 보임
    const total = all.length + (st === "queued" ? W.totalOver : 0); // totalOver: 응답의 total_count가 실제보다 큼
    return json({ ...(W.noTotal ? {} : { total_count: total }), workflow_runs: all.slice((page - 1) * 100, page * 100).map(({ jobs, hidden, ...r }) => r) });
  }
  if ((m = path.match(/^\/actions\/runs\/(\d+)\/jobs/))) return json({ jobs: W.runs.find((r) => r.id === Number(m[1]))?.jobs ?? [] });
  if ((m = path.match(/cancel$/))) return json({}, 202); // 호출되면 안 됨 — 테스트가 W.calls로 검사
  if ((m = path.match(/^\/actions\/runs\/(\d+)$/))) return json({ status: W.runs.find((r) => r.id === Number(m[1]))?.status ?? "completed" });
  if (path.endsWith("/dispatches")) {
    if (W.dispatchThrow) throw new TypeError("network down");
    return new Response(null, { status: W.dispatchStatus });
  }
  return json({ message: "not found" }, 404);
};

// 요청 제한 시간을 가상 시계로 흉내: 실제 타이머 대신 ms만 기록한 신호를 돌려줌
AbortSignal.timeout = (ms) => { const sg = new AbortController().signal; sg.__ms = ms; return sg; };
await import(pathToFileURL(join(tmp, "index.ts")).href);
if (typeof handler !== "function") { console.error("Deno.serve 핸들러를 못 잡음"); process.exit(1); }

const BASE_ENV = { WATCHDOG_CRON_SECRET: "s3cret", GH_WATCHDOG_TOKEN: "gh-fake", SUPABASE_URL: "https://sb.example",
  SUPABASE_SERVICE_ROLE_KEY: "sr-fake", NTFY_TOPIC: "topic-fake" };
async function call({ dry = false, secret = "s3cret", envOver = {}, at = T0 } = {}) {
  clock = at;
  env = { ...BASE_ENV, ...envOver };
  for (const k of Object.keys(env)) if (env[k] === undefined) delete env[k];
  const res = await handler(new Request(`https://x/functions/v1/odte-watchdog${dry ? "?dry=1" : ""}`,
    { headers: secret == null ? {} : { "x-watchdog-secret": secret } }));
  const body = await res.json();
  W.elapsed = clock - at;
  clock = T0;
  return { status: res.status, body };
}
const muts = () => W.calls.filter((c) => c.method === "POST" && c.path.startsWith("/")).map((c) => c.path);
const leased = () => W.calls.some((c) => c.path === "LEASE");
const eq = (a, b, msg) => { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(`${msg}: ${JSON.stringify(a)} != ${JSON.stringify(b)}`); };
const ok = (c, msg) => { if (!c) throw new Error(msg); };
const DISPATCH = "/actions/workflows/odte.yml/dispatches";

const H = [
  ["pr64 P1 인증", "WATCHDOG_CRON_SECRET 미설정 → 503, GitHub 호출 없음", async () => {
    world(); const r = await call({ envOver: { WATCHDOG_CRON_SECRET: undefined } });
    eq(r.status, 503, "status"); eq(W.calls.length, 0, "calls");
  }],
  ["pr64 P1 인증", "헤더 불일치·누락 → 401, GitHub 호출 없음 (dry 포함)", async () => {
    world(); eq((await call({ secret: "wrong" })).status, 401, "status");
    eq((await call({ secret: null, dry: true })).status, 401, "dry status"); eq(W.calls.length, 0, "calls");
  }],
  ["기본", "GH_WATCHDOG_TOKEN 미설정 → 503", async () => {
    world(); eq((await call({ envOver: { GH_WATCHDOG_TOKEN: undefined } })).status, 503, "status"); eq(W.calls.length, 0, "calls");
  }],
  ["기본", "장외(토요일) → GitHub 호출 없음", async () => {
    world(); const r = await call({ at: Date.parse("2026-12-05T15:00:00Z") });
    eq(r.body.act, "장외", "act"); eq(W.calls.length, 0, "calls");
  }],
  ["기본", "원장 신선 → wait, 실행 목록 조회 없음", async () => {
    world({ logAge: 120 }); const r = await call();
    eq(r.body.act, "wait", "act"); ok(!W.calls.some((c) => /runs/.test(c.path)), "runs 조회함");
  }],
  ["기본", "실행 없음 → 임대 후 dispatch 1회(ref main), 200, 알림", async () => {
    world(); const r = await call();
    eq(r.status, 200, "status"); eq(muts(), [DISPATCH], "muts"); ok(leased(), "lease 없음"); eq(W.ntfy.length, 1, "ntfy");
  }],
  ["pr64 P2 실패 상태", "dispatch 503 → 502", async () => {
    world({ dispatchStatus: 503 }); const r = await call(); eq(r.status, 502, "status"); eq(r.body.ok, false, "ok");
  }],
  ["pr64 P2 실패 상태", "dispatch 네트워크 예외 → 502", async () => {
    world({ dispatchThrow: true }); eq((await call()).status, 502, "status");
  }],
  ["pr64 P2 직렬화", "임대 못 얻음 → 변경 없음", async () => {
    world({ lease: false }); const r = await call(); eq(r.body.act, "leased_elsewhere", "act"); eq(muts().length, 0, "muts");
  }],
  ["기본", "임대 요청 500 → 502, 변경 없음", async () => {
    world({ leaseStatus: 500 }); eq((await call()).status, 502, "status"); eq(muts().length, 0, "muts");
  }],
  ["pr64 P2 직렬화", "임대 잡은 사이 다른 호출의 실행이 생김 → 재판단으로 dispatch 안 함", async () => {
    world({ onLease: (w) => w.runs.push(ghRun(9, "pending", { c: 5 })) });
    const r = await call(); eq(muts().length, 0, "muts"); eq(r.body.act, "wait", "act");
  }],
  ["recheck P2 조회 실패", "실행 목록 500 → alert(502)·알림, 임대·변경 없음", async () => {
    world({ fail: /\/runs\?status=queued/ }); const r = await call();
    eq(r.status, 502, "status"); eq(r.body.act, "alert", "act"); eq(muts().length, 0, "muts"); ok(!leased(), "lease함"); eq(W.ntfy.length, 1, "ntfy");
  }],
  ["recheck P2 조회 실패", "잡 조회 500 → alert(502), 변경 없음", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })], fail: /\/jobs/ });
    const r = await call(); eq(r.status, 502, "status"); eq(muts().length, 0, "muts");
  }],
  ["기본", "커밋 정보 없음 → alert(502), 변경 없음", async () => {
    world({ logAge: null }); const r = await call(); eq(r.status, 502, "status"); eq(muts().length, 0, "muts");
  }],
  ["recheck P2 상태 전이", "목록 조회 중 queued→in_progress 전이 → 뒤 조회에서 잡혀 dispatch 안 함", async () => {
    world({ runs: [ghRun(1, "queued", { c: 60 })],
      onList: (st, w) => { if (st === "queued") w.runs[0].status = "in_progress"; } });
    const r = await call(); eq(muts().length, 0, "muts"); eq(r.body.act, "wait", "act");
  }],
  ["recheck2 P2 100건 밖", "queued 101건(첫 쪽 100건 뒤에 오래된 재시도) → 2쪽까지 조회, dispatch 안 함", async () => {
    const runs = Array.from({ length: 100 }, (_, i) => ghRun(100 + i, "queued", { c: 20 * M, branch: "x" }));
    runs.push(ghRun(1, "queued", { c: 300 * M, s: 20 * M, attempt: 2 }));
    world({ runs }); const r = await call();
    ok(W.calls.some((c) => /status=queued&per_page=100&page=2/.test(c.path)), "2쪽 조회 안 함"); eq(muts().length, 0, "muts"); eq(r.body.act, "alert", "act");
  }],
  ["recheck2 P2 100건 밖", "미완료 600건(페이지 상한 초과) → 목록 불완전 alert, 변경 없음", async () => {
    world({ runs: Array.from({ length: 600 }, (_, i) => ghRun(i + 1, "pending", { c: 20 * M })) });
    const r = await call(); eq(r.body.act, "alert", "act"); eq(muts().length, 0, "muts");
  }],
  ["recheck P2 임대 만료 / recheck2 P2 cron 제한", "GitHub 요청마다 7초 → 조회 기한(60초) 넘으면 변경 없이 502", async () => {
    world({ lat: 7 }); const r = await call(); eq(r.status, 502, "status"); eq(muts().length, 0, "muts"); ok(/시간 초과/.test(r.body.reason), r.body.reason);
  }],
  ["recheck P3 dry", "dry=1 → 실제와 같은 판단(dispatch) 반환, 임대·변경·알림 없음", async () => {
    world(); const r = await call({ dry: true });
    eq(r.body.decision.act, "dispatch", "plan"); eq(muts().length, 0, "muts"); ok(!leased(), "lease함"); eq(W.ntfy.length, 0, "ntfy");
  }],
  ["recheck4 범위 축소 / pr64 P2 취소 확인", "명백히 멈춘 실행 + 예전 WATCHDOG_ALLOW_CANCEL=1 → 무시, cancel POST 없음, 수동 취소 안내 경보", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })] });
    const r = await call({ envOver: { WATCHDOG_ALLOW_CANCEL: "1" } });
    eq(r.status, 200, "status"); eq(muts().length, 0, "muts"); eq(W.ntfy.length, 1, "ntfy"); ok(/수동 취소/.test(W.ntfy[0]), W.ntfy[0]);
  }],
  ["기본", "멈춘 실행 → alert만, 변경 없음", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })] });
    const r = await call(); eq(r.body.act, "alert", "act"); eq(r.status, 200, "status"); eq(muts().length, 0, "muts"); eq(W.ntfy.length, 1, "ntfy");
  }],
  ["verify P2 조용한 성공", "NTFY_TOPIC 미설정 + alert → 502(알림 채널 없음), 변경 없음", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })] });
    const r = await call({ envOver: { NTFY_TOPIC: undefined } });
    eq(r.body.act, "alert", "act"); eq(r.status, 502, "status"); eq(r.body.notified, false, "notified"); eq(muts().length, 0, "muts");
  }],
  ["verify P2 조용한 성공", "ntfy 전송 500 + alert → 502", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })], ntfyStatus: 500 });
    const r = await call(); eq(r.body.act, "alert", "act"); eq(r.status, 502, "status");
  }],
  ["verify P3 total_count 없음", "목록 응답에 total_count 없음 → 목록 불완전 alert, dispatch 안 함", async () => {
    world({ noTotal: true }); const r = await call(); eq(r.body.act, "alert", "act"); eq(muts().length, 0, "muts");
  }],
  ["verify P3 생성 직후 미반영", "생성됐지만 목록에 아직 안 보이는 실행 → dispatch 1회 나감(알려진 잔여: 같은 concurrency 그룹의 pending은 하나로 합쳐짐)", async () => {
    world({ runs: [{ ...ghRun(1, "pending", { c: 1 }), hidden: true }] }); const r = await call();
    eq(muts(), [DISPATCH], "muts"); eq(r.status, 200, "status");
  }],
  ["verify P3 취소 직전 재실행", "멈춘 실행이 재실행(시도 2)이어도 자동 취소 없음 → alert만", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { attempt: 2, jobs: stuckJobs() })] });
    const r = await call({ envOver: { WATCHDOG_ALLOW_CANCEL: "1" } }); eq(r.body.act, "alert", "act"); eq(muts().length, 0, "muts");
  }],

  // pr64-recheck3-20261203 (4차)
  ["recheck3 P1 임대 RPC 장애", "실행 없음 + 임대 RPC 503 → 알림 1건 + 502, dispatch 없음", async () => {
    world({ rpcFail: /try_lease/ }); const r = await call();
    eq(r.status, 502, "status"); eq(W.ntfy.length, 1, "ntfy"); eq(muts().length, 0, "muts"); ok(/임대 RPC/.test(r.body.reason), r.body.reason);
  }],
  ["recheck3 P1 임대 RPC 장애", "임대 RPC 타임아웃(예외) → 알림 + 502", async () => {
    world({ rpcThrow: /try_lease/ }); const r = await call(); eq(r.status, 502, "status"); eq(W.ntfy.length, 1, "ntfy"); eq(muts().length, 0, "muts");
  }],
  ["recheck3 P1 임대 RPC 장애", "정상 경합(false)은 알림 없이 leased_elsewhere", async () => {
    world({ lease: false }); const r = await call(); eq(r.body.act, "leased_elsewhere", "act"); eq(W.ntfy.length, 0, "ntfy");
  }],
  ["recheck3 P2 시도 번호 없음", "GitHub 응답에 run_attempt 없음 → alert(시도 ?로 표시), 변경 없음", async () => {
    const r0 = ghRun(1, "in_progress", { jobs: stuckJobs() }); delete r0.run_attempt;
    world({ logAge: 20 * M, runs: [r0] }); const r = await call();
    eq(r.body.act, "alert", "act"); eq(muts().length, 0, "muts");
  }],
  ["recheck3 P2 total_count 불일치", "queued 응답이 total_count:1, workflow_runs:[] → 목록 불완전 alert, dispatch 없음", async () => {
    world({ totalOver: 1 }); const r = await call(); eq(r.body.act, "alert", "act"); eq(muts().length, 0, "muts");
  }],
  ["recheck3 P2 409 / recheck4 범위 축소", "어떤 상황에서도 /cancel·/force-cancel 호출이 나가지 않음", async () => {
    const worlds = [{ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })] },
      { logAge: 60 * M, runs: [ghRun(1, "queued", { c: 60 * M, jobs: [] })] },
      { logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() }), ghRun(2, "pending", { c: 30 * M })] }];
    for (const o of worlds) { world(o); await call({ envOver: { WATCHDOG_ALLOW_CANCEL: "1" } }); ok(!W.calls.some((c) => /cancel/.test(c.path)), "cancel 호출"); }
  }],
  ["recheck3 P2 임대/쿨다운 분리", "멈춘 실행 경보 → 사람이 취소해 실행 사라짐 → 1분 뒤 호출이 dispatch(leased_elsewhere 아님), 임대 해제", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })] });
    const c1 = await call(); eq(c1.body.act, "alert", "1회차");
    W.runs = [];
    const c2 = await call({ at: T0 + 60_000 });
    eq(c2.body.act, "dispatch", "2회차"); eq(muts(), [DISPATCH], "muts"); eq(W.holder, null, "임대 해제");
  }],
  ["recheck3 P2 임대/쿨다운 분리", "dispatch 뒤 실행이 목록에 늦게 보임 → 1분 뒤 호출은 다시 발사하지 않음", async () => {
    world(); await call(); W.calls = [];
    const r = await call({ at: T0 + 60_000 }); eq(r.body.act, "wait", "act"); eq(muts().length, 0, "muts");
  }],
  ["recheck3 P2 원장 재확인", "임대 뒤 마지막 목록 조회 중 원장 갱신 → dispatch 안 함", async () => {
    world({ onList: (st, w) => { if (w.leased && st === "in_progress") w.logAt = clock; } });
    const r = await call(); eq(muts().length, 0, "muts"); eq(r.body.act, "wait", "act");
  }],
  ["recheck3 P2 경보 중복 억제", "같은 정지 상태가 매분 계속 → 처음 1건, 30분 뒤 1건 더", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })] });
    for (let i = 0; i < 5; i++) eq((await call({ at: T0 + i * 60_000 })).status, 200, `status ${i}`);
    eq(W.ntfy.length, 1, "5분간");
    await call({ at: T0 + 31 * 60_000 }); eq(W.ntfy.length, 2, "31분 뒤");
  }],
  ["recheck3 P2 경보 중복 억제", "원인·실행이 바뀌면 바로 새로 알림", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })] });
    await call(); W.runs.push(ghRun(2, "pending", { c: 20 * M })); await call({ at: T0 + 60_000 });
    eq(W.ntfy.length, 2, "ntfy");
  }],
  ["recheck3 P2 경보 중복 억제", "중복 억제 저장소 장애여도 경보는 보냄", async () => {
    world({ logAge: 20 * M, runs: [ghRun(1, "in_progress", { jobs: stuckJobs() })], rpcFail: /alert_/ });
    await call(); await call({ at: T0 + 60_000 }); eq(W.ntfy.length, 2, "ntfy");
  }],
  ["recheck3 P2 배포 순서", "README·cron.sql: 기존 cron 중지 → 시크릿 → SQL → 배포 → 401·dry 확인 → 스케줄 순서", async () => {
    const { readFileSync } = await import("node:fs");
    const md = readFileSync(join(here, "README.md"), "utf8"), sql = readFileSync(join(here, "cron.sql"), "utf8");
    const i = md.indexOf("## 배포"), sec = md.slice(i);
    const order = ["[1]", "Vault", "[2]", "functions deploy", "401", "dry=1", "[3]"].map((k) => sec.indexOf(k));
    ok(i >= 0 && order.every((x, k) => x >= 0 && (k === 0 || x > order[k - 1])), `README 순서 ${order}`);
    const so = ["[1]", "unschedule", "[2]", "watchdog_try_lease", "[3]", "cron.schedule"].map((k) => sql.indexOf(k));
    ok(so.every((x, k) => x >= 0 && (k === 0 || x > so[k - 1])), `cron.sql 순서 ${so}`);
  }],

  // pr64-recheck4-20261203 (5차)
  ["recheck4 P2 쿨다운 필드", "watchdog_action_ages가 {} 반환 → alert(502), dispatch 없음", async () => {
    world({ agesBody: {} }); const r = await call(); eq(r.body.act, "alert", "act"); eq(r.status, 502, "status"); eq(muts().length, 0, "muts");
  }],
  ["recheck4 P2 쿨다운 필드", "dispatch 필드가 문자열(\"5\") → alert, dispatch 없음", async () => {
    world({ agesBody: { dispatch: "5" } }); const r = await call(); eq(r.body.act, "alert", "act"); eq(muts().length, 0, "muts");
  }],
  ["recheck4 P2 장중 재확인", "16:02:50 ET 시작 + 요청마다 3초 → 처리 중 16:03 넘김 → 쿨다운 기록·dispatch 없음", async () => {
    world({ lat: 3 }); const r = await call({ at: Date.parse("2026-12-02T21:02:50Z") });
    eq(muts().length, 0, "muts"); eq(r.body.act, "장외", "act"); ok(!W.calls.some((c) => c.path === "RPC:watchdog_mark_action"), "쿨다운 기록함");
  }],
  ["recheck4 P2 장중 재확인", "조기 마감일 13:02:50 ET 시작 + 요청마다 3초 → dispatch 없음", async () => {
    world({ lat: 3 }); const r = await call({ at: Date.parse("2026-12-24T18:02:50Z") }); eq(muts().length, 0, "muts"); eq(r.body.act, "장외", "act");
  }],
  ["recheck4 P2 전송권 원자 확보", "같은 조회 장애로 두 호출이 겹침 → ntfy 1건", async () => {
    world({ fail: /\/commits/ }); await Promise.all([call(), call()]); eq(W.ntfy.length, 1, "ntfy");
  }],
  ["recheck4 P2 전송권 원자 확보", "전송 실패면 전송권 해제 → 다음 호출이 다시 보냄", async () => {
    world({ fail: /\/commits/, ntfyStatus: 500 }); const r1 = await call(); eq(r1.status, 502, "1회차");
    W.ntfyStatus = 200; const r2 = await call({ at: T0 + 60_000 }); eq(r2.body.notified, true, "2회차 전송"); eq(W.ntfy.length, 2, "시도 수");
  }],
  ["recheck4 P2 복구 뒤 재발", "커밋 조회 503 → 정상(wait) 복구 → 30분 안에 다시 503 → 다시 알림", async () => {
    world({ fail: /\/commits/ }); await call();
    W.fail = null; W.logAt = T0; eq((await call({ at: T0 + 60_000 })).body.act, "wait", "복구");
    W.fail = /\/commits/; await call({ at: T0 + 120_000 }); eq(W.ntfy.length, 2, "ntfy");
  }],
  ["recheck4 P2 발사 알림 실패", "dispatch 204 + ntfy 429 → 502·dispatched:true·retry:notify, 다음 분 재발사 없음", async () => {
    world({ ntfyStatus: 429 }); const r = await call();
    eq(r.status, 502, "status"); eq(r.body.dispatched, true, "dispatched"); eq(r.body.retry, "notify", "retry"); eq(muts(), [DISPATCH], "muts");
    W.calls = []; const r2 = await call({ at: T0 + 60_000 }); eq(muts().length, 0, "재발사"); eq(r2.body.act, "wait", "act");
  }],
  ["recheck4 P2 크론 응답 감시", "cron.sql: 요청 id 기록 + net._http_response 대조 뷰(비정상·타임아웃·응답 누락), README에 점검 쿼리", async () => {
    const { readFileSync } = await import("node:fs");
    const sql = readFileSync(join(here, "cron.sql"), "utf8"), md = readFileSync(join(here, "README.md"), "utf8");
    for (const k of ["watchdog_cron_request(request_id)", "select net.http_post", "net._http_response", "'no_response'", "'timeout'", "not between 200 and 299"]) ok(sql.includes(k), `cron.sql에 ${k} 없음`);
    ok(md.includes("watchdog_cron_health"), "README 점검 안내 없음");
  }],
  ["recheck4 P2 핸들러 401 확인", "README 배포 점검: Authorization은 유지하고 x-watchdog-secret만 빼서 함수의 401(unauthorized) 확인", async () => {
    const { readFileSync } = await import("node:fs");
    const md = readFileSync(join(here, "README.md"), "utf8"); const sec = md.slice(md.indexOf("## 배포"), md.indexOf("## 점검"));
    ok(/Authorization: Bearer <ANON_KEY>/.test(sec) && /x-watchdog-secret.{0,20}(빼|없이)/.test(sec) && /"unauthorized"/.test(sec), "README 401 점검 문구");
  }],

  // pr64-recheck5-20261203 (6차)
  ["recheck5 P2 POST 직전 장 마감", "16:02:55 ET 시작, 쿨다운 기록 RPC가 7.5초 → 기록 뒤 16:03 넘김 → dispatch POST 없음", async () => {
    world({ rpcLat: { watchdog_mark_action: 7.5 } }); const r = await call({ at: Date.parse("2026-12-02T21:02:55Z") });
    eq(muts().length, 0, "muts"); eq(r.body.act, "장외", "act"); ok(W.calls.some((c) => c.path === "RPC:watchdog_mark_action"), "쿨다운 기록 단계까지 못 감");
  }],
  ["recheck5 P2 POST 직전 장 마감", "조기 마감일 13:02:55 ET + 쿨다운 기록 7.5초 → dispatch 없음", async () => {
    world({ rpcLat: { watchdog_mark_action: 7.5 } }); await call({ at: Date.parse("2026-12-24T18:02:55Z") }); eq(muts().length, 0, "muts");
  }],
  ["recheck5 P2 응답 예산", "요청 지연 1~12초(8초 넘으면 시간 초과) 어느 경우든 응답까지 115초 이하", async () => {
    for (const lat of [1, 2, 3, 4, 5, 6, 7, 7.5, 7.9, 9, 12]) {
      world({ lat }); await call(); ok(W.elapsed <= 115_000, `lat ${lat}s → ${W.elapsed / 1000}초`);
    }
  }],
  ["recheck5 P2 응답 예산", "GitHub·RPC·ntfy 지연 조합(각 0.5~12초) 전부 응답까지 115초 이하", async () => {
    const L = [0.5, 3, 4, 5.5, 7.9, 12];
    for (const g of L) for (const rp of L) for (const n of L) {
      world({ lat: g, rpcLat: { all: rp }, ntfyLat: n }); await call(); ok(W.elapsed <= 115_000, `gh ${g} rpc ${rp} ntfy ${n} → ${W.elapsed / 1000}초`);
    }
  }],
  ["recheck5 P2 응답 예산", "요청마다 4초여도 dispatch·알림·임대 해제까지 마치고 115초 이하", async () => {
    world({ lat: 4 }); const r = await call();
    eq(r.body.dispatched, true, "dispatched"); eq(r.body.notified, true, "notified"); eq(W.holder, null, "임대 해제"); ok(W.elapsed <= 115_000, `${W.elapsed}`);
  }],
  ["recheck5 P2 요청 누락 감시", "cron.sql 점검 뷰: 예정 시간대에 최근 5분 요청이 없으면 'no_request' 행", async () => {
    const { readFileSync } = await import("node:fs"); const sql = readFileSync(join(here, "cron.sql"), "utf8");
    for (const k of ["'no_request'", "max(at) from public.watchdog_cron_request", "interval '5 minutes'", "between 13 and 21"]) ok(sql.includes(k), `cron.sql에 ${k} 없음`);
  }],
  ["recheck5 P2 쿨다운 대기는 복구 아님", "dispatch가 계속 403 → 쿨다운 wait가 경보 상태를 안 지움 → 11분간 알림 1건", async () => {
    world({ dispatchStatus: 403 });
    for (let m = 0; m <= 11; m++) await call({ at: T0 + m * 60_000 });
    ok(W.calls.filter((c) => c.path === DISPATCH).length >= 2, "재발사 간격 유지 확인용"); eq(W.ntfy.length, 1, "ntfy");
  }],
  ["recheck5 P2 마지막 재확인 복구", "커밋 조회 500 경보 → 다음 호출 마지막 재확인에서 새 커밋(wait) → 다시 500이면 새로 알림", async () => {
    world({ fail: /\/commits/ }); await call(); eq(W.ntfy.length, 1, "1회차");
    W.fail = null; let n = 0;
    W.onFetch = (url, w) => { if (url.includes("/commits") && ++n === 3) w.logAt = clock; }; // 세 번째 커밋 조회 = 마지막 재확인
    const r2 = await call({ at: T0 + 60_000 }); ok(/원장 갱신 확인/.test(r2.body.reason), r2.body.reason); W.onFetch = null;
    W.fail = /\/commits/; await call({ at: T0 + 120_000 }); eq(W.ntfy.length, 2, "재발 알림");
  }],
  ["recheck5 P3 실행 링크", "멈춘 실행 경보에 화면 번호(#run_number)와 /actions/runs/<id> 링크", async () => {
    world({ logAge: 20 * M, runs: [ghRun(47201685397, "in_progress", { number: 4535, jobs: stuckJobs() })] }); await call();
    ok(W.ntfy[0].includes("#4535") && W.ntfy[0].includes("https://github.com/macchiatopsk-create/0-DTE-trading/actions/runs/47201685397"), W.ntfy[0]);
  }],
  ["recheck5 P3 pg_cron 전 [1]", "cron.sql [1]은 cron.job이 없을 때 건너뜀(to_regclass + 동적 SQL), 맨 위 직접 참조 없음", async () => {
    const { readFileSync } = await import("node:fs"); const sql = readFileSync(join(here, "cron.sql"), "utf8");
    const sec = sql.slice(sql.indexOf("[1]"), sql.indexOf("[2]"));
    ok(sec.includes("to_regclass('cron.job')") && sec.includes("execute"), "가드 없음");
    ok(!/^select cron\./m.test(sec), "[1]에 직접 cron 호출");
  }],
];
console.log("── 핸들러 테스트 ──");
for (const [src, name, fn] of H) {
  try { await fn(); report(true, `[${src}] ${name}`); }
  catch (e) { report(false, `[${src}] ${name}`, e?.message ?? e); }
}
Date.now = realNow;
console.log(`\n결과: ${pass}/${pass + fail} 통과 (decide 표 ${TABLE.length}행, 핸들러 ${H.length}건)`);
process.exit(fail ? 1 : 0);
