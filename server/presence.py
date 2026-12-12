"""사용자가 앱 앞에 있는지 (4번 문서 3장, #10). 앱이 WebSocket으로 presence.active를 보낼 때마다 시각을 남긴다.
같은 프로세스(앱 서버) 안에서만 의미가 있다. CLI는 항상 '없음'이라 승인을 기다리지 않는다."""
from __future__ import annotations

import time

WINDOW_SEC = 300   # 최근 5분 안에 입력이 있었으면 앱 앞에 있다고 본다
_last = 0.0


def touch() -> None:
    global _last
    _last = time.monotonic()


def active(window: float = WINDOW_SEC) -> bool:
    return _last > 0 and time.monotonic() - _last < window
