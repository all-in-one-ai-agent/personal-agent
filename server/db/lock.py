"""advisory lock (4번 문서 6장).

앱 서버와 CLI를 동시에 켜도 공고 처리가 두 번 돌지 않게, 작업 시작 때 잠금을 잡는다.
못 잡으면 기다리지 않고 False를 돌려준다. 호출한 작업은 그냥 끝낸다. 최종 방어는 고유 제약(N-13).
잠금 키는 이름 문자열의 해시(hashtextextended). 세션 잠금이라 연결을 잡고 있는 동안 유지된다.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from server.db.conn import get_pool

POSTING_PROCESS = "job:posting_process"


@contextmanager
def job_lock(name: str = POSTING_PROCESS) -> Iterator[bool]:
    with get_pool().connection() as conn:
        conn.autocommit = True
        try:
            got = conn.execute("select pg_try_advisory_lock(hashtextextended(%s, 0))", (name,)).fetchone()[0]
            try:
                yield bool(got)
            finally:
                if got:
                    conn.execute("select pg_advisory_unlock(hashtextextended(%s, 0))", (name,))
        finally:
            conn.autocommit = False
