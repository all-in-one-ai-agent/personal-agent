"""공고 처리 루프 (4번 문서 2장 · 6장 · 8장, #10 · N-12 · N-14).

한 회차:
1. advisory lock을 잡는다. 못 잡으면 다른 곳(앱 서버 · CLI)에서 돌고 있으니 그냥 끝낸다
2. run_state가 stopped면 끝. active · paused면 판정 대기 공고를 모두 판정한다 (규칙 → 남은 조건만 에이전트)
3. active일 때만 지원 대기열(승인받은 공고 먼저 → 마감 임박순)에서 한 건씩 지원하고, 사이에 apply_interval_sec 쉰다
   매 건마다 run_state를 다시 본다 (최종 합격으로 멈췄을 수 있다)
- 한 건이 실패해도 다음 공고로 간다. LLM 오류는 limits.llm_retries만큼 다시 한다. 제출 단계는 다시 하지 않는다
- 출처 차단 · 로그인 만료(stopped)면 그 회차 지원을 멈춘다
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from server import presence
from server.config import Settings
from server.db import repo
from server.db.conn import connection
from server.db.lock import job_lock
from server.jobs.apply import apply_posting, apply_queue
from server.jobs.collect import fetch_posting_detail
from server.jobs.judge import judge_posting, pending_postings
from server.tools.apply_tools import ApplyRuntime

log = logging.getLogger(__name__)


def retry(fn: Callable[[], dict], tries: int, label: str) -> dict:
    """LLM 오류 · 시간 초과만 다시 한다 (N-12). 마지막까지 실패하면 failed 결과를 돌려준다."""
    last: Exception | None = None
    for i in range(tries + 1):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("%s 실패 (%d/%d): %s", label, i + 1, tries + 1, e)
    return {"status": "failed", "error": f"{type(last).__name__}: {last}"[:300]}


def recover() -> dict:
    """서버 시작 때 한 번: applying에 멈춘 공고를 되돌린다 (4번 문서 8장)."""
    with connection() as conn:
        return repo.recover_stuck_postings(conn)


def fetch_details(rt: ApplyRuntime, limit: int = 200) -> int:
    """판정 전에 상세 원문이 없는 공고를 읽는다 (브라우저 스레드에서)."""
    with connection() as conn:
        ids = [str(r["id"]) for r in repo._all(
            conn, "select id from postings where stage = 'collected' and detail_text is null order by collected_at limit %s",
            (limit,))]
    n = 0
    for pid in ids:
        r = rt.browser.call(fetch_posting_detail, rt.source, pid)
        n += bool(r.get("ok"))
        if not r.get("ok") and r["error"]["code"] == "BLOCKED":
            break
    return n


def judge_all(settings: Settings, limit: int = 200) -> list[dict]:
    out = []
    for pid in pending_postings(limit):
        r = retry(lambda pid=pid: judge_posting(pid, settings), settings.limits.llm_retries, f"judge {pid}")
        out.append({"posting_id": pid, **r})
    return out


def wait_for_approval(posting_id: str, rt: ApplyRuntime, minutes: float, sleep: Callable[[float], Any],
                      every: float = 5) -> dict | None:
    """사용자가 앱 앞에 있으면 승인을 최대 N분 기다린다. 그동안 다른 공고는 처리하지 않는다 (한 건씩 원칙).
    승인되면 바로 다시 지원하고(검증된 답은 로컬 파일에서), 거절 · 시간 초과면 None."""
    for _ in range(int(minutes * 60 / every)):
        sleep(every)
        with connection() as conn:
            a = repo._one(conn, """select status from approvals where posting_id = %s
                                   order by requested_at desc limit 1""", (posting_id,))
        if not a or a["status"] == "rejected":
            return None
        if a["status"] == "approved":
            return apply_posting(posting_id, rt)
        if not presence.active():
            return None
    return None


def process_postings(settings: Settings, rt: ApplyRuntime | None, *, sleep: Callable[[float], Any] = time.sleep,
                     apply_limit: int | None = None) -> dict:
    """공고 처리 1회차. rt가 없으면 판정만 한다 (브라우저 없는 환경)."""
    with job_lock() as got:
        if not got:
            return {"skipped": "다른 곳에서 공고 처리 중"}
        with connection() as conn:
            st = repo.get_app_settings(conn)
        if st["run_state"] == "stopped":
            return {"skipped": "run_state stopped"}
        out: dict[str, Any] = {"details": fetch_details(rt) if rt else 0}
        out["judged"], out["applied"] = judge_all(settings), []
        if rt is None:
            return out
        tried: set[str] = set()
        limit = apply_limit if apply_limit is not None else settings.limits.apply_per_cycle
        while len(out["applied"]) < limit:
            with connection() as conn:
                st = repo.get_app_settings(conn)
                if st["run_state"] != "active":
                    out["apply_stopped"] = f"run_state {st['run_state']}"
                    break
                nxt = [p for p in apply_queue(conn, limit=len(tried) + 1) if str(p["id"]) not in tried]
            if not nxt:
                break
            pid = str(nxt[0]["id"])
            tried.add(pid)  # 같은 회차에 실패한 공고를 다시 집지 않는다
            if out["applied"]:
                sleep(st["apply_interval_sec"])
            try:
                r = apply_posting(pid, rt)
            except Exception as e:  # noqa: BLE001 (예상 못 한 오류도 이 공고만 실패)
                log.exception("apply %s", pid)
                with connection() as conn:
                    repo.close_application(conn, pid, "failed", f"{type(e).__name__}: {e}"[:300])
                    repo.set_posting_stage(conn, pid, "done")
                r = {"posting_id": pid, "status": "failed", "reason": str(e)[:300]}
            if r.get("status") == "approval_pending" and presence.active():
                r = wait_for_approval(pid, rt, settings.limits.approval_wait_minutes, sleep) or r
            out["applied"].append(r)
            if r.get("status") == "stopped":
                out["apply_stopped"] = r.get("reason")
                break
        return out
