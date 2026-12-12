"""CalendarSink: 면접 일정 등록 (3번 문서 4장, #8).

- LocalCalendarSink: 재현용. DB calendar_events 표에만 기록한다 (004)
- GoogleCalendarSink: #11
충돌 = 시간 구간이 겹침 [시작, 끝). 시각은 timestamptz로 저장하고 화면에는 Asia/Seoul로 보인다.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from server.db import repo
from server.db.conn import connection


class CalendarSink(ABC):
    @abstractmethod
    def find_conflicts(self, start: datetime, end: datetime, *, exclude_application: str | None = None) -> list[dict]:
        """그 시간과 겹치는 일정. 같은 지원의 면접 일정(옮길 대상)은 뺄 수 있다."""

    @abstractmethod
    def upsert_interview_event(self, application_id: str | None, interview_id: str, title: str,
                               start: datetime, end: datetime) -> dict:
        """면접 일정을 만들거나, 같은 지원의 일정이 있으면 옮긴다. {event_id, action: created|moved|unchanged}."""


class LocalCalendarSink(CalendarSink):
    def find_conflicts(self, start, end, *, exclude_application=None):
        with connection() as conn:
            return repo._all(
                conn,
                """select id, title, starts_at, ends_at, kind from calendar_events
                   where starts_at < %s and ends_at > %s
                     and (%s::uuid is null or application_id is distinct from %s::uuid)
                   order by starts_at""",
                (end, start, exclude_application, exclude_application),
            )

    def upsert_interview_event(self, application_id, interview_id, title, start, end):
        with connection() as conn:
            cur = repo._one(conn, "select * from calendar_events where kind = 'interview' and application_id = %s",
                            (application_id,)) if application_id else None
            if cur and cur["starts_at"] == start and cur["ends_at"] == end:
                return {"event_id": str(cur["id"]), "action": "unchanged"}
            if cur:
                conn.execute("""update calendar_events set starts_at = %s, ends_at = %s, interview_id = %s, title = %s,
                                updated_at = now() where id = %s""", (start, end, interview_id, title, cur["id"]))
                return {"event_id": str(cur["id"]), "action": "moved"}
            row = repo._one(conn, """insert into calendar_events (title, starts_at, ends_at, kind, application_id, interview_id)
                                     values (%s, %s, %s, 'interview', %s, %s) returning id""",
                            (title, start, end, application_id, interview_id))
            return {"event_id": str(row["id"]), "action": "created"}

    @staticmethod
    def add_personal(title: str, start: datetime, end: datetime) -> str:
        """기존 개인 일정 (시드 · 테스트용)."""
        with connection() as conn:
            row = repo._one(conn, "insert into calendar_events (title, starts_at, ends_at) values (%s, %s, %s) returning id",
                            (title, start, end))
            return str(row["id"])
