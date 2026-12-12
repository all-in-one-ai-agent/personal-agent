"""CLI: 서버와 같은 코어로 작업을 한 번씩 돌린다 (#10).

    python -m server.cli serve   --config config.demo.yaml      # 앱 서버 + 스케줄러
    python -m server.cli collect --config config.demo.yaml      # 수집 → 상세 · 판정 · 지원
    python -m server.cli process | mail | prep
    python -m server.cli approvals                              # 승인 대기 목록
    python -m server.cli approve <승인 ID> approve|reject|continue|pause|accept [--note ..] [--days N]
    python -m server.cli demo    --config config.demo.yaml      # 시연: 테스트 사이트를 띄우고 수집 → 판정 → 지원 → 메일 → 면접 준비

실제 사이트로 제출하지 않는다. demo는 로컬 테스트 사이트(127.0.0.1)에만 지원한다.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from server.config import load_settings


def _print(obj) -> None:
    from server.app import _jsonable

    print(json.dumps(_jsonable(obj), ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m server.cli")
    ap.add_argument("command", choices=["serve", "collect", "process", "mail", "prep", "approvals", "approve", "demo"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--config", default=None, help="설정 파일 (기본 config.yaml)")
    ap.add_argument("--note")
    ap.add_argument("--days", type=int)
    ap.add_argument("--apply-limit", type=int, help="process · demo: 이번에 지원할 최대 건수")
    ap.add_argument("--no-scheduler", action="store_true", help="serve: 스케줄러 없이 앱 명령만")
    ap.add_argument("--postings", help="demo: 테스트 공고 ID 쉼표 목록 (기본: 시연용 몇 건)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = load_settings(a.config)

    if a.command == "serve":
        import uvicorn

        from server.app import create_app

        uvicorn.run(create_app(settings, scheduler=not a.no_scheduler), host=settings.server_host, port=settings.server_port)
        return 0
    if a.command == "demo":
        from server.demo import run_demo

        _print(run_demo(settings, postings=a.postings.split(",") if a.postings else None, apply_limit=a.apply_limit))
        return 0
    if a.command == "approvals":
        from server.db import repo
        from server.db.conn import connection

        with connection() as conn:
            _print([{k: r[k] for k in ("id", "kind", "summary", "posting_id", "requested_at")} for r in repo.list_pending_approvals(conn)])
        return 0
    if a.command == "approve":
        from server import approvals

        if len(a.args) != 2:
            ap.error("approve <승인 ID> <결정>")
        _print(approvals.decide(a.args[0], a.args[1], a.note, a.days))
        return 0

    from server.core import Core
    from server.jobs.process import recover

    recover()
    core = Core(settings).open()
    try:
        if a.command == "collect":
            _print(core.collect("cli"))
        elif a.command == "process":
            _print(core.process("cli", apply_limit=a.apply_limit))
        elif a.command == "mail":
            _print(core.mail("cli"))
        elif a.command == "prep":
            _print(core.prep("cli"))
    finally:
        core.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
