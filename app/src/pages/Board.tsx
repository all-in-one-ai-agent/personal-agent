import { useEffect, useMemo, useState } from "react";
import type { Ctx } from "../App";
import { APPROVAL, dday, describe, get, METHOD, STAGE, SUBMIT } from "../api";
import { SourceTag } from "../Mode";

type Card = {
  id: string; source_id: string; company: string; title: string; stage: string; deadline: string | null; apply_method: string;
  verdict: string | null; decided_by: string | null; submit_status: string | null; submit_reason: string | null;
};
type Approval = { id: string; kind: string; summary: string; posting_id: string | null; requested_at: string };
type BoardData = { counts: Record<string, number>; cards: Card[]; approvals: Approval[]; run_state: string };

const COLUMNS: { stage: string; hint: string }[] = [
  { stage: "passed", hint: "조건을 모두 통과. 차례로 지원해요" },
  { stage: "ambiguous", hint: "판단이 애매해 확인이 필요해요" },
  { stage: "done", hint: "지원을 마쳤어요" },
  { stage: "excluded", hint: "조건에 맞지 않아요" },
];
const RUNS = [
  { kind: "collect", label: "공고 수집" },
  { kind: "process", label: "판정 · 지원" },
  { kind: "mail", label: "메일 확인" },
  { kind: "all", label: "전부" },
];

export default function Board({ ctx }: { ctx: Ctx }) {
  const [data, setData] = useState<BoardData | null>(null);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState<string>("");

  useEffect(() => { get<BoardData>("/api/board").then(setData).catch((e) => ctx.toast(String(e), "err")); }, [ctx.tick]);

  const cards = useMemo(() => (data?.cards || []).filter((c) =>
    !filter || `${c.company} ${c.title}`.toLowerCase().includes(filter.toLowerCase())), [data, filter]);

  const run = async (kind: string, label: string) => {
    setBusy(kind);
    try {
      await ctx.sock.send("run.trigger", { kind });
      ctx.toast(`${label}을 시작했어요`);
    } catch (e) { ctx.toast(String(e), "err"); } finally { setBusy(""); }
  };

  const decide = async (a: Approval, decision: string) => {
    try {
      await ctx.sock.send("approval.decide", { approval_id: a.id, decision });
      ctx.toast(decision === "approve" ? "승인했어요" : "거절했어요");
      setData((d) => d && { ...d, approvals: d.approvals.filter((x) => x.id !== a.id) });
    } catch (e) { ctx.toast(String(e), "err"); }
  };

  if (!data) return <div className="empty big">불러오는 중…</div>;
  const counts = data.counts;
  const total = Object.values(counts).reduce((a, b) => a + b, 0);

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>보드</h1>
          <p className="muted">공고 {total}건 · 수집 대기 {counts.collected || 0}건</p>
        </div>
        <div className="actions">
          {RUNS.map((r) => (
            <button key={r.kind} className={r.kind === "all" ? "btn primary" : "btn"} disabled={!!busy}
              onClick={() => run(r.kind, r.label)}>{busy === r.kind ? "시작 중…" : r.label}</button>
          ))}
        </div>
      </header>

      <AgentBanner ctx={ctx} />

      <section className="stats">
        {[["collected", "수집됨"], ["passed", "통과"], ["ambiguous", "애매"], ["applying", "지원 중"], ["done", "지원 완료"], ["excluded", "제외"]].map(([k, l]) => (
          <div key={k} className={`stat s-${k}`}>
            <div className="stat-n">{counts[k] || 0}</div>
            <div className="stat-l">{l}</div>
          </div>
        ))}
      </section>

      {data.approvals.length > 0 && (
        <section className="panel approvals">
          <h2>확인이 필요해요 <span className="badge">{data.approvals.length}</span></h2>
          {data.approvals.map((a) => (
            <div key={a.id} className="approval">
              <div>
                <div className="tag">{APPROVAL[a.kind] || a.kind}</div>
                <div className="approval-text">{a.summary}</div>
              </div>
              <div className="actions">
                {a.kind === "offer_decision" ? (
                  <>
                    <button className="btn" onClick={() => decide(a, "continue")}>계속 지원</button>
                    <button className="btn primary" onClick={() => decide(a, "accept")}>입사 확정</button>
                  </>
                ) : (
                  <>
                    <button className="btn" onClick={() => decide(a, "reject")}>{a.kind === "site_login" ? "건너뛰기" : "거절"}</button>
                    <button className="btn primary" onClick={() => decide(a, "approve")}>{a.kind === "site_login" ? "로그인 완료" : "승인"}</button>
                  </>
                )}
              </div>
            </div>
          ))}
        </section>
      )}

      <div className="toolbar">
        <input className="search" placeholder="회사 · 공고명 검색" value={filter} onChange={(e) => setFilter(e.target.value)} />
      </div>

      <section className="columns">
        {COLUMNS.map((col) => {
          const list = cards.filter((c) => col.stage === "done" ? ["done", "applying", "manual"].includes(c.stage) : c.stage === col.stage);
          return (
            <div key={col.stage} className="column">
              <div className="col-head">
                <span className={`pill p-${col.stage}`}>{STAGE[col.stage]}</span>
                <span className="col-n">{list.length}</span>
              </div>
              <div className="col-hint">{col.hint}</div>
              <div className="col-body">
                {list.length === 0 && <div className="empty">없어요</div>}
                {list.slice(0, 60).map((c) => <PostingCard key={c.id} c={c} />)}
                {list.length > 60 && <div className="empty">외 {list.length - 60}건</div>}
              </div>
            </div>
          );
        })}
      </section>
    </div>
  );
}

function PostingCard({ c }: { c: Card }) {
  return (
    <div className="card">
      <div className="card-company"><span>{c.company}</span><SourceTag id={c.source_id} /></div>
      <div className="card-title">{c.title}</div>
      <div className="card-meta">
        <span>{METHOD[c.apply_method] || c.apply_method}</span>
        {c.deadline && <span>{dday(c.deadline)}</span>}
        {c.decided_by && <span>{c.decided_by === "rule" ? "규칙 판정" : c.decided_by === "llm" ? "AI 판정" : "직접 판정"}</span>}
      </div>
      {c.submit_status && (
        <div className={`submit sub-${c.submit_status}`} title={c.submit_reason || ""}>
          {SUBMIT[c.submit_status] || c.submit_status}{c.submit_reason && c.submit_status !== "submitted" ? ` · ${c.submit_reason}` : ""}
        </div>
      )}
    </div>
  );
}

function AgentBanner({ ctx }: { ctx: Ctx }) {
  const st = ctx.agent;
  const d = describe(st);
  if (!st) return null;
  const hint = !st.scheduler
    ? "서버가 스케줄러 없이(--no-scheduler) 떠 있어요. 그 서버를 끄고 앱을 다시 켜면 앱이 스케줄러와 함께 서버를 띄워요"
    : st.run_state === "active" ? "통과한 공고는 묻지 않고 지원하고, 막히는 것만 위에서 물어봐요" : "";
  return (
    <div className={`banner as-${d.tone}`}>
      <div>
        <b>{d.title}</b>{d.sub && <span className="muted"> · {d.sub}</span>}
        {hint && <div className="muted">{hint}</div>}
      </div>
    </div>
  );
}
