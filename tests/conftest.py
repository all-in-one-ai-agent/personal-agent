"""공용 픽스처: 임시 DB 스키마, 테스트 사이트 서버."""
from __future__ import annotations

import os
import socket
import threading
import time
import uuid
from contextlib import contextmanager

import httpx
import psycopg
import pytest
import uvicorn
from psycopg import sql

from server.config import load_settings

load_settings()
DB_URL = os.environ.get("DATABASE_URL", "").strip()
needs_db = pytest.mark.skipif(not DB_URL, reason="DATABASE_URL 없음")


@pytest.fixture(scope="module")
def schema():
    """공유 Supabase DB를 더럽히지 않게 임시 스키마(test_xxxx)에 마이그레이션을 적용하고 끝나면 지운다."""
    if not DB_URL:
        pytest.skip("DATABASE_URL 없음")
    from server.db.conn import close_pool, init_pool
    from server.db.migrate import apply_migrations, migration_files

    name = f"test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(DB_URL, connect_timeout=15) as conn:
        conn.execute(sql.SQL("create schema {}").format(sql.Identifier(name)))
        conn.execute(sql.SQL("set search_path to {}, public").format(sql.Identifier(name)))
        conn.commit()
        assert apply_migrations(conn) == [f.name for f in migration_files()]
    init_pool(DB_URL, min_size=1, max_size=3, search_path=name)
    try:
        yield name
    finally:
        close_pool()
        with psycopg.connect(DB_URL, connect_timeout=15, autocommit=True) as conn:
            conn.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(name)))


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
