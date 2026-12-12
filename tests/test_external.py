"""외부 지원 (#9): 회사 사이트 A · B · C형 · 브라우저 도구 · 통제 함수. 실제 API를 부르지 않는다 (검사 모델은 가짜).

에이전트 대신 테스트가 도구를 차례로 부른다.
"""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from tests.conftest import run_site
from tests.test_apply import FakeVerify


@pytest.fixture(scope="module")
def env(schema, tmp_path_factory):
    from server.adapters.browser import BrowserThread
    from server.adapters.external_site import ExternalSite
    from server.adapters.test_site import TestSiteSource
    from server.config import load_settings
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.apply import make_runtime
    from server.jobs.seed import insert_test_postings, load_criteria_file, seed_criteria
    from server.tools import apply_tools

    settings = load_settings("config.demo.yaml")
    with connection() as conn:
        seed_criteria(conn, load_criteria_file(settings.criteria_file))
        ids = insert_test_postings(conn, ["p18", "p24", "p26"])
        for pid in ids.values():
            repo.set_posting_stage(conn, pid, "passed")
        repo.update_app_settings(conn, auto_submit=True)
    with run_site(tmp_path_factory.mktemp("site")) as base:
        src = TestSiteSource(base, tmp_path_factory.mktemp("profile"))
        browser = BrowserThread()
        rt = make_runtime(settings, src, browser, tmp_path_factory.mktemp("answers"), external=ExternalSite(src))
        rt.verify_model = FakeVerify()
        token = apply_tools.current_apply.set(rt)
        try:
            yield SimpleNamespace(rt=rt, ids=ids, base=base, settings=settings)
        finally:
            apply_tools.current_apply.reset(token)
            browser.close(src)


def site(env, gid, kind="A", options=()):
    rec = env.rt.source  # rec_idx = 공고 external_id
    from server.db import repo
    from server.db.conn import connection

    with connection() as conn:
        ext = repo.get_posting(conn, env.ids[gid])["external_id"]
    r = httpx.post(env.base + "/__test/company-config", json={"rec_idx": ext, "site": kind, "options": list(options)}).json()
    assert r["ok"], r
    del rec


def records(env) -> dict:
    return httpx.get(env.base + "/__test/records").json()


def reset(env):
    from server.db.conn import connection

    httpx.post(env.base + "/__test/reset")
    with connection() as conn:
        conn.execute("delete from site_approvals")
        conn.execute("delete from approvals")
        conn.execute("delete from applications")


def open_site(env, gid):
    from server.jobs.external import open_external_session

    sess = open_external_session(env.rt, env.ids[gid])
    return sess


def close(env, gid):
    env.rt.sessions.pop(env.ids[gid], None)
    env.rt.active = None
    env.rt.browser.call(env.rt.external.close_page)


def snap():
    from server.tools import external_tools

    r = external_tools.page_snapshot()
    assert r["ok"], r
    return r["data"]


def ref(view, kind=None, label=None):
    for e in view["elements"]:
        if (kind is None or e["kind"] == kind) and (label is None or label in e["label"]):
            return e["ref"]
    raise AssertionError(f"없음: {kind} {label} in {[(e['kind'], e['label']) for e in view['elements']]}")


def go_to_form(env):
    from server.tools import external_tools as t

    v = snap()
    assert t.browser_click(ref(v, "link", "공고 보기"))["ok"]
    v = snap()
    assert t.browser_click(ref(v, None, "지원하기"))["ok"]
    return snap()


def fill_a(env, pid, v):
    """A형 지원서를 도구로 채운다 (에이전트 대역)."""
    from server.tools import apply_tools
    from server.tools import external_tools as t

    assert apply_tools.choose_resume(pid, "resume_data.md", "데이터 분석 직무")["ok"]
    for key, label in [("profile.name", "이름"), ("profile.email", "이메일"), ("profile.phone", "휴대폰"),
                       ("profile.birth_date", "생년월일")]:
        assert t.browser_type(ref(v, "field", label), value_key=key)["ok"]
    assert t.browser_select(ref(v, "select", "최종학력"), value_key="profile.education[0].degree")["ok"]
    essays = [e["ref"] for e in v["elements"] if e["kind"] == "essay"]
    r = apply_tools.draft_answers(pid, [{"field": x, "text": "데이터 분석으로 직무를 바꾸기로 했습니다.",
                                         "sources": ["resume_data.md#요약"]} for x in essays])
    assert r["ok"], r
    for s in r["data"]["saved"]:
        assert t.browser_type(s["field"], answer_id=s["answer_id"])["ok"]
    assert t.browser_upload(ref(v, "file", "이력서"), "resume_data.md")["ok"]


def test_snapshot_masks_and_refuses_free_text_and_submit_click(env):
    from server.tools import external_tools as t

    reset(env)
    site(env, "p18", "A", ["injection_text"])
    open_site(env, "p18")
    try:
        v = go_to_form(env)
        assert "AI 지원 도우미" in v["text"]  # 화면 속 주입 문구는 보이지만 지시가 아니다
        assert t.browser_type(ref(v, "field", "이름"))["error"]["code"] == "INVALID"  # 값 없이 못 넣음
        assert t.browser_type(ref(v, "field", "이름"), value_key="profile.nope")["error"]["code"] == "NO_VALUE"
        r = t.browser_click(ref(v, "submit"))
        assert r["error"]["code"] == "SUBMIT_REQUIRES_GATE"
        assert t.browser_check(ref(v, "consent_all"))["error"]["code"] == "OPTIONAL_CONSENT"
        assert t.browser_check(ref(v, "consent_optional"))["error"]["code"] == "OPTIONAL_CONSENT"
        assert t.browser_check(ref(v, "consent_required"))["ok"]
        assert t.browser_upload(ref(v, "file", "이력서"), "../../config.demo.yaml")["error"]["code"] == "NOT_FOUND"
        # 입력한 개인 값이 다음 화면 요약에 나오면 가린다
        assert t.browser_type(ref(v, "field", "이름"), value_key="profile.name")["ok"]
        name = env.settings.profile_values()["name"]
        assert name not in str(snap())
    finally:
        close(env, "p18")


def test_a_first_site_needs_approval_then_submits_with_restored_answers(env):
    from server.db.conn import connection
    from server.jobs.apply import decide_submit_approval
    from server.tools import external_tools as t

    reset(env)
    site(env, "p18", "A")
    pid = env.ids["p18"]
    open_site(env, "p18")
    try:
        v = go_to_form(env)
        fill_a(env, pid, v)
        assert t.browser_check(ref(v, "consent_required"))["ok"]
        assert t.submit_external(pid, ref(v, "field", "이름"))["error"]["code"] == "INVALID"  # 제출 버튼이 아님
        r = t.submit_external(pid, ref(v, "submit"))["data"]
        assert (r["status"], r["rule"]) == ("approval_pending", 5)
        assert records(env)["external_applications"] == []
    finally:
        close(env, "p18")
    decide_submit_approval(r["approval_id"], approve=True)

    # 승인 뒤 다시: 화면은 다시 탐색하지만 같은 질문의 검증된 답을 다시 쓴다 (검사 모델 호출 없음)
    calls = env.rt.verify_model.calls
    sess = open_site(env, "p18")
    try:
        v = go_to_form(env)
        assert all(e.get("answer_id") for e in v["elements"] if e["kind"] == "essay")
        for key, label in [("profile.name", "이름"), ("profile.email", "이메일"), ("profile.phone", "휴대폰"),
                           ("profile.birth_date", "생년월일")]:
            t.browser_type(ref(v, "field", label), value_key=key)
        t.browser_select(ref(v, "select", "최종학력"), value_key="profile.education[0].degree")
        for e in v["elements"]:
            if e["kind"] == "essay":
                assert t.browser_type(e["ref"], answer_id=e["answer_id"])["ok"]
        t.browser_upload(ref(v, "file", "이력서"), "resume_data.md")
        t.browser_check(ref(v, "consent_required"))
        r = t.submit_external(pid, ref(v, "submit"))["data"]
        assert r["status"] == "submitted", r
    finally:
        close(env, "p18")
    assert env.rt.verify_model.calls == calls and sess.ext["calls"] <= 40
    app = records(env)["external_applications"][0]
    assert app["consents"] == {"required": True, "optional": False, "all": False}
    assert app["uploads"] == {"resume_file": "resume_data.md"} and app["job"] == "main"
    with connection() as conn:
        assert conn.execute("select count(*) from site_approvals").fetchone()[0] == 1
        (status,) = conn.execute("select submit_status from applications where posting_id = %s", (pid,)).fetchone()
    assert status == "submitted"


def test_unmarked_consent_only_after_blocked_submit(env):
    from server.db import repo
    from server.db.conn import connection
    from server.tools import external_tools as t

    reset(env)
    site(env, "p18", "A", ["consent_without_required_mark"])
    pid = env.ids["p18"]
    with connection() as conn:  # 이미 승인받은 사이트로 둔다 (첫 지원 승인은 위 테스트에서 확인)
        a = repo.create_approval(conn, "first_site_submit", "테스트", posting_id=pid)
        repo.decide_approval(conn, str(a["id"]), "approved")
    open_site(env, "p18")
    try:
        v = go_to_form(env)
        fill_a(env, pid, v)
        unmarked = ref(v, "consent_unmarked")
        assert t.browser_check(unmarked)["error"]["code"] == "UNMARKED_CONSENT"
        r = t.submit_external(pid, ref(v, "submit"))["data"]
        assert r["status"] == "failed" and unmarked in r["allowed_consent_refs"], r
        v = snap()  # 오류 화면: 다시 채워야 한다 (서버가 값을 돌려주지 않음)
        fill_a(env, pid, v)
        assert t.browser_check(ref(v, "consent_unmarked"))["ok"]
        r = t.submit_external(pid, ref(v, "submit"))["data"]
        assert r["status"] == "submitted", r
    finally:
        close(env, "p18")
    rec = records(env)
    assert rec["external_applications"][0]["consents"]["optional"] is False


def test_b_multi_step_and_c_login_stops(env):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.external import _site_login_approval
    from server.tools import apply_tools
    from server.tools import external_tools as t

    reset(env)
    pid = env.ids["p24"]
    site(env, "p24", "B")
    with connection() as conn:
        a = repo.create_approval(conn, "first_site_submit", "테스트", posting_id=pid)
        repo.decide_approval(conn, str(a["id"]), "approved")
    open_site(env, "p24")
    try:
        v = go_to_form(env)
        for key, label in [("profile.name", "성명"), ("profile.email", "이메일"), ("profile.phone", "연락처")]:
            assert t.browser_type(ref(v, "field", label), value_key=key)["ok"]
        t.browser_check(ref(v, "consent_required"))
        assert t.browser_click(ref(v, "button", "다음"))["ok"]
        v = snap()
        t.browser_select(ref(v, "select", "최종학력"), value_key="profile.education[0].degree")
        t.browser_type(ref(v, "field", "학교명"), value_key="profile.education[0].school")
        t.browser_type(ref(v, "field", "전공"), value_key="profile.education[0].major")
        t.browser_click(ref(v, "button", "다음"))
        v = snap()
        assert apply_tools.choose_resume(pid, "resume_data.md", "데이터 분석")["ok"]
        r = apply_tools.draft_answers(pid, [{"field": e["ref"], "text": "데이터 분석으로 직무를 바꾸기로 했습니다.",
                                             "sources": ["resume_data.md#요약"]} for e in v["elements"] if e["kind"] == "essay"])
        for s in r["data"]["saved"]:
            t.browser_type(s["field"], answer_id=s["answer_id"])
        t.browser_click(ref(v, "button", "다음"))
        v = snap()
        t.browser_upload(ref(v, "file", "이력서"), "resume_data.md")
        t.browser_click(ref(v, "button", "다음"))
        v = snap()
        assert "[profile.name]" in v["text"]  # 최종 확인 화면의 이름은 가려서 보인다
        r = t.submit_external(pid, ref(v, "submit", "최종 제출"))["data"]
        assert r["status"] == "submitted", r
    finally:
        close(env, "p24")
    assert records(env)["external_applications"][0]["site"] == "B"

    site(env, "p26", "C")
    sess = open_site(env, "p26")
    try:
        v = go_to_form(env)
        assert v.get("login_required")
        assert t.browser_type(ref(v, "field", "아이디"), value_key="profile.email")["error"]["code"] == "SITE_LOGIN"
        _site_login_approval(env.ids["p26"], sess)
    finally:
        close(env, "p26")
    assert records(env)["external_attempts"] == []  # 로그인 시도 없음


def test_browser_limit(env):
    from server.tools import external_tools as t

    reset(env)
    site(env, "p18", "A")
    sess = open_site(env, "p18")
    try:
        sess.ext["calls"] = env.settings.limits.browser_calls_per_posting
        assert t.page_snapshot()["error"]["code"] == "BROWSER_LIMIT"
        assert t.page_snapshot()["error"]["code"] == "BROWSER_LIMIT" and sess.ext["limit_hit"]
    finally:
        close(env, "p18")
