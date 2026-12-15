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
    conn = { base: "http://127.0.0.1:8765", token };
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
