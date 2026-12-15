"""외부 지원 작업: 사람인 '홈페이지 지원' 공고 (4번 문서 2장 · 3장, #9 · F-16 · F-17 · F-18).

공고 한 건 = 스레드 posting:{id}.
코드가 사람인 공고 화면에서 '홈페이지 지원'을 눌러 회사 사이트 창을 연다 → 메인 에이전트 → external_apply 서브에이전트
(화면 읽기 · 이동 · 입력 · 서술형 · 첨부 · 제출) → 코드가 DB를 보고 결과를 정한다.
- 가입 · 로그인 화면이면 코드가 먼저 해결해 본다 (#11, 12/14. 핵심 원칙: 사용자가 신경 쓰지 않아도 지원까지)
  1. 허용한 간편 로그인 버튼(카카오 · 네이버 · 구글)을 누른다. 그 계정이 브라우저 프로필에 기억돼 있으면 바로 로그인된다
  2. 안 되면(동의 · 계정 선택 · 아이디 · 비밀번호 · 회원가입) 그 창을 띄운 채로 사용자가 로그인하기를 기다린다
     (limits.login_wait_minutes). 아이디 · 비밀번호는 어떤 경우에도 에이전트 · 코드가 입력하지 않는다
  3. 로그인되면 같은 창에서 에이전트가 지원을 이어 간다. 시간이 넘으면 site_login 승인을 올리고 수동 지원
- 승인 뒤 다시 할 때는 화면을 다시 탐색하지만, 같은 질문의 검증된 답은 로컬 파일에서 다시 쓴다
"""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

from server.adapters.external_site import base_domain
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
SOCIAL_WAIT_SEC = 20     # 간편 로그인 버튼을 누른 뒤 저절로 로그인되기를 기다리는 시간
LOGIN_POLL_SEC = 2
MAX_LOGIN_ROUNDS = 2     # 한 공고에서 로그인 해결을 시도하는 최대 횟수
LOGIN_DONE_MESSAGE = ("로그인이 끝났다. 같은 회사 사이트 창이 열려 있다. page_snapshot부터 다시 보고 지원을 이어 간다. "
                      "이미 채운 칸은 다시 확인한다")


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


def _logged_in(st: dict, site: str) -> bool:
    """회사 사이트 창이 같은 사이트로 돌아왔고 비밀번호 칸 · 로그인 팝업이 없으면 로그인된 것으로 본다."""
    return bool(st.get("open")) and not st.get("has_password") and not st.get("popups") \
        and base_domain(st.get("host")) == site


def resolve_login(rt: ApplyRuntime, posting_id: str, sess: ApplySession, sleep=time.sleep,
                  clock=time.monotonic) -> str | None:
    """로그인 화면을 만났을 때. 'social:공급자' · 'user'(사용자가 창에서 로그인) · None(못 함)."""
    ext = rt.external
    site = base_domain((sess.ext.get("opened") or {}).get("host"))
    providers = list(rt.settings.external_social_login or [])
    clicked = rt.browser.call(ext.click_social_login, providers) if providers else None
    if clicked:
        log.info("간편 로그인 버튼 누름: %s (%s)", clicked, posting_id)
        end = clock() + SOCIAL_WAIT_SEC
        while clock() < end:
            if _logged_in(rt.browser.call(ext.login_state), site):
                return f"social:{clicked}"
            sleep(LOGIN_POLL_SEC)
    minutes = rt.settings.limits.login_wait_minutes
    if minutes <= 0:
        return None
    # 사용자가 그 창에서 로그인 · 가입하기를 기다린다 (에이전트는 아무것도 입력하지 않는다)
    with connection() as conn:
        a = repo.create_approval(conn, "site_login",
                                 f"{sess.company} '{sess.title}' 회사 사이트 로그인이 필요합니다. 지금 열린 크롬 창에서 "
                                 f"로그인(또는 가입)해 주세요. {minutes}분 동안 기다렸다가 이어서 지원합니다",
                                 posting_id=posting_id, payload={"site_key": sess.ext.get("site_key"), "waiting": True,
                                                                 "social_tried": clicked})
    try:
        rt.browser.call(ext.bring_to_front)
    except Exception:  # noqa: BLE001
        pass
    if rt.notify:
        rt.notify("site.login_waiting", {"posting_id": posting_id, "company": sess.company, "minutes": minutes,
                                         "approval_id": str(a["id"])})
    log.warning("%s 회사 사이트 로그인 대기 (최대 %d분): 열린 크롬 창에서 로그인해 주세요", sess.company, minutes)
    end = clock() + minutes * 60
    result = None
    while clock() < end:
        st = rt.browser.call(ext.login_state)
        if not st.get("open"):
            break
        if _logged_in(st, site):
            result = "user"
            break
        sleep(LOGIN_POLL_SEC)
    with connection() as conn:  # 기다림 승인은 여기서 끝낸다. 못 했으면 아래에서 보통 site_login 승인을 다시 올린다
        repo.decide_approval(conn, str(a["id"]), "approved" if result else "expired",
                             "창에서 로그인 확인 (자동)" if result else "로그인 대기 시간 초과")
    if rt.notify:
        rt.notify("site.login_done" if result else "site.login_timeout", {"posting_id": posting_id})
    return result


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
        message, rounds = task_message(posting_id, "homepage"), 0
        while True:
            state = agent.invoke(
                {"messages": [{"role": "user", "content": message}]},
                config={"configurable": {"thread_id": thread_id("external", posting_id)},
                        "callbacks": [UsageCallback("other", AGENT_TASKS)], "recursion_limit": 150},
            )
            out["by"], out["agent"] = "agent", _final_json(state)
            if not sess.ext.get("saw_login") or sess.ext.get("limit_hit") or rounds >= MAX_LOGIN_ROUNDS:
                break
            rounds += 1
            how = resolve_login(rt, posting_id, sess)
            out.setdefault("login", []).append(how or "failed")
            if not how:
                break
            sess.ext["saw_login"] = False          # 로그인됨: 같은 창에서 이어서
            sess.ext["started"] = time.monotonic()  # 기다린 시간은 공고당 시간 상한에서 뺀다
            # 공고 ID · 작업을 다시 준다 (12/14 실제: 없으면 못 이어 감)
            message = f"{LOGIN_DONE_MESSAGE}\n\n{task_message(posting_id, 'homepage')}"
    except Exception as e:  # noqa: BLE001 (LLM · 도구 오류: 이 공고만 실패로 두고 다음으로)
        log.exception("apply_external %s", posting_id)
        out["agent"] = None
        first = (str(e).splitlines() or [""])[0]  # 개인 값이 실릴 수 있어 첫 줄만, 가려서 (12/14)
        out["error"] = apply_tools.mask_private(f"{type(e).__name__}: {first}", rt.settings)[:300]
    finally:
        if not sess.ext.get("captures"):  # 제출까지 못 갔다: 멈춘 화면을 남긴다 (사용자 확인용)
            from server.tools.external_tools import capture
            capture(rt, sess, posting_id, "stopped")
        apply_tools.current_apply.reset(token)
        rt.sessions.pop(posting_id, None)
        rt.active = None
        try:
            rt.browser.call(rt.external.close_page)
        except Exception:  # noqa: BLE001
            pass

    # 2. 코드가 아는 멈춤 이유: 로그인 화면 · 상한
    out["browser_calls"] = sess.ext.get("calls", 0)
    out["captures"] = sess.ext.get("captures", [])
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
