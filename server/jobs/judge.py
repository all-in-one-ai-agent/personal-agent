"""공고 판정 작업 (4번 문서 2장 · 6장, F-09 · F-10 · F-12).

공고 한 건 = 스레드 posting:{id}. 규칙 판정 → 남은 조건이 있으면 메인 에이전트 → judge 서브에이전트.
에이전트는 get_posting · get_criteria로 읽고 record_judgment로 저장한다. 전체 판정은 코드가 계산한다.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from server.config import Settings
from server.db import repo
from server.db.conn import connection
from server.jobs.collect import judge_posting_by_rules
from server.tools import judge_tools
from server.tracking.usage import AGENT_TASKS, UsageCallback

log = logging.getLogger(__name__)

_agents: dict[int, Any] = {}


_savers: dict[str, Any] = {}


def thread_id(kind: str, target: str) -> str:
    """체크포인터 대화 ID. 실행마다 새로 만든다 (#10): SQLite에 대화가 남아서 같은 ID를 다시 쓰면
    에이전트가 지난 대화를 보고 "이미 처리했다"며 도구를 안 부른다 (시연 재실행 때 메일 m04 · m05에서 확인).
    판정 · 지원도 같은 공고 ID를 쓰므로 종류(kind)로 나눈다."""
    from server.tracking.context import current_run_id

    return f"{kind}:{target}:{current_run_id.get() or 'norun'}:{time.time_ns()}"


def get_checkpointer(settings: Settings):
    """로컬 SQLite 체크포인터 (4번 문서 3장, #10). 스레드 ID 규칙 posting:{id} · mail:{message_id} · prep:{id}."""
    import sqlite3

    from langgraph.checkpoint.sqlite import SqliteSaver

    path = settings.path(settings.checkpoint_file)
    key = str(path)
    if key not in _savers:
        path.parent.mkdir(parents=True, exist_ok=True)
        saver = SqliteSaver(sqlite3.connect(key, check_same_thread=False))
        saver.setup()
        _savers[key] = saver
    return _savers[key]


def get_agent(settings: Settings):
    from server.agents.factory import build_agent

    key = id(settings)
    if key not in _agents:
        _agents[key] = build_agent(settings, checkpointer=get_checkpointer(settings))
    return _agents[key]


def task_message(posting_id: str, remaining: list[str]) -> str:
    """메인 에이전트에 넘기는 작업. 대상 ID와 남은 조건만 (5번 문서: 추측 · 의견을 붙이지 않는다)."""
    return f"작업: judge\n대상 공고 ID: {posting_id}\n남은 조건: {', '.join(remaining)}"


def _final_json(state: dict) -> dict | None:
    msgs = state.get("messages") or []
    if not msgs:
        return None
    content = msgs[-1].content
    text = content if isinstance(content, str) else " ".join(c.get("text", "") for c in content if isinstance(c, dict))
    m = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        return None


def judge_posting(posting_id: str, settings: Settings, *, force_llm: bool = False) -> dict:
    """규칙으로 끝나면 LLM을 부르지 않는다. force_llm은 채점용: 규칙에서 제외돼도 남은 조건을 에이전트에 맡긴다."""
    rule = judge_posting_by_rules(posting_id)
    if not rule["ok"]:
        return {"posting_id": posting_id, "status": "failed", "by": "rule", "error": rule["error"]}
    data = rule["data"]
    remaining = data["remaining"] or (["keyword"] if force_llm else [])
    if data["verdict"] and not force_llm or not remaining:
        return {"posting_id": posting_id, "status": "done", "by": "rule", "verdict": data["verdict"]}

    token = judge_tools.current_model.set(settings.models.light)
    try:
        state = get_agent(settings).invoke(
            {"messages": [{"role": "user", "content": task_message(posting_id, remaining)}]},
            config={
                "configurable": {"thread_id": thread_id("judge", posting_id)},
                "callbacks": [UsageCallback("other", AGENT_TASKS)],
                "metadata": {"task": "judge", "posting_id": posting_id},
                "recursion_limit": 50,
            },
        )
    finally:
        judge_tools.current_model.reset(token)

    with connection() as conn:
        j = conn.execute(
            "select verdict, decided_by from judgments where posting_id = %s order by created_at desc limit 1", (posting_id,)
        ).fetchone()
    final = _final_json(state)
    if not j or j[1] != "llm":
        log.warning("judge가 판정을 저장하지 않음: %s", posting_id)
        return {"posting_id": posting_id, "status": "failed", "by": "llm", "final": final}
    return {"posting_id": posting_id, "status": "done", "by": "llm", "verdict": j[0], "final": final}


def pending_postings(limit: int = 100) -> list[str]:
    with connection() as conn:
        return [str(r["id"]) for r in repo.list_postings(conn, "collected", limit)]
