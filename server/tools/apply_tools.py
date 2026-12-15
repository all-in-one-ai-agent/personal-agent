"""사람인 즉시지원 도구 구현 (3번 문서 2장, #7 · F-14 · F-15 · F-17 · F-19 · F-20 · N-03 · N-13).

LLM이 보는 설명(docstring)은 registry.py에 있다. 여기는 동작만.
- 지원서 화면은 코드(server/jobs/apply.py)가 열어 둔다. 도구는 열린 지원서 세션(ApplySession)을 쓴다
- 브라우저 조작은 전부 브라우저 전용 스레드에서 (server/adapters/browser.py)
- 서류는 이름 · 연락처 · 주소 · 생년월일을 [profile.키]로 가려서 돌려준다 (F-33)
- 서술형 칸에는 draft_answers 검사를 통과한 답만 들어간다. LLM이 직접 문장을 넣는 경로는 없다
- submit_application은 control_gate를 먼저 부른다 (N-03)
"""
from __future__ import annotations

import json
import re
import uuid
import zipfile
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from server.config import ROOT, Settings
from server.control.gate import Control, GateInput, control_gate
from server.db import repo
from server.db.conn import connection
from server.db.repo import ok
from server.documents import ORIGINAL_EXTS, doc_folder, load_index  # noqa: F401 (ORIGINAL_EXTS · doc_folder는 다른 모듈도 여기서 가져감)
from server.tools.judge_tools import posting_view

MASK_KEYS = ("name", "name_en", "phone", "email", "home_address", "birth_date")  # 서류에서 가리는 개인 값
AGENT_APPROVAL_KINDS = {"no_resume_match", "ambiguous_posting"}
SUBMIT_APPROVAL_KINDS = ("first_site_submit", "submit_ready")
# 지원서에 들어가면 안 되는 에이전트 메모 (12/14 SK: "Isaac Sim ... 경험은 서류에 없습니다"가 경력기술서에 들어감)
META_NOTE = re.compile(r"서류에\s*(없|나와\s*있지\s*않|기재되어\s*있지\s*않)|이력서에\s*(없|나와\s*있지\s*않)|근거(가|는)?\s*없"
                       r"|확인(할\s*수|되지)\s*(없|않)|자료에\s*없|정보가\s*없")
MAX_DRAFT_ATTEMPTS = 2  # 같은 칸에서 근거 검사에 두 번 막히면 수동 지원 (5번 문서 4장)
EM_DASH = ("—", "―")


def fail(code: str, message: str, data: Any = None) -> dict:
    return {"ok": False, "data": data, "error": {"code": code, "message": message}}


@dataclass
class ApplySession:
    posting_id: str
    external_id: str
    company: str
    title: str
    snapshot: dict
    resume: dict | None = None                         # {file, title, reason}
    answers: dict[str, dict] = field(default_factory=dict)   # 칸 ref → {answer_id, question, text, sources}
    attempts: dict[str, int] = field(default_factory=dict)
    last_submit: dict | None = None                    # 마지막 submit_application 결과 (작업이 결과를 정할 때 씀)
    ext: dict = field(default_factory=dict)            # 외부 지원(#9) 상태: 호출 수 · 시작 시각 · 로그인 화면 · 흐름 칸 등


@dataclass
class ApplyRuntime:
    settings: Settings
    source: Any                 # JobSource (지원서 메서드 구현체)
    browser: Any                # BrowserThread
    answers_dir: Path
    sessions: dict[str, ApplySession] = field(default_factory=dict)
    verify_model: Any = None    # 검사 모델 (테스트에서 바꿔 끼운다)
    external: Any = None        # ExternalSite (홈페이지 지원 공고, #9)
    active: str | None = None   # 지금 브라우저 도구가 다루는 공고 ID (외부 지원)
    notify: Any = None          # 앱 알림 (kind, data). core가 넣는다. 외부 사이트 로그인 대기 알림에 쓴다 (#11)


current_apply: ContextVar[ApplyRuntime | None] = ContextVar("current_apply", default=None)


def _rt() -> ApplyRuntime:
    rt = current_apply.get()
    if rt is None:
        raise RuntimeError("지원 세션 밖에서 지원 도구를 불렀다")
    return rt


def _session(posting_id: str) -> ApplySession | dict:
    s = _rt().sessions.get(posting_id)
    return s if s else fail("NO_FORM", "이 공고의 지원서가 열려 있지 않다")


# ------------------------------------------------------------------ 서류
# 폴더 위치 · 태그 · 묶음은 server/documents.py가 맡는다 (#31: 서류 폴더의 agent_documents.yaml을 매번 읽음, 없으면 config.yaml)


def resume_files(settings: Settings) -> dict[str, list[str]]:
    """직무 태그가 붙은 서류 = 이력서."""
    return load_index(settings)["tags"]


def original_file(settings: Settings, file: str) -> Path | str:
    """지원서에 올릴 원본. .md는 에이전트가 읽는 글이므로 같은 이름의 원본(PDF 등)으로 바꾼다. 없으면 이유 글."""
    folder = doc_folder(settings).resolve()
    p = (folder / file).resolve()
    if p.parent != folder:
        return f"서류 폴더 밖 파일: {file}"
    if p.suffix.lower() == ".md":
        for ext in ORIGINAL_EXTS:
            if (o := p.with_suffix(ext)).is_file():
                return o
        return f"{file}의 원본 파일(PDF 등)이 없다. .md는 올리지 않는다. status=manual, reason=NEEDS_USER"
    if p.suffix.lower() not in ORIGINAL_EXTS or not p.is_file():
        return f"서류 폴더에 없는 파일: {file}. list_documents의 파일만"
    return p


def portfolio_files(settings: Settings, resume_file: str) -> tuple[str, list[Path]] | str:
    """고른 이력서에 맞는 포트폴리오 묶음 (documents.portfolio_sets). (zip 이름, 원본 경로들) 또는 이유 글."""
    for name, spec in load_index(settings)["portfolio_sets"].items():
        if resume_file in (spec.get("resumes") or []):
            paths = []
            for f in spec.get("files") or []:
                p = original_file(settings, f)
                if isinstance(p, str):
                    return p
                paths.append(p)
            if not paths:
                return f"포트폴리오 묶음 '{name}'에 파일이 없다"
            return spec.get("zip") or f"{name}.zip", paths
    return f"{resume_file}에 맞는 포트폴리오 묶음이 설정(documents.portfolio_sets)에 없다. 포트폴리오 칸이 필수면 status=manual"


def zip_files(settings: Settings, name: str, paths: list[Path]) -> Path:
    """한 파일만 받는 칸에 올릴 zip. 서류 원본은 건드리지 않고 업로드용 폴더에 만든다."""
    out_dir = Path(settings.capture_dir) if Path(settings.capture_dir).is_absolute() else ROOT / settings.capture_dir
    out = out_dir / "uploads" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in paths:
            z.write(p, arcname=p.name)
    return out


def split_sections(text: str) -> list[tuple[int, str, str]]:
    """마크다운 제목 단위 (level, 제목, 본문). 본문에는 하위 제목까지 들어간다."""
    lines = text.splitlines()
    heads = [(i, len(m.group(1)), m.group(2).strip()) for i, line in enumerate(lines)
             if (m := re.match(r"^(#{1,6})\s+(.*)$", line))]
    out = []
    for n, (i, level, title) in enumerate(heads):
        end = next((j for j, lv, _ in heads[n + 1:] if lv <= level), len(lines))
        out.append((level, title, "\n".join(lines[i:end]).strip()))
    return out


def find_section(text: str, section: str) -> str | None:
    sec = section.strip().lstrip("#").strip()
    secs = [s for s in split_sections(text) if s[0] > 1]  # 맨 위 문서 제목은 빼고
    for pred in (lambda t: t == sec, lambda t: t.startswith(sec), lambda t: sec in t):
        hit = next((body for _, t, body in secs if pred(t)), None)
        if hit:
            return hit
    return None


def mask_private(text: str, settings: Settings) -> str:
    values = settings.profile_values()
    for k in MASK_KEYS:
        v = values.get(k)
        if v and len(str(v)) >= 2:
            text = text.replace(str(v), f"[profile.{k}]")
            if k in ("name", "name_en"):    # OCR 글은 글자 사이에 빈칸 · 줄바꿈이 끼기도 한다 (#33)
                chars = [re.escape(ch) for ch in str(v) if not ch.isspace()]
                text = re.sub(r"\s*".join(chars), f"[profile.{k}]", text)
    text = re.sub(r"\b01[0-9]-?\d{3,4}-?\d{4}\b", "[profile.phone]", text)
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[profile.email]", text)


def _read_doc(settings: Settings, file: str) -> str | None:
    folder = doc_folder(settings)
    p = (folder / file).resolve()
    if p.parent != folder.resolve() or not p.is_file():
        return None
    return p.read_text(encoding="utf-8")


def list_documents() -> dict:
    s = _rt().settings
    tags = resume_files(s)
    docs = []
    for p in sorted(doc_folder(s).glob("*.md")):
        secs = [t for lv, t, _ in split_sections(p.read_text(encoding="utf-8")) if lv > 1]
        orig = next((p.stem + e for e in ORIGINAL_EXTS if p.with_suffix(e).is_file()), None)
        docs.append({"file": p.name, "resume": p.name in tags, "tags": tags.get(p.name, []), "sections": secs, "original": orig})
    return ok({"documents": docs})


def read_document(file: str, section: str | None = None) -> dict:
    s = _rt().settings
    text = _read_doc(s, file)
    if text is None:
        return fail("NOT_FOUND", f"서류가 없다: {file}")
    if not section:
        return ok({"file": file, "sections": [t for lv, t, _ in split_sections(text) if lv > 1],
                   "note": "section을 골라 다시 부른다"})
    body = find_section(text, section)
    if body is None:
        return fail("NOT_FOUND", f"{file}에 '{section}' 부분이 없다")
    return ok({"file": file, "section": section, "text": mask_private(body, s)})


def answer_table(settings: Settings) -> dict:
    if settings.answers_file:
        data = yaml.safe_load((ROOT / settings.answers_file).read_text(encoding="utf-8")) or {}
        return data.get("answers", data)
    return dict(settings.answers)


def get_answer_table() -> dict:
    return ok({"answers": answer_table(_rt().settings)})


# ------------------------------------------------------------------ 이력서 · 지원서
def choose_resume(posting_id: str, file: str, reason: str) -> dict:
    rt = _rt()
    sess = _session(posting_id)
    if isinstance(sess, dict):
        return sess
    if file not in resume_files(rt.settings):
        return fail("INVALID", f"이력서가 아니다: {file}. list_documents에서 resume=true인 파일만")
    title = (rt.settings.documents.get("site_resumes") or {}).get(file)
    if not title:
        return fail("NO_SITE_RESUME", f"{file}에 맞는 사이트 등록 이력서가 설정에 없다")
    if not sess.ext:  # 사람인 지원서: 사이트 이력서를 다시 고른다. 외부 지원은 browser_upload로 파일을 붙인다
        rt.browser.call(rt.source.select_resume, title)
    sess.resume = {"file": file, "title": title, "reason": reason.strip()[:300]}
    save_state(rt, sess)
    return ok({"file": file, "site_resume": title})


def snapshot_view(sess: ApplySession) -> dict:
    fields = []
    for f in sess.snapshot["fields"]:
        v = {k: f[k] for k in ("ref", "kind", "label", "char_limit", "options") if f.get(k) is not None}
        if f["kind"] == "essay":
            v["answer_id"] = (sess.answers.get(f["ref"]) or {}).get("answer_id")
        elif f["kind"] == "resume":
            v["chosen"] = sess.resume["file"] if sess.resume else None
            v.pop("options", None)
        elif f["kind"].startswith("consent"):
            v["note"] = "제출 때 코드가 필수 동의만 체크한다"
        elif f["kind"] == "select":
            v["note"] = "지원부문. 비워 둔다"
        elif f["kind"] == "unknown":
            v["note"] = "처음 보는 칸. status=manual로 끝낸다"
        fields.append(v)
    return {"posting_id": sess.posting_id, "fields": fields, "attachments": sess.snapshot.get("attachments", [])}


def get_form_snapshot(posting_id: str) -> dict:
    rt = _rt()
    sess = _session(posting_id)
    if isinstance(sess, dict):
        return sess
    snap = rt.browser.call(rt.source.form_snapshot)
    sess.snapshot = snap
    return ok(snapshot_view(sess))


# ------------------------------------------------------------------ 서술형 검사 (F-19)
NUM = re.compile(r"\d+(?:[.,]\d+)*")
LATIN = re.compile(r"[A-Za-z][A-Za-z0-9+#]*(?:[/.\-][A-Za-z0-9+#]+)*")


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?。])\s+|\n+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _squash(t: str) -> str:
    return re.sub(r"\s+", "", t).lower()


def code_check(sentence: str, evidence: str) -> str | None:
    """숫자 · 영문 고유명사(기술 · 도구 이름)가 근거에 글자 그대로 있는지. 없으면 이유."""
    ev = _squash(evidence)
    for n in NUM.findall(sentence):
        if n.replace(",", "") not in ev.replace(",", ""):
            return f"숫자 '{n}'이 근거에 없음"
    for w in LATIN.findall(sentence):
        if w.lower() not in ev:
            return f"'{w}'이(가) 근거에 없음"
    return None


def resolve_sources(rt: ApplyRuntime, sess: ApplySession, sources: list[str]) -> tuple[str, list[str]]:
    """근거 목록 → 근거 글. 'file#부분', 'answers.yaml', '공고'. 못 찾은 것은 따로 돌려준다."""
    texts, missing = [], []
    for src in sources or []:
        src = str(src).strip()
        if src in ("answers.yaml", "답변표"):
            texts.append(yaml.safe_dump(answer_table(rt.settings), allow_unicode=True))
            continue
        if src in ("공고", "posting"):
            continue  # 공고는 항상 근거에 들어간다
        file, _, section = src.partition("#")
        text = _read_doc(rt.settings, file.strip())
        body = (find_section(text, section) if section else text) if text else None
        if body is None:
            missing.append(src)
        else:
            texts.append(mask_private(body, rt.settings))
    with connection() as conn:
        p = repo.get_posting(conn, sess.posting_id)
    pv = posting_view(p) if p else {}
    texts.append("\n".join(str(v) for v in pv.values() if v))
    return "\n\n".join(texts), missing


def _verify_prompt() -> str:
    return (ROOT / "server" / "prompts" / "verify_answer.md").read_text(encoding="utf-8")


def llm_verify(rt: ApplyRuntime, sentences: list[str], evidence: str) -> list[dict]:
    """검사 모델(가벼운 모델)이 문장마다 supported · unsupported · neutral (5번 문서 8-1장)."""
    from server.tracking.usage import UsageCallback

    model = rt.verify_model
    if model is None:
        from server.agents.factory import make_model

        model = rt.verify_model = make_model(rt.settings.models.light, max_tokens=4096)
    prompt = (_verify_prompt().replace("{sentences}", json.dumps(list(enumerate(sentences)), ensure_ascii=False))
              .replace("{sources}", evidence))
    res = model.invoke(prompt, config={"callbacks": [UsageCallback("verify_answer")]})
    content = res.content if isinstance(res.content, str) else " ".join(
        c.get("text", "") for c in res.content if isinstance(c, dict))
    out = []
    for m in re.finditer(r"\{[^{}]*\}", content):  # 잘린 출력이어도 완성된 항목은 쓴다 (모자라면 검사 실패로 처리)
        try:
            out.append(json.loads(m.group(0)))
        except json.JSONDecodeError:
            continue
    if not out:
        raise ValueError("검사 결과 JSON 없음")
    return out


def draft_answers(posting_id: str, answers: list[dict]) -> dict:
    rt = _rt()
    sess = _session(posting_id)
    if isinstance(sess, dict):
        return sess
    essays = {f["ref"]: f for f in sess.snapshot["fields"] if f["kind"] == "essay"}
    style = {"no_em_dash": True} | rt.settings.writing_style
    if not answers:
        return fail("INVALID", "answers가 비었다")
    saved, rejected = [], []
    for a in answers:
        ref, text = str(a.get("field", "")).strip(), str(a.get("text", "")).strip()
        if ref not in essays:
            return fail("INVALID", f"서술형 칸이 아니다: {ref}. get_form_snapshot의 kind=essay ref만")
        if sess.attempts.get(ref, 0) >= MAX_DRAFT_ATTEMPTS:
            return fail("LIMIT", f"{ref}는 두 번 막혔다. status=manual로 끝낸다")
        limit = essays[ref].get("char_limit") or style.get("max_chars")
        problems = []
        if not text:
            problems.append({"index": None, "sentence": "", "reason": "빈 답", "by": "code"})
        if limit and len(text) > int(limit):
            problems.append({"index": None, "sentence": "", "reason": f"{len(text)}자 > {limit}자", "by": "code"})
        for s_ in split_sentences(text):
            if META_NOTE.search(s_):
                problems.append({"index": None, "sentence": s_, "by": "code",
                                 "reason": "지원서에 넣지 않는 메모 문장. 없는 경험은 쓰지 말고 문장째 뺀다"})
        if style.get("no_em_dash") and any(d in text for d in EM_DASH):
            problems.append({"index": None, "sentence": "", "reason": "엠대시 사용", "by": "code"})
        evidence, missing = resolve_sources(rt, sess, a.get("sources") or [])
        if missing:
            problems.append({"index": None, "sentence": "", "reason": f"근거를 찾을 수 없음: {', '.join(missing)}", "by": "code"})
        sentences = split_sentences(text)
        verdicts: list[dict] = []
        if not problems:
            # 1단계: 숫자 · 영문 이름 코드 대조. 통과한 문장만 2단계 LLM 검사
            to_llm = []
            for i, s in enumerate(sentences):
                why = code_check(s, evidence)
                if why:
                    problems.append({"index": i, "sentence": s, "reason": why, "by": "code"})
                else:
                    to_llm.append((i, s))
            if to_llm and not problems:
                try:
                    out = llm_verify(rt, [s for _, s in to_llm], evidence)
                except Exception as e:  # noqa: BLE001
                    return fail("TRANSIENT", f"검사 모델 오류: {type(e).__name__}")
                for v in out:
                    k = int(v.get("index", -1))
                    if 0 <= k < len(to_llm):
                        i, s = to_llm[k]
                        verdicts.append({"index": i, "verdict": v.get("verdict"), "reason": v.get("reason")})
                        if v.get("verdict") == "unsupported":
                            problems.append({"index": i, "sentence": s, "reason": v.get("reason"), "by": "llm"})
                if len(verdicts) < len(to_llm):
                    problems.append({"index": None, "sentence": "", "reason": "검사 결과가 모자람", "by": "code"})
        if problems:
            sess.attempts[ref] = sess.attempts.get(ref, 0) + 1
            rejected.append({"field": ref, "attempt": sess.attempts[ref], "problems": problems})
            log_answer(rt, sess, ref, essays[ref]["label"], text, a.get("sources") or [], verdicts, problems)
            continue
        answer_id = f"ans_{uuid.uuid4().hex[:10]}"
        sess.answers[ref] = {"answer_id": answer_id, "question": essays[ref]["label"], "text": text,
                             "sources": a.get("sources") or [], "verdicts": verdicts}
        log_answer(rt, sess, ref, essays[ref]["label"], text, a.get("sources") or [], verdicts, [])
        saved.append({"field": ref, "answer_id": answer_id, "chars": len(text)})
    save_state(rt, sess)
    if rejected:
        return fail("UNSUPPORTED", "근거 없는 문장이 있다. 그 문장을 빼거나 근거 있는 문장으로 바꿔 한 번만 다시 저장한다",
                    {"saved": saved, "rejected": rejected})
    return ok({"saved": saved})


# ------------------------------------------------------------------ 로컬 저장 (answers/{posting_id}.json)
def state_path(rt: ApplyRuntime, posting_id: str) -> Path:
    return rt.answers_dir / f"{posting_id}.json"


def load_state(rt: ApplyRuntime, posting_id: str) -> dict:
    p = state_path(rt, posting_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_state(rt: ApplyRuntime, sess: ApplySession) -> None:
    """검증된 답 · 고른 이력서를 로컬 파일에. 승인 뒤 다시 할 때 그대로 쓴다 (4번 문서 3장). DB에는 본문을 넣지 않는다."""
    rt.answers_dir.mkdir(parents=True, exist_ok=True)
    data = load_state(rt, sess.posting_id)
    data.update({"posting_id": sess.posting_id, "company": sess.company, "title": sess.title,
                 "resume": sess.resume, "answers": sess.answers})
    state_path(rt, sess.posting_id).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def log_answer(rt: ApplyRuntime, sess: ApplySession, ref: str, question: str, text: str, sources: list,
               verdicts: list, problems: list) -> None:
    """검사 이력 (채점 · 사람 확인용). 막힌 초안도 남긴다."""
    rt.answers_dir.mkdir(parents=True, exist_ok=True)
    data = load_state(rt, sess.posting_id)
    data.setdefault("history", []).append({"field": ref, "question": question, "text": text, "sources": sources,
                                           "verdicts": verdicts, "problems": problems})
    state_path(rt, sess.posting_id).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


# ------------------------------------------------------------------ 승인 · 제출
def request_approval(kind: str, ref_id: str, summary: str) -> dict:
    if kind not in AGENT_APPROVAL_KINDS:
        return fail("INVALID", f"에이전트가 올릴 수 있는 승인: {', '.join(sorted(AGENT_APPROVAL_KINDS))}")
    with connection() as conn:
        p = repo.get_posting(conn, ref_id)
        if not p:
            return fail("NOT_FOUND", "공고가 없다")
        a = repo.create_approval(conn, kind, summary.strip()[:300], posting_id=ref_id)
        repo.set_posting_stage(conn, ref_id, "passed")  # 승인 대기 중에는 지원 대기열에서 빠진다
    return ok({"control": "approval", "status": "approval_pending", "approval_id": str(a["id"])})


def approved_submit(conn, posting_id: str) -> dict | None:
    return repo._one(
        conn,
        """select * from approvals where posting_id = %s and kind = any(%s) and status = 'approved'
           order by decided_at desc limit 1""",
        (posting_id, list(SUBMIT_APPROVAL_KINDS)),
    )


def _ready(sess: ApplySession, settings: Settings) -> str | None:
    unknown = [f["label"] for f in sess.snapshot["fields"] if f["kind"] == "unknown"]
    if unknown:
        return f"처음 보는 칸: {', '.join(unknown)}"
    if len(resume_files(settings)) > 1 and not sess.resume:
        return "이력서를 아직 고르지 않았다 (choose_resume)"
    missing = [f["ref"] for f in sess.snapshot["fields"] if f["kind"] == "essay" and f["ref"] not in sess.answers]
    if missing:
        return f"검사를 통과한 답이 없는 서술형: {', '.join(missing)}"
    return None


def submit_application(posting_id: str) -> dict:
    res = _submit(posting_id)
    sess = _rt().sessions.get(posting_id)
    if sess is not None and res.get("ok"):
        sess.last_submit = res["data"]
    return res


def _submit(posting_id: str) -> dict:
    rt = _rt()
    sess = _session(posting_id)
    if isinstance(sess, dict):
        return sess
    not_ready = _ready(sess, rt.settings)
    if not_ready:
        code = "MANUAL_REQUIRED" if not_ready.startswith("처음 보는 칸") else "NOT_READY"
        return fail(code, not_ready)
    snap = sess.snapshot

    # 통제 함수 (N-03). 입력은 전부 DB에서 읽는다
    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
        src = repo._one(conn, "select status from sources where id = %s", (p["source_id"],))
        st = repo.get_app_settings(conn)
        existing = repo.get_application_by_posting(conn, posting_id)
        approval = approved_submit(conn, posting_id)
        gate = control_gate(GateInput(
            action="submit_application",
            source_status=(src or {}).get("status", "active"),
            run_state=st["run_state"],
            already_applied=bool(existing and existing["submit_status"] != "failed"),
            site_approved=not rt.settings.first_site_approval or repo.is_site_approved(conn, snap["site_key"], snap["flow_signature"]),
            auto_submit=st["auto_submit"],
            approved_now=approval is not None,
        ))
        base = {"control": gate.control.value, "rule": gate.rule, "reason": gate.reason}
        if gate.control in (Control.STOP, Control.HOLD):
            repo.set_posting_stage(conn, posting_id, "passed")
            return ok({**base, "status": "held" if gate.control == Control.HOLD else "stopped"})
        if gate.control == Control.SILENT:
            return ok({**base, "status": "silent"})
        if gate.control == Control.APPROVAL:
            kind = "first_site_submit" if gate.rule == 5 else "submit_ready"
            pending = repo._one(conn, "select id from approvals where posting_id = %s and kind = any(%s) and status = 'pending'",
                                (posting_id, list(SUBMIT_APPROVAL_KINDS)))
            if pending:
                aid = pending["id"]
            else:
                a = repo.create_approval(
                    conn, kind, f"{sess.company} '{sess.title}' 제출 승인 필요 ({gate.reason})", posting_id=posting_id,
                    payload={"site_key": snap["site_key"], "flow_signature": snap["flow_signature"],
                             "resume_file": (sess.resume or {}).get("file"), "essays": sorted(sess.answers)})
                aid = a["id"]
            repo.set_posting_stage(conn, posting_id, "passed")
            return ok({**base, "status": "approval_pending", "approval_id": str(aid)})

        # 자동 실행: 제출 기록(submitting)을 먼저 만든다 (N-13)
        resume = sess.resume or {}
        created = repo.create_submitting(conn, posting_id, resume.get("file"), resume.get("reason"))
        if not created["ok"]:
            return ok({**base, "control": "silent", "status": "silent", "reason": created["error"]["message"]})
        app_id = str(created["data"]["id"])

    filled = {"resume": resume.get("file"),
              "essays": {ref: a["answer_id"] for ref, a in sess.answers.items()},
              "consents": [f["label"] for f in snap["fields"] if f["kind"] == "consent_required"]}
    consent_refs = [f["ref"] for f in snap["fields"] if f["kind"] == "consent_required"]
    try:
        res = rt.browser.call(rt.source.submit, {ref: a["text"] for ref, a in sess.answers.items()}, consent_refs)
    except Exception as e:  # noqa: BLE001 (제출 단계는 재시도하지 않는다: needs_check)
        res = {"page": "exception", "message": f"{type(e).__name__}: {e}"[:200]}
    try:
        applied = rt.browser.call(rt.source.verify_applied, sess.external_id)
    except Exception:  # noqa: BLE001
        applied = False

    with connection() as conn:
        if applied:
            status, reason, stage = "submitted", None, "done"
        elif res.get("page") == "form_error":
            status, reason, stage = "failed", res.get("message"), "done"
        else:
            status, reason, stage = "needs_check", res.get("message") or "지원 현황에서 확인 안 됨", "applying"
        repo.mark_application(conn, app_id, status, reason=reason, filled_fields=filled)
        repo.set_posting_stage(conn, posting_id, stage)
        if applied and approval:
            repo.approve_site(conn, snap["site_key"], snap["flow_signature"], str(approval["id"]))
    return ok({**base, "status": status, "application_id": app_id, "reason": reason or base["reason"],
               "ad_closed": res.get("ad_closed"), "bulk_closed": res.get("bulk_closed")})
