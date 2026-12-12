"""메일 골든셋 재생 전 상태 (golden/mail.yaml fixtures): 지원 기록 · 기존 캘린더 일정. 테스트 · 채점용."""
from __future__ import annotations

from datetime import datetime

import yaml

from server.config import ROOT
from server.db import repo
from server.db.conn import connection
from server.jobs.seed import insert_test_postings


def load_mail_golden() -> dict:
    return yaml.safe_load((ROOT / "golden/mail.yaml").read_text(encoding="utf-8"))


def seed_mail_fixtures(golden: dict | None = None) -> dict[str, str]:
    """골든셋 공고를 넣고 제출된 지원 기록을 만든다. {골든 공고 ID: application_id}."""
    from server.adapters.calendar import LocalCalendarSink

    g = golden or load_mail_golden()
    gids = [a["posting_id"] for a in g["fixtures"]["applied_postings"]]
    out = {}
    with connection() as conn:
        pids = insert_test_postings(conn, gids)
        for gid, pid in pids.items():
            created = repo.create_submitting(conn, pid, "resume_data.md", "메일 채점 준비")
            app = created["data"] if created["ok"] else repo.get_application_by_posting(conn, pid)
            repo.mark_application(conn, str(app["id"]), "submitted")
            repo.set_posting_stage(conn, pid, "done")
            out[gid] = str(app["id"])
    for ev in g["fixtures"].get("calendar", []):
        LocalCalendarSink.add_personal(ev["title"], datetime.fromisoformat(ev["start"]), datetime.fromisoformat(ev["end"]))
    return out
