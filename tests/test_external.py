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
    settings.capture_dir = str(tmp_path_factory.mktemp("captures"))  # 캡처는 레포 밖에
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
    assert app["uploads"] == {"resume_file": "resume_data.pdf"} and app["job"] == "main"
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


def test_base_domain():
    from server.adapters.external_site import base_domain

    assert base_domain("www.skcareers.com") == "skcareers.com"
    assert base_domain("recruit.samsung.co.kr") == "samsung.co.kr"
    assert base_domain("127.0.0.1") == "127.0.0.1" and base_domain("localhost") == "localhost"


def test_c_social_login_then_continue(env):
    """로그인 화면에 간편 로그인 버튼이 있으면 코드가 누르고, 로그인되면 같은 창에서 지원서로 이어 간다 (#11)."""
    from server.db.conn import connection
    from server.jobs.external import resolve_login

    reset(env)
    pid = env.ids["p26"]
    site(env, "p26", "C", ["social_login"])
    sess = open_site(env, "p26")
    try:
        v = go_to_form(env)
        assert v.get("login_required") and sess.ext["saw_login"]
        assert resolve_login(env.rt, pid, sess, sleep=lambda s: None) == "social:kakao"
        sess.ext["saw_login"] = False
        v = snap()
        assert not v.get("login_required")
        ref(v, "field", "이메일")  # A형 지원서가 보인다
    finally:
        close(env, "p26")
    rec = records(env)
    assert [a["error"] for a in rec["external_attempts"]] == ["social_login:kakao"]  # 아이디 · 비밀번호 입력 없음
    with connection() as conn:
        assert conn.execute("select count(*) from approvals where posting_id = %s", (pid,)).fetchone()[0] == 0


def test_c_login_wait_user_then_timeout(env):
    """간편 로그인이 없으면 창을 띄운 채로 기다린다: 사용자가 로그인하면 이어 가고, 시간이 넘으면 None (#11)."""
    from server.db.conn import connection
    from server.jobs.external import resolve_login

    reset(env)
    pid = env.ids["p26"]
    rt, lim = env.rt, env.rt.settings.limits
    old_wait, events = lim.login_wait_minutes, []
    rt.notify = lambda kind, data: events.append(kind)
    lim.login_wait_minutes = 1
    try:
        # 1. 사용자가 그 창에서 로그인한다 (테스트는 로그인 주소로 대신 이동)
        site(env, "p26", "C")
        sess = open_site(env, "p26")
        try:
            go_to_form(env)
            user_url = env.base + "/company/" + rt.browser.call(lambda: rt.external.page.url).split("/company/")[1].split("/")[0] \
                + "/member/user-login"
            calls = []

            def user_logs_in(sec):
                calls.append(sec)
                if len(calls) == 2:
                    rt.browser.call(lambda: rt.external.page.goto(user_url))

            assert resolve_login(rt, pid, sess, sleep=user_logs_in) == "user"
        finally:
            close(env, "p26")
        with connection() as conn:
            st = [r[0] for r in conn.execute("select status from approvals where posting_id = %s and kind = 'site_login'",
                                             (pid,)).fetchall()]
        assert st == ["approved"] and events[:2] == ["site.login_waiting", "site.login_done"]

        # 2. 아무도 로그인하지 않으면 시간 초과 (1에서 남은 회사 사이트 로그인 쿠키를 지운다)
        reset(env)
        rt.browser.call(lambda: rt.source.page.context.clear_cookies(name="CO_MEMBER"))
        site(env, "p26", "C")
        sess = open_site(env, "p26")
        try:
            go_to_form(env)
            t = iter(range(0, 10_000, 30))
            assert resolve_login(rt, pid, sess, sleep=lambda s: None, clock=lambda: next(t)) is None
        finally:
            close(env, "p26")
        with connection() as conn:
            st = [r[0] for r in conn.execute("select status from approvals where posting_id = %s and kind = 'site_login'",
                                             (pid,)).fetchall()]
        assert st == ["expired"] and events[-1] == "site.login_timeout"
    finally:
        lim.login_wait_minutes = old_wait
        rt.notify = None
    assert records(env)["external_attempts"] == []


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


def test_split_address_and_profile_parts():
    from server.tools.external_tools import split_address

    assert split_address("서울 가상구 테스트로 1, 6동 304호") == ("서울 가상구 테스트로 1", "6동 304호")
    assert split_address("서울 가상구 테스트로 1") == ("서울 가상구 테스트로 1", None)


def test_address_search_readonly_and_action_failed_masked(env):
    """주소 칸이 readonly면 browser_type은 READONLY, browser_address로 검색 창에서 골라 채운다.
    조작 오류는 실행을 죽이지 않고 ACTION_FAILED로 돌려주며 개인 값을 가린다 (#11, 12/14 SK)."""
    from server.tools import external_tools as t

    reset(env)
    site(env, "p18", "A", ["address_search"])
    open_site(env, "p18")
    try:
        v = go_to_form(env)
        zip_ref = ref(v, "field", "주소 *")
        assert next(e for e in v["elements"] if e["ref"] == zip_ref).get("readonly")
        assert t.browser_type(zip_ref, value_key="profile.home_address")["error"]["code"] == "READONLY"
        assert t.browser_address("profile.home_address")["error"]["code"] == "NO_SEARCH"  # 창 없고 버튼도 안 줌
        r = t.browser_address("profile.home_address", ref(v, "button", "주소 검색"))
        assert r["ok"], r
        assert "detail" not in r["data"]  # 가상 주소에는 상세가 없다
        page = env.rt.external.page
        vals = env.rt.browser.call(lambda: page.evaluate("() => [zip_code.value, address.value]"))
        home = env.settings.profile_values()["home_address"]
        assert vals == ["12345", home]

        def boom():
            raise RuntimeError(f'fill("{home}") 실패\n  call log ...')

        done, res = t._act(boom)
        assert not done and res["error"]["code"] == "ACTION_FAILED"
        assert home not in res["error"]["message"] and "[profile.home_address]" in res["error"]["message"]
    finally:
        close(env, "p18")


def test_first_site_approval_off_submits_without_approval(env, tmp_path):
    """first_site_approval=false + 자동 제출 켜짐: 처음 보는 사이트도 승인 없이 바로 제출 (12/14 사용자 결정)."""
    from server.db import repo
    from server.db.conn import connection
    from server.tools import external_tools as t

    reset(env)
    site(env, "p18", "A")
    pid = env.ids["p18"]
    env.settings.first_site_approval = False
    old_dir, env.settings.capture_dir = env.settings.capture_dir, str(tmp_path)
    with connection() as conn:
        before = repo.get_app_settings(conn)["auto_submit"]
        repo.update_app_settings(conn, auto_submit=True)
    open_site(env, "p18")
    try:
        v = go_to_form(env)
        fill_a(env, pid, v)
        assert t.browser_check(ref(v, "consent_required"))["ok"]
        r = t.submit_external(pid, ref(v, "submit"))["data"]
        assert r["status"] == "submitted", r
    finally:
        close(env, "p18")
        env.settings.first_site_approval = True
        env.settings.capture_dir = old_dir
        with connection() as conn:
            repo.update_app_settings(conn, auto_submit=before)
    assert len(records(env)["external_applications"]) == 1
    shots = sorted(x.name for x in tmp_path.glob("*.png"))  # 제출 직전 · 결과 화면 캡처 (사용자 확인용)
    assert len(shots) == 2 and "1_before_submit" in shots[0] and "2_after_submit" in shots[1]
    with connection() as conn:
        assert conn.execute("select count(*) from approvals").fetchone()[0] == 0


def test_prefilled_career_rows_and_modal_error(env):
    """미리 채운 경력 행: 회사명 칸은 값 대신 프로필 항목 이름(value_is)으로 보이고, 프로필에 없는 행은 지운다.
    제출 오류가 화면 위 팝업으로 떠도 오류로 읽는다. 메모 문장은 서술형 검사에서 막힌다 (12/14 SK)."""
    import json

    from server.db import repo
    from server.db.conn import connection
    from server.tools import apply_tools
    from server.tools import external_tools as t

    reset(env)
    site(env, "p18", "A", ["prefilled_career", "modal_error"])
    pid = env.ids["p18"]
    env.settings.first_site_approval = False
    with connection() as conn:
        before = repo.get_app_settings(conn)["auto_submit"]
        repo.update_app_settings(conn, auto_submit=True)
    open_site(env, "p18")
    try:
        v = go_to_form(env)
        companies = [e for e in v["elements"] if e["label"].startswith("회사명")]
        assert [e.get("value_is") for e in companies] == ["profile.career[0].company", "다른 값(프로필에 없음)"]
        assert "가상산업" not in json.dumps(v, ensure_ascii=False)  # 값 자체는 안 보인다

        essays = [e["ref"] for e in v["elements"] if e["kind"] == "essay"]
        r = apply_tools.draft_answers(pid, [{"field": essays[0], "sources": ["resume_data.md#요약"],
                                             "text": "Isaac Sim 경험은 서류에 없습니다."}])
        assert r["error"]["code"] == "UNSUPPORTED" and "메모" in json.dumps(r, ensure_ascii=False)

        dels = [e["ref"] for e in v["elements"] if e["label"] == "삭제"]
        assert t.browser_click(dels[1])["ok"]  # 프로필에 없는 행 삭제
        v = t.page_snapshot()["data"]
        assert [e.get("value_is") for e in v["elements"] if e["label"].startswith("회사명")] == ["profile.career[0].company"]
        fill_a(env, pid, v)
        r = t.submit_external(pid, ref(v, "submit"))["data"]  # 필수 동의를 안 해서 사이트가 팝업으로 막는다
        assert r["status"] == "failed" and "동의" in (r["reason"] or ""), r
        # 사이트가 지원서를 다시 그렸다: 팝업을 닫고, 다시 지우고 채워 동의까지 한다
        v = t.page_snapshot()["data"]
        assert "동의" in (v["error"] or "")
        assert t.browser_click(ref(v, "button", "확인"))["ok"]
        v = t.page_snapshot()["data"]
        assert t.browser_click([e["ref"] for e in v["elements"] if e["label"] == "삭제"][1])["ok"]
        v = t.page_snapshot()["data"]
        fill_a(env, pid, v)
        assert t.browser_check(ref(v, "consent_required"))["ok"]
        r = t.submit_external(pid, ref(v, "submit"))
        r = r["data"] or r
        assert r.get("status") == "submitted", r
    finally:
        close(env, "p18")
        env.settings.first_site_approval = True
        with connection() as conn:
            repo.update_app_settings(conn, auto_submit=before)
    app = records(env)["external_applications"][0]
    assert "career_desc_0" in app["filled"] and "career_company_1" not in app["filled"]


def _submit_auto(env, tmp_path, opts, portfolio_check):
    """자동 제출(승인 없음)로 A형을 채워 제출하고 기록을 돌려준다."""
    from server.db import repo
    from server.db.conn import connection
    from server.tools import apply_tools
    from server.tools import external_tools as t

    reset(env)
    site(env, "p18", "A", opts)
    pid = env.ids["p18"]
    env.settings.first_site_approval = False
    old_dir, env.settings.capture_dir = env.settings.capture_dir, str(tmp_path)
    with connection() as conn:
        before = repo.get_app_settings(conn)["auto_submit"]
        repo.update_app_settings(conn, auto_submit=True)
    open_site(env, "p18")
    try:
        v = go_to_form(env)
        pf = ref(v, "file", "포트폴리오")
        assert t.browser_upload(ref(v, "file", "이력서"), "self_intro.md")["error"]["code"] == "NOT_FOUND"  # 원본 없는 .md
        fill_a(env, pid, v)
        r = t.browser_upload(pf, "portfolio")
        assert r["ok"], r
        portfolio_check(r["data"]["uploaded"], next(e for e in v["elements"] if e["ref"] == pf))
        assert t.browser_check(ref(v, "consent_required"))["ok"]
        r = t.submit_external(pid, ref(v, "submit"))["data"]
        if "confirm_modal" in opts:  # 제출 확인 창: 아직 접수 전. 창 안의 제출 버튼으로 한 번 더
            assert (r["status"], "확인 창" in r["reason"]) == ("failed", True), r
            assert records(env)["external_applications"] == []
            v = snap()
            assert v.get("confirm") is True
            r = t.submit_external(pid, ref(v, "submit", "제출하기"))["data"]
        assert r["status"] == "submitted", r
    finally:
        close(env, "p18")
        env.settings.first_site_approval = True
        env.settings.capture_dir = old_dir
        with connection() as conn:
            repo.update_app_settings(conn, auto_submit=before)
    assert apply_tools.original_file(env.settings, "resume_data.md").name == "resume_data.pdf"
    return records(env)["external_applications"][-1]


def test_upload_originals_zip_portfolio_confirm_modal_and_plain_done(env, tmp_path):
    """이력서 .md 대신 원본 PDF, 포트폴리오 묶음은 한 파일 칸이면 zip.
    제출 확인 창 뒤 '성공적으로 제출' 화면을 완료로 읽는다 (12/15 애자일소다)."""
    def check(uploaded, el):
        assert uploaded == ["데이터_프로젝트_산출물.zip"] and "multiple" not in el

    rec = _submit_auto(env, tmp_path, ["confirm_modal", "plain_done"], check)
    assert rec["uploads"] == {"resume_file": "resume_data.pdf", "portfolio_file": "데이터_프로젝트_산출물.zip"}
    import zipfile
    with zipfile.ZipFile(tmp_path / "uploads" / "데이터_프로젝트_산출물.zip") as z:
        assert sorted(z.namelist()) == ["portfolio.pdf", "project_report.pdf"]


def test_upload_portfolio_multiple_files(env, tmp_path):
    def check(uploaded, el):
        assert uploaded == ["portfolio.pdf", "project_report.pdf"] and el.get("multiple") is True

    rec = _submit_auto(env, tmp_path, ["portfolio_multiple"], check)
    assert rec["uploads"]["portfolio_file"] == "portfolio.pdf|project_report.pdf"
