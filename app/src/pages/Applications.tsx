import { useEffect, useState } from "react";
import type { Ctx } from "../App";
import { captureUrl, fmt, get, isTestSource, METHOD, openLink, RESULT, SUBMIT } from "../api";
import { RealTag, SourceTag } from "../Mode";

type App = {
  id: string; posting_id: string; source_id: string; company: string; title: string; apply_method: string; url: string | null;
  resume_file: string | null; resume_reason: string | null; submit_status: string; submit_reason: string | null;
  submitted_at: string | null; result_status: string | null; updated_at: string;
  uploads: Record<string, string | string[]>; captures: string[];
};

const FILTERS = [
  { id: "all", label: "전체" },
  { id: "submitted", label: "제출됨" },
  { id: "check", label: "확인 필요 · 실패" },
];

export default function Applications({ ctx }: { ctx: Ctx }) {
  const [apps, setApps] = useState<App[] | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [filter, setFilter] = useState("all");

  useEffect(() => {
    get<{ applications: App[] }>("/api/applications").then((r) => {
      setApps(r.applications);
      if (!sel && r.applications.length) setSel(r.applications[0].id);
    }).catch((e) => ctx.toast(String(e), "err"));
  }, [ctx.tick]);

  if (!apps) return <div className="empty big">불러오는 중…</div>;
  const list = apps.filter((a) => filter === "all" ? true : filter === "submitted" ? a.submit_status === "submitted"
    : ["needs_check", "failed", "manual"].includes(a.submit_status));
  const cur = apps.find((a) => a.id === sel) || null;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>지원 내역</h1>
          <p className="muted">제출 {apps.filter((a) => a.submit_status === "submitted").length}건 · 전체 {apps.length}건</p>
        </div>
        <div className="seg">
          {FILTERS.map((f) => <button key={f.id} className={filter === f.id ? "on" : ""} onClick={() => setFilter(f.id)}>{f.label}</button>)}
        </div>
      </header>
      <div className="split">
        <div className="list">
          {list.length === 0 && <div className="empty">없어요</div>}
          {list.map((a) => (
            <button key={a.id} className={`row ${sel === a.id ? "on" : ""}`} onClick={() => setSel(a.id)}>
              <div className="row-top">
                <span className="row-company">{a.company} <SourceTag id={a.source_id} /></span>
                <span className={`submit sub-${a.submit_status}`}>{SUBMIT[a.submit_status] || a.submit_status}</span>
              </div>
              <div className="row-title">{a.title}</div>
              <div className="row-meta">{METHOD[a.apply_method]} · {fmt(a.submitted_at || a.updated_at)}{a.captures.length ? ` · 캡처 ${a.captures.length}` : ""}</div>
            </button>
          ))}
        </div>
        <div className="detail">
          {!cur ? <div className="empty big">왼쪽에서 지원을 골라요</div> : <Detail a={cur} />}
        </div>
      </div>
    </div>
  );
}

function Detail({ a }: { a: App }) {
  const [zoom, setZoom] = useState<string | null>(null);
  const uploads = Object.entries(a.uploads || {});
  return (
    <div className="panel">
      <div className="detail-head">
        <div>
          <div className="muted">{a.company}</div>
          <h2>{a.title}</h2>
        </div>
        {a.url && <button className="btn" onClick={() => openLink(a.url!)}>공고 열기</button>}
      </div>
      <dl className="facts">
        <dt>어디에</dt><dd>{a.apply_method === "homepage" ? (isTestSource(a.source_id) ? "가상 회사 사이트" : "회사 채용 사이트") : "사람인"}{" "}
          <RealTag real={!isTestSource(a.source_id)}>{isTestSource(a.source_id) ? "테스트 제출" : "실제 제출"}</RealTag></dd>
        <dt>지원 방식</dt><dd>{METHOD[a.apply_method] || a.apply_method}</dd>
        <dt>상태</dt><dd><span className={`submit sub-${a.submit_status}`}>{SUBMIT[a.submit_status]}</span>{a.result_status && ` · ${RESULT[a.result_status] || a.result_status}`}</dd>
        <dt>제출 시각</dt><dd>{fmt(a.submitted_at) || "아직"}</dd>
        {a.submit_reason && <><dt>메모</dt><dd>{a.submit_reason}</dd></>}
        <dt>이력서</dt><dd>{a.resume_file || "없음"}{a.resume_reason && <div className="muted small">{a.resume_reason}</div>}</dd>
        {uploads.length > 0 && <><dt>올린 파일</dt><dd>{uploads.map(([k, v]) => (
          <div key={k}><span className="muted">{k}</span> {Array.isArray(v) ? v.join(", ") : v}</div>))}</dd></>}
      </dl>
      <h3>화면 캡처</h3>
      {a.captures.length === 0 ? <div className="empty">캡처가 없어요 (사람인 즉시지원은 캡처를 남기지 않아요)</div> : (
        <div className="shots">
          {a.captures.map((n) => (
            <figure key={n} className="shot" onClick={() => setZoom(n)}>
              <img src={captureUrl(n)} alt={n} loading="lazy" />
              <figcaption>{/before_submit/.test(n) ? "제출 직전" : /after_submit/.test(n) ? "제출 직후" : "멈춘 화면"} · {n.slice(9, 11)}:{n.slice(11, 13)}</figcaption>
            </figure>
          ))}
        </div>
      )}
      {zoom && (
        <div className="zoom" onClick={() => setZoom(null)}>
          <img src={captureUrl(zoom)} alt={zoom} />
        </div>
      )}
    </div>
  );
}
