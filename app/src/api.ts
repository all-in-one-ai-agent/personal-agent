// 로컬 에이전트 서버와 말하는 곳: HTTP(읽기)와 WebSocket(명령 · 실시간 이벤트).
export type Conn = { base: string; token: string; started?: boolean; error?: string; config?: string };

declare global {
  interface Window {
    agent?: { connect: () => Promise<Conn>; serverLog: () => Promise<string[]>; openExternal: (url: string) => Promise<void> };
  }
}

export type AgentEvent = { type: string; ts: string | null; run_id: string | null; data: any };

let conn: Conn | null = null;

export async function connect(): Promise<Conn> {
  if (window.agent) conn = await window.agent.connect();
  else {
    // 브라우저로 화면만 볼 때 (개발 서버 전용): 토큰은 개발 서버가 secrets/server_token에서 읽어 준다
    const token = await fetch("/__agent_token").then((r) => (r.ok ? r.text() : "")).catch(() => "");
    // ?port=8766 처럼 주면 다른 포트의 개발용 서버에 붙는다 (개발 서버 전용)
    const port = new URLSearchParams(location.search).get("port") || "8765";
    conn = { base: `http://127.0.0.1:${port}`, token };
  }
  return conn;
}

export function captureUrl(name: string): string {
  return `${conn!.base}/api/captures/${encodeURIComponent(name)}?token=${encodeURIComponent(conn!.token)}`;
}

export async function get<T = any>(path: string): Promise<T> {
  const r = await fetch(`${conn!.base}${path}`, { headers: { Authorization: `Bearer ${conn!.token}` } });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}

// 서류 올리기 (#31): 로컬 서버가 서류 폴더에 저장한다. PC 밖으로 나가지 않는다
export async function uploadFiles<T = any>(files: File[]): Promise<T> {
  const body = new FormData();
  for (const f of files) body.append("files", f, f.name);
  const r = await fetch(`${conn!.base}/api/documents`, { method: "POST", headers: { Authorization: `Bearer ${conn!.token}` }, body });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}

export function openLink(url: string) {
  if (window.agent) window.agent.openExternal(url);
  else window.open(url, "_blank");
}

type Pending = { resolve: (v: any) => void; reject: (e: Error) => void };

/** WebSocket: 끊기면 다시 붙는다. send()는 서버 'reply'를 기다린다. */
export class Socket {
  private ws: WebSocket | null = null;
  private seq = 0;
  private pending = new Map<string, Pending>();
  private closed = false;
  constructor(private onEvent: (e: AgentEvent) => void, private onStatus: (up: boolean) => void) {}

  open() {
    if (this.closed) return;
    const url = conn!.base.replace(/^http/, "ws") + `/ws?token=${encodeURIComponent(conn!.token)}`;
    const ws = new WebSocket(url);
    this.ws = ws;
    ws.onopen = () => this.onStatus(true);
    ws.onclose = () => {
      this.onStatus(false);
      for (const p of this.pending.values()) p.reject(new Error("서버 연결이 끊겼어요"));
      this.pending.clear();
      setTimeout(() => this.open(), 2000);
    };
    ws.onmessage = (m) => {
      const msg: AgentEvent = JSON.parse(m.data);
      if (msg.type === "reply") {
        const p = this.pending.get(msg.data?.id);
        if (p) {
          this.pending.delete(msg.data.id);
          msg.data.ok ? p.resolve(msg.data.data) : p.reject(new Error(msg.data.error || "실패"));
        }
        return;
      }
      this.onEvent(msg);
    };
  }

  send<T = any>(type: string, data: object = {}): Promise<T> {
    return new Promise((resolve, reject) => {
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return reject(new Error("서버에 연결되지 않았어요"));
      const id = String(++this.seq);
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ type, id, data }));
    });
  }

  close() {
    this.closed = true;
    this.ws?.close();
  }
}

// 화면 글자 ------------------------------------------------------------------
export const STAGE: Record<string, string> = {
  collected: "수집됨", passed: "통과", ambiguous: "애매", excluded: "제외",
  applying: "지원 중", done: "지원 완료", manual: "직접 지원",
};
export const SUBMIT: Record<string, string> = {
  submitting: "제출 중", submitted: "제출됨", failed: "실패", skipped: "건너뜀", manual: "직접 지원", needs_check: "확인 필요",
};
export const RESULT: Record<string, string> = {
  applied: "지원함", doc_pass: "서류 합격", rejected: "불합격", interview: "면접", offer: "최종 합격",
  accepted: "입사 확정", offer_declined: "합격 후 안 감", closed: "마감",
};
export const METHOD: Record<string, string> = { platform: "사람인 즉시지원", homepage: "홈페이지 지원", unknown: "확인 필요" };
export const APPROVAL: Record<string, string> = {
  ambiguous_posting: "애매한 공고", first_site_submit: "처음 보는 사이트 제출", calendar_conflict: "일정 겹침",
  email_reply: "메일 답장", no_resume_match: "맞는 이력서 없음", site_login: "사이트 로그인 필요", offer_decision: "최종 합격 결정",
};
export const CONTROL: Record<string, string> = { silent: "침묵", hold: "보류", approval: "승인 요청", auto: "자동 실행", stop: "멈춤" };
export const STEP: Record<string, string> = {
  collect: "수집", judge: "판정", select_resume: "이력서", apply: "지원", mail: "메일", schedule: "일정", prep: "면접 준비", system: "시스템",
};

export function fmt(ts?: string | null, withTime = true): string {
  if (!ts) return "";
  const d = new Date(ts);
  if (isNaN(+d)) return ts;
  const p = (n: number) => String(n).padStart(2, "0");
  const day = `${p(d.getMonth() + 1)}.${p(d.getDate())}`;
  return withTime ? `${day} ${p(d.getHours())}:${p(d.getMinutes())}` : day;
}

export function dday(date?: string | null): string {
  if (!date) return "";
  const t = new Date(date + "T23:59:59");
  const n = Math.ceil((+t - Date.now()) / 86400000);
  return n < 0 ? "마감" : n === 0 ? "오늘 마감" : `D-${n}`;
}

// 에이전트가 실제로 도는지 (/api/status, #27) --------------------------------
export type AgentStatus = {
  scheduler: boolean; next_runs: Record<string, string | null>; running: string[];
  run_state: "active" | "paused" | "stopped"; paused_until: string | null; profile_name: string;
  connections: Connection[]; auto_submit?: boolean;
};
export type Connection = { area: string; key: string; label: string; real: boolean };

// 공고 출처: 실제 사이트인지 테스트용인지 (#29)
export const SOURCE: Record<string, string> = { saramin: "사람인", test_site: "테스트 사이트" };
export const isTestSource = (id?: string | null) => !!id && !(id in REAL_SOURCE_IDS);
const REAL_SOURCE_IDS: Record<string, true> = { saramin: true };

// 실행을 누가 시작했는지: 개발 중 명령어(cli)로 돌린 실행은 따로 보이게 (#29)
export const TRIGGER: Record<string, string> = { schedule: "자동 (예약)", event: "자동 (이벤트)", manual: "앱에서 실행", cli: "개발 · 명령어" };
export const isDevRun = (trigger: string) => trigger === "cli";
export const JOB: Record<string, string> = {
  collect: "수집", process: "판정 · 지원", mail: "메일 확인", prep: "면접 준비", all: "전부",
  review_batch: "애매 공고 묶음", check_pause: "멈춤 확인", cleanup: "원문 정리", saramin_login: "사람인 로그인", google_login: "Google 연결", doc_analysis: "서류 분석",
};

export function hhmm(ts?: string | null): string {
  if (!ts) return "";
  const d = new Date(ts);
  const p = (n: number) => String(n).padStart(2, "0");
  const today = new Date().toDateString() === d.toDateString();
  return `${today ? "" : `${d.getMonth() + 1}/${d.getDate()} `}${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** 사이드바 · 보드에 쓰는 한 줄 상태: tone은 색(on 초록 · wait 노랑 · off 회색) */
export function describe(st: AgentStatus | null): { tone: "on" | "wait" | "off"; title: string; sub: string } {
  if (!st) return { tone: "off", title: "상태 확인 중…", sub: "" };
  const running = st.running.map((j) => JOB[j] || j).join(" · ");
  if (!st.scheduler) return {
    tone: "off", title: "자동 실행 꺼짐",
    sub: running ? `지금 ${running} 도는 중 (직접 실행)` : "화면만 보기. '지금 돌리기'로 직접 돌릴 때만 움직여요",
  };
  if (st.run_state === "stopped") return { tone: "off", title: "멈춤 (입사 확정)", sub: "수집 · 지원은 안 하고 메일만 확인해요" };
  if (st.run_state === "paused") return {
    tone: "wait", title: "새 지원 잠시 멈춤", sub: st.paused_until ? `${hhmm(st.paused_until)}에 다시 물어봐요` : "수집 · 메일은 계속 돌아요",
  };
  const next = [["collect", "수집"], ["mail", "메일"]].filter(([k]) => st.next_runs[k]).map(([k, l]) => `${l} ${hhmm(st.next_runs[k])}`);
  return { tone: "on", title: running ? `${running} 도는 중` : "자동 실행 중", sub: next.length ? `다음 ${next.join(" · ")}` : "" };
}
