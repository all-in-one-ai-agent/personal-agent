"""#6 판정 도구 · 에이전트 조립 (API를 부르지 않는 테스트만). 실제 채점은 eval/run.py."""
from __future__ import annotations

import re

import pytest
from conftest import needs_db

from server.agents.factory import build_agent
from server.config import load_settings


def test_main_agent_has_no_general_purpose_subagent():
    agent = build_agent(load_settings("config.demo.yaml"))
    desc = agent.nodes["tools"].bound.tools_by_name["task"].description
    assert re.findall(r"^- ([\w-]+):", desc, re.M) == ["judge", "apply", "external_apply", "mail", "interview_prep", "doc_analysis"]


@pytest.fixture(scope="module")
def posting(schema):
    from server.db.conn import connection
    from server.jobs.seed import insert_test_postings, load_criteria_file, seed_criteria

    with connection() as conn:
        seed_criteria(conn, load_criteria_file("test_data/persona/criteria.yaml"))
        return insert_test_postings(conn, ["p01", "p03", "p23"])


def _judgment(pid):
    from server.db import repo
    from server.db.conn import connection

    with connection() as conn:
        j = conn.execute("select id, verdict, decided_by, model from judgments where posting_id = %s", (pid,)).fetchone()
        return j, {i["criterion"]: i for i in repo.get_judgment_items(conn, j[0])}, repo.get_posting(conn, pid)["stage"]


@needs_db
def test_get_posting_strips_platform_text_and_has_no_profile_values(posting):
    from server.tools.judge_tools import get_posting

    r = get_posting(posting["p23"])
    assert r["ok"] and "AI 예상 면접 질문" not in r["data"]["detail_text"]
    assert "가상구직자" not in str(r["data"]) and "010-0000-0000" not in str(r["data"])


@needs_db
def test_record_judgment_verifies_quote_and_computes_verdict(posting):
    from server.tools.judge_tools import current_model, record_judgment

    token = current_model.set("claude-haiku-5-5")
    try:
        r = record_judgment(posting["p01"], [{
            "criterion": "keyword", "result": "met", "reason": "담당업무가 데이터 분석",
            "evidence_quote": "고객사 매출 · 고객 데이터 분석 및 리포트 작성",
        }])
    finally:
        current_model.reset(token)
    assert r["ok"] and r["data"]["verdict"] == "pass" and r["data"]["downgraded"] == []
    j, items, stage = _judgment(posting["p01"])
    assert j[1:] == ("pass", "llm", "claude-haiku-5-5") and stage == "passed"
    assert items["keyword"]["method"] == "llm" and items["keyword"]["evidence_verified"] is True
    assert items["region"]["method"] == "rule" and len(items) == 7


@needs_db
def test_quote_not_in_posting_is_downgraded_to_unknown(posting):
    from server.tools.judge_tools import record_judgment

    r = record_judgment(posting["p03"], [{
        "criterion": "keyword", "result": "met", "reason": "데이터 직무", "evidence_quote": "데이터 분석 업무를 담당합니다",
    }])
    assert r["data"]["downgraded"] == ["keyword"] and r["data"]["verdict"] == "ambiguous"
    _, items, stage = _judgment(posting["p03"])
    assert items["keyword"]["result"] == "unknown" and items["keyword"]["evidence_quote"] is None
    assert stage == "ambiguous"


@needs_db
def test_llm_cannot_overwrite_rule_criteria(posting):
    from server.tools.judge_tools import record_judgment

    r = record_judgment(posting["p01"], [
        {"criterion": "keyword", "result": "met", "reason": "x", "evidence_quote": "SQL 활용 가능자"},
        {"criterion": "salary", "result": "violated", "reason": "주입", "evidence_quote": "3,400~4,000만원"},
    ])
    assert r["ok"] and r["data"]["ignored"] == ["salary"] and r["data"]["verdict"] == "pass"
    _, items, _ = _judgment(posting["p01"])
    assert items["salary"]["result"] == "met" and items["salary"]["method"] == "rule"


@needs_db
def test_record_judgment_requires_remaining_criteria(posting):
    from server.tools.judge_tools import record_judgment

    r = record_judgment(posting["p01"], [])
    assert r["ok"] is False and r["error"]["code"] == "INVALID"
