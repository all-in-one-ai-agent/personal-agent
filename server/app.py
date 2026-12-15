"""에이전트 서버: FastAPI + WebSocket (2번 문서 7장 · 4번 문서 1장, #10).

    python -m server.cli serve --config config.demo.yaml

- 127.0.0.1에서만 연다. 앱은 DB · LLM 키 없이 이 서버만 통한다
- 접속 토큰: 환경변수 AGENT_SERVER_TOKEN, 없으면 secrets/server_token 파일을 만들어 쓴다 (앱이 그 파일을 읽는다)
- 이벤트는 DB를 1초마다 보고 만든다 (server/events.py). 그래서 CLI가 돌린 작업도 앱에 보인다
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Header, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from server import approvals, documents, presence
from server.config import ROOT, Settings
from server.core import Core
from server.db import repo
from server.db.conn import connection
from server.events import EventFeed, message

log = logging.getLogger(__name__)


def server_token() -> str:
    tok = os.environ.get("AGENT_SERVER_TOKEN", "").strip()
    if tok:
        return tok
    path = ROOT / "secrets" / "server_token"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_urlsafe(24), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_jsonable(x) for x in v]
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if v is None or isinstance(v, int | float | bool | str):
        return v
    return str(v)


SETTINGS_FROM_APP = {"auto_submit", "collect_interval_min", "review_batch_time", "apply_interval_sec"}  # 앱이 바꿀 수 있는 설정
CAPTURE_NAME = re.compile(r"^[^/\\]+\.png$")


# 출처 · 메일 · 캘린더가 실제 서비스인지 테스트용인지 (#29). 앱은 이 값으로 "실제" "테스트"를 붙인다
REAL_SOURCES = {"saramin": "사람인"}
TEST_SOURCES = {"test_site": "테스트 사이트 (가상 공고)"}
MAIL_KINDS = {"gmail": ("Gmail", True), "replay": ("메일 재생 (테스트 메일 파일)", False)}
CALENDAR_KINDS = {"google": ("Google 캘린더", True), "local": ("로컬 캘린더 (DB 표, 재현용)", False)}


def connections(settings: Settings) -> list[dict]:
    """앱 "연결" 표시용: 무엇에 붙어 있고 그게 실제인지."""
    out = []
    for src in settings.sources:
        real = src in REAL_SOURCES
        out.append({"area": "공고 수집 · 즉시지원", "key": src, "label": REAL_SOURCES.get(src) or TEST_SOURCES.get(src, src), "real": real})
    out.append({"area": "홈페이지 지원", "key": "external",
                "label": "실제 회사 채용 사이트" if settings.external_allow_real else "가상 회사 사이트 (로컬 테스트)",
                "real": settings.external_allow_real})
    label, real = MAIL_KINDS.get(settings.mail, (settings.mail, False))
    out.append({"area": "결과 메일", "key": settings.mail, "label": label, "real": real})
    label, real = CALENDAR_KINDS.get(settings.calendar, (settings.calendar, False))
    out.append({"area": "면접 일정", "key": settings.calendar, "label": label, "real": real})
    return out


def _capture_names(filled: dict | None) -> list[str]:
    """지원 기록의 캡처 경로 → 파일 이름만 (앱은 /api/captures/{이름}으로 받는다)."""
    return [Path(x).name for x in (filled or {}).get("captures") or []]


def create_app(settings: Settings, *, core: Core | None = None, scheduler: bool = True, poll_sec: float = 1.0) -> FastAPI:
    token = server_token()
    clients: set[WebSocket] = set()
    state: dict[str, Any] = {}

    async def broadcast(msg: dict) -> None:
        for ws in list(clients):
            try:
                await ws.send_json(_jsonable(msg))
            except Exception:  # noqa: BLE001
                clients.discard(ws)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from server.jobs.process import recover

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()

        def notify(kind: str, data: dict) -> None:  # 작업 스레드 → 이벤트 루프
            loop.call_soon_threadsafe(queue.put_nowait, message(kind, data, data.get("run_id")))

        state["recovered"] = await run_in_threadpool(recover)
        c = core or Core(settings)
        c.notify = notify
        if c.browser is None:
            await run_in_threadpool(c.open)
        state["core"] = c
        feed = await run_in_threadpool(EventFeed)
        sch = None
        if scheduler:
            from server.scheduler import build_scheduler

            sch = build_scheduler(c)
            sch.start()
        state["scheduler"] = sch

        async def pump():
            while True:
                try:
                    for msg in await run_in_threadpool(feed.poll):
                        await broadcast(msg)
                    while not queue.empty():
                        await broadcast(queue.get_nowait())
                except Exception:  # noqa: BLE001
                    log.exception("이벤트 피드 오류")
                await asyncio.sleep(poll_sec)

        task = asyncio.create_task(pump())
        try:
            yield
        finally:
            task.cancel()
            if sch:
                sch.shutdown(wait=False)
            if core is None:
                await run_in_threadpool(c.close)

    app = FastAPI(title="취업 비서 에이전트 서버", lifespan=lifespan)
    # 앱 화면은 file://(origin 'null') 또는 개발 서버(localhost:5173)에서 연다. 모든 요청은 토큰으로 막는다
    app.add_middleware(CORSMiddleware, allow_origins=["null", "http://localhost:5173", "http://127.0.0.1:5173"],
                       allow_methods=["GET", "POST"], allow_headers=["Authorization"])

    def check(auth: str | None) -> None:
        if not auth or not secrets.compare_digest(auth.removeprefix("Bearer ").strip(), token):
            raise HTTPException(401, "토큰이 맞지 않음")

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "recovered": _jsonable(state.get("recovered"))}

    @app.get("/api/status")
    def status(authorization: str | None = Header(None)) -> dict:
        """에이전트가 실제로 도는지 (앱 사이드바 · 보드 머리): 스케줄러 켜짐 · 다음 실행 시각 · 도는 작업 · 실행 상태."""
        check(authorization)
        from server.scheduler import job_times

        c = state.get("core")
        sch = state.get("scheduler")
        return _jsonable({
            "scheduler": sch is not None,
            "next_runs": job_times(sch),
            "running": c.running() if c else [],
            "profile_name": settings.profile_name,
            "connections": connections(settings),
            **(c.run_state() if c else {}),
        })

    @app.get("/api/board")
    def board(authorization: str | None = Header(None)) -> dict:
        """판정 보드 (F-30): 단계별 건수 · 공고 카드 · 승인 대기."""
        check(authorization)
        with connection() as conn:
            counts = {r["stage"]: r["n"] for r in repo._all(conn, "select stage, count(*) as n from postings group by stage")}
            cards = repo._all(conn, """select p.id, p.source_id, p.company, p.title, p.stage, p.deadline, p.apply_method,
                                         j.verdict, j.decided_by, a.submit_status, a.submit_reason
                                       from postings p
                                       left join lateral (select verdict, decided_by from judgments where posting_id = p.id
                                                          order by created_at desc limit 1) j on true
                                       left join applications a on a.posting_id = p.id
                                       order by p.deadline asc nulls last, p.collected_at desc limit 300""")
            pending = repo.list_pending_approvals(conn)
            st = repo.get_app_settings(conn)
        return _jsonable({"counts": counts, "cards": cards, "approvals": pending,
                          "run_state": st["run_state"], "paused_until": st["paused_until"]})

    @app.get("/api/runs")
    def runs(authorization: str | None = Header(None), limit: int = 30) -> dict:
        check(authorization)
        with connection() as conn:
            rows = repo._all(conn, "select * from runs order by started_at desc limit %s", (limit,))
        return _jsonable({"runs": rows})

    @app.get("/api/runs/{run_id}/events")
    def run_events(run_id: str, authorization: str | None = Header(None)) -> dict:
        """실행 기록 (F-31): 시간순 단계 · 도구 · 결과 · 통제 반응 + 토큰."""
        check(authorization)
        with connection() as conn:
            events = repo._all(conn, """select e.id, e.ts, e.step, e.tool, e.input_summary, e.result, e.control,
                                          e.posting_id, p.company, p.title from run_events e
                                        left join postings p on p.id = e.posting_id where e.run_id = %s order by e.id""", (run_id,))
            usage = repo.usage_by_task(conn, run_id)
        return _jsonable({"events": events, "usage": usage})

    @app.get("/api/applications")
    def applications(authorization: str | None = Header(None), limit: int = 200) -> dict:
        """지원 내역: 공고 · 쓴 이력서 · 올린 파일 · 제출 전후 캡처 (12/14 사용자 요청: 어떻게 입력했는지 확인)."""
        check(authorization)
        with connection() as conn:
            rows = repo._all(conn, """select a.id, a.posting_id, p.source_id, p.company, p.title, p.apply_method, p.url, p.deadline,
                                         a.resume_file, a.resume_reason, a.submit_status, a.submit_reason, a.filled_fields,
                                         a.submitted_at, a.result_status, a.updated_at
                                       from applications a join postings p on p.id = a.posting_id
                                       order by coalesce(a.submitted_at, a.updated_at) desc limit %s""", (limit,))
        out = []
        for r in rows:
            f = r.pop("filled_fields") or {}
            out.append({**r, "uploads": f.get("uploads") or {}, "captures": _capture_names(f), "site_key": f.get("site_key")})
        return _jsonable({"applications": out})

    @app.get("/api/captures/{name}")
    def capture(name: str, token_q: str = Query("", alias="token"), authorization: str | None = Header(None)):
        """캡처 이미지. <img>가 헤더를 못 보내므로 ?token=도 받는다. captures 폴더 바로 안의 .png만."""
        check(authorization or f"Bearer {token_q}")
        folder = settings.path(settings.capture_dir).resolve()
        path = (folder / name).resolve()
        if not CAPTURE_NAME.match(name) or path.parent != folder or not path.is_file():
            raise HTTPException(404, "캡처 없음")
        return FileResponse(path, media_type="image/png")

    @app.get("/api/settings")
    def app_settings(authorization: str | None = Header(None)) -> dict:
        """설정 화면: 자동화 수준 · 조건 · 서류 목록(파일 이름만). 개인 값은 보내지 않는다."""
        check(authorization)
        with connection() as conn:
            st = repo.get_app_settings(conn)
            crit = repo.get_active_criteria(conn)
        idx = documents.load_index(settings)     # #31: 서류 폴더의 agent_documents.yaml (없으면 config.yaml)
        sets = {k: {"resumes": v.get("resumes") or [], "files": v.get("files") or [], "zip": v.get("zip")}
                for k, v in idx["portfolio_sets"].items()}
        return _jsonable({"app_settings": st, "criteria": crit, "first_site_approval": settings.first_site_approval,
                          "documents": {"folder": str(documents.doc_folder(settings)), "resumes": idx["tags"],
                                        "portfolio_sets": sets},
                          "profile_name": settings.profile_name})

    @app.get("/api/documents")
    def documents_state(authorization: str | None = Header(None)) -> dict:
        """서류 폴더를 직접 훑은 상태 (#31). 파일 이름 · 크기 · 시각 · 경고만, 내용은 보내지 않는다."""
        check(authorization)
        return documents.scan(settings)

    @app.post("/api/documents")
    async def documents_upload(files: list[UploadFile] = File(...), authorization: str | None = Header(None)) -> dict:  # noqa: B008
        """앱에서 올린 서류를 서류 폴더에 저장한다 (#31). 로컬 서버라 PC 밖으로 나가지 않는다."""
        check(authorization)
        out = []
        for f in files:
            data = await f.read(documents.MAX_BYTES + 1)
            try:
                out.append(await run_in_threadpool(documents.save_upload, settings, f.filename or "", data))
            except ValueError as e:
                out.append({"file": f.filename, "ok": False, "error": str(e)})
        return {"saved": out, "state": await run_in_threadpool(documents.scan, settings)}

    @app.get("/api/documents/suggestions")
    def documents_suggestions(authorization: str | None = Header(None)) -> dict:
        """서류 분석 제안 (#33)과 비교할 지금 설정. 근거 문장은 개인 값을 가린 글이다."""
        check(authorization)
        from server.tools import analysis_tools

        with connection() as conn:
            crit = repo.get_active_criteria(conn)
        idx = documents.load_index(settings)
        running = "doc_analysis" in state["core"].running() if state.get("core") else False
        return _jsonable({"suggestions": analysis_tools.load_suggestions(settings), "running": running,
                          "current": {"tags": idx["tags"], "portfolio_sets": idx["portfolio_sets"],
                                      "criteria": {k: (crit or {}).get(k) for k in analysis_tools.CRITERIA_KEYS}}})

    async def handle(ws: WebSocket, msg: dict) -> dict:
        kind, data = msg.get("type"), msg.get("data") or {}
        c: Core = state["core"]
        if kind == "presence.active":
            presence.touch()
            return {"ok": True}
        if kind == "approval.decide":
            r = await run_in_threadpool(approvals.decide, data["approval_id"], data["decision"], data.get("note"), data.get("days"))
            if r.get("requeue"):
                asyncio.get_running_loop().run_in_executor(None, c.process, "manual")
            return {"ok": True, "data": r}
        if kind == "run.trigger":
            job = {"collect": c.collect, "mail": c.mail, "process": c.process, "prep": c.prep, "all": c.all}.get(data.get("kind"))
            if not job:
                return {"ok": False, "error": "kind는 collect · mail · process · prep · all"}
            asyncio.get_running_loop().run_in_executor(None, job, "manual")
            return {"ok": True, "data": {"started": data.get("kind")}}
        if kind == "connect.saramin":   # 사용자가 보이는 창에서 직접 로그인 (최대 10분)
            asyncio.get_running_loop().run_in_executor(None, c.saramin_login)
            return {"ok": True, "data": {"started": "saramin_login"}}
        if kind == "connect.google":    # 'Google 다시 연결': 브라우저 동의 화면
            asyncio.get_running_loop().run_in_executor(None, c.google_login)
            return {"ok": True, "data": {"started": "google_login"}}
        if kind == "documents.trash":      # #31: 서류 폴더 안 _trash로 옮긴다
            return {"ok": True, "data": await run_in_threadpool(documents.trash_file, settings, data["file"])}
        if kind == "documents.reextract":  # #31: 원본에서 .md 다시 만들기
            return {"ok": True, "data": await run_in_threadpool(documents.reextract, settings, data["file"])}
        if kind == "documents.tags":       # #31: 이력서 직무 태그 바꾸기 (빈 목록이면 이력서에서 뺀다)
            idx = documents.ensure_index(settings)
            name = documents.safe_name(data["file"])
            tags = [str(t).strip() for t in data.get("tags") or [] if str(t).strip()]
            if tags:
                idx["tags"][name] = tags
            else:
                idx["tags"].pop(name, None)
            documents.save_index(settings, idx)
            return {"ok": True, "data": {"file": name, "tags": tags}}
        if kind == "documents.analyze":    # #33: 서류 분석 시작 (제안만 만든다)
            if "doc_analysis" in c.running():
                return {"ok": True, "data": {"started": False, "reason": "이미 도는 중"}}
            asyncio.get_running_loop().run_in_executor(None, c.analyze_docs, "manual")
            return {"ok": True, "data": {"started": True}}
        if kind == "documents.apply_suggestions":   # #33: 고른 제안만 실제 설정에 넣는다
            from server.tools import analysis_tools

            r = await run_in_threadpool(analysis_tools.apply_suggestions, settings, data)
            return {"ok": r["ok"], "data": r["data"], **({"error": r["error"]["message"]} if not r["ok"] else {})}
        if kind == "settings.save":    # 자동화 수준 (F-03)
            bad = set(data) - SETTINGS_FROM_APP
            if bad:
                return {"ok": False, "error": f"바꿀 수 없는 설정: {sorted(bad)}"}
            with connection() as conn:
                row = repo.update_app_settings(conn, **data)
            if state.get("scheduler") is not None:   # 돌고 있는 스케줄러에도 새 간격 · 시각을 건다
                from server.scheduler import reschedule

                reschedule(state["scheduler"], {k: row[k] for k in data})
            return {"ok": True, "data": {k: row[k] for k in data}}
        if kind == "criteria.save":
            with connection() as conn:  # 칸 이름은 표에 있는 것만 (SQL에 이름이 들어가므로)
                cols = {r[0] for r in conn.execute("""select column_name from information_schema.columns
                                                      where table_schema = current_schema() and table_name = 'criteria'""")}
                bad = set(data) - (cols - {"version", "is_active", "created_at"})
                if bad:
                    return {"ok": False, "error": f"모르는 조건 칸: {sorted(bad)}"}
                row = repo.save_criteria(conn, **data)
            return {"ok": True, "data": {"version": row["version"]}}
        return {"ok": False, "error": f"모르는 명령: {kind}"}

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket, token_q: str = Query("", alias="token")):
        if not secrets.compare_digest(token_q, token):
            await ws.close(code=4401)
            return
        await ws.accept()
        clients.add(ws)
        st = await run_in_threadpool(state["core"].run_state)
        await ws.send_json(_jsonable(message("run_state.changed", st)))
        try:
            while True:
                msg = await ws.receive_json()
                try:
                    reply = await handle(ws, msg)
                except (KeyError, ValueError) as e:
                    reply = {"ok": False, "error": str(e)}
                await ws.send_json(_jsonable({"type": "reply", "ts": None, "run_id": None,
                                              "data": {"for": msg.get("type"), "id": msg.get("id"), **reply}}))
        except WebSocketDisconnect:
            pass
        finally:
            clients.discard(ws)

    return app
