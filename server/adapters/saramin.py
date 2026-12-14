"""SaraminSource: 실제 사람인 어댑터 (3번 문서 5장, #11).

- 브라우저: 사용자 PC에 깔린 크롬(channel=chrome)을 보이는 창으로 띄운다. 사람인은 화면 없는 모드와
  Playwright 기본 브라우저(Chrome for Testing) 접속을 끊는다 (2026-12-13 확인). 브라우저 지문을 숨기거나 꾸미지 않는다
- 로그인: 처음 한 번은 사용자가 이 창에서 직접 '구글로 로그인'을 누른다. 사람인 로그인 쿠키(PHPSESSID)는 창을 닫으면
  사라지므로, 다시 열 때는 에이전트가 같은 버튼을 누른다. 구글이 계정 선택 · 비밀번호 · 거부 화면을 띄우면 아무것도
  입력하지 않고 LoginRequired로 멈춘다 (사용자에게 알림)
- 요청 사이에 min_interval_sec만큼 쉰다. 응답마다 캡차 · 보안 화면 · 403 · 429를 검사하고 보이면 SourceBlocked (N-08)
- 동시지원 · 유료 하이라이트 버튼은 누르지 않는다
- 화면 구조는 2026-12-13 실제 화면(검색 · view-ajax · view-detail · 로그인 · 즉시지원 · 입사지원 현황)을 읽어서 맞췄다.
  제출 버튼을 누른 뒤 화면은 아직 못 봤다: 성공 여부는 입사지원 현황 목록으로만 판단한다
"""
from __future__ import annotations

import logging
import math
import re
import time
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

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
    SourceError,
)
from server.adapters.test_site import _acquire_playwright, _release_playwright, flow_signature, loc_codes
from server.jobs.parse import strip_platform_text

log = logging.getLogger(__name__)

BASE_URL = "https://www.saramin.co.kr"
PAGE_SIZE = 100
SUMMARY_LABELS = ("경력", "학력", "근무형태", "급여", "근무지역", "사원수", "기업주소", "마감일", "지원방법", "접수양식")

# 캡차 · 보안 화면 표시 (N-08). 하나라도 보이면 그 출처를 멈춘다
BLOCK_MARKS = ("g-recaptcha", "recaptcha/api", "자동입력 방지", "자동입력방지", "보안문자", "비정상적인 접근", "접근이 제한")
BLOCK_URL = re.compile(r"captcha|robot|block", re.I)


# ------------------------------------------------------------------ 순수 함수 (테스트 대상)
class _DtDd(HTMLParser):
    """<dt>라벨</dt><dd>값</dd> 짝을 읽는다. 툴팁 · 숨김 글 · 버튼 · 스크립트 안의 글은 버린다."""

    SKIP_TAGS = {"button", "script", "style", "svg"}
    SKIP_CLASS = re.compile(r"toolTip|blind|btn_")
    VOID = {"br", "img", "input", "hr", "meta", "link", "use", "source", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pairs: list[tuple[str, str]] = []
        self._stack: list[bool] = []    # 열린 태그마다 '건너뛰는 중' 여부
        self._mode: str | None = None   # dt | dd
        self._buf: list[str] = []
        self._label: str | None = None

    @property
    def _skipping(self) -> bool:
        return any(self._stack)

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            if tag == "br" and self._mode:
                self._buf.append(" ")
            return
        cls = dict(attrs).get("class") or ""
        self._stack.append(tag in self.SKIP_TAGS or bool(self.SKIP_CLASS.search(cls)))
        if tag in ("dt", "dd") and not self._skipping:
            self._flush()
            self._mode, self._buf = tag, []

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        if self._stack:
            self._stack.pop()
        if tag in ("dt", "dd") and self._mode == tag and not self._skipping:
            self._flush()

    def handle_data(self, data):
        if self._mode and not self._skipping:
            self._buf.append(data)

    def _flush(self) -> None:
        if self._mode is None:
            return
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        if self._mode == "dt":
            self._label = text
        elif self._label is not None:
            self.pairs.append((self._label, text))
            self._label = None
        self._mode, self._buf = None, []


def parse_summary(html: str) -> dict[str, str]:
    """view-ajax 응답 → 화면 표기 dict. 라벨마다 처음 나온 값만. 판정 파서(server/jobs/parse.py)가 읽는 형태로 맞춘다."""
    p = _DtDd()
    p.feed(html)
    out: dict[str, str] = {}
    for label, value in p.pairs:
        if label in SUMMARY_LABELS and label not in out and value:
            out[label] = value
    if "근무지역" in out:
        out["근무지역"] = re.sub(r"\s*지도보기\s*$", "", out["근무지역"])
    if "사원수" in out and not out["사원수"].startswith("사원수"):
        out["사원수"] = "사원수 " + out["사원수"]        # parse_company_size는 '사원수 272 명' 형태를 읽는다
    if "마감일" in out:
        m = re.match(r"(\d{4})\.(\d{2})\.(\d{2})", out["마감일"])
        if m:
            out["마감일"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return out


def parse_list_deadline(text: str | None, today: date) -> str | None:
    """목록의 마감 표기 → YYYY-MM-DD. '~ 01/11(월)'은 연도가 없어서 오늘보다 앞이면 다음 해로 본다. 상시 · 채용시는 None."""
    if not text:
        return None
    t = text.strip()
    if "오늘마감" in t:
        return today.isoformat()
    if "내일마감" in t:
        return (today + timedelta(days=1)).isoformat()
    m = re.search(r"(\d{1,2})/(\d{1,2})", t)
    if not m or not t.startswith("~"):
        return None
    month, day = int(m.group(1)), int(m.group(2))
    year = today.year + (1 if (month, day) < (today.month, today.day) else 0)
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def is_blocked_page(url: str, html: str) -> bool:
    return bool(BLOCK_URL.search(url.split("?", 1)[0])) or any(m in html for m in BLOCK_MARKS)


def to_list_item(raw: dict[str, Any], today: date) -> ListItem:
    """검색 목록 한 줄(브라우저에서 읽은 값) → ListItem."""
    cond = raw.get("cond") or []
    apply = raw.get("apply") or ""
    method = "platform" if apply == "immediately" else "homepage" if apply == "homepage" else "unknown"
    return ListItem(
        external_id=raw["rec_idx"],
        title=raw["title"],
        company=raw["company"],
        url=f"{BASE_URL}/zf_user/jobs/relay/view?view_type=search&rec_idx={raw['rec_idx']}",
        location=cond[0] if len(cond) > 0 else None,
        experience_text=cond[1] if len(cond) > 1 else None,
        education_text=cond[2] if len(cond) > 2 else None,
        employment_type=cond[3] if len(cond) > 3 else None,
        deadline=parse_list_deadline(raw.get("date"), today),
        apply_method=method,
    )


SEARCH_JS = r"""() => {
  const list = document.querySelector('#recruit_info_list');
  if (!list) return null;
  const items = [...list.querySelectorAll('.item_recruit')].map(el => {
    const a = el.querySelector('.job_tit a');
    const apply = el.querySelector('.sri_btn_immediately') ? 'immediately'
                : el.querySelector('.sri_btn_homepage_apply') ? 'homepage' : '';
    return {
      rec_idx: el.getAttribute('value'),
      title: (a?.getAttribute('title') || a?.textContent || '').trim(),
      company: (el.querySelector('.corp_name')?.textContent || '').trim(),
      cond: [...el.querySelectorAll('.job_condition > span')].map(s => s.textContent.replace(/\s+/g, ' ').trim()),
      date: (el.querySelector('.job_date .date')?.textContent || '').trim(),
      apply,
    };
  });
  const total = (document.querySelector('.cnt_result')?.textContent || '').replace(/[^0-9]/g, '');
  return {items, total: total ? parseInt(total, 10) : null};
}"""


# ------------------------------------------------------------------ 어댑터
class SaraminSource(JobSource):
    source_id = "saramin"
    kind = "platform"
    base_url = BASE_URL
    # 공고 화면의 '홈페이지 지원' (Saramin.btnJob("homepage") → window.open, 로그인 필요). 외부 지원 어댑터가 누른다
    HOMEPAGE_BUTTON = 'button:has-text("홈페이지 지원"), a.sri_btn_lg:has-text("홈페이지 지원")'

    def __init__(self, profile_dir: str | Path = "./browser_profile_chrome", *, channel: str | None = "chrome",
                 min_interval_sec: float = 3.0, today: date | None = None, on_login_required=None):
        self.profile_dir = Path(profile_dir)
        self.channel = channel
        self.headless = False          # 사람인은 화면 없는 모드 접속을 끊는다
        self.min_interval_sec = min_interval_sec
        self._today = today
        self._ctx = None
        self._page = None
        self._last_request = 0.0
        self.on_login_required = on_login_required   # 자동 로그인이 안 될 때 알림 (core가 넣는다)

    @property
    def today(self) -> date:
        return self._today or date.today()

    # 브라우저 ------------------------------------------------------------
    @property
    def page(self):
        if self._page is None:
            pw = _acquire_playwright()
            try:
                self._ctx = pw.chromium.launch_persistent_context(str(self.profile_dir), headless=self.headless,
                                                                  channel=self.channel, locale="ko-KR")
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

    def _wait_turn(self) -> None:
        """요청 간격 (N-08). 사이트 운영에 지장을 주지 않도록 요청마다 최소 간격을 둔다."""
        gap = time.monotonic() - self._last_request
        if gap < self.min_interval_sec:
            time.sleep(self.min_interval_sec - gap)
        self._last_request = time.monotonic()

    def _goto(self, path: str):
        self._wait_turn()
        res = self.page.goto(BASE_URL + path, wait_until="domcontentloaded")
        self._check_response(res.status if res else 200, self.page.url, self.page.content())
        return res

    def _check_response(self, status: int, url: str, html: str) -> None:
        if status in (403, 429) or is_blocked_page(url, html):
            raise SourceBlocked(f"사람인 차단 · 보안 화면 (HTTP {status})")

    def _logged_in(self) -> bool:
        p = self.page
        return bool(p.locator(LOGOUT_LINK).count())

    # JobSource ------------------------------------------------------------
    def check_session(self) -> SessionStatus:
        try:
            self._goto("/zf_user/")
        except SourceBlocked:
            return "blocked"
        if self._logged_in():
            return "ok"
        try:
            self.auto_login()
        except LoginRequired:
            return "login_required"
        return "ok"

    def search(self, query: SearchQuery, page: int = 1) -> SearchPage:
        params = {"searchword": query.keyword, "loc_cd": ",".join(loc_codes(query.regions)),
                  "recruitPageCount": PAGE_SIZE, "recruitPage": page, "recruitSort": "reg_dt"}
        self._goto("/zf_user/search/recruit?" + urlencode(params))
        data = self.page.evaluate(SEARCH_JS)
        if data is None:
            raise LayoutChanged("검색 목록(#recruit_info_list)이 없음")
        items = [to_list_item(r, self.today) for r in data["items"] if r.get("rec_idx")]
        total = data.get("total")
        pages = max(1, math.ceil(total / PAGE_SIZE)) if total else page
        return SearchPage(items=items, page=page, pages=pages)

    def _post_detail(self, external_id: str, tries: int = 2):
        """상세 요약 요청. 연결이 끊기면(ECONNRESET 등, 12/14 실제 발생) 한 번 더 해 보고, 그래도 안 되면 SourceError로
        올려 그 공고만 건너뛰게 한다."""
        for i in range(tries):
            self._wait_turn()
            try:
                return self.page.request.post(
                    BASE_URL + "/zf_user/jobs/relay/view-ajax",
                    form={"rec_idx": external_id, "rec_seq": "0", "view_type": "search"},
                    # 공고 화면에서 부르는 요청이라 Referer가 없으면 404를 준다 (12/13 실제 확인)
                    headers={"X-Requested-With": "XMLHttpRequest",
                             "Referer": f"{BASE_URL}/zf_user/jobs/relay/view?rec_idx={external_id}"},
                )
            except Exception as e:  # playwright Error: 네트워크 오류
                if i + 1 >= tries:
                    raise SourceError(f"{external_id}: 상세 요청 실패 ({str(e).splitlines()[0][:120]})") from e
                log.warning("사람인 상세 요청 실패, 다시 시도: %s", str(e).splitlines()[0][:120])
                time.sleep(self.min_interval_sec)

    def fetch_detail(self, external_id: str) -> PostingDetail:
        res = self._post_detail(external_id)
        html = res.text()
        self._check_response(res.status, res.url, html)
        if res.status == 404:
            raise PostingNotFound(external_id)
        summary = parse_summary(html)
        if not summary:
            if "jv_summary" not in html:
                raise PostingNotFound(f"{external_id}: 상세가 없음 (삭제 · 마감 추정)")
            raise LayoutChanged("상세 요약(.jv_summary)을 읽지 못함")

        self._goto(f"/zf_user/jobs/relay/view-detail?rec_idx={external_id}&rec_seq=0")
        body = self.page.locator(".user_content")
        if not body.count():
            raise LayoutChanged("상세 본문(.user_content)이 없음")
        text = strip_platform_text(body.inner_text()) or ""
        if len(text.strip()) < 50:   # 본문이 이미지뿐인 공고. 판정은 요약 + 제목으로만 (정보 없음이 늘어남)
            log.info("사람인 %s: 본문 글이 거의 없음 (이미지 공고 추정)", external_id)
        return PostingDetail(external_id=external_id, summary=summary, detail_text=text)

    # 로그인 ------------------------------------------------------------
    def auto_login(self, timeout_sec: float = 30.0) -> None:
        """로그아웃 상태면 '구글로 로그인'을 누른다. 프로필에 구글 로그인이 남아 있으면 팝업이 바로 닫히고 로그인된다.
        구글이 계정 선택 · 비밀번호 · 거부 화면을 띄우면 아무것도 입력하지 않고 LoginRequired."""
        self._goto("/zf_user/auth")
        if "/zf_user/auth" not in self.page.url and self._logged_in():
            return
        btn = self.page.locator(GOOGLE_LOGIN)
        if not btn.count():
            raise LayoutChanged("로그인 화면에 구글 로그인 버튼이 없음")
        with self.page.context.expect_page(timeout=10000) as pop_info:
            btn.first.click()
        popup = pop_info.value
        end = time.monotonic() + timeout_sec
        reason = "시간 초과"
        while time.monotonic() < end and not popup.is_closed():
            stop = google_stop_reason(popup.url)
            if stop:
                reason = stop
                break
            self.page.wait_for_timeout(1000)
        if not popup.is_closed():
            popup.close()
            self._login_failed(f"구글 로그인을 마치지 못함 ({reason})")
        self.page.wait_for_timeout(2000)
        self._goto("/zf_user/")
        if not self._logged_in():
            self._login_failed("구글 팝업은 닫혔지만 로그인 상태가 아님")

    def _login_failed(self, reason: str):
        if self.on_login_required:
            self.on_login_required(reason)
        raise LoginRequired(reason)

    def ensure_login(self) -> None:
        self._goto("/zf_user/")
        if not self._logged_in():
            self.auto_login()

    def wait_for_login(self, timeout_sec: int = 600, poll_sec: float = 3.0) -> bool:
        """로그인 화면을 열고 사용자가 직접 로그인할 때까지 기다린다 (처음 한 번 · 구글이 다시 물을 때). 에이전트는 입력하지 않는다.
        창은 닫지 않는다: 닫으면 사람인 로그인이 풀린다."""
        self.page.goto(BASE_URL + "/zf_user/auth", wait_until="domcontentloaded")
        end = time.monotonic() + timeout_sec
        while time.monotonic() < end:
            if self.page.is_closed():
                return False
            if "/zf_user/auth" not in self.page.url and self._logged_in():
                return True
            self.page.wait_for_timeout(int(poll_sec * 1000))
        return False

    # 즉시지원 지원서 ------------------------------------------------------------
    # 이력서 목록은 틀(ul)이 먼저 뜨고 항목(li)이 늦게 채워진다. 틀만 보고 찾으면 '목록에 없음'이 된다 (12/14 실제 확인)
    RESUME_ITEM = "ul.list_resume li span.title span.inner"

    def open_apply_form(self, external_id: str) -> dict:
        """지원서 페이지(/zf_user/member/apply)를 연다. '사람인 이력서로 지원'을 고르고 기본 이력서를 확정해 둔다
        (select_resume이 '이력서 변경'으로 다시 고른다). 제출하지 않는다."""
        self.ensure_login()
        self._goto(f"/zf_user/member/apply?rec_idx={external_id}")
        p = self.page
        try:
            p.wait_for_selector(".wrap_global_apply", timeout=10000)
        except Exception as e:  # noqa: BLE001
            if "/zf_user/auth" in p.url:
                raise LoginRequired("지원서를 열려면 로그인 필요") from e
            raise LayoutChanged("지원서(.wrap_global_apply)가 없음 (마감 · 지원 완료 · 홈페이지 지원 추정)") from e
        self._current = external_id
        mode = p.locator(".area_btn_form button", has_text="사람인 이력서로 지원")
        if mode.count():
            mode.first.click()
            p.wait_for_selector(self.RESUME_ITEM, timeout=10000)
            self._resume_titles = [t.strip() for t in p.locator("ul.list_resume span.title span.inner").all_inner_texts()]
            p.locator(RESUME_DONE).first.click()
            p.wait_for_timeout(800)
        elif p.locator(".area_btn_form button", has_text="파일로 지원").count():
            raise LayoutChanged("사람인 이력서로 지원할 수 없는 공고 (파일 지원만)")
        return self.form_snapshot()

    def form_snapshot(self) -> dict:
        """지원서 칸을 종류별로 읽는다 (test_site와 같은 모양). 모르는 칸은 kind=unknown (수동 지원으로 넘긴다)."""
        data = self.page.evaluate(FORM_JS)
        if data is None:
            raise LayoutChanged("지원서(.wrap_global_apply)가 없음")
        selected = data.pop("selected_resume")
        fields = [{"ref": "resume", "kind": "resume", "label": "이력서", "options": getattr(self, "_resume_titles", []),
                   "value": selected, "confirmed": selected is not None}]
        fields += data["fields"]
        data["fields"] = fields
        data["flow_signature"] = flow_signature(fields)
        data["site_key"] = f"{self.source_id}:www.saramin.co.kr:apply"
        return data

    def select_resume(self, title: str) -> str:
        p = self.page
        change = p.locator(".wrap_global_apply button", has_text="이력서 변경")
        if change.count():
            change.first.click()
        else:
            p.locator(".area_btn_form button", has_text="사람인 이력서로 지원").first.click()
        p.wait_for_selector(self.RESUME_ITEM, timeout=10000)
        item = p.locator("ul.list_resume li").filter(has=p.locator("span.title span.inner", has_text=title))
        exact = [i for i in range(item.count())
                 if item.nth(i).locator("span.title span.inner").inner_text().strip() == title]
        if not exact:
            raise LayoutChanged(f"이력서 목록에 없음: {title}")
        item.nth(exact[0]).locator("input[name=list_res]").check(force=True)
        p.locator(RESUME_DONE).first.click()
        p.wait_for_timeout(800)
        chosen = p.locator(".wrap_global_apply strong.title_resume").first.inner_text().strip()
        if chosen != title:
            raise LayoutChanged(f"이력서 선택이 반영되지 않음: {chosen}")
        return chosen

    def submit(self, answers: dict[str, str], consent_refs: list[str]) -> dict:
        """검증된 답 · 필수 동의만 넣고 '입사지원'을 누른다. control_gate를 거친 뒤에만 부른다.
        확인 창(confirm)은 수락, 알림(alert)은 글을 남긴다. 성공 여부는 verify_applied가 판단한다."""
        p = self.page
        for ref, text in answers.items():
            p.locator(f'[data-agent-ref="{ref}"]').fill(text)
        for ref in consent_refs:
            p.locator(f'[data-agent-ref="{ref}"]').check(force=True)
        dialogs: list[str] = []
        extra: list = []

        def on_dialog(d):
            dialogs.append(f"{d.type}: {d.message[:150]}")
            d.accept()

        p.on("dialog", on_dialog)
        try:
            before = len(p.context.pages)
            p.locator(SUBMIT_BUTTON).first.click()
            p.wait_for_timeout(4000)
            self._check_response(200, p.url, p.content())
            extra = p.context.pages[before:]
            for pg in extra:          # 제출 뒤 뜨는 새 창(광고 · 동시지원)은 누르지 않고 닫는다
                pg.close()
        finally:
            p.remove_listener("dialog", on_dialog)
        err = [d for d in dialogs if d.startswith("alert") and re.search(r"입력|선택|동의|필수|확인해", d)]
        out = {"ad_closed": False, "bulk_closed": bool(extra), "dialogs": dialogs}
        if err and not dialogs[-1].startswith("confirm"):
            return {**out, "page": "form_error", "message": err[-1]}
        return {**out, "page": "submitted_unverified", "message": "; ".join(dialogs)[:200] or None}

    def verify_applied(self, external_id: str) -> bool:
        self._goto("/zf_user/persons/apply-status-list")
        return self.page.locator(f'div.row._apply_list[data-rec_idx="{external_id}"]').count() > 0


def google_stop_reason(url: str) -> str | None:
    """구글 팝업이 사람 손을 원하는 화면이면 이유. 에이전트는 구글 화면에서 아무것도 누르거나 입력하지 않는다."""
    if "accounts.google.com" not in url:
        return None
    if "rejected" in url:
        return "구글이 이 브라우저 로그인을 거부함"
    if re.search(r"/challenge/|/signin/identifier|/v3/signin/identifier|pwd", url):
        return "구글이 비밀번호 · 본인 확인을 물음"
    if re.search(r"accountchooser|chooseaccount|selectaccount", url, re.I):
        return "구글 계정 선택 화면"
    return None


LOGOUT_LINK = 'a[href*="/zf_user/auth/logout"]'
GOOGLE_LOGIN = 'a[href*="sign-in-with?provider=google.com"]'
RESUME_DONE = ".layer_second .area_btns button.btn_type_blue"
SUBMIT_BUTTON = ".wrap_global_apply .area_btns button.btn:has-text('입사지원')"

FORM_JS = r"""() => {
  const root = document.querySelector('.wrap_global_apply');
  if (!root) return null;
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const text = e => (e?.textContent || '').replace(/\s+/g, ' ').trim();
  const labelOf = el => {
    if (el.id) { const l = root.querySelector(`label[for="${el.id}"]`); if (l) return text(l); }
    const wrap = el.closest('label, li, .row, dl, section, div');
    return text(el.closest('label') || wrap?.querySelector('dt, .tit, strong, label') || wrap).slice(0, 120);
  };
  const fields = [];
  let n = 0;
  for (const el of root.querySelectorAll('input, textarea, select')) {
    if (el.type === 'hidden' || el.type === 'file') continue;
    if (el.name === 'list_res' || /^title_form_/.test(el.id)) continue;      // 이력서 고르기 · 이력서 제목 고치기
    if (el.closest('.layer_second')) continue;
    if (!vis(el) && el.tagName !== 'SELECT' && el.type !== 'checkbox') continue;
    const ref = el.getAttribute('data-agent-ref') || `f${++n}`;
    el.setAttribute('data-agent-ref', ref);
    const label = labelOf(el);
    const f = {ref, label};
    if (el.tagName === 'TEXTAREA') {
      Object.assign(f, {kind: 'essay', char_limit: el.maxLength > 0 ? el.maxLength : null, filled: el.value.trim() !== ''});
    } else if (el.type === 'checkbox') {
      f.kind = (el.required || /필수/.test(label)) ? 'consent_required' : (/선택|전체/.test(label) ? 'consent_optional' : 'unknown');
    } else if (el.tagName === 'SELECT') {
      const opts = [...el.options].filter(o => o.value);
      // 지원부문: 하나뿐이면 이미 골라져 있다. 여럿이면 에이전트가 고르지 않는다 (수동)
      Object.assign(f, {kind: opts.length <= 1 ? 'select' : 'unknown', label: label || '지원부문',
                        options: opts.map(o => o.textContent.trim()), filled: el.value !== ''});
    } else {
      Object.assign(f, {kind: 'unknown', filled: el.value !== ''});
    }
    fields.push(f);
  }
  const attachments = [...root.querySelectorAll('.info_name')]
    .map(e => text(e.closest('li') || e.parentElement).replace(/삭제$/, '').trim());
  const sel = root.querySelector('strong.title_resume');
  return {fields, attachments, selected_resume: sel ? text(sel) : null};
}"""
