"""Postgres 연결 풀 (7번 문서 1-3).

Supabase 세션 풀러(IPv4)로 `DATABASE_URL`에 직접 붙는다. 12/11 확인:
- 직접 연결은 IPv6 전용이라 집 네트워크에서 쓰지 않는다
- 트랜잭션 풀러는 연결이 요청마다 바뀌어 advisory lock이 풀린다. 세션 풀러는 연결이 유지된다
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

_pool: ConnectionPool | None = None


def database_url() -> str:
    from server.config import load_settings  # .env 읽기

    load_settings()
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL이 비어 있다. .env에 Supabase 세션 풀러 연결 문자열을 넣는다")
    return url


def init_pool(url: str | None = None, *, min_size: int = 1, max_size: int = 5, search_path: str | None = None) -> ConnectionPool:
    """풀을 만든다. search_path는 테스트가 임시 스키마를 쓸 때만 준다."""
    global _pool
    close_pool()

    def configure(conn: psycopg.Connection) -> None:
        if search_path:
            conn.execute(sql.SQL("set search_path to {}, public").format(sql.Identifier(search_path)))
            conn.commit()

    _pool = ConnectionPool(
        url or database_url(),
        min_size=min_size,
        max_size=max_size,
        configure=configure,
        kwargs={"connect_timeout": 15},
        open=True,
    )
    _pool.wait(timeout=30)
    return _pool


def get_pool() -> ConnectionPool:
    if _pool is None:
        from server.config import load_settings

        s = load_settings()
        return init_pool(min_size=s.db.pool_min, max_size=s.db.pool_max)
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    """풀에서 연결 하나. 블록이 정상 종료하면 commit, 예외면 rollback."""
    with get_pool().connection() as conn:
        yield conn
