// 설정 > 서류 (#31): 서류 올리기 · 폴더 상태. 서류는 로컬 서버가 서류 폴더에 저장하고 PC 밖으로 나가지 않는다.
import { useEffect, useRef, useState } from "react";
import type { Ctx } from "./App";
import { fmt, get, uploadFiles } from "./api";
import Suggestions from "./Suggestions";

type Doc = {
  file: string; ext: string; size: number; modified: string; kind: "resume" | "portfolio" | "other";
  tags: string[]; set: string | null; md: string | null; md_generated: boolean; ocr?: number; warnings: string[];
};
type DocState = {
  folder: string; exists: boolean; index_source: "file" | "config"; documents: Doc[];
  missing: { file: string; where: string }[];
};
type Saved = { file: string; ok: boolean; error?: string; replaced?: boolean; text_ok?: boolean; note?: string | null; ocr_pages?: number };

const ACCEPT = ".pdf,.docx,.doc,.hwp,.hwpx,.pptx,.zip,.md,.txt";
const KIND: Record<Doc["kind"], string> = { resume: "이력서", portfolio: "포트폴리오", other: "태그 없음" };
const size = (n: number) => (n > 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)}MB` : `${Math.max(1, Math.round(n / 1024))}KB`);
const mdName = (d: Doc) => d.md || d.file;   // 직무 태그는 에이전트가 읽는 .md 이름에 붙는다

export default function Documents({ ctx, onChanged }: { ctx: Ctx; onChanged?: () => void }) {
  const [sugKey, setSugKey] = useState(0);
  const [st, setSt] = useState<DocState | null>(null);
  const [busy, setBusy] = useState(false);
  const [over, setOver] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [tagText, setTagText] = useState("");
  const pick = useRef<HTMLInputElement>(null);

  const load = () => get<DocState>("/api/documents").then(setSt).catch((e) => ctx.toast(String(e), "err"));
  useEffect(() => { load(); }, []);

  const upload = async (files: File[]) => {
    if (!files.length) return;
    setBusy(true);
    try {
      const r = await uploadFiles<{ saved: Saved[]; state: DocState }>(files);
      setSt(r.state);
      const bad = r.saved.filter((x) => !x.ok);
      const weak = r.saved.filter((x) => x.ok && x.text_ok === false);
      if (bad.length) ctx.toast(`${bad.length}개는 못 올렸어요: ${bad.map((x) => `${x.file} (${x.error})`).join(", ")}`, "err");
      else if (weak.length) ctx.toast(`올렸어요. ${weak.map((x) => x.file).join(", ")}은 글을 거의 못 읽었어요. 글자를 고를 수 있는 원본을 올려 주세요`, "err");
      else ctx.toast(`${r.saved.length}개를 서류 폴더에 저장했어요${r.saved.some((x) => x.ocr_pages) ? " (이미지 쪽은 이 PC에서 글자를 읽었어요)" : ""}`);
      if (r.saved.some((x) => x.ok)) {   // 올리면 바로 분석을 시작한다 (#33). 설정은 사용자가 고른 것만 바뀐다
        await ctx.sock.send("documents.analyze").catch(() => undefined);
        setSugKey((k) => k + 1);
      }
    } catch (e) { ctx.toast(String(e), "err"); } finally { setBusy(false); }
  };

  const act = async (type: string, data: object, msg: string) => {
    try { await ctx.sock.send(type, data); ctx.toast(msg); load(); } catch (e) { ctx.toast(String(e), "err"); }
  };
  const reextract = async (d: Doc) => {
    ctx.toast(`${d.file}에서 글을 뽑는 중이에요. 이미지 쪽이 많으면 몇십 초 걸려요`);
    try {
      const r = await ctx.sock.send<{ text_ok?: boolean; ocr_pages?: number }>("documents.reextract", { file: d.file });
      ctx.toast(r.text_ok === false ? `${d.file}은 글을 거의 못 읽었어요. 원본 파일을 올려 주세요` : `${d.file}에서 글을 다시 뽑았어요${r.ocr_pages ? ` (OCR ${r.ocr_pages}쪽)` : ""}`, r.text_ok === false ? "err" : "ok");
      load();
    } catch (e) { ctx.toast(String(e), "err"); }
  };

  const saveTags = (d: Doc) => {
    const tags = tagText.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
    setEditing(null);
    act("documents.tags", { file: mdName(d), tags }, tags.length ? `${d.file}을 이력서로 정했어요` : `${d.file}을 이력서에서 뺐어요`);
  };

  if (!st) return <div className="muted small">서류 폴더를 읽는 중…</div>;
  const resumes = st.documents.filter((d) => d.kind === "resume");

  return (
    <>
      <div
        className={`drop ${over ? "over" : ""} ${busy ? "busy" : ""}`}
        onDragOver={(e) => { e.preventDefault(); setOver(true); }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); upload([...e.dataTransfer.files]); }}
        onClick={() => !busy && pick.current?.click()}
      >
        <input ref={pick} type="file" multiple accept={ACCEPT} hidden onChange={(e) => { upload([...(e.target.files || [])]); e.target.value = ""; }} />
        <div className="drop-title">{busy ? "저장하는 중…" : "이력서 · 포트폴리오 · 자기소개서를 끌어다 놓거나 눌러서 고르세요"}</div>
        <div className="muted small">
          이 PC의 서류 폴더에만 저장해요 ({st.folder}). PDF · Word는 에이전트가 읽을 글(.md)을 같이 만들고, 지원서에는 원본을 올려요.
          같은 이름이면 옛 파일은 폴더 안 _trash로 옮겨요
        </div>
      </div>

      {!resumes.length && st.documents.length > 0 && (
        <div className="callout warn">이력서로 정한 서류가 없어요. 이력서 줄의 “직무 태그”를 눌러 태그를 달아야 에이전트가 지원에 써요</div>
      )}
      {st.index_source === "config" && st.documents.length > 0 && (
        <div className="muted small">태그 · 묶음은 아직 config.yaml 값이에요. 태그를 한 번 바꾸면 서류 폴더의 agent_documents.yaml로 옮겨지고 그때부터 재시작 없이 바로 반영돼요</div>
      )}

      {st.documents.length ? (
        <table className="docs">
          <thead><tr><th>서류</th><th>쓰임</th><th>직무 태그</th><th>상태</th><th /></tr></thead>
          <tbody>
            {st.documents.map((d) => (
              <tr key={d.file} className={d.warnings.length ? "has-warn" : ""}>
                <td>
                  <b>{d.file}</b>
                  <div className="muted small">{size(d.size)} · {fmt(d.modified)}{d.md && d.md !== d.file ? ` · 글 ${d.md}${d.md_generated ? " (자동)" : ""}` : ""}{d.ocr ? ` · 이미지 ${d.ocr}쪽은 OCR` : ""}</div>
                </td>
                <td><span className={`rt ${d.kind === "other" ? "rt-test" : "rt-src"}`}>{KIND[d.kind]}</span>{d.set && <div className="muted small">묶음 {d.set}</div>}</td>
                <td>
                  {editing === d.file ? (
                    <span className="tag-edit">
                      <input autoFocus value={tagText} placeholder="예: 데이터 분석, AI 엔지니어" onChange={(e) => setTagText(e.target.value)}
                        onKeyDown={(e) => { if (e.key === "Enter") saveTags(d); if (e.key === "Escape") setEditing(null); }} />
                      <button className="btn small primary" onClick={() => saveTags(d)}>저장</button>
                    </span>
                  ) : (
                    <button className="tag-btn" title="눌러서 직무 태그 바꾸기. 태그가 있으면 이력서로 써요"
                      onClick={() => { setEditing(d.file); setTagText(d.tags.join(", ")); }}>
                      {d.tags.length ? d.tags.map((t) => <span key={t} className="tag">{t}</span>) : <span className="muted small">+ 태그</span>}
                    </button>
                  )}
                </td>
                <td>{d.warnings.length ? d.warnings.map((w) => <div key={w} className="warn-line">{w}</div>) : <span className="ok-line">문제 없음</span>}</td>
                <td className="row-acts">
                  {d.warnings.some((w) => w.includes("새로움") || w.includes("글(.md)이 없음") || w.includes("못 읽음")) && (
                    <button className="btn small" onClick={() => reextract(d)}>글 다시 뽑기</button>
                  )}
                  <button className="btn small ghost" onClick={() => confirm(`${d.file}을 지울까요? 서류 폴더 안 _trash로 옮겨요`) && act("documents.trash", { file: d.file }, `${d.file}을 _trash로 옮겼어요`)}>지우기</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="empty">{st.exists ? "서류 폴더가 비어 있어요" : "아직 서류가 없어요. 위에서 올려 주세요"}</div>
      )}

      {st.documents.length > 0 && <Suggestions ctx={ctx} refresh={sugKey} onApplied={() => { load(); onChanged?.(); }} />}

      {st.missing.length > 0 && (
        <div className="callout warn">
          설정에는 있는데 폴더에 없는 파일: {st.missing.map((m) => `${m.file} (${m.where})`).join(", ")}. 이 파일이 필요한 지원은 “직접 지원”으로 넘어가요
        </div>
      )}
    </>
  );
}
