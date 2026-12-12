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


def use_schema(name: str, *, reset: bool = False, url: str | None = None) -> str:
    """이름 있는 스키마(예: demo)를 쓴다. 시연 결과를 남겨 두고 실행 기록을 뽑으려고 지우지 않는다 (#10).
    reset=True면 지우고 새로 만든다. 공유 DB의 기본 스키마(public)는 건드리지 않는다."""
    if name in ("public", ""):
        raise ValueError("기본 스키마는 쓰지 않는다")
    url = url or database_url()
    with psycopg.connect(url, connect_timeout=15, autocommit=True) as conn:
        if reset:
            conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(name)))
        conn.execute(sql.SQL("create schema if not exists {}").format(sql.Identifier(name)))
    with psycopg.connect(url, connect_timeout=15) as conn:
        conn.execute(sql.SQL("set search_path to {}, public").format(sql.Identifier(name)))
        conn.commit()
        apply_migrations(conn)
    init_pool(url, min_size=1, max_size=4, search_path=name)
    return name
