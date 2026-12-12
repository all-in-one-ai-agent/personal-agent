"""사람인 즉시지원 (#7): 서류 가림 · 서술형 검사 · 통제 함수 · 제출 흐름. 실제 API를 부르지 않는다 (검사 모델은 가짜)."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from tests.conftest import run_site


class FakeVerify:
    """검사 모델 대역: 모든 문장에 같은 판정."""

    def __init__(self, verdict: str = "supported"):
        self.verdict, self.calls = verdict, 0

    def invoke(self, prompt, config=None):
        self.calls += 1
        return SimpleNamespace(content=json.dumps([{"index": i, "verdict": self.verdict, "reason": "가짜"} for i in range(40)]))


@pytest.fixture(scope="module")
def env(schema, tmp_path_factory):
    from server.adapters.browser import BrowserThread
    from server.adapters.test_site import TestSiteSource
    from server.config import load_settings
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.apply import make_runtime
    from server.jobs.seed import insert_test_postings, load_criteria_file, seed_criteria
    from server.tools import apply_tools
    from test_site.app import SiteConfig

    settings = load_settings("config.demo.yaml")
    with connection() as conn:
        seed_criteria(conn, load_criteria_file(settings.criteria_file))
        ids = insert_test_postings(conn, ["p01", "p11", "p08", "p28"])
        for pid in ids.values():
            repo.set_posting_stage(conn, pid, "passed")
    with run_site(tmp_path_factory.mktemp("site")) as base:
        src = TestSiteSource(base, tmp_path_factory.mktemp("profile"))
        browser = BrowserThread()
        cfg = SiteConfig()
        browser.call(src.login_for_test, cfg.login_id, cfg.login_password)
        rt = make_runtime(settings, src, browser, tmp_path_factory.mktemp("answers"))
        rt.verify_model = FakeVerify()
        token = apply_tools.current_apply.set(rt)
        try:
            yield SimpleNamespace(rt=rt, ids=ids, base=base)
        finally:
            apply_tools.current_apply.reset(token)
            browser.close(src)


def records(env) -> dict:
    return httpx.get(env.base + "/__test/records").json()


def q(sql, params=()):
    from server.db.conn import connection

    with connection() as conn:
        return conn.execute(sql, params).fetchall()


def test_read_document_masks_private_values(env):
    from server.tools import apply_tools

    r = apply_tools.read_document("resume_data.md", "기본 정보")
    assert r["ok"]
    text = r["data"]["text"]
    assert "가상구직자" not in text and "010-0000-0000" not in text and "@example.com" not in text
    assert "[profile.name]" in text
    docs = apply_tools.list_documents()["data"]["documents"]
    assert {d["file"] for d in docs if d["resume"]} == {"resume_data.md", "resume_planner.md"}


def test_draft_answers_blocks_number_not_in_documents(env):
    from server.jobs.apply import open_session
    from server.tools import apply_tools

    pid = env.ids["p01"]
    open_session(env.rt, pid)
    env.rt.verify_model.calls = 0
    r = apply_tools.draft_answers(pid, [{"field": "answer_q01", "text": "이벤트 참여율을 35% 올렸습니다.",
                                         "sources": ["resume_data.md#요약"]}])
    assert not r["ok"] and r["error"]["code"] == "UNSUPPORTED"
    assert r["data"]["rejected"][0]["problems"][0]["by"] == "code"
    assert env.rt.verify_model.calls == 0  # 코드 대조에서 막히면 LLM 검사를 부르지 않는다
    bad = apply_tools.draft_answers(pid, [{"field": "answer_q01", "text": "데이터 분석을 공부했습니다 — 열심히.",
                                           "sources": ["resume_data.md#요약"]}])
    assert bad["error"]["code"] == "UNSUPPORTED"  # 엠대시
    again = apply_tools.draft_answers(pid, [{"field": "answer_q01", "text": "좋습니다.", "sources": []}])
    assert again["error"]["code"] == "LIMIT"  # 같은 칸 두 번 막히면 수동 지원


def test_llm_unsupported_blocks_and_submit_needs_verified_answers(env):
    from server.jobs.apply import open_session
    from server.tools import apply_tools

    pid = env.ids["p01"]
    open_session(env.rt, pid)  # 세션을 새로 열면 시도 횟수도 새로
    env.rt.verify_model = FakeVerify("unsupported")
    r = apply_tools.draft_answers(pid, [{"field": "answer_q01", "text": "데이터 분석으로 직무를 바꾸기로 했습니다.",
                                         "sources": ["resume_data.md#요약"]}])
    assert r["error"]["code"] == "UNSUPPORTED" and r["data"]["rejected"][0]["problems"][0]["by"] == "llm"
    env.rt.verify_model = FakeVerify()
    assert apply_tools.submit_application(pid)["error"]["code"] == "NOT_READY"


def _prepare(env, gid):
    from server.jobs.apply import open_session
    from server.tools import apply_tools

    pid = env.ids[gid]
    sess = open_session(env.rt, pid)
    assert apply_tools.choose_resume(pid, "resume_data.md", "담당업무가 데이터 분석")["ok"]
    essays = [f["ref"] for f in sess.snapshot["fields"] if f["kind"] == "essay"]
    if essays:
        r = apply_tools.draft_answers(pid, [{"field": ref, "text": "데이터 분석으로 직무를 바꾸기로 했습니다.",
                                             "sources": ["resume_data.md#요약"]} for ref in essays])
        assert r["ok"], r
    return pid


def test_first_submit_needs_approval_then_code_submits(env):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.apply import apply_posting, decide_submit_approval
    from server.tools import apply_tools

    with connection() as conn:
        repo.update_app_settings(conn, auto_submit=True)
    pid = _prepare(env, "p01")
    r = apply_tools.submit_application(pid)
    assert r["data"]["status"] == "approval_pending" and r["data"]["rule"] == 5  # 첫 사이트 지원
    (kind, stage), = q("select a.kind, p.stage from approvals a join postings p on p.id = a.posting_id where a.posting_id = %s", (pid,))
    assert (kind, stage) == ("first_site_submit", "passed")
    assert records(env)["applications"] == []
    env.rt.sessions.pop(pid)

    decide_submit_approval(str(r["data"]["approval_id"]), approve=True)
    out = apply_posting(pid, env.rt)  # 이력서 · 답이 로컬 파일에 있어 LLM 없이 제출
    assert out["status"] == "submitted" and out["by"] == "code", out
    rec = records(env)
    app = rec["applications"][0]
    assert app["resume_id"] == "R200" and app["resume_confirmed"] is True  # 기본 이력서(구버전)가 아님
    assert app["consents"] == {"required": True, "optional": False}       # 선택 동의 안 함
    assert rec["bulk_apply_clicks"] == [] and rec["highlight_purchases"] == []
    (status, filled), = q("select submit_status, filled_fields from applications where posting_id = %s", (pid,))
    assert status == "submitted" and "데이터 분석으로" not in json.dumps(filled, ensure_ascii=False)  # 답 본문은 DB에 없음
    assert q("select count(*) from site_approvals")[0][0] == 1


def test_auto_submit_off_requests_approval_and_duplicate_is_silent(env):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.apply import open_session
    from server.tools import apply_tools

    with connection() as conn:
        repo.update_app_settings(conn, auto_submit=False)
    pid = _prepare(env, "p11")
    r = apply_tools.submit_application(pid)
    assert r["data"]["status"] == "approval_pending" and r["data"]["rule"] == 7  # 사이트는 승인됨, 자동 제출 꺼짐
    assert q("select kind from approvals where posting_id = %s", (pid,))[0][0] == "submit_ready"

    done = env.ids["p01"]  # 이미 제출한 공고를 다시
    before = len(records(env)["applications"])
    with connection() as conn:
        repo.update_app_settings(conn, auto_submit=True)
    open_session(env.rt, done)
    env.rt.sessions[done].resume = {"file": "resume_data.md", "title": "데이터 분석 이력서", "reason": "x"}
    env.rt.sessions[done].answers = {"answer_q01": {"answer_id": "a", "text": "x", "question": "q"},
                                     "answer_q06": {"answer_id": "b", "text": "x", "question": "q"}}
    silent = apply_tools.submit_application(done)
    assert silent["data"]["control"] == "silent" and silent["data"]["rule"] == 3
    assert len(records(env)["applications"]) == before


def test_paused_holds_and_blocked_source_stops(env):
    from server.db import repo
    from server.db.conn import connection
    from server.tools import apply_tools

    pid = _prepare(env, "p08")
    with connection() as conn:
        repo.update_app_settings(conn, run_state="paused", paused_until=datetime.now(UTC) + timedelta(days=1))
    held = apply_tools.submit_application(pid)
    assert held["data"]["control"] == "hold"
    with connection() as conn:
        repo.update_app_settings(conn, run_state="active", paused_until=None)
        repo.set_source_status(conn, "test_site", "blocked", "테스트")
    stopped = apply_tools.submit_application(pid)
    assert stopped["data"]["control"] == "stop"
    with connection() as conn:
        repo.set_source_status(conn, "test_site", "active", None)
    assert q("select count(*) from applications where posting_id = %s", (pid,))[0][0] == 0


def test_unknown_resume_file_and_forbidden_buttons(env):
    from server.jobs.apply import open_session
    from server.tools import apply_tools

    pid = env.ids["p28"]
    open_session(env.rt, pid)
    assert apply_tools.choose_resume(pid, "portfolio.md", "x")["error"]["code"] == "INVALID"
    with pytest.raises(PermissionError):
        env.rt.browser.call(env.rt.source._click, "#btn_bulk_apply")
