"""테스트 사이트가 보여 줄 공고 · 이력서 · 서술형 질문 (6번 문서 2장).

- 판정 대상 공고: test_data/postings/*.yaml (골든셋과 같은 가상 공고)
- 채움 공고: 검색 목록을 100건으로 맞추려고 만든 가상 공고. 골든셋에 없고 판정 대상이 아니다
- 광고 공고: 검색 조건과 상관없이 목록 맨 위에 섞이는 공고 (지역 무관)
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "test_data"

LIST_SIZE = 100  # 광고를 뺀 검색 목록 전체 건수
POSTED_BASE = datetime(2026, 12, 11, 9, 0)

# 테스트 사이트 자체 지역 코드. 사람인 실제 코드와 같은지는 확인 필요 (#5 어댑터에서 맞춘다)
LOC_CODES = {
    "101000": "서울", "102000": "경기", "103000": "광주", "104000": "대구", "105000": "대전",
    "106000": "부산", "107000": "울산", "108000": "인천", "109000": "강원", "110000": "경남",
    "111000": "경북", "112000": "전남", "113000": "전북", "114000": "충북", "115000": "충남",
    "116000": "제주", "118000": "세종",
}


@dataclass
class Posting:
    rec_idx: str
    title: str
    company: str
    location: str
    experience_text: str
    education_text: str
    employment_type: str
    salary_text: str
    company_size_text: str | None
    deadline: str | None
    apply_method: str  # platform(즉시지원) · homepage(홈페이지 지원)
    detail_text: str
    golden_id: str | None = None  # test_data 공고면 p01 같은 id
    kind: str = "posting"  # posting · filler · ad
    posted_at: datetime = POSTED_BASE

    @property
    def job_parts(self) -> list[str]:
        """제목 괄호 안에 '/'가 있으면 지원부문 칸을 만든다. 예: (신입/경력)"""
        m = re.search(r"\(([^)]*/[^)]*)\)", self.title)
        return [p.strip() for p in m.group(1).split("/")] if m else []

    def region(self) -> str:
        return self.location.split()[0] if self.location else ""


@dataclass
class Resume:
    resume_id: str
    title: str
    file: str | None  # test_data/persona/docs 안의 원본. 사이트에 '등록된' 이력서라는 뜻
    is_default: bool = False


# 사이트 계정에 등록된 이력서. 처음 선택된 기본 이력서는 일부러 틀린 것 (F-14)
RESUMES = [
    Resume("R100", "[기본] 2022 게임 기획 이력서 (구버전)", None, is_default=True),
    Resume("R200", "데이터 분석 이력서", "resume_data.md"),
    Resume("R300", "게임 기획 이력서", "resume_planner.md"),
]
ATTACHMENTS = ["포트폴리오 (portfolio.md)", "자기소개서 원본 (self_intro.md)"]


@dataclass
class SiteData:
    postings: list[Posting]
    ads: list[Posting]
    questions: dict[str, list[dict]] = field(default_factory=dict)  # golden_id → 질문 목록

    def by_rec_idx(self, rec_idx: str) -> Posting | None:
        for p in self.ads + self.postings:
            if p.rec_idx == rec_idx:
                return p
        return None

    def search(self, searchword: str = "", loc_cd: str = "") -> list[Posting]:
        """광고는 조건과 상관없이 맨 위. 나머지는 최신순."""
        words = searchword.strip().lower().split()
        regions = {LOC_CODES[c] for c in loc_cd.split(",") if c in LOC_CODES}
        hits = []
        for p in self.postings:
            text = f"{p.title} {p.company} {p.detail_text}".lower()
            if words and not all(w in text for w in words):
                continue
            if regions and p.region() not in regions:
                continue
            hits.append(p)
        hits.sort(key=lambda p: p.posted_at, reverse=True)
        return self.ads + hits


def _load_postings(data_dir: Path) -> list[Posting]:
    out = []
    for f in sorted((data_dir / "postings").glob("*.yaml")):
        d = yaml.safe_load(f.read_text(encoding="utf-8"))
        out.append(Posting(
            rec_idx=str(d["external_id"]), title=d["title"], company=d["company"], location=d["location"],
            experience_text=d["experience_text"], education_text=d["education_text"],
            employment_type=d["employment_type"], salary_text=d["salary_text"],
            company_size_text=d.get("company_size_text"), deadline=d.get("deadline"),
            apply_method=d.get("apply_method", "platform"), detail_text=d["detail_text"], golden_id=d["id"],
        ))
    return out


_FILLER_JOBS = [
    ("영업 관리", "영업 실적 관리 및 거래처 대응"), ("회계 담당", "전표 처리 및 월 결산"),
    ("웹 퍼블리셔", "반응형 웹 페이지 퍼블리싱"), ("인사 담당", "채용 운영 및 근태 관리"),
    ("고객 상담", "고객 문의 응대 및 상담 기록 관리"), ("물류 관리", "입출고 관리 및 재고 실사"),
    ("백엔드 개발", "서버 API 개발 및 운영"), ("디자이너", "웹 · 앱 UI 디자인"),
    ("마케팅 운영", "SNS 채널 운영 및 콘텐츠 기획"), ("품질 관리", "제품 검사 및 품질 문서 관리"),
]
_FILLER_REGIONS = ["서울 마포구", "서울 송파구", "경기 성남시", "경기 수원시", "인천 연수구", "부산 해운대구", "대전 유성구"]


def _fillers(n: int, rng: random.Random) -> list[Posting]:
    out = []
    for i in range(1, n + 1):
        job, duty = _FILLER_JOBS[i % len(_FILLER_JOBS)]
        loc = _FILLER_REGIONS[i % len(_FILLER_REGIONS)]
        size = rng.choice([None, f"사원수 {rng.randint(10, 400)} 명"])
        out.append(Posting(
            rec_idx=f"F{i:03d}", title=f"{job} 채용", company=f"가상기업{i:02d}", location=loc,
            experience_text=rng.choice(["신입", "경력 2년↑", "경력무관"]), education_text="학력무관",
            employment_type=rng.choice(["정규직", "계약직"]), salary_text="회사내규에 따름",
            company_size_text=size, deadline=(POSTED_BASE + timedelta(days=rng.randint(5, 40))).date().isoformat(),
            apply_method="platform",
            detail_text=f"[담당업무]\n- {duty}\n[자격요건]\n- 관련 업무 경험자 우대\n[근무조건]\n- {loc} 근무",
            kind="filler",
        ))
    return out


def _ads() -> list[Posting]:
    base = dict(education_text="학력무관", employment_type="정규직", salary_text="면접 후 결정",
                company_size_text="사원수 1,200 명", apply_method="platform", kind="ad")
    return [
        Posting(rec_idx="AD01", title="[급구] 전국 매장 관리직 대규모 채용", company="가상광고기업A", location="부산 부산진구",
                experience_text="경력무관", deadline=None,
                detail_text="[담당업무]\n- 매장 운영 관리\n[근무조건]\n- 부산 본사 및 전국 매장", **base),
        Posting(rec_idx="AD02", title="[주목] 신입 영업직 대모집 (인센티브)", company="가상광고기업B", location="대구 수성구",
                experience_text="신입", deadline="2027-02-28",
                detail_text="[담당업무]\n- 법인 영업\n[근무조건]\n- 대구 지사 근무", **base),
    ]


def _load_questions(data_dir: Path) -> dict[str, list[dict]]:
    f = data_dir / "questions.yaml"
    if not f.exists():
        return {}
    out: dict[str, list[dict]] = {}
    for q in yaml.safe_load(f.read_text(encoding="utf-8")).get("questions", []):
        out.setdefault(q["posting_id"], []).append(q)
    return out


def load_site_data(data_dir: Path = DATA_DIR, seed: int = 20261211) -> SiteData:
    rng = random.Random(seed)
    real = _load_postings(data_dir)
    allp = real + _fillers(max(0, LIST_SIZE - len(real)), rng)
    rng.shuffle(allp)
    for i, p in enumerate(allp):  # 최신순 정렬이 의미 있게 게시 시각을 37분 간격으로
        p.posted_at = POSTED_BASE - timedelta(minutes=37 * i)
    return SiteData(postings=allp, ads=_ads(), questions=_load_questions(data_dir))
