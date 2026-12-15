"""서류 분석 작업 (#33, F-01 · F-02 · F-33). 4번 문서 4장 · 6장.

앱에서 서류를 올리거나 '서류로 설정 채우기'를 누르면 돈다. 스레드 docs:analysis.
1. 원본(PDF · docx)에 글(.md)이 없거나 원본이 더 새로우면 먼저 글을 뽑는다 (이미지 쪽은 PC 안 OCR)
2. 메인 에이전트 → doc_analysis 서브에이전트 → record_document_analysis (제안 파일에만 쓴다)
3. 코드가 프로필 주소의 시 · 도를 지역 제안으로 덧붙인다 (서류에 희망 근무지가 없을 때. LLM을 거치지 않는다)
실제 설정은 사용자가 앱에서 고른 것만 바뀐다 (analysis_tools.apply_suggestions).
"""
from __future__ import annotations

import logging
from typing import Any

from server import documents
from server.config import Settings
from server.jobs.judge import _final_json, get_agent, thread_id
from server.jobs.prep import make_prep_runtime
from server.tools import analysis_tools, apply_tools
from server.tracking.usage import AGENT_TASKS, UsageCallback

log = logging.getLogger(__name__)

TASK = "작업: doc_analysis\n대상: 사용자 서류 폴더 전체"


def prepare_texts(settings: Settings) -> list[dict]:
    """글이 없거나 낡은 원본의 .md를 다시 만든다. 직접 쓴 .md는 건드리지 않는다."""
    folder = documents.doc_folder(settings)
    out = []
    if not folder.is_dir():
        return out
    for p in sorted(folder.iterdir()):
        if not p.is_file() or p.suffix.lower() not in documents.TEXT_EXTS:
            continue
        md = p.with_suffix(".md")
        if md.is_file() and not documents._is_generated(md):
            continue
        if not md.is_file() or p.stat().st_mtime > md.stat().st_mtime + 1:
            r = documents.write_md(p)
            out.append({"file": p.name, "md": r.get("md"), "ocr_pages": r.get("ocr_pages", 0), "text_ok": r.get("text_ok")})
    return out


def _current_regions() -> list[str] | None:
    try:
        from server.db import repo
        from server.db.conn import connection

        with connection() as conn:
            return (repo.get_active_criteria(conn) or {}).get("regions")
    except Exception:  # noqa: BLE001 (DB 없이 돌릴 때)
        return None


def analyze_documents(settings: Settings, invoke=None) -> dict:
    """invoke: 테스트에서 에이전트 대신 끼우는 함수 (메시지 → 상태)."""
    data = analysis_tools.empty_suggestions()
    analysis_tools.save_suggestions(settings, data)
    out: dict[str, Any] = {}
    try:
        out["prepared"] = prepare_texts(settings)
        rt = make_prep_runtime(settings)
        token = apply_tools.current_apply.set(rt)
        try:
            msg = {"messages": [{"role": "user", "content": TASK}]}
            if invoke is not None:
                state = invoke(msg)
            else:
                state = get_agent(settings).invoke(msg, config={
                    "configurable": {"thread_id": thread_id("docs", "analysis")},
                    "callbacks": [UsageCallback("other", AGENT_TASKS)], "recursion_limit": 40,
                    "metadata": {"task": "doc_analysis"}})
            out["agent"] = _final_json(state)
        finally:
            apply_tools.current_apply.reset(token)
    except Exception as e:  # noqa: BLE001 (실패를 제안 파일에 남겨 앱이 보여 준다)
        log.exception("서류 분석 실패")
        data = analysis_tools.load_suggestions(settings) or data
        data.update(status="failed", error=f"{type(e).__name__}: {e}"[:300], finished_at=analysis_tools._now())
        analysis_tools.save_suggestions(settings, data)
        return {**out, "status": "failed", "error": data["error"]}

    data = analysis_tools.load_suggestions(settings) or data
    if not (data["resumes"] or data["portfolio_sets"] or data["criteria"]):
        data.update(status="failed", error="분석 결과를 저장하지 않음", finished_at=analysis_tools._now())
        analysis_tools.save_suggestions(settings, data)
        return {**out, "status": "failed", "error": data["error"]}
    analysis_tools.add_keywords_from_resumes(data)
    analysis_tools.add_profile_region(settings, data, _current_regions())
    data.update(status="done", finished_at=analysis_tools._now())
    analysis_tools.save_suggestions(settings, data)
    return {**out, "status": "done", "counts": {k: len(data[k]) for k in ("resumes", "portfolio_sets", "criteria")}}
