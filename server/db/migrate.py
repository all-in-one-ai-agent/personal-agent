"""마이그레이션 적용: python -m server.db.migrate

supabase/migrations/*.sql을 번호 순서로, 아직 안 한 것만 한 트랜잭션씩 실행한다.
적용 기록은 schema_migrations 테이블. 001을 SQL Editor로 먼저 돌린 DB(테이블은 있는데 기록 없음)는 001을 적용된 것으로 본다.
"""
from __future__ import annotations

import sys
from pathlib import Path

import psycopg

from server.config import ROOT

MIGRATIONS = ROOT / "supabase" / "migrations"


def migration_files() -> list[Path]:
    return sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"))


def apply_migrations(conn: psycopg.Connection, files: list[Path] | None = None) -> list[str]:
    files = files if files is not None else migration_files()
    conn.execute(
        "create table if not exists schema_migrations (name text primary key, applied_at timestamptz not null default now())"
    )
    conn.execute("alter table schema_migrations enable row level security")
    done = {r[0] for r in conn.execute("select name from schema_migrations")}
    has_001 = conn.execute(
        "select exists (select 1 from information_schema.tables where table_schema = current_schema() and table_name = 'criteria')"
    ).fetchone()[0]
    if not done and has_001:
        conn.execute("insert into schema_migrations (name) values ('001_init.sql')")
        done.add("001_init.sql")
    conn.commit()

    applied = []
    for f in files:
        if f.name in done:
            continue
        with conn.transaction():
            conn.execute(f.read_text(encoding="utf-8"))
            conn.execute("insert into schema_migrations (name) values (%s)", (f.name,))
        applied.append(f.name)
    return applied


def main() -> int:
    from server.db.conn import database_url

    with psycopg.connect(database_url(), connect_timeout=15) as conn:
        applied = apply_migrations(conn)
    print("적용:", ", ".join(applied) if applied else "없음 (최신)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
