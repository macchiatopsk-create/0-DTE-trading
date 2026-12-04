// odte-watchdog 판단부 — 입출력 없는 순수 함수 하나.
// "지금 상태(snapshot) → 할 일 하나"만 정한다. GitHub·DB·시계 접근은 index.ts가 하고, 여기는 받은 값만 본다.
// 범위(다섯 차례 리뷰 뒤 축소): 감지 + 알림. 자동 취소는 없다 — 멈춘 실행 취소는 경보를 받은 사람이 한다.
//   - dispatch: 원장 7분 넘게 묵음 + 모든 브랜치에 odte.yml 미완료 실행이 하나도 없음 (concurrency 그룹 'odte'는 브랜치 공용)
//     + 직전 dispatch 뒤 5분(쿨다운)이 지남
//   - 그 밖에 원장이 묵었으면: 최근 진척이 있고 원장 15분 이하면 wait, 아니면 alert
// alert에는 key(원인 코드 + 관련 실행)를 붙인다 — index.ts가 같은 상태가 이어지는 동안 30분에 한 번만 알린다.

export type Step = { name?: string | null; status?: string | null; started_at?: string | null; completed_at?: string | null };
export type Job = {
  status?: string | null; created_at?: string | null; started_at?: string | null; completed_at?: string | null; steps?: Step[];
};
export type Run = {
  id: number;
  number?: number | null;   // run_number — Actions 화면의 #번호 (id와 다름)
  attempt: number | null;   // run_attempt (모르면 null) — 경보 key·표시용
  branch: string; status: string;
  created_at: string; run_started_at?: string | null; updated_at?: string | null;
  jobs?: Job[]; // 잡 조회를 안 했거나 못 했으면 undefined
};
export type Snapshot = {
  logAgeS: number | null;   // odte_log.json 마지막 커밋 나이(초). 모르면 null
  runs: Run[];              // odte.yml 미완료 실행, 모든 브랜치
  listComplete: boolean;    // 실행 목록을 빠짐없이 받았는가 (페이지 상한 초과·건수 불일치·조회 실패면 false)
  errors?: string[];        // 조회 실패 내역 — 하나라도 있으면 alert
  sinceDispatchS?: number | null; // 마지막 dispatch 뒤 경과 초 (기록 없으면 null, 못 읽었으면 undefined → alert)
};
export type Action =
  | { act: "wait"; reason: string; keepAlert?: boolean } // keepAlert: 쿨다운 대기 — 복구가 아니므로 경보 상태를 지우지 않음
  | { act: "alert"; reason: string; key: string }
  | { act: "dispatch"; reason: string };

export const STALE_S = 7 * 60;    // 원장이 이보다 묵으면 연쇄 끊김 의심
export const QUIET_S = 15 * 60;   // 원장이 이보다 덜 묵었고 최근 진척이 있으면 조용히 기다림
export const FRESH_S = 4 * 60;    // 이 안에 실행·잡·단계 시각이 있으면 '진행 중'
export const STUCK_S = 15 * 60;   // 모든 시각이 이보다 묵은 실행은 '멈춤 의심'으로 경보에 표시 (취소는 사람이)
export const DISPATCH_COOLDOWN_S = 5 * 60; // 발사한 실행이 목록에 늦게 보여도 다시 발사하지 않는 시간
export const BRANCH = "main";
export const RUN_URL = "https://github.com/macchiatopsk-create/0-DTE-trading/actions/runs/";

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

const label = (r: Run) => `#${r.number ?? "?"}(${r.branch},${r.status},시도${r.attempt ?? "?"}) ${RUN_URL}${r.id}`;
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
    const since = s.sinceDispatchS;
    if (since === undefined || (since !== null && !Number.isFinite(since))) {
      return alert("no-cooldown", `${mins}, 실행 없음 — 발사 쿨다운 기록을 확인 못 함`);
    }
    if (since !== null && since < DISPATCH_COOLDOWN_S) {
      return { act: "wait", reason: `${mins}, 실행 없음 — ${Math.round(since)}초 전 발사, 목록 반영 대기`, keepAlert: true };
    }
    return { act: "dispatch", reason: `${mins}, 미완료 odte.yml 실행 없음(모든 브랜치)` };
  }

  // 실행이 있으면 절대 바꾸지 않는다: 진척이 보이면 (원장 15분까지) 기다리고, 아니면 사람에게 알린다
  let newest = -Infinity;
  const stuck: Run[] = [];
  for (const r of runs) {
    const xs = stamps(r);
    if (!xs) return alert("bad-time", `${mins}, 실행 ${label(r)} 시각 형식 이상`, [r]);
    const last = Math.max(...xs);
    newest = Math.max(newest, last);
    if (r.jobs && now - last >= STUCK_S * 1000) stuck.push(r);
  }
  const who = runs.map(label).join(", ");
  if (age <= QUIET_S && now - newest < FRESH_S * 1000) return { act: "wait", reason: `${mins}, 최근 진척 있음: ${who}` };
  if (stuck.length) {
    return alert("stuck", `${mins}, 멈춤 의심 실행 ${stuck.map(label).join(", ")} — 확인 후 GitHub에서 수동 취소 검토 (전체: ${who})`, runs);
  }
  const other = runs.filter((r) => r.branch !== BRANCH);
  if (other.length) return alert("other-branch", `${mins}, 다른 브랜치 실행이 슬롯 공유: ${who}`, runs);
  return alert("stale-runs", `${mins}, 미완료 실행 있음: ${who}`, runs);
}
