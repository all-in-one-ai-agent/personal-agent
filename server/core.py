"""서버 · CLI가 함께 쓰는 코어 (4번 문서 1장 · 6장, #10).

어댑터(공고 출처 · 브라우저 · 메일 · 캘린더)를 설정대로 만들고, 스케줄러 · 앱 · CLI가 부르는 작업을 한 곳에 둔다.
작업마다 실행 기록(start_run)을 연다. 같은 종류의 작업은 동시에 하나만 돈다 (공고 처리는 DB advisory lock까지).
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from server.config import Settings
from server.db import repo
from server.db.conn import connection
from server.tracking.run import start_run

log = logging.getLogger(__name__)

TRIGGERS = ("schedule", "manual", "cli")


class Core:
    def __init__(self, settings: Settings, *, test_site_url: str | None = None, notify: Callable[[str, dict], None] | None = None):
        self.settings = settings
        self.test_site_url = test_site_url or settings.test_site_url
        self.notify = notify or (lambda kind, data: None)   # 앱 알림 (서버가 WebSocket으로 보낸다)
        self._locks: dict[str, threading.Lock] = {}
        self.browser = self.source = self.apply_rt = self.mail_rt = self.prep_rt = None
        self._mail_since: datetime | None = None

    # ------------------------------------------------------------ 준비
    def open(self) -> Core:
        from server.adapters.browser import BrowserThread
        from server.adapters.external_site import ExternalSite
        from server.jobs.apply import make_runtime
        from server.jobs.mail import make_mail_runtime
        from server.jobs.prep import make_prep_runtime
        from server.tracking.tools import register_private_values

        s = self.settings
        register_private_values(s.profile_values().values())
        self.browser = BrowserThread(timeout_sec=900)
        self.source = self._make_source()
        external = ExternalSite(self.source, allow_real=s.external_allow_real) if self.source is not None else None
        self.apply_rt = make_runtime(s, self.source, self.browser, external=external) if self.source else None
        if self.apply_rt is not None:
            self.apply_rt.notify = self.notify
        self.mail_rt = make_mail_runtime(s, source=self._make_mail_source(), calendar=self._make_calendar())
        self.prep_rt = make_prep_runtime(s)
        return self

    def _make_source(self):
        s = self.settings
        if "test_site" in s.sources:
            from server.adapters.test_site import TestSiteSource

            src = TestSiteSource(self.test_site_url, s.path(s.browser_profile_dir))
            if s.profile_name == "demo":  # 가상 계정 (로컬 테스트 사이트에만 있음)
                from test_site.app import SiteConfig

                cfg = SiteConfig()
                self.browser.call(src.login_for_test, cfg.login_id, cfg.login_password)
            return src
        if "saramin" in s.sources:
            from server.adapters import get_job_source

            src = get_job_source("saramin", s)   # 로그아웃이면 '구글로 로그인'을 직접 누른다. 안 되면 알림
            src.on_login_required = lambda reason: self.notify("source.login_required",
                                                               {"source_id": "saramin", "reason": reason})
            return src
        return None

    def _make_mail_source(self):
        if self.settings.mail == "replay":
            from server.adapters.mail_source import ReplayMailSource

            return ReplayMailSource(self.settings.path(self.settings.mail_replay_dir))
        if self.settings.mail == "gmail":
            from server.adapters.google import GmailSource, GoogleAuthRequired

            try:
                return GmailSource(self.settings)
            except GoogleAuthRequired as e:
                self._google_auth_needed(e)
                return None
        log.warning("모르는 메일 설정: %s. 메일을 읽지 않는다", self.settings.mail)
        return None

    def _make_calendar(self):
        if self.settings.calendar == "google":
            from server.adapters.google import GoogleAuthRequired, GoogleCalendarSink

            try:
                return GoogleCalendarSink(self.settings)
            except GoogleAuthRequired as e:
                self._google_auth_needed(e)
                return None   # make_mail_runtime이 로컬 캘린더로 대신한다. 다시 연결하면 바뀐다
        return None

    def _google_auth_needed(self, e: Exception) -> None:
        log.warning("Google 연결 필요: %s", e)
        self.notify("google.reauth_required", {"reason": str(e)[:200]})

    # ------------------------------------------------------------ 다시 연결 (사용자가 직접 로그인 · 동의)
    def saramin_login(self, timeout_sec: int = 600) -> dict:
        """에이전트 크롬 창에 로그인 화면을 띄우고 사용자가 직접 로그인한다 (처음 한 번 · 구글이 다시 물을 때 · 캡차).
        창은 닫지 않는다: 닫으면 사람인 로그인이 풀린다. 확인되면 출처를 다시 켠다."""
        from server.adapters.saramin import SaraminSource

        src = self.source
        if not isinstance(src, SaraminSource):
            return {"ok": False, "error": "사람인 출처를 쓰지 않는 설정"}

        def job() -> bool:
            return src.wait_for_login(timeout_sec)

        ok = self.browser.call(job)
        if ok:
            with connection() as conn:
                repo.set_source_status(conn, src.source_id, "active", None)
        self.notify("source.login", {"source_id": src.source_id, "ok": ok})
        return {"ok": ok}

    def google_login(self) -> dict:
        """'Google 다시 연결': 브라우저로 동의를 받고 메일 · 캘린더 어댑터를 새로 만든다."""
        from server.adapters.google import login

        r = login(self.settings)
        if r.get("ok") and self.mail_rt is not None:
            self.mail_rt.source = self._make_mail_source() or self.mail_rt.source
            cal = self._make_calendar()
            if cal is not None:
                self.mail_rt.calendar = cal
        self.notify("google.connected" if r.get("ok") else "google.reauth_required", {k: v for k, v in r.items() if k != "ok"})
        return r

    def close(self) -> None:
        if self.browser:
            self.browser.close(self.source)

    # ------------------------------------------------------------ 공통
    def _run(self, name: str, trigger: str, fn: Callable[[], Any]) -> dict:
        lock = self._locks.setdefault(name, threading.Lock())
        if not lock.acquire(blocking=False):
            return {"job": name, "skipped": "이미 도는 중"}
        try:
            with start_run(trigger, name=name) as run_id:
                self.notify("run.started", {"run_id": run_id, "job": name, "trigger": trigger})
                result = fn()
            self.notify("run.finished", {"run_id": run_id, "job": name, "status": "done"})
            return {"job": name, "run_id": run_id, "result": result}
        except Exception as e:  # noqa: BLE001 (작업 하나가 죽어도 스케줄러는 계속)
            log.exception("작업 %s 실패", name)
            if type(e).__name__ == "GoogleAuthRequired":
                self._google_auth_needed(e)
            self.notify("run.finished", {"job": name, "status": "failed", "error": str(e)[:200]})
            return {"job": name, "error": f"{type(e).__name__}: {e}"[:300]}
        finally:
            lock.release()

    def running(self) -> list[str]:
        """지금 도는 작업 이름 (앱 상태 표시용)."""
        return sorted(name for name, lock in self._locks.items() if lock.locked())

    def run_state(self) -> dict:
        with connection() as conn:
            st = repo.get_app_settings(conn)
        return {"run_state": st["run_state"], "paused_until": st["paused_until"], "auto_submit": st["auto_submit"]}

    # ------------------------------------------------------------ 작업 (4번 문서 6장)
    def collect(self, trigger: str = "manual", then_process: bool = True) -> dict:
        from server.jobs.collect import collect_new_postings

        if self.source is None:
            return {"job": "collect", "skipped": "공고 출처 없음"}
        r = self._run("collect", trigger, lambda: self.browser.call(collect_new_postings, self.source))
        if then_process and not r.get("skipped"):
            r["process"] = self.process(trigger)
        return r

    def process(self, trigger: str = "manual", apply_limit: int | None = None) -> dict:
        from server.jobs.process import process_postings

        return self._run("process", trigger, lambda: process_postings(self.settings, self.apply_rt, apply_limit=apply_limit))

    def mail(self, trigger: str = "manual", until: datetime | None = None) -> dict:
        from server.jobs.mail import process_new_mail

        if self.mail_rt is None or self.mail_rt.source is None:
            return {"job": "mail", "skipped": "메일 출처 없음"}
        return self._run("mail", trigger, lambda: process_new_mail(self.mail_rt, self._mail_start(), until))

    def _mail_start(self) -> datetime | None:
        """실제 메일함은 마지막으로 처리한 메일 이후만 읽는다. 처음이면 limits.mail_lookback_days 전부터. 재현은 처음부터."""
        if self.settings.mail == "replay":
            return None
        with connection() as conn:
            row = repo._one(conn, "select max(received_at) as at from emails")
        if row and row["at"]:
            return row["at"] - timedelta(minutes=1)   # 경계 메일은 처리 기록(gmail_message_id)으로 거른다
        return datetime.now(UTC) - timedelta(days=self.settings.limits.mail_lookback_days)

    def prep(self, trigger: str = "manual", limit: int = 5) -> dict:
        from server.jobs.prep import run_prep

        return self._run("prep", trigger, lambda: run_prep(self.prep_rt, limit))

    def analyze_docs(self, trigger: str = "manual") -> dict:
        """서류 분석 (#33). 제안 파일만 만든다. 실제 설정은 앱에서 고른 것만 바뀐다."""
        from server.jobs.doc_analysis import analyze_documents

        return self._run("doc_analysis", trigger, lambda: analyze_documents(self.settings))

    def review_batch(self, trigger: str = "schedule") -> dict:
        """애매 공고 묶음 알림 (S2): 하루 한 번 보류 목록을 앱에 보낸다."""
        def job():
            with connection() as conn:
                if repo.get_app_settings(conn)["run_state"] == "stopped":
                    return {"skipped": "run_state stopped"}
                rows = repo._all(conn, """select id, company, title, deadline from postings where stage = 'ambiguous'
                                          order by deadline asc nulls last limit 50""")
            items = [{"posting_id": str(r["id"]), "company": r["company"], "title": r["title"],
                      "deadline": r["deadline"].isoformat() if r["deadline"] else None} for r in rows]
            if items:
                self.notify("review.batch", {"count": len(items), "postings": items})
            return {"ambiguous": len(items)}
        return self._run("review_batch", trigger, job)

    def check_pause(self, trigger: str = "schedule") -> dict:
        """멈춤 기한이 지나면 F-34 선택을 다시 묻는다 (offer_decision 승인 다시 올림)."""
        def job():
            with connection() as conn:
                st = repo.get_app_settings(conn)
                if st["run_state"] != "paused" or not st["paused_until"] or st["paused_until"] > datetime.now().astimezone():
                    return {"asked": False}
                if repo._one(conn, "select id from approvals where kind = 'offer_decision' and status = 'pending'"):
                    return {"asked": False, "reason": "이미 묻는 중"}
                last = repo._one(conn, """select * from approvals where kind = 'offer_decision' and status = 'approved'
                                          order by decided_at desc nulls last limit 1""")
                payload = (last or {}).get("payload") or {}
                a = repo.create_approval(conn, "offer_decision", "잠시 멈춤 기한이 지났습니다. 계속 · 더 멈춤 · 입사 확정 중 골라 주세요",
                                         email_id=(last or {}).get("email_id"), payload=payload)
            return {"asked": True, "approval_id": str(a["id"])}
        return self._run("check_pause", trigger, job)

    def cleanup_details(self, trigger: str = "schedule", days: int = 30) -> dict:
        """마감 30일 지난 공고의 상세 원문을 비운다. 판정 · 근거 문장은 남는다 (2번 문서 9장, 사람인 약관)."""
        def job():
            cut = datetime.now().astimezone().date() - timedelta(days=days)
            with connection() as conn:
                n = conn.execute("""update postings set detail_text = null, raw = null
                                    where deadline < %s and (detail_text is not null or raw is not null)""", (cut,)).rowcount
            return {"cleared": n}
        return self._run("cleanup", trigger, job)

    def all(self, trigger: str = "manual") -> dict:
        """수집 → (상세 · 판정 · 지원) → 메일 → 면접 준비. 시연 · 수동 실행용."""
        return {"collect": self.collect(trigger), "mail": self.mail(trigger), "prep": self.prep(trigger)}
