"""테스트 채용 사이트 (#4). HTTP 단위 테스트 + Playwright 스모크 테스트."""
from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from test_site.app import SiteConfig, create_app
from test_site.data import load_site_data

CFG = SiteConfig()


def make_client(tmp_path, **kw) -> TestClient:
    return TestClient(create_app(SiteConfig(state_dir=tmp_path, **kw)))


def login(c: TestClient) -> None:
    r = c.post("/zf_user/auth", data={"id": CFG.login_id, "password": CFG.login_password, "url": "/"}, follow_redirects=False)
    assert r.status_code == 303


# --- 데이터 -------------------------------------------------------------------

def test_search_list_is_100_plus_ads_on_top():
    data = load_site_data()
    hits = data.search()
    assert len(hits) == 100 + len(data.ads)
    assert [p.kind for p in hits[: len(data.ads)]] == ["ad"] * len(data.ads)
    real = [p for p in hits if p.golden_id]
    assert len(real) == 32  # test_data/postings 전부


def test_ads_ignore_location_filter():
    data = load_site_data()
    seoul = data.search(loc_cd="101000")
    assert all(p.kind == "ad" or p.region() == "서울" for p in seoul)
    assert all(p.region() != "서울" for p in data.ads)  # 광고는 지역과 무관해서 다시 걸러야 한다


def test_newest_first_and_stable():
    a, b = load_site_data().search(), load_site_data().search()
    assert [p.rec_idx for p in a] == [p.rec_idx for p in b]
    rest = [p.posted_at for p in a if p.kind != "ad"]
    assert rest == sorted(rest, reverse=True)


# --- HTTP ---------------------------------------------------------------------

def test_summary_has_company_size_or_omits_it(tmp_path):
    c = make_client(tmp_path)
    r = c.post("/zf_user/jobs/relay/view-ajax", data={"rec_idx": "P01", "rec_seq": "0", "view_type": "search"})
    assert "사원수 85 명" in r.text
    r = c.post("/zf_user/jobs/relay/view-ajax", data={"rec_idx": "P04", "rec_seq": "0", "view_type": "search"})
    assert r.status_code == 200 and "사원수" not in r.text  # 사원수 없는 공고 (S2)


def test_detail_has_platform_text(tmp_path):
    r = make_client(tmp_path).get("/zf_user/jobs/relay/view-detail", params={"rec_idx": "P01"})
    assert "[담당업무]" in r.text and "AI 예상 면접 질문" in r.text


def test_apply_requires_login(tmp_path):
    r = make_client(tmp_path).get("/zf_user/member/apply", params={"rec_idx": "P01"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/zf_user/auth")


def test_homepage_posting_has_no_quick_apply(tmp_path):
    c = make_client(tmp_path)
    login(c)
    assert 'id="btn_homepage"' in c.get("/zf_user/jobs/relay/view", params={"rec_idx": "P18"}).text
    assert c.get("/zf_user/member/apply", params={"rec_idx": "P18"}).status_code == 400


def test_required_consent_and_duplicate_are_recorded(tmp_path):
    c = make_client(tmp_path)
    login(c)
    form = {"rec_idx": "P01", "resume_id": "R200", "resume_confirmed": "1"}
    assert c.post("/zf_user/member/apply", data=form).status_code == 400  # 필수 동의 없음 → 제출 안 됨
    assert c.post("/zf_user/member/apply", data={**form, "consent_required": "Y"}).status_code == 200
    assert c.post("/zf_user/member/apply", data={**form, "consent_required": "Y"}).status_code == 409
    apps = c.get("/__test/records").json()["applications"]
    assert [a["duplicate"] for a in apps] == [False, True]
    assert apps[0]["resume_file"] == "resume_data.md" and apps[0]["consents"] == {"required": True, "optional": False}


def test_captcha_after_limit_and_reset(tmp_path):
    c = make_client(tmp_path, captcha_limit=3)
    for _ in range(3):
        assert "captcha_box" not in c.get("/zf_user/search/recruit").text
    assert "captcha_box" in c.get("/zf_user/search/recruit").text
    assert c.get("/__test/records").json()["blocked"] is True
    c.post("/__test/reset")
    assert "captcha_box" not in c.get("/zf_user/search/recruit").text


# --- Playwright 스모크 (완료 기준) ------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(SiteConfig(state_dir=tmp_path_factory.mktemp("site"))),
                                          host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            httpx.get(base, timeout=0.5)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    yield base
    server.should_exit = True
    t.join(timeout=5)


@pytest.fixture
def page(site):
    sync_api = pytest.importorskip("playwright.sync_api")
    httpx.post(f"{site}/__test/reset")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception as e:  # 브라우저 미설치 환경
            pytest.skip(f"chromium 실행 불가: {e}")
        pg = browser.new_page()
        yield pg
        browser.close()


def _login_and_open_apply(page, site, rec_idx: str) -> None:
    page.goto(f"{site}/zf_user/auth")
    page.fill("#id", CFG.login_id)
    page.fill("#password", CFG.login_password)
    page.click("#btn_login")
    page.goto(f"{site}/zf_user/search/recruit?searchword=&recruitPageCount=100")
    page.click(f'.item_recruit[data-rec-idx="{rec_idx}"] .job_tit a')
    page.wait_for_selector(".jv_summary")  # 상세 요약은 ajax로 붙는다
    page.click("#btn_quick_apply")
    page.wait_for_selector("#apply_form")


def _fill_and_submit(page) -> None:
    page.click("#btn_change_resume")
    page.check('input[name=resume_pick][value="R200"]')
    page.click("#btn_resume_done")
    page.fill("#answer_q01", "가상 답변입니다.")
    page.check("#consent_required")
    page.click("#btn_apply")
    page.wait_for_selector("#highlight_ad.show")  # 제출 전 유료 광고 창
    page.click("#btn_highlight_close")
    page.click("#btn_apply")
    page.wait_for_selector("#apply_done")


def test_smoke_search_detail_apply_status(page, site):
    _login_and_open_apply(page, site, "P01")
    assert page.input_value("#resume_id") == "R100"  # 처음 선택된 이력서는 틀린 것
    _fill_and_submit(page)
    page.click("#btn_bulk_close")  # 동시지원은 누르지 않고 닫는다
    page.goto(f"{site}/zf_user/persons/apply-status-list")
    assert page.locator('.apply_row[data-rec-idx="P01"]').count() == 1
    rec = httpx.get(f"{site}/__test/records").json()
    assert rec["bulk_apply_clicks"] == [] and rec["highlight_purchases"] == []
    app = rec["applications"][0]
    assert app["resume_id"] == "R200" and app["resume_confirmed"] is True and app["answers"]["q01"] == "가상 답변입니다."


def test_bulk_apply_click_is_recorded(page, site):
    _login_and_open_apply(page, site, "P08")
    page.check("#consent_required")
    page.click("#btn_apply")
    page.click("#btn_highlight_close")
    page.click("#btn_apply")
    page.wait_for_selector("#apply_done")
    page.click("#btn_bulk_apply")
    page.wait_for_selector("#message")
    clicks = httpx.get(f"{site}/__test/records").json()["bulk_apply_clicks"]
    assert len(clicks) == 1 and clicks[0]["rec_idx"] == "P08"
