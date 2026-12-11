"""실행 1회 기록 (4번 문서 7장, N-04).

    with start_run("manual") as run_id:
        ... 에이전트 호출 ...

시작할 때 runs 행을 만들고, 끝나면 status(done · failed)와 종료 시각을 쓴다.
LangSmith 추적이 켜져 있으면 trace를 열고 trace ID를 runs.langsmith_trace_id에 저장한다. 꺼져 있으면 건너뛴다.
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

from server.db import repo
from server.db.conn import connection
from server.tracking.context import current_run_id


def langsmith_enabled() -> bool:
    return os.environ.get("LANGSMITH_TRACING", "").lower() == "true" and bool(os.environ.get("LANGSMITH_API_KEY", "").strip())


@contextmanager
def start_run(trigger: str, name: str = "job") -> Iterator[str]:
    with connection() as conn:
        run_id = str(repo.create_run(conn, trigger)["id"])
    token = current_run_id.set(run_id)
    status = "done"
    try:
        with ExitStack() as stack:
            if langsmith_enabled():
                import langsmith

                rt = stack.enter_context(langsmith.trace(name, run_type="chain", metadata={"run_id": run_id, "trigger": trigger}))
                with connection() as conn:
                    repo.set_run_trace(conn, run_id, str(rt.trace_id))
            yield run_id
    except KeyboardInterrupt:
        status = "stopped"
        raise
    except BaseException:
        status = "failed"
        raise
    finally:
        current_run_id.reset(token)
        with connection() as conn:
            repo.finish_run(conn, run_id, status)
