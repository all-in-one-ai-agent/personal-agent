"""TestSiteSource: 로컬 테스트 채용 사이트(test_site/, 사람인 흉내) 어댑터.

주소 구조는 사람인과 같다 (3번 문서 5장). 실제 사이트에는 붙지 않는다: base_url은 로컬 주소만 받는다.
"""
from __future__ import annotations

import html as htmllib
import re
from pathlib import Path
from urllib.parse import urlencode, urlparse

from server.adapters.job_source import (
    JobSource,
    LayoutChanged,
    ListItem,
    PostingDetail,
    PostingNotFound,
    SearchPage,
    SearchQuery,
    SessionStatus,
    SourceBlocked,
)
from server.jobs.parse import strip_platform_text

# 시 · 도 → 지역 코드 (테스트 사이트 자체 코드. 사람인 실제 코드와 같은지는 확인 필요, #11)
LOC_CODES = {
    "서울": "101000", "경기": "102000", "광주": "103000", "대구": "104000", "대전": "105000",
    "부산": "106000", "울산": "107000", "인천": "108000", "강원": "109000", "경남": "110000",
    "경북": "111000", "전남": "112000", "전북": "113000", "충북": "114000", "충남": "115000",
    "제주": "116000", "세종": "118000",
}
SUMMARY_KEYS = {
    "experience": "경력", "education": "학력", "employment_type": "근무형태", "salary": "급여",
    "location": "근무지역", "company_size": "사원수", "address": "기업주소", "deadline": "마감일",
}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
PAGE_SIZE = 100

_playwright = None  # 동기 Playwright는 스레드당 하나만 켤 수 있어 어댑터끼리 같이 쓴다
_open_contexts = 0


def _acquire_playwright():
    global _playwright, _open_contexts
    if _playwright is None:
        from playwright.sync_api import sync_playwright

        _playwright = sync_playwright().start()
    _open_contexts += 1
    return _playwright


def _release_playwright() -> None:
    global _playwright, _open_contexts
    _open_contexts -= 1
    if _open_contexts <= 0 and _playwright is not None:
        _playwright.stop()
        _playwright, _open_contexts = None, 0


def loc_codes(regions: list[str]) -> list[str]:
    """조건 지역의 시 · 도 부분만 코드로. 시 · 군 · 구는 판정에서 다시 본다."""
    codes = []
    for r in regions:
        c = LOC_CODES.get(r.split()[0]) if r.strip() else None
        if c and c not in codes:
            codes.append(c)
    return codes


class TestSiteSource(JobSource):
    __test__ = False  # pytest 수집 대상 아님
    source_id = "test_site"
    kind = "test"

    def __init__(self, base_url: str = "http://127.0.0.1:8800", profile_dir: str | Path = "./browser_profile_demo",
                 headless: bool = True):
        host = urlparse(base_url).hostname
        if host not in LOCAL_HOSTS:
            raise ValueError(f"TestSiteSource는 로컬 주소만 쓴다: {base_url}")
        self.base_url = base_url.rstrip("/")
        self.profile_dir = Path(profile_dir)
        self.headless = headless
        self._ctx = None
        self._page = None

    # 브라우저 ------------------------------------------------------------
    @property
    def page(self):
        if self._page is None:
            pw = _acquire_playwright()
            try:
                self._ctx = pw.chromium.launch_persistent_context(str(self.profile_dir), headless=self.headless)
            except Exception:
                _release_playwright()
                raise
            self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        return self._page

    def close(self) -> None:
        if self._ctx is not None:
            self._ctx.close()
            _release_playwright()
        self._ctx = self._page = None

    def _goto(self, path: str) -> None:
        self.page.goto(self.base_url + path, wait_until="domcontentloaded")
        self._check_blocked()

    def _check_blocked(self) -> None:
        if self.page.locator("#captcha_box").count():
            raise SourceBlocked("보안 문자 화면")

    # JobSource ------------------------------------------------------------
    def check_session(self) -> SessionStatus:
        try:
            self._goto("/zf_user/search/recruit?recruitPageCount=1")  # 사람인처럼 /zf_user 화면에서 확인
        except SourceBlocked:
            return "blocked"
        return "ok" if self.page.locator("#user_name").count() else "login_required"

    def search(self, query: SearchQuery, page: int = 1) -> SearchPage:
        params = {"searchword": query.keyword, "loc_cd": ",".join(loc_codes(query.regions)),
                  "recruitPageCount": PAGE_SIZE, "recruitPage": page}
        self._goto("/zf_user/search/recruit?" + urlencode(params))
        p = self.page
        if not p.locator("#recruit_info_list").count():
            raise LayoutChanged("검색 목록(#recruit_info_list)이 없음")
        items = []
        for el in p.locator(".item_recruit").all():
            rec_idx = el.get_attribute("data-rec-idx")
            cond = [s.inner_text().strip() for s in el.locator(".job_condition span").all()]
            date = el.locator(".job_date .date").inner_text().strip()
            items.append(ListItem(
                external_id=rec_idx,
                title=el.locator(".job_tit a").inner_text().strip(),
                company=el.locator(".corp_name").inner_text().strip(),
                url=f"{self.base_url}/zf_user/jobs/relay/view?rec_idx={rec_idx}",
                location=cond[0] if len(cond) > 0 else None,
                experience_text=cond[1] if len(cond) > 1 else None,
                education_text=cond[2] if len(cond) > 2 else None,
                employment_type=cond[3] if len(cond) > 3 else None,
                deadline=date.lstrip("~") if date.startswith("~") else None,
                apply_method="homepage" if el.locator(".homepage").count() else "platform",
            ))
        m = re.search(r"(\d+)\s*/\s*(\d+)\s*페이지", p.locator("main").inner_text())
        pages = int(m.group(2)) if m else page
        return SearchPage(items=items, page=page, pages=pages)

    def fetch_detail(self, external_id: str) -> PostingDetail:
        res = self.page.request.post(
            self.base_url + "/zf_user/jobs/relay/view-ajax",
            form={"rec_idx": external_id, "rec_seq": "0", "view_type": "search"},
        )
        html = res.text()
        if "captcha_box" in html:
            raise SourceBlocked("보안 문자 화면")
        if res.status == 404:
            raise PostingNotFound(external_id)
        summary = {}
        for cls, label in SUMMARY_KEYS.items():
            m = re.search(rf'<dd class="{cls}">(.*?)</dd>', html, re.S)
            if m:
                summary[label] = htmllib.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
        if not summary:
            raise LayoutChanged("상세 요약(.jv_summary)을 읽지 못함")

        self._goto(f"/zf_user/jobs/relay/view-detail?rec_idx={external_id}")
        body = self.page.locator(".user_content")
        if not body.count():
            raise LayoutChanged("상세 본문(.user_content)이 없음")
        return PostingDetail(external_id=external_id, summary=summary, detail_text=strip_platform_text(body.inner_text()) or "")
