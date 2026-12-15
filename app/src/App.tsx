import { useEffect, useMemo, useRef, useState } from "react";
import { AgentEvent, AgentStatus, connect, describe, get, Socket } from "./api";
import { ModeTag } from "./Mode";
import Board from "./pages/Board";
import Applications from "./pages/Applications";
import Runs from "./pages/Runs";
import Settings from "./pages/Settings";

export type Ctx = {
  sock: Socket;
  tick: number;                       // 서버 이벤트가 오면 올라간다 → 화면이 다시 읽는다
  toast: (text: string, kind?: "ok" | "err") => void;
  events: AgentEvent[];
  agent: AgentStatus | null;          // 스케줄러 켜짐 · 다음 실행 · 도는 작업 (#27)
  go: (page: Page) => void;
};

type Page = "board" | "apps" | "runs" | "settings";
const NAV: { id: Page; label: string; hint: string }[] = [
  { id: "board", label: "보드", hint: "공고 · 승인" },
  { id: "apps", label: "지원 내역", hint: "제출 · 캡처" },
  { id: "runs", label: "실행 기록", hint: "판단 · 도구" },
  { id: "settings", label: "설정", hint: "조건 · 자동화" },
];
const REFRESH = new Set(["posting.collected", "posting.judged", "approval.requested", "approval.resolved",
  "application.updated", "run_state.changed", "run.step", "run.started", "run.finished", "source.blocked"]);

export default function App() {
  const [status, setStatus] = useState<"connecting" | "up" | "down" | "error">("connecting");
  const [error, setError] = useState("");
  const [page, setPage] = useState<Page>("board");
  const [tick, setTick] = useState(0);
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [toasts, setToasts] = useState<{ id: number; text: string; kind: string }[]>([]);
  const [agent, setAgent] = useState<AgentStatus | null>(null);
  const sockRef = useRef<Socket | null>(null);
  const lastTick = useRef(0);

  const toast = (text: string, kind: "ok" | "err" = "ok") => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, text, kind }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 4000);
  };

  useEffect(() => {
    let sock: Socket | null = null;
    connect().then((c) => {
      if (c.error || !c.token) {
        setStatus("error");
        setError(c.error || "서버 토큰(secrets/server_token)을 찾지 못했어요");
        return;
      }
      sock = new Socket((e) => {
        setEvents((ev) => [e, ...ev].slice(0, 80));
        if (e.type === "source.blocked") toast(`수집이 멈췄어요: ${e.data?.reason ?? ""}`, "err");
        if (e.type === "approval.requested") toast("승인 요청이 왔어요");
        if (e.type === "source.login_required") toast("사람인 로그인이 필요해요. 설정 > 사람인 로그인", "err");
        if (e.type === "google.reauth_required") toast("Google 연결이 만료됐어요. 설정 > Google 다시 연결", "err");
        if (e.type === "google.connected") toast("Google을 연결했어요");
        if (e.type === "run.finished") toast("실행이 끝났어요");
        if (REFRESH.has(e.type) && Date.now() - lastTick.current > 800) {   // 이벤트가 몰려도 1초에 한 번만 다시 읽는다
          lastTick.current = Date.now();
          setTick((t) => t + 1);
        }
      }, (up) => setStatus(up ? "up" : "down"));
      sockRef.current = sock;
      sock.open();
    }).catch((e) => { setStatus("error"); setError(String(e)); });
    return () => sock?.close();
  }, []);

  const ctx: Ctx | null = useMemo(() => sockRef.current
    ? { sock: sockRef.current, tick, toast, events, agent, go: setPage } : null, [tick, events, status, agent]);

  // 에이전트 상태: 연결될 때 · 이벤트가 올 때 · 30초마다 다시 읽는다
  useEffect(() => {
    if (status !== "up") return;
    const load = () => get<AgentStatus>("/api/status").then(setAgent).catch(() => setAgent(null));
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [status, tick]);
  const desc = describe(agent);

  return (
    <div className="shell">
      <aside className="side">
        <div className="brand">
          <div className="brand-mark">취</div>
          <div>
            <div className="brand-name">취업 비서</div>
            <div className="brand-sub">알아서 지원까지</div>
          </div>
        </div>
        <nav>
          {NAV.map((n) => (
            <button key={n.id} className={`nav ${page === n.id ? "on" : ""}`} onClick={() => setPage(n.id)}>
              <span className="nav-label">{n.label}</span>
              <span className="nav-hint">{n.hint}</span>
            </button>
          ))}
        </nav>
        {status === "up" && (
          <div className={`agent-state as-${desc.tone}`} title={desc.sub}>
            {agent?.connections?.length ? <ModeTag agent={agent} /> : null}
            <div className="as-title"><span className="as-dot" />{desc.title}</div>
            {desc.sub && <div className="as-sub">{desc.sub}</div>}
            {agent?.auto_submit === false && <div className="as-sub as-ask">자동 지원 꺼짐 · 제출 전에 물어봐요</div>}
            {agent?.auto_submit === true && <div className="as-sub as-auto">자동 지원 켜짐 · 묻지 않고 제출해요</div>}
          </div>
        )}
        <div className="side-foot">
          <div className={`dot ${status}`} />
          <div>
            <div className="foot-main">{status === "up" ? "서버 연결됨" : status === "connecting" ? "서버 준비 중…" : status === "down" ? "다시 연결 중…" : "연결 실패"}</div>
          </div>
        </div>
      </aside>
      <main className="main">
        {status === "error" && <ConnectError error={error} />}
        {status === "connecting" && <div className="empty big">에이전트 서버를 준비하고 있어요. 처음엔 30초쯤 걸려요.</div>}
        {ctx && status !== "error" && (
          <>
            {page === "board" && <Board ctx={ctx} />}
            {page === "apps" && <Applications ctx={ctx} />}
            {page === "runs" && <Runs ctx={ctx} />}
            {page === "settings" && <Settings ctx={ctx} />}
          </>
        )}
      </main>
      <div className="toasts">
        {toasts.map((t) => <div key={t.id} className={`toast ${t.kind}`}>{t.text}</div>)}
      </div>
    </div>
  );
}

function ConnectError({ error }: { error: string }) {
  const [log, setLog] = useState<string[]>([]);
  useEffect(() => { window.agent?.serverLog().then(setLog); }, []);
  return (
    <div className="panel">
      <h2>에이전트 서버에 연결하지 못했어요</h2>
      <p className="muted">{error}</p>
      <p className="muted">레포 폴더에서 직접 띄워 볼 수 있어요: <code>python -m server.cli serve --config config.yaml</code></p>
      {log.length > 0 && <pre className="log">{log.join("\n")}</pre>}
    </div>
  );
}
