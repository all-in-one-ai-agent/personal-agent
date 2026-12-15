import { useEffect, useState } from "react";
import type { Ctx } from "../App";
import { fmt, get } from "../api";
import { ConnectionRows } from "../Mode";

type Criteria = {
  version: number; keywords: string[]; regions: string[]; max_experience_years: number | null; min_company_size: number | null;
  employment_types: string[]; min_salary_manwon: number | null; exclude_companies: string[]; created_at: string;
};
type SettingsData = {
  app_settings: { auto_submit: boolean; collect_interval_min: number; review_batch_time: string; apply_interval_sec: number; run_state: string };
  criteria: Criteria | null;
  first_site_approval: boolean;
  documents: { folder: string; resumes: Record<string, string[]>; portfolio_sets: Record<string, { resumes: string[]; files: string[]; zip: string | null }> };
  profile_name: string;
};

const list = (s: string) => s.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
const num = (s: string) => (s.trim() === "" ? null : Number(s));

export default function Settings({ ctx }: { ctx: Ctx }) {
  const [d, setD] = useState<SettingsData | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);

  const load = () => get<SettingsData>("/api/settings").then((r) => {
    setD(r);
    const c = r.criteria;
    setForm({
      keywords: (c?.keywords || []).join(", "), regions: (c?.regions || []).join(", "),
      max_experience_years: c?.max_experience_years?.toString() ?? "", min_company_size: c?.min_company_size?.toString() ?? "",
      employment_types: (c?.employment_types || []).join(", "), min_salary_manwon: c?.min_salary_manwon?.toString() ?? "",
      exclude_companies: (c?.exclude_companies || []).join(", "),
    });
  }).catch((e) => ctx.toast(String(e), "err"));
  useEffect(() => { load(); }, []);

  if (!d) return <div className="empty big">불러오는 중…</div>;
  const st = d.app_settings;

  const setAuto = async (patch: object, msg: string) => {
    try {
      await ctx.sock.send("settings.save", patch);
      setD({ ...d, app_settings: { ...st, ...patch } });
      ctx.toast(msg);
    } catch (e) { ctx.toast(String(e), "err"); }
  };

  const saveCriteria = async () => {
    setSaving(true);
    try {
      const r = await ctx.sock.send<{ version: number }>("criteria.save", {
        keywords: list(form.keywords), regions: list(form.regions), employment_types: list(form.employment_types),
        exclude_companies: list(form.exclude_companies), max_experience_years: num(form.max_experience_years),
        min_company_size: num(form.min_company_size), min_salary_manwon: num(form.min_salary_manwon),
      });
      ctx.toast(`조건을 저장했어요 (버전 ${r.version}). 다음 수집부터 적용돼요`);
      load();
    } catch (e) { ctx.toast(String(e), "err"); } finally { setSaving(false); }
  };

  const connectSite = async (type: string, label: string) => {
    try { await ctx.sock.send(type); ctx.toast(`${label} 창을 열었어요. 창에서 직접 로그인해 주세요`); }
    catch (e) { ctx.toast(String(e), "err"); }
  };

  const field = (key: string, label: string, hint: string, wide = false) => (
    <label className={`field ${wide ? "wide" : ""}`}>
      <span>{label}</span>
      <input value={form[key] ?? ""} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
      <small>{hint}</small>
    </label>
  );

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>설정</h1>
          <p className="muted">프로필 {d.profile_name === "demo" ? "데모(가상 구직자)" : "실제"} · 조건 버전 {d.criteria?.version ?? "-"} ({fmt(d.criteria?.created_at, false)})</p>
        </div>
      </header>

      <section className="panel">
        <h2>자동화</h2>
        <div className="switch-row">
          <div>
            <div className="sw-title">통과한 공고는 묻지 않고 지원</div>
            <div className="muted small">끄면 제출 직전에 승인을 물어봐요. 처음 보는 사이트 승인: {d.first_site_approval ? "물어봄" : "묻지 않음"} (config.yaml)</div>
          </div>
          <Toggle on={st.auto_submit} onChange={(v) => setAuto({ auto_submit: v }, v ? "자동 지원을 켰어요" : "자동 지원을 껐어요")} />
        </div>
        <div className="grid3">
          <label className="field">
            <span>수집 간격 (분)</span>
            <input type="number" min={15} defaultValue={st.collect_interval_min}
              onBlur={(e) => Number(e.target.value) !== st.collect_interval_min && setAuto({ collect_interval_min: Number(e.target.value) }, "수집 간격을 바꿨어요")} />
          </label>
          <label className="field">
            <span>지원 사이 간격 (초)</span>
            <input type="number" min={5} defaultValue={st.apply_interval_sec}
              onBlur={(e) => Number(e.target.value) !== st.apply_interval_sec && setAuto({ apply_interval_sec: Number(e.target.value) }, "지원 간격을 바꿨어요")} />
          </label>
          <label className="field">
            <span>애매한 공고 모아 묻는 시각</span>
            <input type="time" defaultValue={String(st.review_batch_time).slice(0, 5)}
              onBlur={(e) => setAuto({ review_batch_time: e.target.value }, "묻는 시각을 바꿨어요")} />
          </label>
        </div>
      </section>

      <section className="panel">
        <h2>지원 조건</h2>
        <div className="grid2">
          {field("keywords", "직무 키워드", "쉼표로 구분. 예: AI 엔지니어, 머신러닝", true)}
          {field("regions", "근무 지역", "예: 서울, 경기 성남시", true)}
          {field("max_experience_years", "요구 경력 상한 (년)", "비우면 조건 없음")}
          {field("employment_types", "고용형태", "예: 정규직")}
          {field("min_company_size", "회사 규모 하한 (명)", "비우면 조건 없음")}
          {field("min_salary_manwon", "연봉 하한 (만원)", "비우면 조건 없음")}
          {field("exclude_companies", "제외 회사", "쉼표로 구분", true)}
        </div>
        <div className="actions end"><button className="btn primary" disabled={saving} onClick={saveCriteria}>{saving ? "저장 중…" : "조건 저장"}</button></div>
      </section>

      <section className="panel">
        <h2>연결 <span className="muted small">실제 = 진짜 사이트 · 메일 · 캘린더에 붙어서 실제로 지원 · 등록해요. 테스트 = 가상 데이터로만 돌아요</span></h2>
        {ctx.agent?.connections?.length ? <ConnectionRows conns={ctx.agent.connections} /> : <div className="muted small">서버를 새로 켜면 보여요</div>}
        <h3>다시 연결</h3>
        <div className="connect">
          <div><div className="sw-title">사람인</div><div className="muted small">로그인이 풀리면 창을 열어 직접 로그인해요. 에이전트는 비밀번호를 입력하지 않아요</div></div>
          <button className="btn" onClick={() => connectSite("connect.saramin", "사람인 로그인")}>사람인 로그인</button>
        </div>
        <div className="connect">
          <div><div className="sw-title">Google (Gmail · 캘린더)</div><div className="muted small">메일 읽기와 일정 등록 권한</div></div>
          <button className="btn" onClick={() => connectSite("connect.google", "Google 연결")}>Google 다시 연결</button>
        </div>
      </section>

      <section className="panel">
        <h2>서류 <span className="muted small">{d.documents.folder} · 보기만</span></h2>
        <table className="docs">
          <thead><tr><th>이력서</th><th>직무 태그</th><th>함께 올리는 포트폴리오</th></tr></thead>
          <tbody>
            {Object.entries(d.documents.resumes).map(([file, tags]) => {
              const set = Object.entries(d.documents.portfolio_sets).find(([, v]) => v.resumes.includes(file));
              return (
                <tr key={file}>
                  <td>{file.replace(/\.md$/, "")}<div className="muted small">원본 PDF를 올려요</div></td>
                  <td>{tags.map((t) => <span key={t} className="tag">{t}</span>)}</td>
                  <td>{set ? <><b>{set[0]}</b> · {set[1].files.length}개<div className="muted small">{set[1].files.join(", ")}</div></> : <span className="muted">없음</span>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>
    </div>
  );
}

function Toggle({ on, onChange }: { on: boolean; onChange: (v: boolean) => void }) {
  return (
    <button className={`toggle ${on ? "on" : ""}`} role="switch" aria-checked={on} onClick={() => onChange(!on)}>
      <span />
    </button>
  );
}
