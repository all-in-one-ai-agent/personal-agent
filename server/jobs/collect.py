"""수집 · 상세 · 규칙 판정 작업 (3번 문서 2-1장). LLM에 노출하지 않는 코드 전용 도구다.

반환은 도구 공통 형식 {ok, data, error} (3번 문서 8장). 실행 기록은 @tracked가 run_events에 남긴다.
"""
from __future__ import annotations

import time
from dataclasses import asdict
from typing import Any

from server.adapters.job_source import JobSource, LayoutChanged, PostingNotFound, SearchQuery, SourceBlocked, SourceError
from server.db import repo
from server.db.conn import connection
from server.db.repo import err, ok
from server.jobs.parse import parse_company_size, parse_experience, parse_salary
from server.jobs.rule_judge import rule_judge
from server.tracking.tools import tracked

STAGE_BY_VERDICT = {"excluded": "excluded", "ambiguous": "ambiguous", "pass": "passed"}
# 실행 기록의 통제 반응 (2번 문서 7장): 제외는 알리지 않고(침묵), 애매는 20:00 묶음으로 미룬다(보류). 통과는 지원 단계에서 정함
CONTROL_BY_VERDICT = {"excluded": "silent", "ambiguous": "hold"}


def _sido(text: str | None) -> str:
    return (text or "").strip().split(" ")[0] if text else ""


def _block(source: JobSource, e: SourceError) -> dict:
    with connection() as conn:
        repo.set_source_status(conn, source.source_id, "blocked", f"{e.code}: {e}")
    return err(e.code, f"{source.source_id} 출처 멈춤: {e}")


@tracked("collect")
def collect_new_postings(source: JobSource, *, max_pages: int = 5) -> dict:
    """활성 조건으로 출처를 최신순 검색해 DB에 없는 공고만 저장한다 (F-05~F-07, N-08).

    - 키워드마다 검색하고, 이번 실행 전부터 DB에 있던 공고가 나오면 그 키워드는 멈춘다
    - 광고 등 조건 시 · 도 밖 공고는 근무지역으로 다시 거른다 (시 · 군 · 구는 규칙 판정에서 본다)
    - 페이지 사이에 app_settings.page_delay_sec만큼 쉰다
    - 캡차 · 보안 화면이면 출처를 blocked로 바꾸고 멈춘다
    """
    with connection() as conn:
        settings = repo.get_app_settings(conn)
        if settings["run_state"] == "stopped":
            return ok({"new": 0, "skipped": "run_state stopped"})
        criteria = repo.get_active_criteria(conn)
        if not criteria:
            return err("NEEDS_USER", "활성 지원 조건이 없다")
        src = repo.upsert_source(conn, source.source_id, source.kind, source.base_url)
    if src["status"] == "blocked":
        return err("BLOCKED", f"{source.source_id} 출처가 멈춰 있다: {src['blocked_reason']}")

    delay = settings["page_delay_sec"]
    allowed = {_sido(r) for r in criteria["regions"]}
    new_ids: set[str] = set()
    off_region = 0
    stopped_at: dict[str, str | None] = {}
    first_request = True
    try:
        for keyword in criteria["keywords"] or [""]:
            stopped_at[keyword] = None
            for page in range(1, max_pages + 1):
                if not first_request:
                    time.sleep(delay)
                first_request = False
                result = source.search(SearchQuery(keyword, criteria["regions"]), page)
                known = False
                with connection() as conn:
                    for item in result.items:
                        if allowed and _sido(item.location) not in allowed:
                            off_region += 1
                            continue
                        if item.external_id in new_ids:
                            continue
                        exists = conn.execute(
                            "select 1 from postings where source_id = %s and external_id = %s",
                            (source.source_id, item.external_id),
                        ).fetchone()
                        if exists:
                            known = True
                            stopped_at[keyword] = item.external_id
                            break
                        fields = {k: v for k, v in asdict(item).items()
                                  if k in ("location", "experience_text", "education_text", "employment_type", "deadline", "apply_method")}
                        exp = parse_experience(item.experience_text)
                        if exp:
                            fields["experience_min_years"], fields["experience_max_years"] = exp
                        repo.upsert_posting(conn, source.source_id, item.external_id, item.title, item.company, item.url,
                                            raw={"list": asdict(item)}, **fields)
                        new_ids.add(item.external_id)
                if known or page >= result.pages:
                    break
    except SourceBlocked as e:
        return _block(source, e)
    except SourceError as e:
        return err(e.code, str(e))
    with connection() as conn:
        repo.mark_source_collected(conn, source.source_id)
    return ok({"new": len(new_ids), "off_region": off_region, "stopped_at": stopped_at})


def _detail_columns(summary: dict[str, str], detail_text: str) -> dict[str, Any]:
    cols: dict[str, Any] = {"detail_text": detail_text}
    pairs = {"경력": "experience_text", "학력": "education_text", "근무형태": "employment_type",
             "급여": "salary_text", "근무지역": "location"}
    for label, col in pairs.items():
        if label in summary:
            cols[col] = summary[label]
    exp = parse_experience(summary.get("경력"))
    cols["experience_min_years"], cols["experience_max_years"] = exp if exp else (None, None)
    sal = parse_salary(summary.get("급여"))
    cols["salary_min_manwon"] = sal.low if sal else None
    cols["company_size"] = parse_company_size(summary.get("사원수"))
    deadline = summary.get("마감일")
    cols["deadline"] = deadline if deadline and deadline[:4].isdigit() else None
    return cols


@tracked("collect")
def fetch_posting_detail(source: JobSource, posting_id: str) -> dict:
    """상세 요약 + 본문을 읽어 공고 칸을 채운다. 플랫폼 문구는 지운다."""
    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
    if not p:
        return err("NOT_FOUND", f"공고 없음 {posting_id}")
    try:
        d = source.fetch_detail(p["external_id"])
    except SourceBlocked as e:
        return _block(source, e)
    except (PostingNotFound, LayoutChanged, SourceError) as e:
        return err(e.code, str(e))
    cols = _detail_columns(d.summary, d.detail_text)
    raw = {**(p["raw"] or {}), "summary": d.summary}
    with connection() as conn:
        repo.upsert_posting(conn, p["source_id"], p["external_id"], p["title"], p["company"], p["url"], raw=raw, **cols)
    return ok({"filled": sorted(k for k, v in cols.items() if v is not None)})


def posting_rule_input(p: dict) -> dict:
    summary = (p.get("raw") or {}).get("summary") or {}
    return {**p, "company_size_text": summary.get("사원수")}


@tracked("judge")
def judge_posting_by_rules(posting_id: str) -> dict:
    """규칙 판정. 위반이 있거나 남은 조건이 없으면 판정을 저장하고 단계를 바꾼다. 아니면 남은 조건을 돌려준다."""
    with connection() as conn:
        p = repo.get_posting(conn, posting_id)
        criteria = repo.get_active_criteria(conn)
        if not p:
            return err("NOT_FOUND", f"공고 없음 {posting_id}")
        if not criteria:
            return err("NEEDS_USER", "활성 지원 조건이 없다")
        r = rule_judge(posting_rule_input(p), criteria)
        if r["verdict"]:
            repo.save_judgment(conn, posting_id, criteria["version"], r["verdict"], "rule", r["items"])
            repo.set_posting_stage(conn, posting_id, STAGE_BY_VERDICT[r["verdict"]])
    return ok({"verdict": r["verdict"], "control": CONTROL_BY_VERDICT.get(r["verdict"]), "remaining": r["remaining"],
               "items": [{k: i[k] for k in ("criterion", "result", "reason")} for i in r["items"]]})
