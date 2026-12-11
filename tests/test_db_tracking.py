"""#3 DB 연결 · 실행 기록 (N-04, N-05, N-06, N-13).

공유 Supabase DB를 더럽히지 않게 임시 스키마(test_xxxx)에 001 · 002를 적용하고 끝나면 지운다.
DATABASE_URL이 없으면 건너뛴다.
"""
from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.tools import tool
from psycopg import sql

from server.config import load_settings
from server.db import repo
from server.db.conn import close_pool, connection, init_pool
from server.db.lock import job_lock
from server.db.migrate import apply_migrations
from server.tracking.run import start_run
from server.tracking.tools import clear_private_values, register_private_values, tracked
from server.tracking.usage import UsageCallback

load_settings()
URL = os.environ.get("DATABASE_URL", "").strip()
pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL 없음")


@pytest.fixture(scope="module", autouse=True)
def schema():
    name = f"test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(URL, connect_timeout=15) as conn:
        conn.execute(sql.SQL("create schema {}").format(sql.Identifier(name)))
        conn.execute(sql.SQL("set search_path to {}, public").format(sql.Identifier(name)))
        conn.commit()
        assert apply_migrations(conn) == ["001_init.sql", "002_rls_and_enums.sql"]
    init_pool(URL, min_size=1, max_size=3, search_path=name)
    yield name
    close_pool()
    with psycopg.connect(URL, connect_timeout=15, autocommit=True) as conn:
        conn.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(name)))


def _posting(conn, ext: str | None = None) -> str:
    repo.upsert_source(conn, "test_site", "test", "http://127.0.0.1:8800")
    p = repo.upsert_posting(conn, "test_site", ext or uuid.uuid4().hex[:8], "데이터 분석가", "가상기업", "http://127.0.0.1:8800/x")
    return str(p["id"])


def test_rls_enabled_on_every_table_and_server_can_still_write(schema):
    with connection() as conn:
        off = conn.execute(
            "select relname from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = %s and c.relkind = 'r' and not c.relrowsecurity",
            (schema,),
        ).fetchall()
        assert off == []
        assert repo.get_app_settings(conn)["run_state"] == "active"


def test_upsert_posting_dedupes(schema):
    with connection() as conn:
        repo.upsert_source(conn, "test_site", "test", "http://127.0.0.1:8800")
        a = repo.upsert_posting(conn, "test_site", "P01", "공고", "가상기업", "u", company_size=120, raw={"k": 1})
        b = repo.upsert_posting(conn, "test_site", "P01", "공고(수정)", "가상기업", "u")
        assert a["created"] is True and b["created"] is False and a["id"] == b["id"]
        assert repo.get_posting(conn, a["id"])["title"] == "공고(수정)"


def test_duplicate_application_is_blocked_by_unique_constraint(schema):
    with connection() as conn:
        pid = _posting(conn)
        first = repo.create_submitting(conn, pid, "resume_data.pdf", "데이터 직무")
        assert first["ok"] and first["data"]["submit_status"] == "submitting"
        second = repo.create_submitting(conn, pid)
        assert second["ok"] is False and second["error"]["code"] == "DUPLICATE"
        # 고유 제약에 막혀도 같은 트랜잭션의 다음 작업은 계속된다 (savepoint)
        assert conn.execute("select count(*) from applications where posting_id = %s", (pid,)).fetchone()[0] == 1
        # 다른 경로로 직접 넣어도 DB가 막는다
        with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
            conn.execute("insert into applications (posting_id) values (%s)", (pid,))


def test_failed_application_can_retry_on_same_row(schema):
    with connection() as conn:
        pid = _posting(conn)
        app = repo.create_submitting(conn, pid)["data"]
        repo.mark_application(conn, app["id"], "failed", reason="일시 오류")
        again = repo.create_submitting(conn, pid)
        assert again["ok"] and again["data"]["id"] == app["id"]
        done = repo.mark_application(conn, app["id"], "submitted", filled_fields={"이름": "profile.name"})
        assert done["result_status"] == "applied" and done["submitted_at"] is not None
        assert repo.create_submitting(conn, pid)["error"]["code"] == "DUPLICATE"


def test_judgment_with_items(schema):
    with connection() as conn:
        pid = _posting(conn)
        c = repo.save_criteria(conn, keywords=["데이터"], regions=["서울"])
        items = [
            {"criterion": "keyword", "result": "met", "reason": "제목에 데이터", "evidence_quote": "데이터 분석가"},
            {"criterion": "company_size", "result": "unknown", "reason": "정보 없음"},
        ]
        j = repo.save_judgment(conn, pid, c["version"], "ambiguous", "rule", items)
        j2 = repo.save_judgment(conn, pid, c["version"], "pass", "user", items[:1])
        assert j["id"] == j2["id"]
        assert [i["criterion"] for i in repo.get_judgment_items(conn, j["id"])] == ["keyword"]


def test_run_events_and_llm_usage_are_recorded(schema):
    register_private_values(["가상구직자", "010-0000-0000"])

    @tool
    @tracked("judge")
    def get_posting(posting_id: str, note: str = "") -> dict:
        """테스트용 도구."""
        return {"ok": True, "data": {"title": "데이터 분석가"}, "error": None}

    @tool
    @tracked("apply")
    def submit_application(posting_id: str) -> dict:
        """테스트용 제출 도구."""
        return {"ok": False, "data": None, "error": {"code": "DUPLICATE", "message": "이미 지원"}}

    with connection() as conn:
        pid = _posting(conn)
    try:
        with start_run("cli") as run_id:
            assert get_posting.invoke({"posting_id": pid, "note": "가상구직자 010-0000-0000 메모"})["ok"]
            submit_application.invoke({"posting_id": pid})
            cb = UsageCallback("judge")
            msg = AIMessage("ok", usage_metadata={"input_tokens": 4200, "output_tokens": 120, "total_tokens": 4320},
                            response_metadata={"model_name": "claude-haiku-5-5"})
            cb.on_llm_end(LLMResult(generations=[[ChatGeneration(message=msg)]]), run_id=uuid.uuid4())
    finally:
        clear_private_values()

    with connection() as conn:
        run = conn.execute("select status, ended_at from runs where id = %s", (run_id,)).fetchone()
        assert run[0] == "done" and run[1] is not None
        events = conn.execute(
            "select step, tool, input_summary, result, control, posting_id::text from run_events where run_id = %s order by id",
            (run_id,),
        ).fetchall()
        assert [(e[0], e[1]) for e in events] == [("judge", "get_posting"), ("apply", "submit_application")]
        assert "가상구직자" not in events[0][2] and "010-0000-0000" not in events[0][2] and "[개인값]" in events[0][2]
        assert events[0][3] == "ok title" and events[0][5] == pid
        assert events[1][3].startswith("error DUPLICATE") and events[1][4] == "silent"
        usage = repo.usage_by_task(conn, run_id)
        assert usage[0]["task"] == "judge" and usage[0]["model"] == "claude-haiku-5-5"
        assert usage[0]["input_tokens"] == 4200 and usage[0]["output_tokens"] == 120


def test_failed_run_is_marked(schema):
    with pytest.raises(RuntimeError):
        with start_run("manual") as run_id:
            raise RuntimeError("boom")
    with connection() as conn:
        assert conn.execute("select status from runs where id = %s", (run_id,)).fetchone()[0] == "failed"


def test_tool_outside_run_is_not_recorded(schema):
    @tracked("system")
    def ping() -> dict:
        return {"ok": True, "data": None, "error": None}

    with connection() as conn:
        before = conn.execute("select count(*) from run_events").fetchone()[0]
    assert ping()["ok"]
    with connection() as conn:
        assert conn.execute("select count(*) from run_events").fetchone()[0] == before


def test_advisory_lock_blocks_second_holder(schema):
    with job_lock("job:test_lock") as first:
        assert first is True
        with job_lock("job:test_lock") as second:  # 풀의 다른 연결 = 다른 세션
            assert second is False
    with job_lock("job:test_lock") as again:
        assert again is True


def test_recover_stuck_postings(schema):
    with connection() as conn:
        a, b = _posting(conn), _posting(conn)
        repo.set_posting_stage(conn, a, "applying")
        repo.set_posting_stage(conn, b, "applying")
        repo.create_submitting(conn, a)
        r = repo.recover_stuck_postings(conn)
        assert r == {"needs_check": 1, "back_to_passed": 1}
        assert repo.get_application_by_posting(conn, a)["submit_status"] == "needs_check"
        assert repo.get_posting(conn, b)["stage"] == "passed"
