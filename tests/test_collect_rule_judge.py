"""#5 어댑터 · 수집 · 규칙 판정 (F-05, F-07, F-09, F-11, N-08)."""
from __future__ import annotations

import pytest
from conftest import needs_db, run_site

from eval.score_rule_judge import score
from server.jobs.parse import parse_company_size, parse_experience, parse_salary, strip_platform_text
from server.jobs.rule_judge import judge_employment_type, judge_region, judge_salary

# --- 규칙 · 파서 (DB 없이) ---------------------------------------------------------------

def test_rule_judge_matches_golden_set():
    hit, total, misses = score()
    assert total == 180 and misses == [], misses


@pytest.mark.parametrize("text,want", [
    ("신입·경력", (0, None)), ("경력무관", (0, None)), ("경력 1~4년", (1, 4)), ("경력 5년↑", (5, None)),
    ("경력 3년 이상", (3, None)), (None, None), ("", None),
])
def test_parse_experience(text, want):
    assert parse_experience(text) == want


def test_parse_salary_and_size():
    assert parse_salary("3,400~4,000만원") == (s := parse_salary("3,400~4,000만원")) and (s.low, s.high) == (3400, 4000)
    assert (parse_salary("3,000만원 이상").low, parse_salary("3,000만원 이상").high) == (3000, None)
    assert parse_salary("회사내규에 따름") is None and parse_salary("면접 후 결정") is None
    assert parse_company_size("사원수* 28 명") == 28 and parse_company_size("사원수 1,200 명") == 1200
    assert parse_company_size(None) is None


def test_rule_edge_cases():
    assert judge_region("경기 성남시 분당구", ["서울", "경기 성남시"])["result"] == "met"
    assert judge_region("경기 성남시청앞", ["경기 성남시"])["result"] == "violated"  # 접두어만 같은 다른 지역
    assert judge_region("전국 (프로젝트별 배치)", ["서울"])["result"] == "unknown"
    assert judge_employment_type("정규직 (수습 3개월)", ["정규직"])["result"] == "met"
    assert judge_employment_type("인턴 (정규직 전환 가능)", ["정규직"])["result"] == "unknown"
    assert judge_employment_type("정규직 수습기간 3개월", ["정규직"])["result"] == "met"
    assert judge_employment_type("계약직 1년, 정규직 전환 가능", ["정규직"])["result"] == "unknown"
    assert judge_employment_type("인턴직 3개월, 정규직 전환 가능", ["정규직"])["result"] == "unknown"
    assert judge_salary("3,000~3,600만원", 3200)["result"] == "unknown"
    assert judge_salary("3,000만원", 3200)["result"] == "violated"


def test_strip_platform_text():
    assert strip_platform_text("[담당업무]\n- 분석\n\n[AI 예상 면접 질문]\n- 왜?") == "[담당업무]\n- 분석"


# --- 테스트 사이트 + 임시 DB ---------------------------------------------------------------

@pytest.fixture(scope="module")
def env(schema, tmp_path_factory):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.seed import load_criteria_file, seed_criteria

    with connection() as conn:
        seed_criteria(conn, load_criteria_file("test_data/persona/criteria.yaml"))
        repo.update_app_settings(conn, page_delay_sec=0)
    with run_site(tmp_path_factory.mktemp("site")) as base:
        from server.adapters.test_site import TestSiteSource

        src = TestSiteSource(base, tmp_path_factory.mktemp("profile"))
        try:
            yield src
        finally:
            src.close()


def _rows(sql_text, params=()):
    from server.db.conn import connection

    with connection() as conn:
        return conn.execute(sql_text, params).fetchall()


@needs_db
def test_collect_stores_new_only_and_filters_ads(env):
    from server.jobs.collect import collect_new_postings
    from server.tracking.run import start_run

    with start_run("cli") as run_id:
        first = collect_new_postings(env)
    assert first["ok"], first
    assert first["data"]["new"] > 0
    locs = [r[0] for r in _rows("select location from postings")]
    assert all(loc.split()[0] in ("서울", "경기") for loc in locs)
    assert _rows("select count(*) from postings where external_id like 'AD%%'")[0][0] == 0  # 광고는 다시 걸러짐
    assert first["data"]["off_region"] >= 2

    second = collect_new_postings(env)
    assert second["ok"] and second["data"]["new"] == 0  # 같은 공고 두 번 수집 안 됨 (F-07)
    assert any(second["data"]["stopped_at"].values())
    assert _rows("select count(*) from postings")[0][0] == first["data"]["new"]

    ev = _rows("select step, tool, result from run_events where run_id = %s", (run_id,))
    assert ev and ev[0][:2] == ("collect", "collect_new_postings") and ev[0][2].startswith("ok")


@needs_db
def test_fetch_detail_strips_platform_text_and_fills_columns(env):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.collect import fetch_posting_detail

    with connection() as conn:  # p23: 본문 끝에 플랫폼 문구, 사원수 별표 표기
        pid = str(repo.upsert_posting(conn, "test_site", "P23", "공고", "회사", env.base_url + "/x")["id"])
    r = fetch_posting_detail(env, pid)
    assert r["ok"], r
    with connection() as conn:
        p = repo.get_posting(conn, pid)
    assert "AI 예상 면접 질문" not in p["detail_text"] and "첨부 가능 파일" not in p["detail_text"]
    assert p["company_size"] == 150 and p["salary_min_manwon"] == 3200 and p["experience_min_years"] == 0
    assert p["raw"]["summary"]["사원수"].startswith("사원수")


@needs_db
def test_rule_judge_job_excludes_or_returns_remaining(env):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.collect import fetch_posting_detail, judge_posting_by_rules

    ids = {}
    with connection() as conn:
        for ext in ("P06", "P01"):  # p06: 경력 5년↑ (위반), p01: 규칙 조건 전부 충족
            ids[ext] = str(repo.upsert_posting(conn, "test_site", ext, "공고", "회사", env.base_url + "/x")["id"])
    for pid in ids.values():
        assert fetch_posting_detail(env, pid)["ok"]

    excluded = judge_posting_by_rules(ids["P06"])
    assert excluded["ok"] and excluded["data"]["verdict"] == "excluded"
    rest = judge_posting_by_rules(ids["P01"])
    assert rest["data"]["verdict"] is None and rest["data"]["remaining"] == ["keyword"]
    with connection() as conn:
        assert repo.get_posting(conn, ids["P06"])["stage"] == "excluded"
        assert repo.get_posting(conn, ids["P01"])["stage"] == "collected"
        j = conn.execute("select decided_by, verdict from judgments where posting_id = %s", (ids["P06"],)).fetchone()
        assert j == ("rule", "excluded")


@needs_db
def test_captcha_blocks_source(env, tmp_path_factory):
    from server.adapters.test_site import TestSiteSource
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.collect import collect_new_postings

    with run_site(tmp_path_factory.mktemp("site2"), captcha_limit=0) as base:
        src = TestSiteSource(base, tmp_path_factory.mktemp("profile2"))
        try:
            r = collect_new_postings(src)
            assert r["ok"] is False and r["error"]["code"] == "BLOCKED"
            assert src.check_session() == "blocked"
        finally:
            src.close()
    with connection() as conn:
        s = conn.execute("select status, blocked_reason from sources where id = 'test_site'").fetchone()
        assert s[0] == "blocked" and "BLOCKED" in s[1]
        again = collect_new_postings(src)
        assert again["error"]["code"] == "BLOCKED"  # 멈춘 출처는 다시 요청하지 않음
        repo.set_source_status(conn, "test_site", "active")


def test_test_site_source_refuses_non_local_url():
    from server.adapters.test_site import TestSiteSource

    with pytest.raises(ValueError):
        TestSiteSource("https://www.saramin.co.kr")
