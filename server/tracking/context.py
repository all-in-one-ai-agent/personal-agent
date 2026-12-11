"""지금 실행 중인 run · 도구 기록 ID (contextvars). 스레드 · 비동기 작업에도 따라간다."""
from __future__ import annotations

from contextvars import ContextVar

current_run_id: ContextVar[str | None] = ContextVar("current_run_id", default=None)
current_event_id: ContextVar[int | None] = ContextVar("current_event_id", default=None)
