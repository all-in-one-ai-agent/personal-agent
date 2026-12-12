"""면접 준비 작업 (4번 문서 4장 · 6장, #10 · F-27 · F-28).

메일 처리에서 면접이 저장되면 다음 회차에 이 작업이 문서를 만든다 (메일 처리를 길게 붙잡지 않으려고).
면접 한 건 = 스레드 prep:{interview_id}. 메인 에이전트 → interview_prep 서브에이전트 → write_prep_doc.
"""
from __future__ import annotations

import logging
from typing import Any

from server.config import Settings
from server.db import repo
from server.db.conn import connection
from server.jobs.judge import _final_json, get_agent, thread_id
from server.tools import apply_tools
from server.tools.apply_tools import ApplyRuntime
from server.tracking.usage import AGENT_TASKS, UsageCallback

log = logging.getLogger(__name__)


def prep_queue(limit: int = 20) -> list[dict]:
    """준비 문서가 없고, 지원에 연결됐고, 아직 지나지 않은(또는 일시 미정) 면접. 끝난 지원은 뺀다."""
    with connection() as conn:
        return repo._all(
            conn,
            """select i.id, p.company, p.title, i.interview_type from interviews i
               join applications x on x.id = i.application_id join postings p on p.id = x.posting_id
               where i.prep_doc_file is null and (i.starts_at is null or i.starts_at > now())
                 and coalesce(x.result_status, 'interview') not in ('rejected', 'closed', 'offer_declined', 'accepted')
               order by i.starts_at asc nulls last, i.created_at asc limit %s""",
            (limit,),
        )


def task_message(interview_id: str) -> str:
    return f"작업: interview_prep\n대상 면접 ID: {interview_id}"


def prepare_interview(interview_id: str, rt: ApplyRuntime) -> dict:
    out: dict[str, Any] = {"interview_id": interview_id}
    token = apply_tools.current_apply.set(rt)
    try:
        state = get_agent(rt.settings).invoke(
            {"messages": [{"role": "user", "content": task_message(interview_id)}]},
            config={"configurable": {"thread_id": thread_id("prep", interview_id)},
                    "callbacks": [UsageCallback("other", AGENT_TASKS)], "recursion_limit": 60,
                    "metadata": {"task": "interview_prep", "interview_id": interview_id}},
        )
        out["agent"] = _final_json(state)
    finally:
        apply_tools.current_apply.reset(token)
        rt.sessions.pop(f"prep:{interview_id}", None)
    with connection() as conn:
        row = repo._one(conn, "select prep_doc_file from interviews where id = %s", (interview_id,))
    if row and row["prep_doc_file"]:
        return {**out, "status": "done", "file": row["prep_doc_file"]}
    return {**out, "status": "failed", "reason": "준비 문서를 저장하지 않음"}


def run_prep(rt: ApplyRuntime, limit: int = 5) -> list[dict]:
    from server.jobs.process import retry

    results = []
    for row in prep_queue(limit):
        iid = str(row["id"])
        r = retry(lambda iid=iid: prepare_interview(iid, rt), rt.settings.limits.llm_retries, f"prep {iid}")
        results.append({"interview_id": iid, "company": row["company"], "title": row["title"], **r})
    return results


def make_prep_runtime(settings: Settings, answers_dir=None) -> ApplyRuntime:
    """브라우저 없이 서류 도구만 쓰는 런타임."""
    return ApplyRuntime(settings=settings, source=None, browser=None,
                        answers_dir=settings.path(answers_dir or settings.answers_dir))
