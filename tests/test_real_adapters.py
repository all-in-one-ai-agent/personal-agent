"""실제 연결 어댑터 (#11): 사이트 · Google API를 부르지 않고 파싱 · 분기만 본다.

사람인 HTML은 실제 화면 구조(2026-12-13)를 흉내 낸 가상 조각이다. 실제 수집 데이터는 레포에 넣지 않는다.
"""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from server.adapters.google import GmailSource, GoogleAuthRequired, GoogleCalendarSink, html_to_text, load_credentials
from server.adapters.saramin import (
    SaraminSource,
    google_stop_reason,
    is_blocked_page,
    parse_list_deadline,
    parse_summary,
    to_list_item,
)
from server.config import Settings
from server.jobs.parse import parse_company_size, parse_experience, parse_salary

KST = ZoneInfo("Asia/Seoul")

SUMMARY_HTML = """
<div class="jv_cont jv_summary"><h2 class="jv_title blind">핵심 정보</h2>
 <div class="cont"><div class="col">
  <dl><dt>경력</dt><dd><strong>경력 3년 ↑</strong></dd></dl>
  <dl><dt>학력</dt><dd> <strong>대졸(4년제) 이상</strong> </dd></dl>
  <dl><dt>근무형태</dt><dd> <strong>정규직</strong> 수습기간 3개월 </dd></dl>
  <dl><dt>자격요건</dt><dd class="preferred"><div class="toolTipWrap ic_arrow">
     <button type="button" class="spr_jview btn_jview btn_tooltip"><span class="blind">자격요건</span><span>상세보기</span></button>
     <div class="toolTip toolTip_left"><div class="toolTipCont"><dl><dt>숨은</dt><dd>툴팁 안 글</dd></dl></div></div>
  </div></dd></dl>
 </div><div class="col">
  <dl><dt>급여</dt><dd> 연봉 3,000 만원 (주 40시간) <div class="toolTipWrap salary_wrap empty">
     <button type="button" class="btn_tooltip"><span class="blind">근무형태</span><span>상세보기</span></button>
     <div class="toolTip"><ul class="toolTipTxt"><li><span>상세</span> 최저임금 안내</li></ul></div></div></dd></dl>
  <dl><dt>근무지역</dt><dd> 서울 성동구 <a href="#" class="spr_jview btn_jview">지도보기</a></dd></dl>
 </div></div></div>
<div class="jv_cont jv_howto"><dl class="info_period"><dt>시작일</dt><dd>2026.12.11 16:00</dd>
 <dt class="end">마감일</dt><dd>2027.01.10 23:59</dd></dl></div>
<div class="jv_cont jv_company"><dl><dt>사원수</dt><dd>272 명 (2026년 기준)</dd></dl>
 <dl><dt>기업주소</dt><dd title="서울 성동구 가상로 1">서울 성동구 가상로 1</dd></dl></div>
"""


def test_parse_summary_reads_labels_and_skips_tooltips():
    s = parse_summary(SUMMARY_HTML)
    assert s["경력"] == "경력 3년 ↑"
    assert s["근무형태"] == "정규직 수습기간 3개월"
    assert s["급여"] == "연봉 3,000 만원 (주 40시간)"     # 툴팁 글 빠짐
    assert s["근무지역"] == "서울 성동구"                 # '지도보기' 빠짐
    assert s["마감일"] == "2027-01-10"
    assert s["사원수"] == "사원수 272 명 (2026년 기준)"
    assert "숨은" not in s and "자격요건" not in s
    # 판정 파서가 그대로 읽는다
    assert parse_experience(s["경력"]) == (3, None)
    assert parse_salary(s["급여"]).low == 3000
    assert parse_company_size(s["사원수"]) == 272


@pytest.mark.parametrize("text,want", [
    ("~ 01/11(월)", "2027-01-11"),       # 오늘보다 앞 → 다음 해
    ("~ 12/20(일)", "2026-12-20"),
    ("오늘마감", "2026-12-13"),
    ("내일마감", "2026-12-14"),
    ("상시채용", None), ("채용시", None), ("진행예정", None), (None, None),
])
def test_list_deadline(text, want):
    assert parse_list_deadline(text, date(2026, 12, 13)) == want


def test_to_list_item_apply_method():
    raw = {"rec_idx": "1", "title": "게임 기획", "company": "가상회사",
           "cond": ["서울 강남구", "경력무관", "학력무관", "정규직", "3,000 만원"],
           "date": "~ 01/10(일)"}
    assert to_list_item({**raw, "apply": "immediately"}, date(2026, 12, 13)).apply_method == "platform"
    item = to_list_item({**raw, "apply": "homepage"}, date(2026, 12, 13))
    assert item.apply_method == "homepage" and item.location == "서울 강남구" and item.deadline == "2027-01-10"
    assert to_list_item({**raw, "apply": ""}, date(2026, 12, 13)).apply_method == "unknown"   # 우편접수 · 접수예정


def test_block_detection():
    assert is_blocked_page("https://www.saramin.co.kr/zf_user/captcha", "")
    assert is_blocked_page("https://www.saramin.co.kr/zf_user/search", '<div class="g-recaptcha"></div>')
    assert not is_blocked_page("https://www.saramin.co.kr/zf_user/search/recruit?searchword=block", "<div>목록</div>")


def test_fetch_detail_sends_referer():
    """사람인은 Referer 없는 상세 요청에 404를 준다 (12/13 실제 확인). 공고 화면 주소를 붙여 보낸다."""
    from server.adapters.job_source import PostingNotFound

    sent = {}

    class Res:
        status, url = 404, "https://www.saramin.co.kr/zf_user/jobs/relay/view-ajax"

        def text(self):
            return ""

    class Request:
        def post(self, url, form, headers):
            sent.update(url=url, form=form, headers=headers)
            return Res()

    class Page:
        request = Request()

    src = object.__new__(SaraminSource)
    src._page, src.min_interval_sec, src._last_request = Page(), 0, 0.0
    with pytest.raises(PostingNotFound):
        src.fetch_detail("123")
    assert sent["headers"]["Referer"].endswith("/zf_user/jobs/relay/view?rec_idx=123")
    assert sent["form"]["rec_idx"] == "123"


def test_fetch_detail_network_error_retries_then_source_error():
    """연결이 끊기면(ECONNRESET, 12/14 실제 발생) 한 번 더 해 보고, 계속 실패하면 SourceError로 그 공고만 건너뛴다."""
    from server.adapters.job_source import PostingNotFound, SourceError

    calls = []

    class Res:
        status, url = 404, "https://www.saramin.co.kr/zf_user/jobs/relay/view-ajax"

        def text(self):
            return ""

    def page_with(fail_times):
        class Request:
            def post(self, url, form, headers):
                calls.append(1)
                if len(calls) <= fail_times:
                    raise RuntimeError("APIRequestContext.post: socket hang up (ECONNRESET)")
                return Res()

        class Page:
            request = Request()
        return Page()

    src = object.__new__(SaraminSource)
    src.min_interval_sec, src._last_request = 0, 0.0

    src._page = page_with(1)  # 한 번 실패 → 재시도에서 응답
    with pytest.raises(PostingNotFound):
        src.fetch_detail("123")
    assert len(calls) == 2

    calls.clear()
    src._page = page_with(5)  # 계속 실패
    with pytest.raises(SourceError, match="상세 요청 실패"):
        src.fetch_detail("123")
    assert len(calls) == 2


# ------------------------------------------------------------------ Google (가짜 서비스)
class _Req:
    def __init__(self, value=None, error=None):
        self.value, self.error = value, error

    def execute(self):
        if self.error:
            raise self.error
        return self.value


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def _ms(dt: datetime) -> str:
    return str(int(dt.timestamp() * 1000))


class FakeGmail:
    def __init__(self, msgs: dict[str, dict]):
        self.msgs, self.queries = msgs, []

    def users(self):
        return self

    def messages(self):
        return self

    def list(self, userId, q, pageToken=None, maxResults=100):
        self.queries.append(q)
        return _Req({"messages": [{"id": i} for i in reversed(list(self.msgs))]})   # 최신순

    def get(self, userId, id, format="full"):
        return _Req(self.msgs[id])


def test_gmail_poll_and_get():
    t0 = datetime(2026, 12, 13, 9, 0, tzinfo=KST)
    msgs = {
        "a": {"id": "a", "internalDate": _ms(t0), "payload": {"headers": [], "mimeType": "text/plain"}},
        "b": {"id": "b", "internalDate": _ms(t0 + timedelta(hours=1)), "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": "From", "value": "가상 인사팀 <hr@example.com>"}, {"name": "Subject", "value": "면접 안내"}],
            "parts": [{"mimeType": "text/html", "body": {"data": _b64("<p>면접은 <b>12월 20일</b></p><style>x{}</style>")}},
                      {"filename": "a.pdf", "mimeType": "application/pdf", "body": {"attachmentId": "x"}}]}},
    }
    svc = FakeGmail(msgs)
    src = GmailSource(service=svc)
    assert src.poll(t0 - timedelta(minutes=1)) == ["a", "b"]           # 받은 시각 순서
    assert src.poll(t0) == ["b"]                                       # 경계 메일은 다시 거름
    assert "after:" in svc.queries[0] and "in:inbox" in svc.queries[0]
    m = src.get("b")
    assert m.sender == "hr@example.com" and m.sender_domain == "example.com"
    assert m.subject == "면접 안내" and m.body == "면접은 12월 20일"
    assert m.received_at.tzinfo is not None


def test_html_to_text():
    assert html_to_text("a<br>b&amp;c<script>x</script>") == "a\nb&c"


class FakeEvents:
    def __init__(self, items):
        self.items, self.calls = items, []

    def events(self):
        return self

    def list(self, calendarId, **kw):
        self.calls.append(("list", kw))
        if "privateExtendedProperty" in kw:
            k, v = kw["privateExtendedProperty"].split("=", 1)
            return _Req({"items": [e for e in self.items if e.get("extendedProperties", {}).get("private", {}).get(k) == v]})
        return _Req({"items": self.items})

    def insert(self, calendarId, body):
        ev = {**body, "id": f"ev{len(self.items) + 1}"}
        self.items.append(ev)
        self.calls.append(("insert", body))
        return _Req(ev)

    def patch(self, calendarId, eventId, body):
        ev = next(e for e in self.items if e["id"] == eventId)
        ev.update(body)
        self.calls.append(("patch", eventId))
        return _Req(ev)


def _ev(i, start, end, **priv):
    e = {"id": i, "summary": f"일정{i}", "start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}}
    if priv:
        e["extendedProperties"] = {"private": priv}
    return e


def test_calendar_conflicts_and_upsert():
    s = datetime(2026, 12, 20, 14, 0, tzinfo=KST)
    e = s + timedelta(hours=1)
    items = [
        _ev("p1", s + timedelta(minutes=30), e + timedelta(minutes=30)),                     # 겹침
        _ev("p2", e, e + timedelta(hours=1)),                                               # 끝에 붙음: 안 겹침
        {"id": "all", "summary": "공휴일", "start": {"date": "2026-12-20"}, "end": {"date": "2026-12-21"}},   # 종일: 무시
        _ev("own", s, e, source="personal-agent", application_id="app1", interview_id="i1"),
    ]
    cal = GoogleCalendarSink(service=FakeEvents(items))
    assert [c["id"] for c in cal.find_conflicts(s, e)] == ["p1", "own"]
    assert [c["id"] for c in cal.find_conflicts(s, e, exclude_application="app1")] == ["p1"]

    assert cal.upsert_interview_event("app1", "i1", "면접", s, e) == {"event_id": "own", "action": "unchanged"}
    assert cal.upsert_interview_event("app1", "i2", "면접", s + timedelta(days=1), e + timedelta(days=1))["action"] == "moved"
    r = cal.upsert_interview_event("app2", "i3", "면접", s, e)
    assert r["action"] == "created"
    body = cal._svc.calls[-1][1]
    assert body["extendedProperties"]["private"] == {"source": "personal-agent", "interview_id": "i3", "application_id": "app2"}
    assert body["start"]["timeZone"] == "Asia/Seoul"


def test_google_auth_required_without_token(tmp_path):
    st = Settings(google_token_file=str(tmp_path / "none.json"))
    with pytest.raises(GoogleAuthRequired):
        load_credentials(st)


def test_external_site_allows_https_only_when_enabled():
    from server.adapters.external_site import ExternalSite

    class P:
        url = "https://careers.example.com/apply"

        def is_closed(self):
            return False

        def close(self):
            pass

    site = ExternalSite(source=None, allow_real=True)
    site._page = P()
    site._check_host()                       # https면 통과
    P.url = "http://careers.example.com/apply"
    site._page = P()
    with pytest.raises(PermissionError):
        site._check_host()                   # http는 막음
    site = ExternalSite(source=None)
    P.url = "https://careers.example.com/apply"
    site._page = P()
    with pytest.raises(PermissionError):
        site._check_host()                   # 기본은 로컬만


# ------------------------------------------------------------------ 사람인 로그인 · 즉시지원 (합성 HTML, 실제 화면 아님)
@pytest.mark.parametrize("url, stop", [
    ("https://www.saramin.co.kr/zf_user/auth/sign-in-with?provider=google.com", False),
    ("https://accounts.google.com/o/oauth2/v2/auth?client_id=x", False),
    ("https://accounts.google.com/v3/signin/rejected?app_domain=x", True),
    ("https://accounts.google.com/v3/signin/identifier?continue=x", True),
    ("https://accounts.google.com/v3/signin/challenge/pwd?x=1", True),
    ("https://accounts.google.com/o/oauth2/auth/oauthchooseaccount?x=1", True),
    ("https://accounts.google.com/AccountChooser?x=1", True),
])
def test_google_stop_reason(url, stop):
    assert (google_stop_reason(url) is not None) == stop


APPLY_HTML = """<html><body>
<div class="wrap_global_apply">
  <div class="head_apply"><h2>가상회사 입사지원</h2></div>
  <div class="area_scroll">
    <dl><dt>지원부문</dt><dd><select id="inpApply"><option value="1" selected>백엔드</option></select></dd></dl>
    <div class="box_free"><div class="area_btn_form">
      <button type="button" class="btn" id="mode">사람인 이력서로 지원<span>설명</span></button>
      <button type="button" class="btn">파일로 지원하기</button>
    </div></div>
    <div class="box_inner" id="picked" style="display:none"><div class="row"><strong class="title_resume"><a></a></strong></div>
      <button type="button" class="btn" id="change">이력서 변경</button>
      <ul><li><span class="info_name">포트폴리오.pdf</span><button class="info_name">삭제</button></li></ul>
    </div>
    <div class="q"><dt>지원동기</dt><textarea maxlength="500"></textarea></div>
    <label><input type="checkbox" id="agree1"> [필수] 개인정보 제3자 제공 동의</label>
  </div>
  <div class="area_btns"><button type="button" class="btn kakao_pixel_event" id="apply">입사지원</button></div>
  <div class="layer_second" style="display:none">
    <ul class="list_resume list_type_gray">
      <li><span class="input_radio"><input type="radio" name="list_res" id="list_res_1" checked>
          <label class="lbl"><span class="title"><span class="inner">기본 이력서</span></span></label></span></li>
      <li><span class="input_radio"><input type="radio" name="list_res" id="list_res_2">
          <label class="lbl"><span class="title"><span class="inner">백엔드 이력서</span></span></label></span></li>
    </ul>
    <div class="area_btns"><button type="button" class="btn btn_type_blue" id="done">이력서 선택 완료</button></div>
  </div>
</div>
<script>
const layer = document.querySelector('.layer_second');
const open = () => { layer.style.display = 'block'; };
document.getElementById('mode').onclick = open;
document.getElementById('change').onclick = open;
document.getElementById('done').onclick = () => {
  const r = document.querySelector('input[name=list_res]:checked');
  document.querySelector('strong.title_resume a').textContent = r.closest('li').querySelector('.inner').textContent;
  layer.style.display = 'none'; document.getElementById('picked').style.display = 'block';
};
document.getElementById('apply').onclick = () => {
  if (!document.getElementById('agree1').checked) { alert('필수 항목에 동의해 주세요'); return; }
  if (confirm('지원하시겠습니까?')) window.__submitted = document.querySelector('textarea').value;
};
</script></body></html>"""


@pytest.fixture
def apply_page():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception as e:  # 브라우저 미설치 환경
            pytest.skip(f"chromium 실행 불가: {e}")
        pg = browser.new_page()
        pg.set_content(APPLY_HTML)
        src = SaraminSource(channel=None)
        src._page = pg               # 실제 사이트에 가지 않고 합성 화면만 쓴다
        yield src, pg
        browser.close()


def test_saramin_apply_form_resume_and_submit(apply_page):
    src, pg = apply_page
    pg.click("#mode")
    src._resume_titles = [t.strip() for t in pg.locator("ul.list_resume span.title span.inner").all_inner_texts()]
    pg.click("#done")
    snap = src.form_snapshot()
    kinds = {f["kind"]: f for f in snap["fields"]}
    assert kinds["resume"]["value"] == "기본 이력서" and kinds["resume"]["options"] == ["기본 이력서", "백엔드 이력서"]
    assert kinds["select"]["options"] == ["백엔드"]
    assert kinds["essay"]["char_limit"] == 500
    assert "제3자" in kinds["consent_required"]["label"]
    assert snap["site_key"] == "saramin:www.saramin.co.kr:apply" and snap["attachments"]

    assert src.select_resume("백엔드 이력서") == "백엔드 이력서"
    essay = kinds["essay"]["ref"]
    res = src.submit({essay: "지원 동기 답"}, [kinds["consent_required"]["ref"]])
    assert res["page"] == "submitted_unverified" and res["dialogs"][0].startswith("confirm")
    assert pg.evaluate("window.__submitted") == "지원 동기 답"


def test_saramin_submit_without_consent_is_form_error(apply_page):
    src, pg = apply_page
    pg.click("#mode")
    pg.click("#done")
    src.form_snapshot()
    res = src.submit({}, [])
    assert res["page"] == "form_error" and "동의" in res["message"]


def test_saramin_select_resume_unknown_title(apply_page):
    src, pg = apply_page
    pg.click("#mode")
    pg.click("#done")
    with pytest.raises(Exception, match="이력서 목록에 없음"):
        src.select_resume("없는 이력서")
