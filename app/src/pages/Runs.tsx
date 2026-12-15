import { useEffect, useState } from "react";
import type { Ctx } from "../App";
import { CONTROL, fmt, get, isDevRun, STEP, TRIGGER } from "../api";

type Run = { id: string; trigger: string; started_at: string; ended_at: string | null; status: string };
type Ev = { id: number; ts: string; step: string; tool: string | null; input_summary: string | null; result: string | null;
  control: string | null; company: string | null; title: string | null };
type Usage = { task: string; model: string; calls: number; input_tokens: number; output_tokens: number };

const RSTATUS: Record<string, string> = { running: "도는 중", done: "끝", failed: "실패", stopped: "중단됨" };
const WHO = [
  { id: "agent", label: "자동 · 앱" },
  { id: "dev", label: "개발 · 명령어" },
  { id: "all", label: "전체" },
];

export default function Runs({ ctx }: { ctx: Ctx }) {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [events, setEvents] = useState<{ events: Ev[]; usage: Usage[] } | null>(null);
  const [onlyControl, setOnlyControl] = useState(false);
  const [who, setWho] = useState("agent");   // 기본은 에이전트가 스스로 · 앱에서 돌린 것만 (#29)

  useEffect(() => {
    get<{ runs: Run[] }>("/api/runs?limit=50").then((r) => {
      setRuns(r.runs);
      if (!sel) { const first = r.runs.find((x) => !isDevRun(x.trigger)) || r.runs[0]; if (first) setSel(first.id); }
    }).catch((e) => ctx.toast(String(e), "err"));
  }, [ctx.tick]);

  useEffect(() => {
    if (!sel) return;
    get<{ events: Ev[]; usage: Usage[] }>(`/api/runs/${sel}/events`).then(setEvents).catch((e) => ctx.toast(String(e), "err"));
  }, [sel, ctx.tick]);

  if (!runs) return <div className="empty big">불러오는 중…</div>;
  const shown = runs.filter((r) => who === "all" || (who === "dev") === isDevRun(r.trigger));
  const devCount = runs.filter((r) => isDevRun(r.trigger)).length;
  const evs = (events?.events || []).filter((e) => !onlyControl || e.control);
  const tokens = (events?.usage || []).reduce((a, u) => a + (u.input_tokens || 0) + (u.output_tokens || 0), 0);

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>실행 기록</h1>
          <p className="muted">에이전트가 무엇을 보고 어떤 도구를 불렀는지 시간순으로 남아요</p>
        </div>
        <div className="actions">
          <div className="seg">
            {WHO.map((w) => <button key={w.id} className={who === w.id ? "on" : ""} onClick={() => setWho(w.id)}>
              {w.label}{w.id === "dev" && devCount ? ` ${devCount}` : ""}</button>)}
          </div>
          <label className="check"><input type="checkbox" checked={onlyControl} onChange={(e) => setOnlyControl(e.target.checked)} /> 통제 반응만</label>
        </div>
      </header>
      <div className="split">
        <div className="list">
          {shown.length === 0 && <div className="empty">{who === "agent" ? "아직 자동 · 앱 실행이 없어요. 개발 중 명령어로 돌린 실행은 \"개발 · 명령어\"에 있어요" : "없어요"}</div>}
          {shown.map((r) => (
            <button key={r.id} className={`row ${sel === r.id ? "on" : ""}`} onClick={() => setSel(r.id)}>
              <div className="row-top">
                <span className="row-company">{fmt(r.started_at)}</span>
                <span className={`run-st rs-${r.status}`}>{RSTATUS[r.status] || r.status}</span>
              </div>
              <div className="row-meta">{isDevRun(r.trigger) && <span className="rt rt-dev">개발</span>} {TRIGGER[r.trigger] || r.trigger} · {r.id.slice(0, 8)}</div>
            </button>
          ))}
        </div>
        <div className="detail">
          {events && (
            <div className="panel">
              <div className="usage">
                <div><b>{evs.length}</b><span>기록</span></div>
                <div><b>{tokens.toLocaleString()}</b><span>토큰</span></div>
                {(events.usage || []).map((u) => (
                  <div key={u.task + u.model} className="usage-row"><span>{u.task}</span><span className="muted">{u.model} · {u.calls}회 · {((u.input_tokens || 0) + (u.output_tokens || 0)).toLocaleString()}</span></div>
                ))}
              </div>
              <ol className="timeline">
                {evs.length === 0 && <div className="empty">기록이 없어요</div>}
                {evs.map((e) => (
                  <li key={e.id} className={e.control ? `c-${e.control}` : ""}>
                    <div className="tl-time">{fmt(e.ts).slice(6)}</div>
                    <div className="tl-body">
                      <div className="tl-head">
                        <span className="tag">{STEP[e.step] || e.step}</span>
                        <code>{e.tool || "-"}</code>
                        {e.control && <span className={`ctrl ct-${e.control}`}>{CONTROL[e.control]}</span>}
                      </div>
                      {e.company && <div className="tl-posting">{e.company} · {e.title}</div>}
                      {e.input_summary && <div className="tl-in">{e.input_summary}</div>}
                      {e.result && <div className="tl-out">→ {e.result}</div>}
                    </div>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
