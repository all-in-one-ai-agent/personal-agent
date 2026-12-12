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


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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
