"""JobSource 인터페이스 (3번 문서 4장).

공고 출처(사람인 · 테스트 사이트 · 회사 채용 페이지)마다 하나씩 구현한다. 설정의 sources로 고른다.
검색 · 상세 · 지원 모두 브라우저(Playwright)로 한다. 로그인은 사용자가 에이전트 브라우저에서 직접 하고
세션은 로컬 브라우저 프로필(browser_profile_dir)에 남는다.

오류는 예외로 알린다. 호출한 작업이 도구 공통 오류 코드(3번 문서 8장)로 바꾼다.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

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

    def open_apply_form(self, external_id: str) -> Any:  # 이슈 #7
        raise NotImplementedError

    def submit(self, external_id: str, form: Any) -> Any:  # 이슈 #7. control_gate를 거친 뒤에만
        raise NotImplementedError

    def verify_applied(self, external_id: str) -> bool:  # 이슈 #7
        raise NotImplementedError

    def close(self) -> None:  # noqa: B027 (브라우저를 쓰지 않는 구현체는 할 일 없음)
        return None
