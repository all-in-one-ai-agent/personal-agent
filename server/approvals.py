"""승인 처리 (3번 문서 2-6장 · 4번 문서 3장, #10). 앱(approval.decide)과 CLI가 같은 함수를 쓴다.

결정은 DB에만 남기고, 실제 제출 · 일정 · 발송은 다시 도는 작업이 통제 함수(control_gate)를 거쳐 한다 (N-03).
"""
from __future__ import annotations

from server.db import repo
from server.db.conn import connection

SUBMIT_KINDS = ("first_site_submit", "submit_ready")


def decide(approval_id: str, decision: str, note: str | None = None, days: int | None = None) -> dict:
    """decision: approve · reject. 최종 합격 선택(offer_decision)은 continue · pause · accept.
    돌려주는 requeue=True면 공고 처리를 다시 돌린다 (승인된 공고가 대기열 맨 앞으로 온다)."""
    from server.jobs.apply import decide_submit_approval
    from server.jobs.mail import decide_offer

    with connection() as conn:
        a = repo._one(conn, "select * from approvals where id = %s", (approval_id,))
    if not a:
        raise ValueError("승인 요청이 없다")
    if a["status"] != "pending":
        return {"approval_id": approval_id, "status": a["status"], "changed": False}
    kind, pid = a["kind"], a["posting_id"] and str(a["posting_id"])

    if kind == "offer_decision":
        if decision not in ("continue", "pause", "accept"):
            raise ValueError("최종 합격 선택은 continue · pause · accept")
        return {"approval_id": approval_id, "kind": kind, **decide_offer(approval_id, decision, days)}
    if decision not in ("approve", "reject"):
        raise ValueError("decision은 approve · reject")
    approve = decision == "approve"

    if kind in SUBMIT_KINDS:  # 승인 → 대기열 맨 앞, 거절 → 수동 지원 (F-17)
        decide_submit_approval(approval_id, approve, note)
        return {"approval_id": approval_id, "kind": kind, "status": "approved" if approve else "rejected", "requeue": approve}

    with connection() as conn:
        repo.decide_approval(conn, approval_id, "approved" if approve else "rejected", note)
        requeue = False
        if kind == "site_login" and pid and approve:
            # 사용자가 에이전트 브라우저에서 직접 로그인하고 '완료'를 누름 → 그 공고를 다시 대기열에 (3번 문서 2-5장)
            conn.execute("""update applications set submit_status = 'failed', submit_reason = '로그인 완료 후 다시 시도',
                            updated_at = now() where posting_id = %s and submit_status = 'manual'""", (pid,))
            repo.set_posting_stage(conn, pid, "passed")
            requeue = True
        elif kind == "ambiguous_posting" and pid:  # 애매 공고: 승인 = 지원, 거절 = 제외 (S2)
            repo.set_posting_stage(conn, pid, "passed" if approve else "excluded")
            requeue = approve
        elif kind == "no_resume_match" and pid and not approve:
            repo.close_application(conn, pid, "manual", "맞는 이력서 없음: 사용자가 거절")
            repo.set_posting_stage(conn, pid, "manual")
    return {"approval_id": approval_id, "kind": kind, "status": "approved" if approve else "rejected", "requeue": requeue}
