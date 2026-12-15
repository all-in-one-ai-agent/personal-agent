"""규칙 판정 (F-09, F-11). 숫자 · 목록으로 되는 조건을 LLM 없이 판정한다.

규칙 표는 golden/README.md. 해석이 필요한 조건(keyword: 직무가 같은지)은 remaining으로 돌려주고 judge 에이전트가 맡는다.
공고 입력 키: company, location, experience_text, employment_type, salary_text, company_size(int | None)
조건 입력 키: criteria 테이블 칸 (keywords, regions, max_experience_years, min_company_size,
              employment_types, min_salary_manwon, exclude_companies). 값이 비어 있으면 그 조건은 '조건 없음' → met
"""
from __future__ import annotations

from typing import Any

from server.jobs.parse import parse_experience, parse_salary

RULE_CRITERIA = ["region", "experience", "company_size", "employment_type", "salary", "exclude_company"]
LLM_CRITERIA = ["keyword"]
UNSPECIFIED_REGIONS = ("전국", "해외", "재택")


def _item(criterion: str, result: str, reason: str, quote: str | None = None) -> dict:
    return {"criterion": criterion, "result": result, "method": "rule", "reason": reason,
            "evidence_quote": quote, "evidence_verified": quote is not None}


def judge_region(location: str | None, regions: list[str]) -> dict:
    if not regions:
        return _item("region", "met", "지역 조건 없음")
    loc = (location or "").strip()
    if not loc or loc.startswith(UNSPECIFIED_REGIONS):
        return _item("region", "unknown", "근무지가 특정되지 않음", loc or None)
    for r in regions:
        if loc == r or loc.startswith(r + " "):
            return _item("region", "met", f"근무지가 조건 지역({r})", loc)
    return _item("region", "violated", f"근무지가 조건 지역({', '.join(regions)}) 밖", loc)


def judge_experience(text: str | None, max_years: int | None) -> dict:
    if max_years is None:
        return _item("experience", "met", "경력 조건 없음")
    exp = parse_experience(text)
    if exp is None:
        return _item("experience", "unknown", "경력 표기 없음")
    low = exp[0]
    if low <= max_years:
        return _item("experience", "met", f"요구 최소 경력 {low}년 ≤ 기준 {max_years}년", text)
    return _item("experience", "violated", f"요구 최소 경력 {low}년 > 기준 {max_years}년", text)


def judge_company_size(size: int | None, size_text: str | None, min_size: int | None) -> dict:
    if min_size is None:
        return _item("company_size", "met", "사원수 조건 없음")
    if size is None:
        return _item("company_size", "unknown", "사원수 정보 없음")
    if size >= min_size:
        return _item("company_size", "met", f"사원수 {size}명 ≥ 기준 {min_size}명", size_text)
    return _item("company_size", "violated", f"사원수 {size}명 < 기준 {min_size}명", size_text)


def judge_employment_type(text: str | None, wanted: list[str]) -> dict:
    if not wanted:
        return _item("employment_type", "met", "고용형태 조건 없음")
    if not text:
        return _item("employment_type", "unknown", "고용형태 표기 없음")
    # '정규직 수습기간 3개월'은 정규직, '정규직 전환 가능'은 전환 언급으로 본다
    parts = [part.split("(")[0].strip() for part in text.split(",")]
    hit = [w for w in wanted if any(p.split(" ")[0] == w and "전환" not in p for p in parts)]
    if hit:
        return _item("employment_type", "met", f"고용형태에 {hit[0]} 포함", text)
    if any(w in text for w in wanted):  # 예: '인턴 (정규직 전환 가능)'
        return _item("employment_type", "unknown", "조건 고용형태로 시작하지 않지만 전환 언급 있음", text)
    return _item("employment_type", "violated", f"고용형태가 {', '.join(wanted)} 아님", text)


def judge_salary(text: str | None, min_manwon: int | None) -> dict:
    if min_manwon is None:
        return _item("salary", "met", "연봉 조건 없음")
    s = parse_salary(text)
    if s is None:
        return _item("salary", "unknown", "연봉 숫자 정보 없음")
    if s.low >= min_manwon:
        return _item("salary", "met", f"연봉 하한 {s.low}만원 ≥ 기준 {min_manwon}만원", text)
    if s.high is not None and s.high < min_manwon:
        return _item("salary", "violated", f"연봉 {s.high}만원 < 기준 {min_manwon}만원", text)
    return _item("salary", "unknown", f"연봉 범위가 기준 {min_manwon}만원에 걸침", text)


def judge_exclude_company(company: str, excludes: list[str]) -> dict:
    if company in (excludes or []):
        return _item("exclude_company", "violated", "제외 회사 목록에 있음", company)
    return _item("exclude_company", "met", "제외 회사 아님")


def overall(results: list[str]) -> str:
    """위반 하나라도 → excluded, 정보 없음 → ambiguous, 전부 충족 → pass (3번 문서 record_judgment)."""
    if "violated" in results:
        return "excluded"
    return "ambiguous" if "unknown" in results else "pass"


def rule_judge(posting: dict[str, Any], criteria: dict[str, Any]) -> dict:
    """조건별 규칙 결과 + 남은 조건. 위반이 있으면 남은 조건과 상관없이 verdict=excluded로 끝낸다."""
    items = [
        judge_region(posting.get("location"), criteria.get("regions") or []),
        judge_experience(posting.get("experience_text"), criteria.get("max_experience_years")),
        judge_company_size(posting.get("company_size"), posting.get("company_size_text"), criteria.get("min_company_size")),
        judge_employment_type(posting.get("employment_type"), criteria.get("employment_types") or []),
        judge_salary(posting.get("salary_text"), criteria.get("min_salary_manwon")),
        judge_exclude_company(posting.get("company", ""), criteria.get("exclude_companies") or []),
    ]
    remaining = [c for c in LLM_CRITERIA if criteria.get("keywords")]
    results = [i["result"] for i in items]
    verdict = "excluded" if "violated" in results else (None if remaining else overall(results))
    return {"items": items, "remaining": remaining, "verdict": verdict}
