"""임시 스키마: 공유 Supabase DB를 더럽히지 않고 테스트 · 채점을 돌린다.

    with temp_schema() as name:   # test_xxxx 스키마에 마이그레이션 적용, 연결 풀이 그 스키마를 본다
        ...
"""
from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import sql

from server.db.conn import close_pool, database_url, init_pool
from server.db.migrate import apply_migrations, migration_files


@contextmanager
def temp_schema(prefix: str = "test", url: str | None = None) -> Iterator[str]:
    url = url or database_url()
    name = f"{prefix}_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(url, connect_timeout=15) as conn:
        conn.execute(sql.SQL("create schema {}").format(sql.Identifier(name)))
        conn.execute(sql.SQL("set search_path to {}, public").format(sql.Identifier(name)))
        conn.commit()
        applied = apply_migrations(conn)
        assert applied == [f.name for f in migration_files()], applied
    init_pool(url, min_size=1, max_size=3, search_path=name)
    try:
        yield name
    finally:
        close_pool()
        with psycopg.connect(url, connect_timeout=15, autocommit=True) as conn:
            conn.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(name)))
