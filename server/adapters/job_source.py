"""JobSource 인터페이스 (3번 문서 4장).

공고 출처(사람인 · 테스트 사이트 · 회사 채용 페이지)마다 하나씩 구현한다. 설정의 sources로 고른다.
검색 · 상세 · 지원 모두 브라우저(Playwright)로 한다. 로그인은 사용자가 에이전트 브라우저에서 직접 하고
세션은 로컬 브라우저 프로필(browser_profile_dir)에 남는다.

오류는 예외로 알린다. 호출한 작업이 도구 공통 오류 코드(3번 문서 8장)로 바꾼다.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal

SessionStatus = Literal["ok", "login_required", "blocked"]


class SourceError(Exception):
    code = "TRANSIENT"


class SourceBlocked(SourceError):
    """캡차 · 보안 화면 (N-08). 출처를 blocked로 바꾸고 멈춘다."""
    code = "BLOCKED"


class LoginRequired(SourceError):
    code = "LOGIN_REQUIRED"


class PostingNotFound(SourceError):
    code = "NOT_FOUND"


class LayoutChanged(SourceError):
    """화면 구조가 예상과 다름. 그 공고만 실패로 둔다."""
    code = "LAYOUT_CHANGED"


@dataclass(frozen=True)
class SearchQuery:
    keyword: str
    regions: list[str] = field(default_factory=list)  # 조건 지역 (예: 서울, 경기 성남시). 출처 코드로는 어댑터가 바꾼다


@dataclass
class ListItem:
    """검색 목록 한 줄. 최신순."""
    external_id: str
    title: str
    company: str
    url: str
    location: str | None = None
    experience_text: str | None = None
    education_text: str | None = None
    employment_type: str | None = None
    deadline: str | None = None          # YYYY-MM-DD, 상시채용이면 None
    apply_method: str = "unknown"        # platform | homepage | unknown


@dataclass
class SearchPage:
    items: list[ListItem]
    page: int
    pages: int


@dataclass
class PostingDetail:
    """상세 요약 + 본문. detail_text는 플랫폼 문구를 지운 것."""
    external_id: str
    summary: dict[str, str]              # 화면 표기 원문 (경력 · 학력 · 근무형태 · 급여 · 근무지역 · 사원수 · 마감일)
    detail_text: str


class JobSource(ABC):
    source_id: str
    kind: str          # platform | company_page | test
    base_url: str

    @abstractmethod
    def check_session(self) -> SessionStatus:
        """로그인 · 차단 상태. 수집 · 지원 전에 부른다."""

    @abstractmethod
    def search(self, query: SearchQuery, page: int = 1) -> SearchPage:
        """최신순 검색 한 페이지. 첫 페이지 맨 위에는 조건과 상관없는 광고가 섞일 수 있다."""

    @abstractmethod
    def fetch_detail(self, external_id: str) -> PostingDetail:
        """상세 요약 + 본문."""

    # 즉시지원 지원서 (#7, 3번 문서 5장). 브라우저 스레드에서만 부른다 (server/adapters/browser.py)
    def open_apply_form(self, external_id: str) -> dict:
        """지원서를 열고 칸 목록을 돌려준다. 제출하지 않는다."""
        raise NotImplementedError

    def form_snapshot(self) -> dict:
        """열린 지원서의 칸 목록 {fields: [{ref, kind, label, ...}], attachments: [...]}."""
        raise NotImplementedError

    def select_resume(self, title: str) -> str:
        """'이력서 변경'으로 이력서를 다시 고른다. 처음 선택된 이력서는 믿지 않는다."""
        raise NotImplementedError

    def submit(self, answers: dict[str, str], consent_refs: list[str]) -> dict:
        """검증된 답과 필수 동의만 넣고 제출한다. control_gate를 거친 뒤에만. 광고 · 동시지원 창은 닫는다."""
        raise NotImplementedError

    def verify_applied(self, external_id: str) -> bool:
        """지원 현황 목록에 공고 번호가 있는지."""
        raise NotImplementedError

    def close(self) -> None:  # noqa: B027 (브라우저를 쓰지 않는 구현체는 할 일 없음)
        return None
