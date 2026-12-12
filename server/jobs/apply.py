"""사람인 즉시지원 작업 (4번 문서 2장 · 3장 · 8장, #7).

공고 한 건 = 스레드 posting:{id}.
코드가 지원서를 연다 → 메인 에이전트 → apply 서브에이전트(이력서 · 서술형 · 제출) → 코드가 DB를 보고 결과를 정한다.
승인 뒤 다시 할 때 이력서 · 검증된 답이 로컬 파일에 다 있으면 LLM 없이 바로 제출한다.
"""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from server.adapters.job_source import LayoutChanged, LoginRequired, SourceBlocked
from server.config import ROOT, Settings
from server.db import repo
from server.db.conn import connection
from server.jobs.judge import _final_json, get_agent, thread_id
from server.tools import apply_tools
from server.tools.apply_tools import ApplyRuntime, ApplySession
from server.tracking.usage import AGENT_TASKS, UsageCallback

log = logging.getLogger(__name__)

def make_runtime(settings: Settings, source: Any, browser: Any, answers_dir: str | Path | None = None,
                 external: Any = None) -> ApplyRuntime:
    d = Path(answers_dir or settings.answers_dir)
    return ApplyRuntime(settings=settings, source=source, browser=browser, answers_dir=d if d.is_absolute() else ROOT / d,
                        external=external)


def apply_queue(conn, limit: int = 50, methods: tuple[str, ...] = ("platform", "homepage")) -> list[dict]:
    """지원 대기열: 승인받은 공고 먼저 → 마감 임박순 → 수집순. 승인 대기 · 기록 있는 공고는 뺀다 (4번 문서 6장)."""
    return repo._all(
        conn,
        """select p.* from postings p
           where p.stage = 'passed' and p.apply_method = any(%s)
             and not exists (select 1 from approvals a where a.posting_id = p.id and a.status = 'pending')
             and not exists (select 1 from applications x where x.posting_id = p.id and x.submit_status <> 'failed')
           order by exists (select 1 from approvals a where a.posting_id = p.id and a.status = 'approved'
                             and a.kind = any(%s)) desc,
                    p.deadline asc nulls last, p.collected_at asc
           limit %s""",
        (list(methods), list(apply_tools.SUBMIT_APPROVAL_KINDS), limit),
    )


def task_message(posting_id: str, method: str = "platform") -> str:
    return f"작업: apply\n대상 공고 ID: {posting_id}\n지원 방식: {method}"


def _outcome(posting_id: str) -> dict:
    with connection() as conn:
        app = repo.get_application_by_posting(conn, posting_id)
        pending = repo._one(conn, "select id, kind from approvals where posting_id = %s and status = 'pending' "
                                  "order by requested_at desc limit 1", (posting_id,))
    return {"application": app, "pending": pending}


def _restore(rt: ApplyRuntime, sess: ApplySession) -> None:
    """승인 뒤 다시 할 때: 고른 이력서와 같은 질문의 검증된 답을 로컬 파일에서 다시 쓴다."""
    state = apply_tools.load_state(rt, sess.posting_id)
    essays = {f["ref"]: f["label"] for f in sess.snapshot["fields"] if f["kind"] == "essay"}
    for ref, a in (state.get("answers") or {}).items():
        if essays.get(ref) == a.get("question"):
            sess.answers[ref] = a
    r = state.get("resume")
    if r and r.get("file") in apply_tools.resume_files(rt.settings):
        rt.browser.call(rt.source.select_resume, r["title"])
        sess.resume = r


def open_session(rt: ApplyRuntime, posting_id: str) -> ApplySession:
    """지원서를 열고 세션을 등록한다 (테스트에서도 쓴다). 어댑터 예외는 그대로 올린다."""
    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
    snap = rt.browser.call(rt.source.open_apply_form, p["external_id"])
    sess = ApplySession(posting_id, p["external_id"], p["company"], p["title"], snap)
    rt.sessions[posting_id] = sess
    return sess


def apply_posting(posting_id: str, rt: ApplyRuntime) -> dict:
    """공고 한 건 지원. 돌려주는 status: submitted · needs_check · failed · manual · approval_pending · held · stopped · silent."""
    settings = rt.settings
    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
        if not p:
            return {"posting_id": posting_id, "status": "failed", "reason": "공고 없음"}
        if p["apply_method"] == "homepage":
            from server.jobs.external import apply_external
            return apply_external(posting_id, rt)
        approved = apply_tools.approved_submit(conn, posting_id)
        repo.set_posting_stage(conn, posting_id, "applying")
    out = {"posting_id": posting_id, "company": p["company"], "title": p["title"]}
    started = datetime.now(UTC)

    # 1. 지원서 열기 (코드)
    try:
        snap = rt.browser.call(rt.source.open_apply_form, p["external_id"])
    except (SourceBlocked, LoginRequired) as e:
        with connection() as conn:
            if isinstance(e, SourceBlocked):
                repo.set_source_status(conn, p["source_id"], "blocked", str(e))
            repo.set_posting_stage(conn, posting_id, "passed")
        return {**out, "status": "stopped", "reason": f"{type(e).__name__}: {e}"}
    except LayoutChanged as e:
        with connection() as conn:
            repo.close_application(conn, posting_id, "manual", f"지원서 화면을 읽지 못함: {e}")
            repo.set_posting_stage(conn, posting_id, "manual")
        return {**out, "status": "manual", "reason": str(e)}

    sess = ApplySession(posting_id, p["external_id"], p["company"], p["title"], snap)
    rt.sessions[posting_id] = sess
    token = apply_tools.current_apply.set(rt)
    try:
        resumes = apply_tools.resume_files(settings)
        if len(resumes) == 1:  # F-14: 이력서가 하나면 고르는 단계를 건너뛴다
            only = next(iter(resumes))
            apply_tools.choose_resume(posting_id, only, "이력서가 하나뿐")
        if approved:
            _restore(rt, sess)
        if approved and apply_tools._ready(sess, settings) is None:
            apply_tools.submit_application(posting_id)  # 승인된 공고: 준비가 다 돼 있으면 LLM 없이 제출
            out["by"], out["agent"] = "code", None
        else:
            agent = get_agent(settings)
            state = agent.invoke(
                {"messages": [{"role": "user", "content": task_message(posting_id)}]},
                config={"configurable": {"thread_id": thread_id("apply", posting_id)},
                        "callbacks": [UsageCallback("other", AGENT_TASKS)], "recursion_limit": 80},
            )
            out["by"], out["agent"] = "agent", _final_json(state)
    except Exception as e:  # noqa: BLE001 (LLM · 도구 오류: 이 공고만 실패로 두고 다음으로)
        log.exception("apply_posting %s", posting_id)
        out["agent"] = None
        out["error"] = f"{type(e).__name__}: {e}"[:300]
    finally:
        apply_tools.current_apply.reset(token)
        rt.sessions.pop(posting_id, None)

    return _finish(posting_id, sess, out, started)


def _finish(posting_id: str, sess: ApplySession, out: dict, started: datetime, extra_manual: str | None = None) -> dict:
    """결과는 DB와 마지막 제출 결과를 보고 코드가 정한다 (4번 문서 8장). extra_manual: 코드가 이미 아는 멈춤 이유."""
    o = _outcome(posting_id)
    app, pending = o["application"], o["pending"]
    fresh = app is not None and app["updated_at"] >= started
    last = sess.last_submit or {}
    if fresh and app["submit_status"] in ("submitted", "needs_check"):
        status, reason = app["submit_status"], app["submit_reason"]
    elif extra_manual:
        status, reason = "manual", extra_manual
        with connection() as conn:
            repo.close_application(conn, posting_id, "manual", extra_manual)
            repo.set_posting_stage(conn, posting_id, "manual")
    elif pending:
        status, reason = "approval_pending", pending["kind"]
    elif last.get("status") in ("held", "stopped", "silent"):
        status, reason = last["status"], last.get("reason")
    elif fresh and app["submit_status"] == "failed":
        status, reason = "failed", app["submit_reason"]
    else:
        final = out.get("agent") or {}
        status = "manual" if final.get("status") == "manual" else "failed"
        reason = final.get("reason") or out.get("error") or "에이전트가 제출 없이 끝남"
        with connection() as conn:
            repo.close_application(conn, posting_id, status, reason)
            repo.set_posting_stage(conn, posting_id, "manual" if status == "manual" else "done")
    if status in ("held", "stopped", "silent", "approval_pending"):
        with connection() as conn:
            cur = repo.get_posting(conn, posting_id)
            if cur and cur["stage"] == "applying":
                repo.set_posting_stage(conn, posting_id, "passed")
    return {**out, "status": status, "reason": reason}


def decide_submit_approval(approval_id: str, approve: bool, note: str | None = None) -> dict | None:
    """사용자가 승인 · 거절. 승인되면 대기열 맨 앞으로 (apply_queue 정렬), 거절하면 수동 지원 (F-17)."""
    with connection() as conn:
        a = repo.decide_approval(conn, approval_id, "approved" if approve else "rejected", note)
        if a and not approve and a["posting_id"]:
            repo.close_application(conn, str(a["posting_id"]), "manual", "사용자가 제출을 거절함")
            repo.set_posting_stage(conn, str(a["posting_id"]), "manual")
    return a


def run_apply_queue(rt: ApplyRuntime, limit: int = 10) -> list[dict]:
    """대기열을 한 건씩. 지원 사이 apply_interval_sec 대기 (4번 문서 2장)."""
    results = []
    with connection() as conn:
        queue = apply_queue(conn, limit)
        interval = repo.get_app_settings(conn)["apply_interval_sec"]
    for i, p in enumerate(queue):
        if i:
            time.sleep(interval)
        results.append(apply_posting(str(p["id"]), rt))
        if results[-1]["status"] == "stopped":
            break
    return results
