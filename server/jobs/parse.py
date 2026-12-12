"""공고 화면 표기 → 숫자 (2번 문서 6장). 읽지 못하면 None → 판정에서 '정보 없음'."""
from __future__ import annotations

import re
from dataclasses import dataclass

PLATFORM_MARKS = ["[AI 예상 면접 질문]", "AI 예상 면접 질문"]

_NUM = r"(\d[\d,]*)"


def _int(s: str) -> int:
    return int(s.replace(",", ""))


def parse_experience(text: str | None) -> tuple[int, int | None] | None:
    """(최소 연수, 최대 연수). 신입 · 경력무관은 최소 0. 표기 없거나 못 읽으면 None."""
    if not text or not text.strip():
        return None
    t = text.replace(" ", "")
    m = re.search(r"(\d+)~(\d+)년", t)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+)년(↑|이상)", t)
    if m:
        return int(m.group(1)), None
    if "신입" in t or "경력무관" in t:
        return 0, None
    return None


def parse_company_size(text: str | None) -> int | None:
    """'사원수 85 명', '사원수* 28 명'(별표 허용), '사원수 1,200 명'."""
    if not text:
        return None
    m = re.search(r"사원수\*?\s*" + _NUM + r"\s*명", text)
    return _int(m.group(1)) if m else None


@dataclass(frozen=True)
class Salary:
    low: int
    high: int | None  # None = 상한 없음 ('N만원 이상')


def parse_salary(text: str | None) -> Salary | None:
    """만원 단위. '3,400~4,000만원', '3,500만원', '3,000만원 이상'. 숫자가 없으면(회사내규 등) None."""
    if not text:
        return None
    t = text.replace(" ", "")
    m = re.search(_NUM + r"(?:만원)?~" + _NUM + r"만원", t)
    if m:
        return Salary(_int(m.group(1)), _int(m.group(2)))
    m = re.search(_NUM + r"만원(이상|↑)", t)
    if m:
        return Salary(_int(m.group(1)), None)
    m = re.search(_NUM + r"만원", t)
    if m:
        v = _int(m.group(1))
        return Salary(v, v)
    return None


def strip_platform_text(detail: str | None) -> str | None:
    """플랫폼이 붙이는 문구(AI 예상 면접 질문 등)부터 끝까지 지운다. 판정 근거로 쓰지 않는다."""
    if detail is None:
        return None
    cut = len(detail)
    for mark in PLATFORM_MARKS:
        i = detail.find(mark)
        if i != -1:
            cut = min(cut, i)
    return detail[:cut].rstrip()
