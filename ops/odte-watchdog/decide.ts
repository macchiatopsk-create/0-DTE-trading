// odte-watchdog 판단부 — 입출력 없는 순수 함수 하나.
// "지금 상태(snapshot) → 할 일 하나"만 정한다. GitHub·DB·시계 접근은 index.ts가 하고, 여기는 받은 값만 본다.
// 원칙: 되돌릴 수 없는 동작(dispatch·cancel)은 애매함이 전혀 없을 때만. 조금이라도 애매하면 alert.
//   - dispatch: 원장 7분 넘게 묵음 + 모든 브랜치에 odte.yml 미완료 실행이 하나도 없음 (concurrency 그룹 'odte'는 브랜치 공용)
//     + 직전 dispatch 뒤 5분(쿨다운)이 지남
//   - cancel: 기본 꺼짐(allowCancel). 켜도 '하나뿐인 main 첫 시도(확인된) 실행 + 실행·잡·단계 시각 전부 15분 넘음 +
//     원장 15분 넘게 묵음 + 직전 cancel 뒤 10분 지남'일 때만
//   - 한 번 호출에 한 동작. 취소 뒤 확인·재발사는 다음 분 호출이 상태를 새로 읽고 다시 판단한다.
// alert에는 key(원인 코드 + 관련 실행)를 붙인다 — index.ts가 같은 key의 반복 알림을 30분에 한 번으로 줄인다.

export type Step = { name?: string | null; status?: string | null; started_at?: string | null; completed_at?: string | null };
export type Job = {
  status?: string | null; created_at?: string | null; started_at?: string | null; completed_at?: string | null; steps?: Step[];
};
export type Run = {
  id: number;
  attempt: number | null;   // run_attempt. 응답에 없으면 null(모름) — 첫 시도로 가정하지 않음
  branch: string; status: string;
  created_at: string; run_started_at?: string | null; updated_at?: string | null;
  jobs?: Job[]; // 잡 조회를 안 했거나 못 했으면 undefined
};
export type Snapshot = {
  logAgeS: number | null;   // odte_log.json 마지막 커밋 나이(초). 모르면 null
  runs: Run[];              // odte.yml 미완료 실행, 모든 브랜치
  listComplete: boolean;    // 실행 목록을 빠짐없이 받았는가 (페이지 상한 초과·건수 불일치·조회 실패면 false)
  errors?: string[];        // 조회 실패 내역 — 하나라도 있으면 alert
  allowCancel?: boolean;    // WATCHDOG_ALLOW_CANCEL=1
  sinceDispatchS?: number | null; // 마지막 dispatch 뒤 경과 초 (기록 없으면 null, 안 읽었으면 undefined)
  sinceCancelS?: number | null;   // 마지막 cancel 뒤 경과 초
};
export type Action =
  | { act: "wait"; reason: string }
  | { act: "alert"; reason: string; key: string }
  | { act: "dispatch"; reason: string }
  | { act: "cancel"; runId: number; attempt: number; reason: string };

export const STALE_S = 7 * 60;    // 원장이 이보다 묵으면 연쇄 끊김 의심
export const CANCEL_S = 15 * 60;  // 취소는 원장·모든 시각이 이보다 묵었을 때만
export const FRESH_S = 4 * 60;    // 이 안에 실행·잡·단계 시각이 있으면 '진행 중'으로 보고 (원장 15분까지) 기다림
export const DISPATCH_COOLDOWN_S = 5 * 60; // 발사한 실행이 목록에 늦게 보여도 다시 발사하지 않는 시간
export const CANCEL_COOLDOWN_S = 10 * 60;  // 같은 취소를 반복하지 않는 시간 (취소 뒤에도 남아 있으면 alert)
export const BRANCH = "main";
const LOOP_STEP = /1분 확인 루프/; // 원장을 안 바꾸고도 정상으로 오래 도는 단계 — 생존 신호가 없어 절대 취소 판단에 쓰지 않음

// 실행 하나의 모든 시각(실행·잡·단계). 형식이 깨진 값이 있으면 null (애매 → alert)
function stamps(r: Run): number[] | null {
  const xs: (string | null | undefined)[] = [r.created_at, r.run_started_at, r.updated_at];
  for (const j of r.jobs ?? []) {
    xs.push(j.created_at, j.started_at, j.completed_at);
    for (const s of j.steps ?? []) xs.push(s.started_at, s.completed_at);
  }
  if (!r.created_at) return null;
  const out: number[] = [];
  for (const x of xs) {
    if (x == null || x === "") continue;
    const t = Date.parse(x);
    if (!Number.isFinite(t)) return null;
    out.push(t);
  }
  return out;
}

const label = (r: Run) => `#${r.id}(${r.branch},${r.status},시도${r.attempt ?? "?"})`;
const ids = (rs: Run[]) => rs.map((r) => `${r.id}.${r.attempt ?? "?"}`).sort().join(",");
const alert = (code: string, reason: string, rs: Run[] = []): Action => ({ act: "alert", reason, key: `${code}|${ids(rs)}` });

export function decide(s: Snapshot, now: number): Action {
  if (s.errors && s.errors.length) return alert(`lookup:${s.errors.join(";")}`, `조회 실패: ${s.errors.join("; ")}`);
  const age = s.logAgeS;
  if (age == null || !Number.isFinite(age)) return alert("no-log", "원장 커밋 시각을 모름");
  if (age <= STALE_S) return { act: "wait", reason: `원장 ${Math.round(age)}초 전 갱신 — 정상` };
  const mins = `원장 ${Math.round(age / 60)}분 묵음`;
  if (!s.listComplete) return alert("incomplete", `${mins}, 실행 목록 불완전`);

  const runs = s.runs;
  if (runs.length === 0) {
    if (s.sinceDispatchS === undefined) return alert("no-cooldown", `${mins}, 실행 없음 — 발사 쿨다운 기록을 읽지 않음`);
    if (s.sinceDispatchS != null && s.sinceDispatchS < DISPATCH_COOLDOWN_S) {
      return { act: "wait", reason: `${mins}, 실행 없음 — ${Math.round(s.sinceDispatchS)}초 전 발사, 목록 반영 대기` };
    }
    return { act: "dispatch", reason: `${mins}, 미완료 odte.yml 실행 없음(모든 브랜치)` };
  }

  const all: number[] = [];
  for (const r of runs) {
    const xs = stamps(r);
    if (!xs) return alert("bad-time", `${mins}, 실행 ${label(r)} 시각 형식 이상`, [r]);
    all.push(...xs);
  }
  const newestAgo = now - Math.max(...all);
  const who = runs.map(label).join(", ");

  // 최근 진척이 있으면 원장 15분까지는 조용히 기다림 (막 발사된 실행·준비 중인 실행)
  if (age <= CANCEL_S && newestAgo < FRESH_S * 1000) return { act: "wait", reason: `${mins}, 최근 진척 있음: ${who}` };
  if (!s.allowCancel) return alert("stale-runs", `${mins}, 미완료 실행 ${who} (취소 꺼짐)`, runs);

  // ── 취소: 아래를 모두 만족할 때만 ──
  if (runs.length !== 1) return alert("multi", `${mins}, 미완료 실행 여럿: ${who}`, runs);
  const r = runs[0];
  if (r.branch !== BRANCH) return alert("other-branch", `${mins}, 다른 브랜치 실행이 슬롯 점유: ${who}`, runs);
  if (r.attempt !== 1) return alert("attempt", `${mins}, 첫 시도가 아니거나 시도 번호 모름: ${who}`, runs);
  // 잡·단계 정보가 온전해야 1분 루프 여부를 판단할 수 있다. 비었거나 빠졌으면 alert
  //   (큐에서 러너를 기다리는 queued 잡만 단계가 비어 있어도 됨 — 아직 아무 단계도 돌지 않음)
  if (!r.jobs || r.jobs.length === 0) return alert("no-jobs", `${mins}, 잡 정보 없음: ${who}`, runs);
  if (r.jobs.some((j) => !Array.isArray(j.steps) || (j.steps.length === 0 && j.status !== "queued"))) {
    return alert("no-steps", `${mins}, 단계 정보 없음: ${who}`, runs);
  }
  const steps = r.jobs.flatMap((j) => j.steps as Step[]);
  // 진행 중인 잡·단계의 시작 시각을 모르면 '방금 시작했는지' 판단 불가
  if (r.jobs.some((j) => j.status === "in_progress" && !j.started_at) || steps.some((st) => st.status === "in_progress" && !st.started_at)) {
    return alert("no-start", `${mins}, 진행 중 잡·단계의 시작 시각 없음: ${who}`, runs);
  }
  if (steps.some((st) => st.status === "in_progress" && LOOP_STEP.test(st.name ?? ""))) {
    return alert("loop", `${mins}, 1분 확인 루프 진행 중(생존 판단 불가): ${who}`, runs);
  }
  if (age <= CANCEL_S) return alert("young-log", `${mins}(15분 미만), 진척 없는 실행: ${who}`, runs);
  if (newestAgo < CANCEL_S * 1000) return alert("recent", `${mins}, 15분 안에 활동 흔적: ${who}`, runs);
  if (s.sinceCancelS === undefined) return alert("no-cooldown", `${mins}, 취소 쿨다운 기록을 읽지 않음: ${who}`, runs);
  if (s.sinceCancelS != null && s.sinceCancelS < CANCEL_COOLDOWN_S) {
    return alert("cancel-cooldown", `${mins}, ${Math.round(s.sinceCancelS / 60)}분 전 취소 요청 뒤에도 남음: ${who}`, runs);
  }
  return { act: "cancel", runId: r.id, attempt: 1, reason: `${mins}, 실행 ${label(r)} 모든 시각 15분 넘게 정지` };
}
