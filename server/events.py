"""앱으로 보내는 이벤트 (2번 문서 7장, #10).

DB를 1초마다 보고 바뀐 것을 이벤트로 만든다. 그래서 CLI가 같은 DB에서 돌린 작업도 앱에 보인다.
메시지 모양: {"type", "ts", "run_id", "data"}. 개인 값은 넣지 않는다 (run_events 입력 요약은 이미 가려져 있다).
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from server.db import repo
from server.db.conn import connection


def message(kind: str, data: dict, run_id: str | None = None) -> dict:
    return {"type": kind, "ts": datetime.now(UTC).isoformat(timespec="seconds"), "run_id": run_id, "data": data}


def _iso(v: Any) -> Any:
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v is not None and not isinstance(v, int | float | bool | str) else v)


class EventFeed:
    """poll()을 부를 때마다 지난번 이후 바뀐 것을 이벤트 목록으로 돌려준다."""

    def __init__(self):
        with connection() as conn:
            self.event_id = (conn.execute("select coalesce(max(id), 0) from run_events").fetchone()[0])
            self.since = conn.execute("select now()").fetchone()[0]
            st = repo.get_app_settings(conn)
            self.blocked = {r[0] for r in conn.execute("select id from sources where status = 'blocked'").fetchall()}
        self.run_state = (st["run_state"], st["paused_until"])

    def poll(self) -> list[dict]:
        out: list[dict] = []
        with connection() as conn:
            now = conn.execute("select now()").fetchone()[0]
            for r in repo._all(conn, """select e.*, p.company, p.title from run_events e left join postings p on p.id = e.posting_id
                                        where e.id > %s order by e.id limit 500""", (self.event_id,)):
                self.event_id = r["id"]
                out.append(message("run.step", {
                    "id": r["id"], "step": r["step"], "tool": r["tool"], "result": r["result"], "control": r["control"],
                    "posting_id": _iso(r["posting_id"]), "company": r["company"], "title": r["title"],
                    "message": f"{r['step']} · {r['tool'] or ''}{' · ' + r['company'] if r['company'] else ''}",
                }, str(r["run_id"])))
                if r["tool"] == "collect_new_postings" and (r["result"] or "").startswith("ok"):
                    out.append(message("posting.collected", {"result": r["result"]}, str(r["run_id"])))
            for r in repo._all(conn, """select j.posting_id, j.verdict, j.decided_by, p.company, p.title, p.stage
                                        from judgments j join postings p on p.id = j.posting_id
                                        where j.created_at > %s and j.created_at <= %s order by j.created_at""", (self.since, now)):
                out.append(message("posting.judged", {"posting_id": _iso(r["posting_id"]), "verdict": r["verdict"],
                                                      "by": r["decided_by"], "stage": r["stage"],
                                                      "company": r["company"], "title": r["title"]}))
            for r in repo._all(conn, """select * from approvals where (requested_at > %s and requested_at <= %s)
                                        or (decided_at > %s and decided_at <= %s) order by coalesce(decided_at, requested_at)""",
                               (self.since, now, self.since, now)):
                data = {"approval_id": str(r["id"]), "kind": r["kind"], "summary": r["summary"], "status": r["status"],
                        "posting_id": _iso(r["posting_id"])}
                if r["requested_at"] > self.since:
                    out.append(message("approval.requested", data))
                if r["decided_at"] and r["decided_at"] > self.since:
                    out.append(message("approval.resolved", data))
            for r in repo._all(conn, """select a.id, a.posting_id, a.submit_status, a.submit_reason, a.result_status, p.company, p.title
                                        from applications a join postings p on p.id = a.posting_id
                                        where a.updated_at > %s and a.updated_at <= %s order by a.updated_at""", (self.since, now)):
                out.append(message("application.updated", {
                    "application_id": str(r["id"]), "posting_id": str(r["posting_id"]), "submit_status": r["submit_status"],
                    "reason": r["submit_reason"], "result_status": r["result_status"], "company": r["company"], "title": r["title"]}))
            blocked = {r["id"]: r["blocked_reason"] for r in repo._all(
                conn, "select id, blocked_reason from sources where status = 'blocked'")}
            for sid, reason in blocked.items():
                if sid not in self.blocked:
                    out.append(message("source.blocked", {"source_id": sid, "reason": reason}))
            self.blocked = set(blocked)
            st = repo.get_app_settings(conn)
            if (st["run_state"], st["paused_until"]) != self.run_state:
                self.run_state = (st["run_state"], st["paused_until"])
                out.append(message("run_state.changed", {"run_state": st["run_state"], "paused_until": _iso(st["paused_until"])}))
            self.since = now
        return out
