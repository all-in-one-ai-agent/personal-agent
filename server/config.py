"""config.yaml + .env 읽기 · 검증 (7번 문서 4장)."""
from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]


class Models(BaseModel):
    light: str = "claude-haiku-5-5"
    writer: str = "claude-sonnet-5-5"
    browser: str = "claude-haiku-5-5"


class Limits(BaseModel):
    main_model_calls: int = 10
    judge_model_calls: int = 6
    apply_model_calls: int = 15
    mail_model_calls: int = 10
    browser_calls_per_posting: int = 40
    browser_minutes_per_posting: int = 10
    approval_wait_minutes: int = 5
    mail_poll_minutes: int = 10
    interview_minutes: int = 60        # 메일에 끝 시각이 없을 때 면접 길이 (충돌 판정용, #8)
    prep_model_calls: int = 12         # 면접 준비 서브에이전트 (#10)
    prep_questions: int = 10           # 예상 질문 수 (F-27)
    llm_retries: int = 1               # 판정 · 메일 · 면접 준비 LLM 오류 재시도 (N-12). 제출 단계는 재시도 안 함
    apply_per_cycle: int = 20          # 공고 처리 1회차에 지원하는 최대 건수 (#10)
    source_request_sec: float = 3.0    # 실제 사이트 요청 사이 최소 간격 (N-08, #11)
    mail_lookback_days: int = 3        # 실제 메일함을 처음 읽을 때 며칠 전부터 (#11)
    login_wait_minutes: int = 10       # 외부 사이트 로그인 화면에서 사용자가 그 창에 로그인하기를 기다리는 시간 (#11)
    analysis_model_calls: int = 10     # 서류 분석 서브에이전트 (#33)
    analysis_doc_chars: int = 6000     # 서류 분석에서 서류 한 개당 읽는 글자 수 상한
    analysis_total_chars: int = 60000  # 서류 분석 한 번에 읽는 글자 수 상한 (입력 토큰 상한 대신)
    analysis_max_tokens: int = 12000   # 서류 분석 응답 한 번의 출력 토큰 상한 (#35: 4096이면 서류 12개 기록이 잘림)


class DB(BaseModel):
    pool_min: int = 1
    pool_max: int = 5          # 세션 풀러 연결 수 상한. 무료 플랜 한도는 확인 필요


class Settings(BaseModel):
    profile_name: str = "live"
    sources: list[str] = Field(default_factory=lambda: ["saramin"])
    mail: str = "gmail"
    calendar: str = "google"
    route: str = "none"
    models: Models = Field(default_factory=Models)
    limits: Limits = Field(default_factory=Limits)
    db: DB = Field(default_factory=DB)
    writing_style: dict = Field(default_factory=dict)
    browser_profile_dir: str = "./browser_profile"
    test_site_url: str = "http://127.0.0.1:8800"   # python -m test_site 기본 주소
    profile: dict = Field(default_factory=dict)
    profile_file: str | None = None
    answers: dict = Field(default_factory=dict)
    answers_file: str | None = None
    criteria_file: str | None = None
    documents: dict = Field(default_factory=dict)
    mail_replay_dir: str = "test_data/mail"   # ReplayMailSource 메일 파일 폴더 (#8)
    answers_dir: str = "answers"     # 검증된 서술형 답 로컬 저장 (git 제외)
    prep_dir: str = "prep"           # 면접 준비 문서 로컬 저장 (git 제외, #10)
    capture_dir: str = "captures"    # 회사 사이트 지원서 화면 캡처 (제출 직전 · 결과 · 멈춤). 개인 값이 보여 git 제외 (12/14)
    checkpoint_file: str = "checkpoints.sqlite"   # LangGraph 체크포인터 (git 제외, #10)
    server_host: str = "127.0.0.1"   # 앱 서버는 로컬에서만 연다 (#10)
    server_port: int = 8765
    google_client_file: str = "secrets/google_client.json"   # 데스크톱 앱 OAuth 클라이언트 (사용자가 만듦, git 제외, #11)
    google_token_file: str = "secrets/google_token.json"     # 동의 후 저장되는 토큰 (git 제외)
    external_allow_real: bool = False   # 외부 지원에서 실제 회사 사이트(https)를 열지. 끄면 로컬 주소만 (#11)
    # 외부 사이트 로그인 화면에서 에이전트가 누를 수 있는 간편 로그인 버튼. 아이디 · 비밀번호는 어떤 경우에도 입력하지 않는다 (#11)
    # 사이트 첫 제출 승인 (control_gate 규칙 5, F-17). 끄면 처음 보는 사이트도 승인 없이 제출한다 (12/14 사용자 결정: 알아서 지원이 핵심)
    first_site_approval: bool = True
    external_social_login: list[str] = Field(default_factory=lambda: ["kakao", "naver", "google"])
    saramin_profile_dir: str = "./browser_profile_chrome"   # 사람인용 크롬 프로필 (git 제외). 구글 로그인이 여기 남는다 (#11)
    saramin_browser_channel: str = "chrome"   # 사용자 PC에 깔린 크롬. 사람인은 Playwright 기본 브라우저 접속을 끊는다

    def path(self, value: str) -> Path:
        q = Path(value)
        return q if q.is_absolute() else ROOT / q

    def profile_values(self) -> dict:
        """개인 값. 코드만 쓴다. LLM에 넘기지 않는다 (F-33)."""
        if self.profile_file:
            data = yaml.safe_load((ROOT / self.profile_file).read_text(encoding="utf-8"))
            return data.get("profile", data)
        return self.profile

    def profile_keys(self) -> list[str]:
        """LLM에 보여도 되는 것: 항목 이름만."""
        return sorted(_flatten_keys(self.profile_values()))


def _flatten_keys(d: dict, prefix: str = "profile") -> list[str]:
    keys = []
    for k, v in d.items():
        name = f"{prefix}.{k}"
        if isinstance(v, dict):
            keys += _flatten_keys(v, name)
        elif isinstance(v, list) and v and isinstance(v[0], dict):
            for i, item in enumerate(v):
                keys += _flatten_keys(item, f"{name}[{i}]")
        else:
            keys.append(name)
    return keys


def load_settings(path: str | os.PathLike | None = None) -> Settings:
    load_dotenv(ROOT / ".env")
    if not os.environ.get("LANGSMITH_API_KEY", "").strip():
        os.environ["LANGSMITH_TRACING"] = "false"  # 키 없이 켜면 401 경고가 쏟아진다 (12/10)
    p = Path(path) if path else ROOT / "config.yaml"
    if not p.is_absolute():
        p = ROOT / p
    data = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
    return Settings(**(data or {}))
