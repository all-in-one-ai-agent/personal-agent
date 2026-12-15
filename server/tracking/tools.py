"""도구 래퍼 (3번 문서 2-4장, N-04 · N-05).

모든 도구 호출 전후로 run_events에 단계 · 도구 · 입력 요약 · 결과 · 통제 반응을 남긴다.

    @tool
    @tracked("judge")
    def get_posting(posting_id: str) -> dict: ...

- 실행(start_run) 밖에서 부르면 기록 없이 그냥 실행한다
- 입력 요약에는 인자 이름과 짧게 자른 값만. 등록된 개인 값은 가린다 (N-07)
- 기록이 실패해도 도구는 그대로 돌린다 (경고 로그만)
"""
from __future__ import annotations

import functools
import inspect
import logging
import re
from collections.abc import Callable, Iterable
from typing import Any

from server.db import repo
from server.db.conn import connection
from server.tracking.context import current_event_id, current_run_id

log = logging.getLogger(__name__)

MAX_VALUE_CHARS = 80
MAX_SUMMARY_CHARS = 500
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)

# 통제 함수 규칙에서 나온 오류 코드 → 통제 반응 (3번 문서 3장: 1번 멈춤, 3번 침묵)
ERROR_CONTROL = {"DUPLICATE": "silent", "BLOCKED": "stop", "LOGIN_REQUIRED": "stop"}

_private_values: set[str] = set()


def register_private_values(values: Iterable[Any]) -> None:
    """입력 요약에서 가릴 개인 값 (settings.profile_values()의 값들). 3자 이하는 오탐이 많아 뺀다."""
    for v in values:
        if isinstance(v, dict):
            register_private_values(v.values())
        elif isinstance(v, list):
            register_private_values(v)
        elif v is not None and len(str(v)) > 3:
            _private_values.add(str(v))


def clear_private_values() -> None:
    _private_values.clear()


def _redact(text: str) -> str:
    for v in sorted(_private_values, key=len, reverse=True):
        text = text.replace(v, "[개인값]")
    return text


def _short(v: Any) -> str:
    if isinstance(v, dict):
        return "{" + ",".join(map(str, v.keys())) + "}"
    if isinstance(v, (list, tuple)):
        return f"[{len(v)}개]"
    s = _redact(str(v)).replace("\n", " ")
    return s if len(s) <= MAX_VALUE_CHARS else s[:MAX_VALUE_CHARS] + "…"


def summarize_input(args: dict[str, Any]) -> str:
    s = ", ".join(f"{k}={_short(v)}" for k, v in args.items())
    return s[:MAX_SUMMARY_CHARS]


def summarize_result(result: Any) -> tuple[str, str | None]:
    """(결과 요약, 통제 반응). 도구 공통 반환 {ok, data, error} 기준 (3번 문서 8장)."""
    if isinstance(result, dict) and "ok" in result:
        data, error = result.get("data"), result.get("error")
        control = data.get("control") if isinstance(data, dict) else None
        if result["ok"]:
            keys = ",".join(data.keys()) if isinstance(data, dict) else _short(data)
            return f"ok {keys}"[:MAX_SUMMARY_CHARS], control
        code = (error or {}).get("code", "ERROR")
        msg = _redact(str((error or {}).get("message", "")))
        return f"error {code}: {msg}"[:MAX_SUMMARY_CHARS], control or ERROR_CONTROL.get(code)
    return _short(result), None


def tracked(step: str, tool_name: str | None = None) -> Callable:
    def deco(fn: Callable) -> Callable:
        name = tool_name or fn.__name__
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            run_id = current_run_id.get()
            if run_id is None:
                return fn(*args, **kwargs)
            bound = sig.bind_partial(*args, **kwargs)
            posting_id = bound.arguments.get("posting_id")
            event_id = _start_event(run_id, step, name, summarize_input(bound.arguments),
                                    posting_id if isinstance(posting_id, str) and _UUID.match(posting_id) else None)
            token = current_event_id.set(event_id)
            try:
                result = fn(*args, **kwargs)
            except Exception as e:
                _finish_event(event_id, f"exception {type(e).__name__}: {_short((str(e).splitlines() or [''])[0])}", None)
                raise
            finally:
                current_event_id.reset(token)
            _finish_event(event_id, *summarize_result(result))
            return result

        return wrapper

    return deco


def _start_event(run_id: str, step: str, tool: str, input_summary: str, posting_id: str | None) -> int | None:
    try:
        with connection() as conn:
            return repo.add_run_event(conn, run_id, step, tool=tool, input_summary=input_summary, posting_id=posting_id)
    except Exception:
        log.warning("run_events 기록 실패 (%s)", tool, exc_info=True)
        return None


def _finish_event(event_id: int | None, result: str, control: str | None) -> None:
    if event_id is None:
        return
    try:
        with connection() as conn:
            repo.finish_run_event(conn, event_id, result=result, control=control)
    except Exception:
        log.warning("run_events 결과 기록 실패 (%s)", event_id, exc_info=True)
