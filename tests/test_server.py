"""서버 · 스케줄러 · 공고 처리 루프 · 면접 준비 (#10). 실제 API를 부르지 않는다 (에이전트 · 검사 모델은 가짜)."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from server.config import ROOT
from tests.test_apply import FakeVerify


@pytest.fixture(scope="module")
def env(schema, tmp_path_factory):
    from server.config import load_settings
    from server.db.conn import connection
    from server.jobs.seed import insert_test_postings, load_criteria_file, seed_criteria

    settings = load_settings("config.demo.yaml").model_copy(update={
        "prep_dir": str(tmp_path_factory.mktemp("prep")), "checkpoint_file": str(tmp_path_factory.mktemp("ck") / "c.sqlite")})
    with connection() as conn:
        seed_criteria(conn, load_criteria_file(settings.criteria_file))
        ids = insert_test_postings(conn, ["p01", "p08", "p11", "p16", "p23", "p28"])
    return SimpleNamespace(settings=settings, ids=ids)


def q(sql, params=()):
    from server.db.conn import connection

    with connection() as conn:
        return conn.execute(sql, params).fetchall()


def reset(env, stage="passed"):
    from server.db import repo
    from server.db.conn import connection

    with connection() as conn:
        conn.execute("delete from interviews")
        conn.execute("delete from emails")
        for t in ("approvals", "applications"):
            conn.execute(f"delete from {t} where posting_id is not null")  # noqa: S608
        for pid in env.ids.values():
            repo.set_posting_stage(conn, pid, stage)
        repo.update_app_settings(conn, run_state="active", paused_until=None, apply_interval_sec=7)


# ------------------------------------------------------------------ 체크포인터
def test_sqlite_checkpointer(env):
    from server.jobs.judge import get_checkpointer

    saver = get_checkpointer(env.settings)
    assert saver is get_checkpointer(env.settings)
    assert (env.settings.path(env.settings.checkpoint_file)).exists()


# ------------------------------------------------------------------ 공고 처리 루프
def fake_jobs(monkeypatch, fail_on=(), stop_on=(), boom_on=()):
    import server.jobs.process as proc
    from server.db import repo
    from server.db.conn import connection

    calls = {"judge": [], "apply": [], "sleep": []}

    def judge(pid, settings):
        calls["judge"].append(pid)
        with connection() as conn:
            repo.set_posting_stage(conn, pid, "passed")
        return {"status": "done"}

    def apply(pid, rt):
        calls["apply"].append(pid)
        if pid in boom_on:
            raise RuntimeError("브라우저가 죽음")
        with connection() as conn:
            if pid in stop_on:
                repo.set_posting_stage(conn, pid, "passed")
                return {"posting_id": pid, "status": "stopped", "reason": "SourceBlocked"}
            status = "failed" if pid in fail_on else "manual"
            repo.close_application(conn, pid, status, "가짜")
            repo.set_posting_stage(conn, pid, "done")
        return {"posting_id": pid, "status": status}

    monkeypatch.setattr(proc, "judge_posting", judge)
    monkeypatch.setattr(proc, "apply_posting", apply)
    monkeypatch.setattr(proc, "fetch_details", lambda rt, limit=200: 0)
    return calls


def test_loop_judges_first_then_applies_by_deadline_one_at_a_time(env, monkeypatch):
    from server.db.conn import connection
    from server.jobs.process import process_postings

    reset(env, stage="collected")
    with connection() as conn:  # 마감: p28 < p01 < 나머지
        conn.execute("update postings set deadline = null")
        conn.execute("update postings set deadline = %s where id = %s", (date.today() + timedelta(days=1), env.ids["p28"]))
        conn.execute("update postings set deadline = %s where id = %s", (date.today() + timedelta(days=2), env.ids["p01"]))
    calls = fake_jobs(monkeypatch, fail_on={env.ids["p01"]}, boom_on={env.ids["p08"]})
    rt = SimpleNamespace()
    out = process_postings(env.settings, rt, sleep=calls["sleep"].append, apply_limit=10)
    assert len(calls["judge"]) == 6 and calls["apply"][:2] == [env.ids["p28"], env.ids["p01"]]  # 판정 전부 → 마감 임박순
    assert len(calls["apply"]) == 6 and len(set(calls["apply"])) == 6        # 실패한 공고를 같은 회차에 다시 집지 않음
    assert calls["sleep"] == [7] * 5                                         # 지원 사이 간격
    st = {r["posting_id"]: r["status"] for r in out["applied"]}
    assert st[env.ids["p01"]] == "failed" and st[env.ids["p08"]] == "failed"  # 한 건 실패 · 예외에도 계속 (N-12)
    (status,), = q("select submit_status from applications where posting_id = %s", (env.ids["p08"],))
    assert status == "failed"


def test_loop_respects_run_state_and_stop(env, monkeypatch):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.process import process_postings

    reset(env, stage="collected")
    calls = fake_jobs(monkeypatch)
    with connection() as conn:
        repo.update_app_settings(conn, run_state="paused", paused_until=datetime.now(UTC) + timedelta(days=1))
    out = process_postings(env.settings, SimpleNamespace(), sleep=lambda s: None)
    assert len(calls["judge"]) == 6 and calls["apply"] == [] and "paused" in out["apply_stopped"]  # 판정만

    with connection() as conn:
        repo.update_app_settings(conn, run_state="stopped", paused_until=None)
    assert process_postings(env.settings, SimpleNamespace())["skipped"] == "run_state stopped"

    reset(env)
    calls = fake_jobs(monkeypatch, stop_on=set(env.ids.values()))
    out = process_postings(env.settings, SimpleNamespace(), sleep=lambda s: None)
    assert len(calls["apply"]) == 1 and out["apply_stopped"] == "SourceBlocked"  # 출처 차단이면 회차를 멈춤


def test_lock_skips_second_runner(env, monkeypatch):
    from server.db.lock import job_lock
    from server.jobs.process import process_postings

    fake_jobs(monkeypatch)
    with job_lock() as got:
        assert got
        assert process_postings(env.settings, None)["skipped"].startswith("다른 곳")


def test_retry_and_recover(env):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.process import recover, retry

    n = {"c": 0}

    def flaky():
        n["c"] += 1
        if n["c"] < 2:
            raise TimeoutError("느림")
        return {"status": "done"}

    assert retry(flaky, 1, "t") == {"status": "done"}
    assert retry(lambda: 1 / 0, 1, "t")["status"] == "failed"

    reset(env)
    with connection() as conn:
        repo.create_submitting(conn, env.ids["p01"], "resume_data.md", "테스트")
        repo.set_posting_stage(conn, env.ids["p01"], "applying")
        repo.set_posting_stage(conn, env.ids["p08"], "applying")
    r = recover()
    assert r["needs_check"] == 1 and r["back_to_passed"] == 1


def test_wait_for_approval_when_user_present(env, monkeypatch):
    import server.jobs.process as proc
    from server import presence
    from server.db import repo
    from server.db.conn import connection

    reset(env)
    pid = env.ids["p01"]
    with connection() as conn:
        a = repo.create_approval(conn, "first_site_submit", "테스트", posting_id=pid)
    monkeypatch.setattr(proc, "apply_posting", lambda p, rt: {"posting_id": p, "status": "submitted"})
    presence.touch()
    ticks = []

    def sleep(sec):  # 두 번째 확인 때 사용자가 승인
        ticks.append(sec)
        if len(ticks) == 2:
            with connection() as conn:
                repo.decide_approval(conn, str(a["id"]), "approved")

    assert proc.wait_for_approval(pid, None, 5, sleep)["status"] == "submitted" and ticks == [5, 5]
    presence._last = 0.0
    assert not presence.active()


# ------------------------------------------------------------------ 승인 처리
def test_decide_site_login_ambiguous_and_resume(env):
    from server import approvals
    from server.db import repo
    from server.db.conn import connection

    reset(env)
    p1, p2, p3 = env.ids["p01"], env.ids["p08"], env.ids["p11"]
    with connection() as conn:
        repo.close_application(conn, p1, "manual", "SITE_LOGIN")
        repo.set_posting_stage(conn, p1, "manual")
        login = repo.create_approval(conn, "site_login", "로그인 필요", posting_id=p1)
        repo.set_posting_stage(conn, p2, "ambiguous")
        amb = repo.create_approval(conn, "ambiguous_posting", "애매", posting_id=p2)
        nores = repo.create_approval(conn, "no_resume_match", "이력서 없음", posting_id=p3)
    assert approvals.decide(str(login["id"]), "approve")["requeue"]
    assert q("select stage from postings where id = %s", (p1,))[0][0] == "passed"
    assert q("select submit_status from applications where posting_id = %s", (p1,))[0][0] == "failed"  # 대기열에 다시 들어감
    assert approvals.decide(str(amb["id"]), "reject")["status"] == "rejected"
    assert q("select stage from postings where id = %s", (p2,))[0][0] == "excluded"
    approvals.decide(str(nores["id"]), "reject")
    assert q("select stage from postings where id = %s", (p3,))[0][0] == "manual"
    assert approvals.decide(str(login["id"]), "approve")["changed"] is False  # 이미 결정된 것은 그대로
    with connection() as conn:
        fresh = repo.create_approval(conn, "ambiguous_posting", "애매", posting_id=p2)
    with pytest.raises(ValueError):
        approvals.decide(str(fresh["id"]), "maybe")


# ------------------------------------------------------------------ 면접 준비 (F-27 · F-28)
@pytest.fixture
def interview(env):
    from server.db import repo
    from server.db.conn import connection

    pid = env.ids["p16"]
    with connection() as conn:
        conn.execute("delete from interviews")
        conn.execute("delete from emails")
        created = repo.create_submitting(conn, pid, "resume_planner.md", "테스트")
        app = created["data"] if created["ok"] else repo.get_application_by_posting(conn, pid)
        repo.mark_application(conn, str(app["id"]), "submitted")
        e = repo._one(conn, """insert into emails (gmail_message_id, received_at, category, application_id)
                               values ('t-m04', now(), 'interview', %s) returning id""", (app["id"],))
        i = repo._one(conn, """insert into interviews (application_id, email_id, starts_at, is_online, location_text, interview_type)
                               values (%s, %s, %s, false, '경기 성남시 분당구 가상로 10', '1차 실무 면접') returning id""",
                      (app["id"], e["id"], datetime.now(UTC) + timedelta(days=5)))
    return str(i["id"])


def test_type_plan():
    from server.tools.prep_tools import type_plan

    kind, plan = type_plan("1차 실무 면접", 10)
    assert kind == "실무" and plan["직무"] + plan["경험"] >= 8 and sum(plan.values()) == 10
    kind, plan = type_plan("2차 임원 · 인성 면접", 10)
    assert kind == "인성" and plan["인성"] >= 5 and sum(plan.values()) == 10
    assert type_plan(None, 6)[0] == "미정" and sum(type_plan(None, 6)[1].values()) == 6


def test_write_prep_doc_checks_and_saves(env, interview):
    from server.jobs.prep import make_prep_runtime, prep_queue
    from server.tools import apply_tools, prep_tools

    rt = make_prep_runtime(env.settings)
    rt.verify_model = FakeVerify()
    token = apply_tools.current_apply.set(rt)
    try:
        info = prep_tools.get_interview(interview)["data"]
        assert info["type_kind"] == "실무" and info["questions"] == 10 and info["submitted_resume"] == "resume_planner.md"
        assert interview in [str(r["id"]) for r in prep_queue()]
        good = {"question": "라이브 이벤트를 어떻게 기획했나요?", "category": "경험",
                "answer": "라이브 이벤트를 기획하고 참여율을 집계해 보고했습니다.", "sources": ["resume_planner.md"]}
        none = {"question": "Unity를 써 보셨나요?", "category": "직무", "answer": "", "sources": []}
        r = prep_tools.write_prep_doc(interview, "모바일 RPG 콘텐츠를 기획하는 자리입니다.", [good] * 3)
        assert r["error"]["code"] == "INVALID"  # 질문 수
        bad = {**good, "answer": "참여율을 97% 올렸습니다."}  # 서류에 없는 숫자
        qs = [bad] + [good] * 8 + [none]
        r = prep_tools.write_prep_doc(interview, "모바일 RPG 콘텐츠를 기획하는 자리입니다.", qs)
        assert r["error"]["code"] == "UNSUPPORTED" and r["data"]["problems"][0]["question"] == 0
        r = prep_tools.write_prep_doc(interview, "모바일 RPG 콘텐츠를 기획하는 자리입니다.", qs)  # 두 번째: 막힌 답은 버림
        assert r["ok"] and r["data"]["dropped_answers"] == 1 and r["data"]["needs_prep"] == 2, r
    finally:
        apply_tools.current_apply.reset(token)
    text = (env.settings.path(env.settings.prep_dir) / r["data"]["file"]).read_text(encoding="utf-8")
    assert "97%" not in text and "준비 필요: 근거 확인 실패" in text and "준비 필요: 서류에 관련 경험 없음" in text
    assert "1차 실무 면접 (질문 구성: 실무)" in text and "미리내게임즈" in text
    for v in ("가상구직자", env.settings.profile_values().get("phone", "@@")):
        assert v not in text  # 개인 값 없음
    assert interview not in [str(r["id"]) for r in prep_queue()]  # 다 만든 면접은 대기열에서 빠짐


# ------------------------------------------------------------------ 코어 작업 · 스케줄러
def test_core_check_pause_and_cleanup(env):
    from server.core import Core
    from server.db import repo
    from server.db.conn import connection

    core = Core(env.settings)
    with connection() as conn:
        repo.update_app_settings(conn, run_state="paused", paused_until=datetime.now(UTC) - timedelta(minutes=1))
        conn.execute("update postings set deadline = %s, detail_text = 'x' where id = %s",
                     (date.today() - timedelta(days=40), env.ids["p23"]))
    r = core.check_pause("cli")["result"]
    assert r["asked"] and core.check_pause("cli")["result"]["reason"] == "이미 묻는 중"
    assert core.cleanup_details("cli")["result"]["cleared"] >= 1
    assert q("select detail_text from postings where id = %s", (env.ids["p23"],))[0][0] is None
    with connection() as conn:
        repo.update_app_settings(conn, run_state="active", paused_until=None)


def test_scheduler_jobs(env):
    from server.core import Core
    from server.scheduler import build_scheduler

    sch = build_scheduler(Core(env.settings))
    assert {j.id for j in sch.get_jobs()} == {"collect", "mail", "review_batch", "check_pause", "cleanup"}


def test_scheduler_reschedule_and_job_times(env):
    """앱에서 바꾼 수집 간격 · 묶음 시각이 돌고 있는 스케줄러에 걸리고, 다음 실행 시각을 읽을 수 있다 (#27)."""
    from datetime import time as dtime

    from server.core import Core
    from server.scheduler import build_scheduler, job_times, reschedule

    assert job_times(None) == {}
    sch = build_scheduler(Core(env.settings))
    sch.start(paused=True)    # 작업은 돌리지 않고 다음 실행 시각만 계산
    try:
        assert set(job_times(sch)) == {"collect", "mail", "review_batch", "check_pause", "cleanup"}
        assert reschedule(sch, {"collect_interval_min": 45, "review_batch_time": dtime(21, 30), "auto_submit": True}) == [
            "collect", "review_batch"]
        assert sch.get_job("collect").trigger.interval.total_seconds() == 45 * 60
        nxt = datetime.fromisoformat(job_times(sch)["review_batch"])
        assert (nxt.hour, nxt.minute) == (21, 30)
        assert reschedule(sch, {"review_batch_time": "08:05"}) == ["review_batch"]
        nxt = datetime.fromisoformat(job_times(sch)["review_batch"])
        assert (nxt.hour, nxt.minute) == (8, 5)
    finally:
        sch.shutdown(wait=False)


# ------------------------------------------------------------------ 앱 서버 (HTTP · WebSocket)
class StubCore:
    browser = "stub"

    def __init__(self):
        self.calls = []
        self.notify = None

    def run_state(self):
        return {"run_state": "active", "paused_until": None}

    def running(self):
        return ["collect"]

    def __getattr__(self, name):
        if name in ("collect", "mail", "process", "prep", "all"):
            return lambda trigger="manual", **kw: self.calls.append(name) or {"job": name}
        raise AttributeError(name)


def test_app_http_and_ws(env, monkeypatch):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from server.app import create_app
    from server.db import repo
    from server.db.conn import connection

    monkeypatch.setenv("AGENT_SERVER_TOKEN", "t0k")
    reset(env)
    core = StubCore()
    app = create_app(env.settings, core=core, scheduler=False, poll_sec=0.2)
    with TestClient(app) as c:
        assert c.get("/health").json()["ok"]
        assert c.get("/api/board").status_code == 401
        board = c.get("/api/board", headers={"Authorization": "Bearer t0k"}).json()
        assert board["counts"]["passed"] == 6 and board["run_state"] == "active"
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/ws?token=wrong") as ws:
                ws.receive_json()
        with c.websocket_connect("/ws?token=t0k") as ws:
            assert ws.receive_json()["type"] == "run_state.changed"
            ws.send_json({"type": "presence.active"})
            assert ws.receive_json()["data"]["ok"]
            ws.send_json({"type": "run.trigger", "data": {"kind": "mail"}})
            assert ws.receive_json()["data"]["data"] == {"started": "mail"}
            ws.send_json({"type": "criteria.save", "data": {"drop table": 1}})
            assert "모르는 조건 칸" in ws.receive_json()["data"]["error"]
            with connection() as conn:
                a = repo.create_approval(conn, "ambiguous_posting", "애매한 공고", posting_id=env.ids["p01"])
            seen = []
            for _ in range(30):
                m = ws.receive_json()
                seen.append(m["type"])
                if m["type"] == "approval.requested":
                    assert m["data"]["approval_id"] == str(a["id"]) and json.dumps(m, ensure_ascii=False)
                    break
            assert "approval.requested" in seen
            ws.send_json({"type": "approval.decide", "data": {"approval_id": str(a["id"]), "decision": "approve"}})
            for _ in range(30):
                m = ws.receive_json()
                if m["type"] == "reply":
                    assert m["data"]["data"]["requeue"] is True
                    break
    assert "mail" in core.calls and "process" in core.calls


def test_thread_id_is_new_every_call():
    """SQLite 체크포인터에 지난 대화가 남아 있어도 같은 메일 · 공고를 다시 처리할 때 새 대화로 시작한다."""
    from server.jobs.judge import thread_id

    a, b = thread_id("mail", "m04"), thread_id("mail", "m04")
    assert a != b and a.startswith("mail:m04:") and thread_id("apply", "x").split(":")[0] == "apply"


def test_app_applications_captures_settings(env, monkeypatch, tmp_path):
    """앱 화면용: 지원 내역(캡처 이름) · 캡처 이미지(captures 폴더 안만) · 설정 보기 · 자동 제출 바꾸기 (#25)."""
    from fastapi.testclient import TestClient

    from server.app import create_app
    from server.db import repo
    from server.db.conn import connection

    monkeypatch.setenv("AGENT_SERVER_TOKEN", "t0k")
    reset(env)
    shot = tmp_path / "20261215-091647_회사_abc_1_before_submit.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path.parent / "secret.png").write_bytes(b"x")
    settings = env.settings.model_copy(update={"capture_dir": str(tmp_path)})
    pid = env.ids["p01"]
    with connection() as conn:
        app_id = repo.create_submitting(conn, pid, "resume_data.md", "데이터 직무")["data"]["id"]
        repo.mark_application(conn, str(app_id), "submitted", filled_fields={
            "site_key": "external:x", "uploads": {"이력서": "resume_data.pdf"}, "captures": [str(shot)]})
        before = repo.get_app_settings(conn)["auto_submit"]
    H = {"Authorization": "Bearer t0k"}
    with TestClient(create_app(settings, core=StubCore(), scheduler=False, poll_sec=0.2)) as c:
        assert c.get("/api/applications").status_code == 401
        apps = c.get("/api/applications", headers=H).json()["applications"]
        a = next(x for x in apps if x["posting_id"] == pid)
        assert a["source_id"]
        assert a["captures"] == [shot.name] and a["uploads"] == {"이력서": "resume_data.pdf"} and a["submit_status"] == "submitted"
        assert c.get(f"/api/captures/{shot.name}").status_code == 401
        r = c.get(f"/api/captures/{shot.name}?token=t0k")
        assert r.status_code == 200 and r.content.startswith(b"\x89PNG")
        assert c.get("/api/captures/..%2Fsecret.png?token=t0k").status_code == 404
        assert c.get("/api/captures/nope.png?token=t0k").status_code == 404
        assert c.get("/api/status").status_code == 401
        status = c.get("/api/status", headers=H).json()   # #27: 스케줄러 없이 띄우면 꺼짐으로 보인다
        assert status["scheduler"] is False and status["next_runs"] == {} and status["running"] == ["collect"]
        assert status["run_state"] == "active"
        conns = {x["area"]: x for x in status["connections"]}   # #29: 실제 · 테스트 구분
        assert conns["결과 메일"]["real"] is (env.settings.mail == "gmail")
        assert all(x["real"] is False for x in status["connections"] if x["key"] in ("test_site", "replay", "local"))
        st = c.get("/api/settings", headers=H).json()
        assert "auto_submit" in st["app_settings"] and st["criteria"]["version"] >= 1
        assert "resume_data.md" in st["documents"]["resumes"] and "데이터" in st["documents"]["portfolio_sets"]
        with c.websocket_connect("/ws?token=t0k") as ws:
            ws.receive_json()
            ws.send_json({"type": "settings.save", "data": {"run_state": "stopped"}})
            assert "바꿀 수 없는 설정" in ws.receive_json()["data"]["error"]
            ws.send_json({"type": "settings.save", "data": {"auto_submit": not before}})
            for _ in range(30):
                m = ws.receive_json()
                if m["type"] == "reply":
                    assert m["data"]["data"] == {"auto_submit": not before}
                    break
    with connection() as conn:
        assert repo.get_app_settings(conn)["auto_submit"] is (not before)
        repo.update_app_settings(conn, auto_submit=before)


def test_app_documents_upload_and_tags(env, monkeypatch, tmp_path):
    """앱에서 서류 올리기 · 폴더 상태 · 태그 바꾸기 · 지우기 (#31). 서류 폴더는 임시 폴더."""
    from fastapi.testclient import TestClient

    from server.app import create_app

    monkeypatch.setenv("AGENT_SERVER_TOKEN", "t0k")
    folder = tmp_path / "docs"
    settings = env.settings.model_copy(update={"documents": {"folder": str(folder), "tags": {"old.md": ["데이터"]}}})
    pdf = (ROOT / "test_data/persona/docs/resume_data.pdf").read_bytes()
    H = {"Authorization": "Bearer t0k"}

    def reply(ws):
        for _ in range(30):
            m = ws.receive_json()
            if m["type"] == "reply":
                return m["data"]
        raise AssertionError("reply 없음")

    with TestClient(create_app(settings, core=StubCore(), scheduler=False, poll_sec=0.2)) as c:
        assert c.post("/api/documents", files=[("files", ("cv.pdf", pdf))]).status_code == 401
        r = c.post("/api/documents", headers=H, files=[("files", ("cv.pdf", pdf)), ("files", ("x.exe", b"1"))]).json()
        assert [x["ok"] for x in r["saved"]] == [True, False]
        assert (folder / "cv.pdf").is_file() and (folder / "cv.md").is_file()
        assert (folder / "agent_documents.yaml").is_file()               # config.yaml 태그를 옮겨 옴
        st = c.get("/api/documents", headers=H).json()
        assert {d["file"] for d in st["documents"]} == {"cv.pdf"} and st["missing"] == [{"file": "old.md", "where": "직무 태그"}]
        with c.websocket_connect("/ws?token=t0k") as ws:
            ws.receive_json()
            ws.send_json({"type": "documents.tags", "data": {"file": "cv.md", "tags": ["데이터", " 분석 "]}})
            assert reply(ws)["data"]["tags"] == ["데이터", "분석"]
            ws.send_json({"type": "documents.tags", "data": {"file": "old.md", "tags": []}})
            reply(ws)
            assert c.get("/api/settings", headers=H).json()["documents"]["resumes"] == {"cv.md": ["데이터", "분석"]}
            ws.send_json({"type": "documents.trash", "data": {"file": "cv.pdf"}})
            assert len(reply(ws)["data"]["moved"]) == 2
        assert c.get("/api/documents", headers=H).json()["documents"] == []
