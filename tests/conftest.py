"""공용 픽스처: 임시 DB 스키마, 테스트 사이트 서버."""
from __future__ import annotations

import os
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import uvicorn

from server.config import load_settings

load_settings()
DB_URL = os.environ.get("DATABASE_URL", "").strip()
needs_db = pytest.mark.skipif(not DB_URL, reason="DATABASE_URL 없음")


@pytest.fixture(scope="module")
def schema():
    """공유 Supabase DB를 더럽히지 않게 임시 스키마(test_xxxx)에 마이그레이션을 적용하고 끝나면 지운다."""
    if not DB_URL:
        pytest.skip("DATABASE_URL 없음")
    from server.db.testing import temp_schema

    with temp_schema(url=DB_URL) as name:
        yield name


# Chromium이 막는 포트 (ERR_UNSAFE_PORT). 빈 포트가 이 중 하나로 잡히면 다시 고른다
UNSAFE_PORTS = {1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669,
                6679, 6697, 10080}


def free_port() -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in UNSAFE_PORTS:
            return port


@contextmanager
def run_site(state_dir, **cfg):
    """테스트 채용 사이트를 스레드로 띄운다. base URL을 돌려준다."""
    from test_site.app import SiteConfig, create_app

    port = free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(SiteConfig(state_dir=state_dir, **cfg)),
                                          host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            httpx.get(base, timeout=0.5)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    try:
        yield base
    finally:
        server.should_exit = True
        t.join(timeout=5)
