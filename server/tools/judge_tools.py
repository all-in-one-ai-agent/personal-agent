"""판정 도구 구현 (3번 문서 2-1장: get_posting · get_criteria · record_judgment, F-09 · F-10 · F-12).

LLM이 보는 설명(docstring)은 registry.py에 있다. 여기는 동작만.
- 근거 문장이 공고 원문에 글자 그대로 없으면 그 조건을 unknown으로 내린다 (코드 대조)
- 규칙이 판정한 조건은 LLM이 덮어쓰지 못한다
- 전체 판정은 코드가 계산한다
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from typing import Any

from server.db import repo
from server.db.conn import connection
from server.db.repo import err, ok
from server.jobs.collect import CONTROL_BY_VERDICT, STAGE_BY_VERDICT, posting_rule_input
from server.jobs.parse import strip_platform_text
from server.jobs.rule_judge import LLM_CRITERIA, overall, rule_judge

current_model: ContextVar[str | None] = ContextVar("current_judge_model", default=None)

POSTING_FIELDS = ["title", "company", "location", "experience_text", "education_text", "employment_type",
                  "salary_text", "deadline", "apply_method"]
CRITERIA_FIELDS = ["keywords", "regions", "max_experience_years", "min_company_size", "employment_types",
                   "min_salary_manwon", "exclude_companies"]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def posting_view(p: dict) -> dict:
    """LLM에 보여 줄 공고. 플랫폼 문구는 지우고 판정에 필요한 칸만."""
    view = {k: (str(p[k]) if p.get(k) is not None else None) for k in POSTING_FIELDS}
    summary = (p.get("raw") or {}).get("summary") or {}
    view["company_size_text"] = summary.get("사원수")
    view["detail_text"] = strip_platform_text(p.get("detail_text")) or ""
    return view


def quote_in_posting(quote: str | None, p: dict) -> bool:
    if not quote or not _norm(quote):
        return False
    corpus = _norm(" ".join(v for v in posting_view(p).values() if v))
    return _norm(quote) in corpus


def get_posting(posting_id: str) -> dict:
    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
    if not p:
        return err("NOT_FOUND", f"공고 없음 {posting_id}")
    return ok({"posting_id": posting_id, **posting_view(p)})


def get_criteria() -> dict:
    with connection() as conn:
        c = repo.get_active_criteria(conn)
    if not c:
        return err("NEEDS_USER", "활성 지원 조건이 없다")
    return ok({"version": c["version"], **{k: c[k] for k in CRITERIA_FIELDS}})


def record_judgment(posting_id: str, items: list[dict[str, Any]]) -> dict:
    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
        criteria = repo.get_active_criteria(conn)
        if not p:
            return err("NOT_FOUND", f"공고 없음 {posting_id}")
        if not criteria:
            return err("NEEDS_USER", "활성 지원 조건이 없다")

        rule = rule_judge(posting_rule_input(p), criteria)
        allowed = set(rule["remaining"]) or set(LLM_CRITERIA)
        llm_items, ignored, downgraded = {}, [], []
        for it in items or []:
            c = it.get("criterion")
            if c not in allowed:
                ignored.append(c)  # 규칙이 정한 조건 · 모르는 조건은 덮어쓰지 않음
                continue
            result = it.get("result")
            if result not in ("met", "violated", "unknown"):
                return err("INVALID", f"{c}: result는 met | violated | unknown")
            quote = it.get("evidence_quote") or None
            reason = str(it.get("reason") or "").strip() or "이유 없음"
            verified = quote_in_posting(quote, p)
            if result in ("met", "violated") and not verified:
                downgraded.append(c)
                reason = f"{reason} (근거 문장이 원문에 없어 정보 없음으로 내림)"
                result = "unknown"
            llm_items[c] = {"criterion": c, "result": result, "method": "llm", "reason": reason,
                            "evidence_quote": quote if verified else None, "evidence_verified": verified}
        missing = [c for c in allowed if c not in llm_items]
        if missing:
            return err("INVALID", f"남은 조건이 빠졌다: {missing}")

        all_items = rule["items"] + list(llm_items.values())
        verdict = overall([i["result"] for i in all_items])
        repo.save_judgment(conn, posting_id, criteria["version"], verdict, "llm", all_items, model=current_model.get())
        repo.set_posting_stage(conn, posting_id, STAGE_BY_VERDICT[verdict])
    return ok({"verdict": verdict, "control": CONTROL_BY_VERDICT.get(verdict), "downgraded": downgraded, "ignored": ignored})
