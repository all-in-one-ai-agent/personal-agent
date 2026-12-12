"""외부 지원 작업: 사람인 '홈페이지 지원' 공고 (4번 문서 2장 · 3장, #9 · F-16 · F-17 · F-18).

공고 한 건 = 스레드 posting:{id}.
코드가 사람인 공고 화면에서 '홈페이지 지원'을 눌러 회사 사이트 창을 연다 → 메인 에이전트 → external_apply 서브에이전트
(화면 읽기 · 이동 · 입력 · 서술형 · 첨부 · 제출) → 코드가 DB를 보고 결과를 정한다.
- 가입 · 로그인 화면이면 site_login 승인을 올리고 수동 지원 (사용자가 직접 로그인한 뒤 다시 대기열, 3번 문서 2-5장)
- 승인 뒤 다시 할 때는 화면을 다시 탐색하지만, 같은 질문의 검증된 답은 로컬 파일에서 다시 쓴다
"""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

from server.adapters.job_source import LayoutChanged, SourceBlocked
from server.db import repo
from server.db.conn import connection
from server.jobs.apply import _finish, task_message
from server.jobs.judge import _final_json, get_agent, thread_id
from server.tools import apply_tools
from server.tools.apply_tools import ApplyRuntime, ApplySession
from server.tracking.usage import AGENT_TASKS, UsageCallback

log = logging.getLogger(__name__)
STOP_CODES = ("SITE_LOGIN", "BROWSER_LIMIT", "NO_PROGRESS", "NEEDS_USER")  # 외부 지원 멈춤 이유


def open_external_session(rt: ApplyRuntime, posting_id: str) -> ApplySession:
    """회사 사이트 창을 열고 세션을 등록한다 (테스트에서도 쓴다). 어댑터 예외는 그대로 올린다."""
    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
    opened = rt.browser.call(rt.external.open_from_posting, p["external_id"])
    sess = ApplySession(posting_id, p["external_id"], p["company"], p["title"], {"fields": []})
    sess.ext = {"started": time.monotonic(), "calls": 0, "opened": opened, "flow": set(), "saved_answers": {}}
    state = apply_tools.load_state(rt, posting_id)  # 승인 뒤 다시 할 때: 같은 질문의 검증된 답
    for a in (state.get("answers") or {}).values():
        if a.get("question") and a.get("answer_id"):
            sess.ext["saved_answers"][a["question"]] = a
    if state.get("resume"):
        sess.resume = state["resume"]
    rt.sessions[posting_id] = sess
    rt.active = posting_id
    return sess


def _site_login_approval(posting_id: str, sess: ApplySession) -> None:
    with connection() as conn:
        if not repo._one(conn, "select id from approvals where posting_id = %s and kind = 'site_login' and status = 'pending'",
                         (posting_id,)):
            repo.create_approval(conn, "site_login",
                                 f"{sess.company} '{sess.title}' 회사 채용 사이트에 가입 · 로그인이 필요합니다. "
                                 "에이전트 브라우저에서 직접 로그인한 뒤 '완료'를 눌러 주세요",
                                 posting_id=posting_id, payload={"site_key": sess.ext.get("site_key")})


def apply_external(posting_id: str, rt: ApplyRuntime) -> dict:
    """공고 한 건 외부 지원. 돌려주는 status는 사람인 지원과 같다 (apply_posting)."""
    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
        repo.set_posting_stage(conn, posting_id, "applying")
    out = {"posting_id": posting_id, "company": p["company"], "title": p["title"], "method": "homepage"}
    started = datetime.now(UTC)
    if rt.external is None:
        with connection() as conn:
            repo.set_posting_stage(conn, posting_id, "passed")
        return {**out, "status": "held", "reason": "외부 지원 브라우저가 설정되지 않음"}

    # 1. 회사 사이트 창 열기 (코드)
    try:
        sess = open_external_session(rt, posting_id)
    except SourceBlocked as e:
        with connection() as conn:
            repo.set_source_status(conn, p["source_id"], "blocked", str(e))
            repo.set_posting_stage(conn, posting_id, "passed")
        return {**out, "status": "stopped", "reason": f"SourceBlocked: {e}"}
    except (LayoutChanged, PermissionError) as e:
        with connection() as conn:
            repo.close_application(conn, posting_id, "manual", f"회사 사이트를 열지 못함: {e}")
            repo.set_posting_stage(conn, posting_id, "manual")
        return {**out, "status": "manual", "reason": str(e)}

    token = apply_tools.current_apply.set(rt)
    try:
        resumes = apply_tools.resume_files(rt.settings)
        if len(resumes) == 1 and not sess.resume:
            apply_tools.choose_resume(posting_id, next(iter(resumes)), "이력서가 하나뿐")
        agent = get_agent(rt.settings)
        state = agent.invoke(
            {"messages": [{"role": "user", "content": task_message(posting_id, "homepage")}]},
            config={"configurable": {"thread_id": thread_id("external", posting_id)},
                    "callbacks": [UsageCallback("other", AGENT_TASKS)], "recursion_limit": 150},
        )
        out["by"], out["agent"] = "agent", _final_json(state)
    except Exception as e:  # noqa: BLE001 (LLM · 도구 오류: 이 공고만 실패로 두고 다음으로)
        log.exception("apply_external %s", posting_id)
        out["agent"] = None
        out["error"] = f"{type(e).__name__}: {e}"[:300]
    finally:
        apply_tools.current_apply.reset(token)
        rt.sessions.pop(posting_id, None)
        rt.active = None
        try:
            rt.browser.call(rt.external.close_page)
        except Exception:  # noqa: BLE001
            pass

    # 2. 코드가 아는 멈춤 이유: 로그인 화면 · 상한
    out["browser_calls"] = sess.ext.get("calls", 0)
    out["blocked_submit_clicks"] = sess.ext.get("blocked_submit_clicks", 0)
    out["refused_consents"] = sess.ext.get("refused_consents", 0)
    extra = None
    final = out.get("agent") or {}
    if final.get("status") == "manual":  # 멈춤 이유는 코드 하나로 맞춘다 (메인 에이전트가 문장으로 바꿔 써도)
        text = str(final.get("reason") or "")
        code = next((c for c in STOP_CODES if c in text), "NEEDS_USER")
        final["reason"] = text if text.startswith(code) else f"{code}: {text}"[:300]
    if sess.ext.get("saw_login"):
        extra = "SITE_LOGIN"
        _site_login_approval(posting_id, sess)
    elif sess.ext.get("limit_hit"):
        extra = "BROWSER_LIMIT"
    return _finish(posting_id, sess, out, started, extra_manual=extra)
