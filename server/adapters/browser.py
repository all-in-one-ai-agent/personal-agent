"""브라우저 전용 스레드 (#7).

동기 Playwright 객체는 만든 스레드에서만 쓸 수 있다. 그런데 LangGraph는 도구를 스레드 풀에서 돌린다.
그래서 지원서 조작은 전부 이 스레드 하나에 넘겨 실행한다: browser.call(source.select_resume, title)
"""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

T = TypeVar("T")


class BrowserThread:
    def __init__(self, timeout_sec: float = 120):
        self._ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="browser")
        self.timeout_sec = timeout_sec

    def call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        return self._ex.submit(fn, *args, **kwargs).result(timeout=self.timeout_sec)

    def close(self, source: Any = None) -> None:
        """source가 있으면 그 브라우저를 같은 스레드에서 닫고 끝낸다."""
        if source is not None:
            try:
                self.call(source.close)
            except Exception:  # noqa: BLE001 (닫기 실패는 무시)
                pass
        self._ex.shutdown(wait=True)
