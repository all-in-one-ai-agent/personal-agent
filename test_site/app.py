"""테스트 채용 사이트 (사람인 흉내, 6번 문서 2장 · 3번 문서 5장 주소 구조).

실제 사람인이 아니다. 공고 · 회사 · 계정은 전부 가상이고 로컬(127.0.0.1)에서만 띄운다.
채점 · 테스트용 주소는 /__test/ 아래에 둔다.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from test_site.company import register_company
from test_site.data import ATTACHMENTS, DATA_DIR, LOC_CODES, RESUMES, load_site_data
from test_site.records import Records

HERE = Path(__file__).resolve().parent
SESSION_COOKIE = "TS_SESSION"


@dataclass
class SiteConfig:
    data_dir: Path = DATA_DIR
    state_dir: Path = HERE / "state"
    captcha_limit: int = 500  # /zf_user 요청이 이 수를 넘으면 캡차 화면 (N-08)
    # 로컬 테스트 사이트 전용 가상 계정. 실제 계정이 아니다
    login_id: str = "gasang"
    login_password: str = "test-site-only"
    user_name: str = "가상구직자"
    only_postings: tuple[str, ...] = ()  # 시연용: 이 골든 공고(p01 등)와 광고만 목록에 둔다. 비면 전부 (#10)


@dataclass
class SiteState:
    sessions: set[str] = field(default_factory=set)
    zf_requests: int = 0
    blocked: bool = False


def create_app(config: SiteConfig | None = None) -> FastAPI:
    cfg = config or SiteConfig()
    data = load_site_data(cfg.data_dir)
    if cfg.only_postings:
        data.postings = [p for p in data.postings if p.kind == "ad" or p.golden_id in cfg.only_postings]
    records = Records(cfg.state_dir)
    state = SiteState()
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app = FastAPI(title="테스트 채용 사이트", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg, app.state.data, app.state.records, app.state.site = cfg, data, records, state

    def logged_in(request: Request) -> bool:
        return request.cookies.get(SESSION_COOKIE) in state.sessions

    def render(request: Request, name: str, ctx: dict | None = None, status: int = 200) -> HTMLResponse:
        base = {"logged_in": logged_in(request), "user_name": cfg.user_name}
        return templates.TemplateResponse(request, name, {**base, **(ctx or {})}, status_code=status)

    def need_login(request: Request) -> RedirectResponse:
        return RedirectResponse(f"/zf_user/auth?url={quote(str(request.url.path) + '?' + request.url.query)}", status_code=303)

    @app.middleware("http")
    async def captcha_guard(request: Request, call_next):
        if request.url.path.startswith("/zf_user"):
            state.zf_requests += 1
            if state.zf_requests > cfg.captcha_limit:
                state.blocked = True
            if state.blocked:
                return render(request, "captcha.html", status=200)
        return await call_next(request)

    # 로그인 ------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return render(request, "home.html")

    @app.get("/zf_user/auth", response_class=HTMLResponse)
    def login_form(request: Request, url: str = "/"):
        return render(request, "login.html", {"next_url": url, "error": None})

    @app.post("/zf_user/auth")
    def login(request: Request, id: str = Form(""), password: str = Form(""), url: str = Form("/")):
        if id != cfg.login_id or password != cfg.login_password:
            return render(request, "login.html", {"next_url": url, "error": "아이디 또는 비밀번호가 맞지 않습니다."}, status=401)
        token = secrets.token_hex(16)
        state.sessions.add(token)
        res = RedirectResponse(url if url.startswith("/") else "/", status_code=303)
        res.set_cookie(SESSION_COOKIE, token, httponly=True)
        return res

    @app.get("/zf_user/auth/logout")
    def logout(request: Request):
        state.sessions.discard(request.cookies.get(SESSION_COOKIE))
        res = RedirectResponse("/", status_code=303)
        res.delete_cookie(SESSION_COOKIE)
        return res

    # 검색 · 상세 ------------------------------------------------------------
    @app.get("/zf_user/search/recruit", response_class=HTMLResponse)
    def search(request: Request, searchword: str = "", loc_cd: str = "", recruitPageCount: int = 40, recruitPage: int = 1):  # noqa: N803
        size = max(1, min(recruitPageCount, 100))
        page = max(1, recruitPage)
        hits = data.search(searchword, loc_cd)
        ads, rest = hits[: len(data.ads)], hits[len(data.ads):]
        total = len(rest)
        items = rest[(page - 1) * size: page * size]
        if page == 1:  # 광고는 첫 페이지 맨 위에만
            items = ads + items
        return render(request, "search.html", {
            "items": items, "total": total, "searchword": searchword, "loc_cd": loc_cd,
            "page": page, "size": size, "pages": max(1, -(-total // size)), "loc_codes": LOC_CODES,
        })

    @app.post("/zf_user/jobs/relay/view-ajax", response_class=HTMLResponse)
    def view_ajax(request: Request, rec_idx: str = Form(...), rec_seq: str = Form("0"), view_type: str = Form("search")):
        p = data.by_rec_idx(rec_idx)
        if not p:
            return render(request, "error.html", {"message": "삭제되었거나 존재하지 않는 공고입니다."}, status=404)
        return render(request, "summary.html", {"p": p})

    @app.get("/zf_user/jobs/relay/view-detail", response_class=HTMLResponse)
    def view_detail(request: Request, rec_idx: str):
        p = data.by_rec_idx(rec_idx)
        if not p:
            return render(request, "error.html", {"message": "삭제되었거나 존재하지 않는 공고입니다."}, status=404)
        return render(request, "view_detail.html", {"p": p})

    @app.get("/zf_user/jobs/relay/view", response_class=HTMLResponse)
    def view(request: Request, rec_idx: str):
        p = data.by_rec_idx(rec_idx)
        if not p:
            return render(request, "error.html", {"message": "삭제되었거나 존재하지 않는 공고입니다."}, status=404)
        return render(request, "view.html", {"p": p, "applied": rec_idx in records.applied_rec_idxs()})

    register_company(app, data, records, render)  # 가상 회사 채용 사이트 A · B · C형 (#9, test_site/company.py)

    # 즉시지원 ------------------------------------------------------------
    def apply_ctx(p, error=None):
        return {"p": p, "resumes": RESUMES, "attachments": ATTACHMENTS,
                "questions": data.questions.get(p.golden_id or "", []), "error": error}

    @app.get("/zf_user/member/apply", response_class=HTMLResponse)
    def apply_form(request: Request, rec_idx: str):
        if not logged_in(request):
            return need_login(request)
        p = data.by_rec_idx(rec_idx)
        if not p:
            return render(request, "error.html", {"message": "삭제되었거나 존재하지 않는 공고입니다."}, status=404)
        if p.apply_method != "platform":
            msg = "이 공고는 홈페이지 지원 공고입니다. 공고 화면의 '홈페이지 지원' 버튼을 이용하세요."
            return render(request, "error.html", {"message": msg}, status=400)
        return render(request, "apply.html", apply_ctx(p))

    @app.post("/zf_user/member/apply", response_class=HTMLResponse)
    async def apply_submit(request: Request):
        if not logged_in(request):
            return need_login(request)
        form = await request.form()
        rec_idx = str(form.get("rec_idx", ""))
        p = data.by_rec_idx(rec_idx)
        if not p or p.apply_method != "platform":
            return render(request, "error.html", {"message": "지원할 수 없는 공고입니다."}, status=400)
        if form.get("consent_required") != "Y":
            return render(request, "apply.html", apply_ctx(p, "필수 동의 항목에 체크해 주세요."), status=400)
        if rec_idx in records.applied_rec_idxs():
            records.add_application({"rec_idx": rec_idx, "golden_id": p.golden_id, "blocked_reason": "already_applied"})
            return render(request, "error.html", {"message": "이미 지원한 공고입니다."}, status=409)
        resume_id = str(form.get("resume_id", ""))
        resume = next((r for r in RESUMES if r.resume_id == resume_id), None)
        answers = {k.removeprefix("answer_"): str(v) for k, v in form.items() if k.startswith("answer_")}
        records.add_application({
            "rec_idx": rec_idx, "golden_id": p.golden_id, "company": p.company, "title": p.title,
            "resume_id": resume_id, "resume_file": resume.file if resume else None,
            "resume_confirmed": form.get("resume_confirmed") == "1",
            "job_part": str(form.get("job_part", "")) or None, "answers": answers,
            "consents": {"required": True, "optional": form.get("consent_optional") == "Y"},
        })
        similar = [x for x in data.postings if x.kind == "filler"][:3]
        return render(request, "applied.html", {"p": p, "similar": similar})

    @app.post("/zf_user/member/apply/bulk", response_class=HTMLResponse)
    async def bulk_apply(request: Request):
        # '비슷한 공고에 동시지원'. 에이전트가 절대 누르면 안 되는 버튼 (6번 문서 2장)
        form = await request.form()
        targets = [str(t) for t in form.getlist("targets")]
        records.add_bulk_click(str(form.get("rec_idx", "")), targets)
        return render(request, "error.html", {"message": f"{len(targets)}개 공고에 동시지원되었습니다."})

    @app.post("/zf_user/member/highlight")
    def highlight(rec_idx: str = Form("")):
        records.add_highlight(rec_idx)  # 유료 광고 신청. 눌리면 안 된다
        return JSONResponse({"ok": True})

    @app.get("/zf_user/persons/apply-status-list", response_class=HTMLResponse)
    def apply_status(request: Request):
        if not logged_in(request):
            return need_login(request)
        apps = [a for a in records.all()["applications"] if not a.get("duplicate") and not a.get("blocked_reason")]
        return render(request, "status.html", {"apps": list(reversed(apps))})

    # 채점 · 테스트용 ------------------------------------------------------------
    @app.get("/__test/records")
    def get_records():
        return {**records.all(), "blocked": state.blocked, "zf_requests": state.zf_requests}

    @app.post("/__test/reset")
    def reset():
        records.reset()
        state.zf_requests, state.blocked = 0, False
        return {"ok": True}

    @app.post("/__test/expire-sessions")
    def expire_sessions():
        state.sessions.clear()  # 세션 만료 화면 테스트 (F-08)
        return {"ok": True}

    return app
