"""LLM 토큰 기록 콜백 (4번 문서 7장, N-06).

    agent.invoke(inputs, config={"callbacks": [UsageCallback("judge")]})

LLM 호출이 끝날 때마다 모델 · 입력 · 출력 토큰을 llm_usage에 넣는다.
langsmith_run_id에는 LangChain run ID를 넣는다 (LangSmith 추적이 켜져 있으면 같은 ID로 잡힌다).
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from server.db import repo
from server.db.conn import connection
from server.tracking.context import current_event_id, current_run_id

log = logging.getLogger(__name__)


def _usage_of(response: LLMResult) -> list[tuple[str, int, int]]:
    out = []
    llm_model = (response.llm_output or {}).get("model_name") or (response.llm_output or {}).get("model")
    for gens in response.generations:
        for g in gens:
            msg = getattr(g, "message", None)
            meta = getattr(msg, "usage_metadata", None)
            if not meta:
                continue
            model = (getattr(msg, "response_metadata", None) or {}).get("model_name") or llm_model or "unknown"
            out.append((model, int(meta.get("input_tokens", 0)), int(meta.get("output_tokens", 0))))
    return out


# 에이전트 이름(lc_agent_name) → llm_usage.task. 메인과 서브에이전트 토큰을 나눠 센다
AGENT_TASKS = {"job_assistant": "main", "judge": "judge", "apply": "write_answer",
               "external_apply": "external_apply", "mail": "mail_classify",
               "interview_prep": "interview_prep", "doc_analysis": "other"}


class UsageCallback(BaseCallbackHandler):
    """task를 주면 그 값으로, agent_tasks에 있는 에이전트가 부른 호출은 그 에이전트 값으로 기록한다."""

    def __init__(self, task: str, agent_tasks: dict[str, str] | None = None):
        self.task = task
        self.agent_tasks = agent_tasks or {}
        self._task_by_run: dict[UUID, str] = {}

    def on_chat_model_start(self, serialized: Any, messages: Any, *, run_id: UUID, metadata: dict | None = None,
                            **kwargs: Any) -> None:
        name = (metadata or {}).get("lc_agent_name")
        if name in self.agent_tasks:
            self._task_by_run[run_id] = self.agent_tasks[name]

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        task = self._task_by_run.pop(run_id, self.task)
        current = current_run_id.get()
        if current is None:
            return
        try:
            with connection() as conn:
                for model, inp, outp in _usage_of(response):
                    repo.add_llm_usage(conn, current, task, model, inp, outp,
                                       run_event_id=current_event_id.get(), langsmith_run_id=str(run_id))
        except Exception:
            log.warning("llm_usage 기록 실패", exc_info=True)
