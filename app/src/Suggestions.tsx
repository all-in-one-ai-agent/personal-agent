// 설정 > 서류 > 서류로 설정 채우기 (#33): 에이전트가 서류를 근거로 낸 제안을 사용자가 골라서 넣는다.
// 제안만으로는 아무 설정도 바뀌지 않는다. 자동 지원 설정은 여기서 바꾸지 않는다.
import { useEffect, useState } from "react";
import type { Ctx } from "./App";
import { fmt, get } from "./api";

type Evidence = { file: string; quote: string } | null;
type ResumeS = { file: string; tags: string[]; reason: string; evidence: Evidence };
type SetS = { name: string; resumes: string[]; files: string[]; skipped_files: string[]; reason: string };
type CritS = { field: string; value: any; reason: string; evidence: Evidence; source?: string };
type Sug = {
  status: "running" | "done" | "failed"; started_at: string; finished_at: string | null; error: string | null;
  resumes: ResumeS[]; portfolio_sets: SetS[]; criteria: CritS[]; rejected: object[];
  applied: { resumes?: string[]; portfolio_sets?: string[]; criteria?: string[] };
};
type Resp = {
  suggestions: Sug | null; running: boolean;
  current: { tags: Record<string, string[]>; portfolio_sets: Record<string, { resumes?: string[]; files?: string[] }>; criteria: Record<string, any> };
};

export const FIELD: Record<string, string> = {
  keywords: "직무 키워드", regions: "근무 지역", max_experience_years: "경력 상한 (년)",
  employment_types: "고용 형태", min_salary_manwon: "연봉 하한 (만원)",
};
const show = (v: any) => (v == null || (Array.isArray(v) && !v.length) ? "없음" : Array.isArray(v) ? v.join(", ") : String(v));
const same = (a: any, b: any) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const empty = (v: any) => v == null || (Array.isArray(v) && !v.length);

function Quote({ e, source }: { e: Evidence; source?: string }) {
  if (source === "profile") return <div className="muted small">근거: 설정의 프로필 주소 (에이전트에는 보내지 않음)</div>;
  if (source === "resume_tags") return <div className="muted small">근거: 위 이력서 직무 태그를 모음</div>;
  if (!e) return null;
  return <div className="quote small">“{e.quote}” <span className="muted">· {e.file}</span></div>;
}

export default function Suggestions({ ctx, refresh, onApplied }: { ctx: Ctx; refresh: number; onApplied: () => void }) {
  const [r, setR] = useState<Resp | null>(null);
  const [pick, setPick] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);

  const load = () => get<Resp>("/api/documents/suggestions").then((x) => {
    setR(x);
    const s = x.suggestions;
    if (s?.status === "done") {   // 비어 있는 칸만 미리 골라 둔다. 사용자가 이미 정한 값을 덮는 제안은 직접 골라야 한다
      const ap = s.applied || {};
      const p = new Set<string>();
      s.resumes.forEach((y) => !ap.resumes?.includes(y.file) && empty(x.current.tags[y.file]) && p.add(`r:${y.file}`));
      s.portfolio_sets.forEach((y) => !ap.portfolio_sets?.includes(y.name) && !x.current.portfolio_sets[y.name] && p.add(`p:${y.name}`));
      s.criteria.forEach((y) => !ap.criteria?.includes(y.field) && empty(x.current.criteria[y.field]) && p.add(`c:${y.field}`));
      setPick(p);
    }
  }).catch((e) => ctx.toast(String(e), "err"));

  useEffect(() => { load(); }, [refresh, ctx.tick]);
  const running = !!r && (r.running || r.suggestions?.status === "running");
  useEffect(() => {
    if (!running) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [running]);

  const start = async () => {
    try { await ctx.sock.send("documents.analyze"); ctx.toast("서류를 읽고 있어요. 1~2분 걸려요"); setTimeout(load, 800); }
    catch (e) { ctx.toast(String(e), "err"); }
  };
  const toggle = (k: string) => setPick((p) => { const n = new Set(p); n.has(k) ? n.delete(k) : n.add(k); return n; });
  const apply = async () => {
    const take = (pre: string) => [...pick].filter((k) => k.startsWith(pre)).map((k) => k.slice(2));
    setBusy(true);
    try {
      await ctx.sock.send("documents.apply_suggestions", { resumes: take("r:"), portfolio_sets: take("p:"), criteria: take("c:") });
      ctx.toast(`고른 ${pick.size}개를 설정에 넣었어요`);
      onApplied();
      load();
    } catch (e) { ctx.toast(String(e), "err"); } finally { setBusy(false); }
  };

  if (!r) return null;
  const s = r.suggestions;
  const ap = s?.applied || {};
  const Row = ({ k, done, children }: { k: string; done: boolean; children: React.ReactNode }) => (
    <label className={`sug-row ${done ? "done" : ""}`}>
      <input type="checkbox" disabled={done} checked={!done && pick.has(k)} onChange={() => toggle(k)} />
      <div>{children}{done && <span className="ok-line small"> 넣음</span>}</div>
    </label>
  );

  return (
    <div className="sug">
      <div className="sug-head">
        <div>
          <h3>서류로 설정 채우기</h3>
          <div className="muted small">
            에이전트가 올린 서류를 읽고 직무 태그 · 포트폴리오 묶음 · 지원 조건을 제안해요. 이름 · 연락처는 가린 글만 보내요.
            고른 것만 설정에 들어가고, 자동 지원 설정은 바꾸지 않아요
          </div>
        </div>
        <button className="btn" disabled={running} onClick={start}>{running ? "읽는 중…" : s ? "다시 분석" : "서류로 설정 채우기"}</button>
      </div>

      {running && <div className="muted small">서류를 읽는 중이에요 ({fmt(s?.started_at)} 시작). 끝나면 여기에 제안이 떠요</div>}
      {s?.status === "failed" && <div className="callout warn">분석이 실패했어요: {s.error}. “다시 분석”을 눌러 주세요</div>}

      {s?.status === "done" && (
        <>
          <div className="muted small">{fmt(s.finished_at)} 분석 · 근거를 서류에서 못 찾아 뺀 제안 {s.rejected.length}개</div>
          {s.resumes.length > 0 && <h4>이력서 · 직무 태그</h4>}
          {s.resumes.map((y) => (
            <Row key={y.file} k={`r:${y.file}`} done={!!ap.resumes?.includes(y.file)}>
              <b>{y.file}</b> → {y.tags.map((t) => <span key={t} className="tag">{t}</span>)}
              <span className="muted small"> ({same(r.current.tags[y.file], y.tags) ? "지금과 같음" : `지금: ${show(r.current.tags[y.file])}`})</span>
              <div className="small">{y.reason}</div>
              <Quote e={y.evidence} />
            </Row>
          ))}
          {s.portfolio_sets.length > 0 && <h4>포트폴리오 묶음</h4>}
          {s.portfolio_sets.map((y) => (
            <Row key={y.name} k={`p:${y.name}`} done={!!ap.portfolio_sets?.includes(y.name)}>
              <b>{y.name}</b>: {y.resumes.join(", ")}에 {y.files.join(", ")}을 함께 올려요
              {r.current.portfolio_sets[y.name] && !ap.portfolio_sets?.includes(y.name) && <span className="muted small"> (같은 이름 묶음을 바꿔요)</span>}
              <div className="small">{y.reason}</div>
              {y.skipped_files.length > 0 && <div className="warn-line small">원본이 없어 뺀 파일: {y.skipped_files.join(", ")}</div>}
            </Row>
          ))}
          {s.criteria.length > 0 && <h4>지원 조건</h4>}
          {s.criteria.map((y) => (
            <Row key={y.field} k={`c:${y.field}`} done={!!ap.criteria?.includes(y.field)}>
              <b>{FIELD[y.field] ?? y.field}</b>: {show(y.value)}
              <span className="muted small"> ({same(r.current.criteria[y.field], y.value) ? "지금과 같음" : `지금: ${show(r.current.criteria[y.field])}`})</span>
              <div className="small">{y.reason}</div>
              <Quote e={y.evidence} source={y.source} />
            </Row>
          ))}
          {!s.resumes.length && !s.portfolio_sets.length && !s.criteria.length && <div className="empty">근거가 있는 제안이 없어요</div>}
          <div className="sug-foot">
            <button className="btn primary" disabled={busy || !pick.size} onClick={apply}>고른 {pick.size}개 넣기</button>
            <span className="muted small">비어 있던 칸만 미리 골라 뒀어요. 이미 정한 값을 바꾸려면 직접 체크하세요. 지원 조건을 넣으면 새 조건 버전이 생기고 다음 수집부터 그 조건으로 찾아요</span>
          </div>
        </>
      )}
    </div>
  );
}
