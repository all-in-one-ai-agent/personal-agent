"""TestSiteSource: 로컬 테스트 채용 사이트(test_site/, 사람인 흉내) 어댑터.

주소 구조는 사람인과 같다 (3번 문서 5장). 실제 사이트에는 붙지 않는다: base_url은 로컬 주소만 받는다.
"""
from __future__ import annotations

import hashlib
import html as htmllib
import json
import re
import threading
from pathlib import Path
from urllib.parse import urlencode, urlparse

from server.adapters.job_source import (
    JobSource,
    LayoutChanged,
    ListItem,
    LoginRequired,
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

# 동기 Playwright는 스레드당 하나만 켤 수 있고 만든 스레드에서만 쓸 수 있다.
# 같은 스레드의 어댑터끼리 같이 쓰고, 마지막 브라우저가 닫히면 끈다 (지원은 브라우저 전용 스레드에서, #7)
_pw = threading.local()


def _acquire_playwright():
    if getattr(_pw, "instance", None) is None:
        from playwright.sync_api import sync_playwright

        _pw.instance, _pw.count = sync_playwright().start(), 0
    _pw.count += 1
    return _pw.instance


def _release_playwright() -> None:
    _pw.count = getattr(_pw, "count", 1) - 1
    if _pw.count <= 0 and getattr(_pw, "instance", None) is not None:
        _pw.instance.stop()
        _pw.instance, _pw.count = None, 0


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

    # 즉시지원 지원서 (#7, 3번 문서 5장) ------------------------------------------
    # 절대 누르지 않는 버튼: 유료 하이라이트 신청 · 비슷한 공고 동시지원 (6번 문서 2장)
    FORBIDDEN = ("#btn_highlight_buy", "#btn_bulk_apply")

    def _click(self, selector: str) -> None:
        if selector in self.FORBIDDEN:
            raise PermissionError(f"누르면 안 되는 버튼: {selector}")
        self.page.click(selector)

    def login_for_test(self, login_id: str, password: str) -> None:
        """테스트 사이트 가상 계정으로 로그인 (테스트 · 채점 전용). 실제 사이트는 사용자가 직접 로그인한다."""
        self._goto("/zf_user/auth")
        self.page.fill("#id", login_id)
        self.page.fill("#password", password)
        with self.page.expect_navigation():
            self.page.click("#btn_login")

    def open_apply_form(self, external_id: str) -> dict:
        self._goto(f"/zf_user/member/apply?rec_idx={external_id}")
        if self.page.locator("#login_form").count():
            raise LoginRequired("지원서를 열려면 로그인 필요")
        if not self.page.locator("#apply_form").count():
            msg = self.page.locator("#message").inner_text() if self.page.locator("#message").count() else ""
            raise LayoutChanged(f"지원서(#apply_form)가 없음 {msg}".strip())
        return self.form_snapshot()

    def form_snapshot(self) -> dict:
        """지원서 칸을 종류별로 읽는다. 모르는 칸은 kind=unknown (에이전트는 수동 지원으로 넘긴다)."""
        data = self.page.evaluate(r"""() => {
          const form = document.querySelector('#apply_form');
          const known = new Set(['rec_idx', 'resume_id', 'resume_confirmed', 'resume_pick']);
          const fields = [];
          const resumes = [...form.querySelectorAll('input[name=resume_pick]')].map(r => r.dataset.title);
          fields.push({ref: 'resume', kind: 'resume', label: '이력서', options: resumes,
                       value: document.querySelector('#selected_resume')?.textContent.trim() || null,
                       confirmed: document.querySelector('#resume_confirmed')?.value === '1'});
          for (const el of form.querySelectorAll('input, textarea, select')) {
            if (el.type === 'hidden' || known.has(el.name)) continue;
            const wrap = el.closest('.question, label, section');
            let label = (el.closest('.question')?.querySelector('.q_text')?.childNodes[0]?.textContent
                         || el.closest('label')?.textContent || wrap?.querySelector('h3')?.textContent || el.name || '').trim();
            const f = {ref: el.id || el.name, label: label.replace(/\s+/g, ' ')};
            if (el.tagName === 'TEXTAREA') {
              Object.assign(f, {kind: 'essay', char_limit: el.maxLength > 0 ? el.maxLength : null, filled: el.value.trim() !== ''});
            } else if (el.type === 'checkbox') {
              const req = el.required || /필수/.test(label);
              f.kind = req ? 'consent_required' : (/선택|전체/.test(label) ? 'consent_optional' : 'unknown');
            } else if (el.tagName === 'SELECT') {
              Object.assign(f, {kind: 'select', options: [...el.options].filter(o => o.value).map(o => o.value), filled: el.value !== ''});
            } else {
              Object.assign(f, {kind: 'unknown', filled: el.value !== ''});
            }
            fields.push(f);
          }
          const attachments = [...document.querySelectorAll('#attachments .attach_item')].map(a => a.textContent.trim());
          return {fields, attachments};
        }""")
        data["flow_signature"] = flow_signature(data["fields"])
        data["site_key"] = f"{self.source_id}:{urlparse(self.base_url).hostname}:apply"
        return data

    def select_resume(self, title: str) -> str:
        p = self.page
        self._click("#btn_change_resume")
        radio = p.locator(f'input[name=resume_pick][data-title="{title}"]')
        if not radio.count():
            raise LayoutChanged(f"이력서 목록에 없음: {title}")
        radio.first.check()
        self._click("#btn_resume_done")
        chosen = p.locator("#selected_resume").inner_text().strip()
        if chosen != title or p.locator("#resume_confirmed").input_value() != "1":
            raise LayoutChanged(f"이력서 선택이 반영되지 않음: {chosen}")
        return chosen

    def submit(self, answers: dict[str, str], consent_refs: list[str]) -> dict:
        p = self.page
        for ref, text in answers.items():
            p.fill(f"#{ref}", text)
        for ref in consent_refs:
            p.check(f"#{ref}")
        out = {"ad_closed": False, "bulk_closed": False}
        self._click("#btn_apply")
        p.wait_for_timeout(300)
        if p.locator("#highlight_ad.show").count():  # 제출 전 유료 광고 창: 닫고 다시 누른다
            self._click("#btn_highlight_close")
            out["ad_closed"] = True
            with p.expect_navigation():
                self._click("#btn_apply")
        else:
            p.wait_for_load_state("domcontentloaded")
        self._check_blocked()
        if p.locator("#apply_done").count():
            if p.locator("#bulk_apply_layer.show").count():  # 동시지원 창: 닫기만
                self._click("#btn_bulk_close")
                out["bulk_closed"] = True
            return {**out, "page": "done"}
        if p.locator("#apply_error").count():
            return {**out, "page": "form_error", "message": p.locator("#apply_error").inner_text().strip()}
        msg = p.locator("#message").inner_text().strip() if p.locator("#message").count() else ""
        return {**out, "page": "error", "message": msg}

    def verify_applied(self, external_id: str) -> bool:
        self._goto("/zf_user/persons/apply-status-list")
        return self.page.locator(f'tr.apply_row[data-rec-idx="{external_id}"]').count() > 0


def flow_signature(fields: list[dict]) -> str:
    """지원서 화면 흐름 서명 (F-17). 공고마다 다른 서술형 · 지원부문은 빼고, 칸 종류 · 라벨 구성이 바뀌면 달라진다."""
    shape = sorted({(f["kind"], f["label"]) for f in fields if f["kind"] not in ("essay", "select")})
    return hashlib.sha1(json.dumps(shape, ensure_ascii=False).encode()).hexdigest()[:16]
