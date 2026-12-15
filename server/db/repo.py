"""테이블별 함수 (2번 문서 스키마, supabase/migrations).

모든 함수는 첫 인자로 연결을 받는다. 트랜잭션 범위는 부르는 쪽이 정한다 (`with connection() as conn:`).
개인 값(이름 · 연락처 · 주소)과 메일 본문은 여기로 넘기지 않는다 (N-07).
"""
from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

Conn = psycopg.Connection


def ok(data: Any = None) -> dict:
    return {"ok": True, "data": data, "error": None}


def err(code: str, message: str) -> dict:
    return {"ok": False, "data": None, "error": {"code": code, "message": message}}


def _one(conn: Conn, query: str, params: tuple | dict = ()) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(query, params).fetchone()


def _all(conn: Conn, query: str, params: tuple | dict = ()) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(query, params).fetchall()


def _jsonb(v: Any) -> Jsonb | None:
    return None if v is None else Jsonb(v)


# ------------------------------------------------------------------ 설정 · 조건
APP_SETTING_FIELDS = {
    "auto_submit", "review_batch_time", "collect_interval_min", "page_delay_sec",
    "apply_interval_sec", "max_retries", "run_state", "paused_until",
}


def get_app_settings(conn: Conn) -> dict:
    """1행짜리 설정. 없으면 기본값으로 만든다."""
    conn.execute("insert into app_settings (id) values (1) on conflict (id) do nothing")
    return _one(conn, "select * from app_settings where id = 1")


def update_app_settings(conn: Conn, **fields: Any) -> dict:
    bad = set(fields) - APP_SETTING_FIELDS
    if bad:
        raise ValueError(f"app_settings에 없는 칸: {sorted(bad)}")
    get_app_settings(conn)
    sets = ", ".join(f"{k} = %({k})s" for k in fields)
    return _one(conn, f"update app_settings set {sets}, updated_at = now() where id = 1 returning *", fields)


def get_active_criteria(conn: Conn) -> dict | None:
    return _one(conn, "select * from criteria where is_active")


def save_criteria(conn: Conn, **fields: Any) -> dict:
    """새 버전을 만들고 활성으로 바꾼다 (F-01: 수정하면 새 버전 행)."""
    conn.execute("update criteria set is_active = false where is_active")
    cols = ["version", "is_active", *fields]
    vals = ["(select coalesce(max(version), 0) + 1 from criteria)", "true", *(f"%({k})s" for k in fields)]
    return _one(conn, f"insert into criteria ({', '.join(cols)}) values ({', '.join(vals)}) returning *", fields)


# ------------------------------------------------------------------ 출처 · 공고
def upsert_source(conn: Conn, source_id: str, kind: str, base_url: str) -> dict:
    return _one(
        conn,
        """insert into sources (id, kind, base_url) values (%s, %s, %s)
           on conflict (id) do update set kind = excluded.kind, base_url = excluded.base_url returning *""",
        (source_id, kind, base_url),
    )


def set_source_status(conn: Conn, source_id: str, status: str, reason: str | None = None) -> None:
    conn.execute("update sources set status = %s, blocked_reason = %s where id = %s", (status, reason, source_id))


def mark_source_collected(conn: Conn, source_id: str) -> None:
    conn.execute("update sources set last_collected_at = now() where id = %s", (source_id,))


POSTING_FIELDS = {
    "location", "experience_text", "experience_min_years", "experience_max_years", "education_text",
    "employment_type", "salary_text", "salary_min_manwon", "company_size", "deadline", "apply_method",
    "detail_text", "raw",
}


def upsert_posting(conn: Conn, source_id: str, external_id: str, title: str, company: str, url: str, **fields: Any) -> dict:
    """공고 저장 (F-07 중복 제거). 돌려주는 dict의 created가 True면 새 공고."""
    bad = set(fields) - POSTING_FIELDS
    if bad:
        raise ValueError(f"postings에 없는 칸: {sorted(bad)}")
    if "raw" in fields:
        fields["raw"] = _jsonb(fields["raw"])
    params = {"source_id": source_id, "external_id": external_id, "title": title, "company": company, "url": url, **fields}
    cols = list(params)
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in ("source_id", "external_id"))
    return _one(
        conn,
        f"""insert into postings ({', '.join(cols)}) values ({', '.join(f'%({c})s' for c in cols)})
            on conflict (source_id, external_id) do update set {updates}
            returning *, (xmax = 0) as created""",
        params,
    )


def get_posting(conn: Conn, posting_id: str) -> dict | None:
    return _one(conn, "select * from postings where id = %s", (posting_id,))


def set_posting_stage(conn: Conn, posting_id: str, stage: str) -> None:
    conn.execute("update postings set stage = %s where id = %s", (stage, posting_id))


def list_postings(conn: Conn, stage: str, limit: int = 100) -> list[dict]:
    return _all(conn, "select * from postings where stage = %s order by collected_at limit %s", (stage, limit))


# ------------------------------------------------------------------ 판정
def save_judgment(
    conn: Conn, posting_id: str, criteria_version: int, verdict: str, decided_by: str, items: list[dict], model: str | None = None
) -> dict:
    """판정 1건 + 조건별 항목. 같은 공고 · 같은 조건 버전이면 덮어쓴다."""
    j = _one(
        conn,
        """insert into judgments (posting_id, criteria_version, verdict, decided_by, model) values (%s, %s, %s, %s, %s)
           on conflict (posting_id, criteria_version)
           do update set verdict = excluded.verdict, decided_by = excluded.decided_by, model = excluded.model, created_at = now()
           returning *""",
        (posting_id, criteria_version, verdict, decided_by, model),
    )
    conn.execute("delete from judgment_items where judgment_id = %s", (j["id"],))
    with conn.cursor() as cur:
        cur.executemany(
            """insert into judgment_items (judgment_id, criterion, result, method, reason, evidence_quote, evidence_verified)
               values (%s, %s, %s, %s, %s, %s, %s)""",
            [
                (j["id"], it["criterion"], it["result"], it.get("method", "rule"), it["reason"],
                 it.get("evidence_quote"), bool(it.get("evidence_verified", False)))
                for it in items
            ],
        )
    return j


def get_judgment_items(conn: Conn, judgment_id: str) -> list[dict]:
    return _all(conn, "select * from judgment_items where judgment_id = %s order by id", (judgment_id,))


# ------------------------------------------------------------------ 승인
def create_approval(
    conn: Conn, kind: str, summary: str, *, posting_id: str | None = None, interview_id: str | None = None,
    email_id: str | None = None, payload: dict | None = None,
) -> dict:
    return _one(
        conn,
        """insert into approvals (kind, summary, posting_id, interview_id, email_id, payload)
           values (%s, %s, %s, %s, %s, %s) returning *""",
        (kind, summary, posting_id, interview_id, email_id, _jsonb(payload)),
    )


def decide_approval(conn: Conn, approval_id: str, status: str, note: str | None = None) -> dict | None:
    if status not in ("approved", "rejected", "expired"):
        raise ValueError(status)
    return _one(
        conn,
        """update approvals set status = %s, decided_at = now(), decision_note = %s
           where id = %s and status = 'pending' returning *""",
        (status, note, approval_id),
    )


def list_pending_approvals(conn: Conn) -> list[dict]:
    return _all(conn, "select * from approvals where status = 'pending' order by requested_at")


def is_site_approved(conn: Conn, site_key: str, flow_signature: str) -> bool:
    row = _one(conn, "select flow_signature from site_approvals where site_key = %s", (site_key,))
    return bool(row and row["flow_signature"] == flow_signature)


def approve_site(conn: Conn, site_key: str, flow_signature: str, approval_id: str) -> None:
    conn.execute(
        """insert into site_approvals (site_key, flow_signature, approval_id) values (%s, %s, %s)
           on conflict (site_key) do update set flow_signature = excluded.flow_signature,
             approval_id = excluded.approval_id, approved_at = now()""",
        (site_key, flow_signature, approval_id),
    )


# ------------------------------------------------------------------ 지원 (N-13)
def create_submitting(conn: Conn, posting_id: str, resume_file: str | None = None, resume_reason: str | None = None) -> dict:
    """제출 버튼을 누르기 전에 부른다. ok가 아니면 제출하지 않는다.

    - 새 공고: submitting 행을 만들고 ok
    - 이전 시도가 failed: 같은 행을 submitting으로 되돌리고 ok (재시도 한도 안에서)
    - 그 외 기록이 있음: DUPLICATE (control_gate 3번 규칙 → 침묵)
    """
    try:
        with conn.transaction():
            row = _one(
                conn,
                """insert into applications (posting_id, resume_file, resume_reason) values (%s, %s, %s) returning *""",
                (posting_id, resume_file, resume_reason),
            )
        return ok(row)
    except psycopg.errors.UniqueViolation:
        pass
    row = _one(
        conn,
        """update applications set submit_status = 'submitting', submit_reason = null, updated_at = now(),
             resume_file = coalesce(%s, resume_file), resume_reason = coalesce(%s, resume_reason)
           where posting_id = %s and submit_status = 'failed' returning *""",
        (resume_file, resume_reason, posting_id),
    )
    if row:
        return ok(row)
    return err("DUPLICATE", "같은 공고 지원 기록이 이미 있다")


def mark_application(
    conn: Conn, application_id: str, submit_status: str, *, reason: str | None = None, filled_fields: dict | None = None
) -> dict:
    """제출 결과. filled_fields는 칸 라벨과 출처 키만 (값 저장 금지)."""
    return _one(
        conn,
        """update applications set submit_status = %s, submit_reason = %s,
             filled_fields = coalesce(%s, filled_fields),
             submitted_at = case when %s = 'submitted' then now() else submitted_at end,
             result_status = case when %s = 'submitted' and result_status is null then 'applied' else result_status end,
             updated_at = now()
           where id = %s returning *""",
        (submit_status, reason, _jsonb(filled_fields), submit_status, submit_status, application_id),
    )


def close_application(conn: Conn, posting_id: str, submit_status: str, reason: str) -> dict | None:
    """제출 없이 끝난 지원 (manual · failed · skipped)도 이유와 함께 남긴다 (F-20). 제출됨 · 확인 필요는 덮어쓰지 않는다."""
    if submit_status not in ("manual", "failed", "skipped"):
        raise ValueError(submit_status)
    return _one(
        conn,
        """insert into applications (posting_id, submit_status, submit_reason) values (%s, %s, %s)
           on conflict (posting_id) do update set submit_status = excluded.submit_status,
             submit_reason = excluded.submit_reason, updated_at = now()
           where applications.submit_status in ('submitting', 'failed', 'manual', 'skipped') returning *""",
        (posting_id, submit_status, reason),
    )


def get_application_by_posting(conn: Conn, posting_id: str) -> dict | None:
    return _one(conn, "select * from applications where posting_id = %s", (posting_id,))


def recover_stuck_postings(conn: Conn) -> dict:
    """서버 재시작 때: applying에 멈춘 공고를 submitting 기록이 있으면 needs_check, 없으면 passed로 (4번 문서 8장)."""
    checked = conn.execute(
        """update applications a set submit_status = 'needs_check', submit_reason = '재시작 때 제출 중이었음', updated_at = now()
           from postings p where p.id = a.posting_id and p.stage = 'applying' and a.submit_status = 'submitting'"""
    ).rowcount
    reset = conn.execute(
        """update postings p set stage = 'passed' where p.stage = 'applying'
           and not exists (select 1 from applications a where a.posting_id = p.id)"""
    ).rowcount
    # 서버가 만든 실행(예약 · 앱 · 이벤트)이 끝나지 않은 채 남았으면 서버가 꺼졌던 것. CLI 실행은 다른 프로세스일 수 있어 두지 않는다 (#29)
    stopped = conn.execute(
        """update runs set status = 'stopped', ended_at = coalesce(ended_at, now())
           where status = 'running' and trigger in ('schedule', 'manual', 'event')"""
    ).rowcount
    return {"needs_check": checked, "back_to_passed": reset, "runs_stopped": stopped}


# ------------------------------------------------------------------ 실행 기록 (N-04~N-06)
def create_run(conn: Conn, trigger: str) -> dict:
    return _one(conn, "insert into runs (trigger) values (%s) returning *", (trigger,))


def finish_run(conn: Conn, run_id: str, status: str) -> None:
    conn.execute("update runs set status = %s, ended_at = now() where id = %s", (status, run_id))


def set_run_trace(conn: Conn, run_id: str, trace_id: str) -> None:
    conn.execute("update runs set langsmith_trace_id = %s where id = %s", (trace_id, run_id))


def add_run_event(
    conn: Conn, run_id: str, step: str, *, tool: str | None = None, input_summary: str | None = None,
    evidence: str | None = None, result: str | None = None, control: str | None = None, posting_id: str | None = None,
    application_id: str | None = None, approval_id: str | None = None, langsmith_run_id: str | None = None,
) -> int:
    row = conn.execute(
        """insert into run_events (run_id, step, tool, input_summary, evidence, result, control,
             posting_id, application_id, approval_id, langsmith_run_id)
           values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
        (run_id, step, tool, input_summary, evidence, result, control, posting_id, application_id, approval_id, langsmith_run_id),
    ).fetchone()
    return row[0]


def finish_run_event(conn: Conn, event_id: int, *, result: str, control: str | None = None) -> None:
    conn.execute("update run_events set result = %s, control = coalesce(%s, control) where id = %s", (result, control, event_id))


def add_llm_usage(
    conn: Conn, run_id: str, task: str, model: str, input_tokens: int, output_tokens: int, *,
    run_event_id: int | None = None, langsmith_run_id: str | None = None,
) -> None:
    conn.execute(
        """insert into llm_usage (run_id, run_event_id, task, model, input_tokens, output_tokens, langsmith_run_id)
           values (%s, %s, %s, %s, %s, %s, %s)""",
        (run_id, run_event_id, task, model, input_tokens, output_tokens, langsmith_run_id),
    )


def usage_by_task(conn: Conn, run_id: str | None = None) -> list[dict]:
    """task · model별 토큰 합계 (N-06, N-11)."""
    where, params = ("where run_id = %s", (run_id,)) if run_id else ("", ())
    return _all(
        conn,
        f"""select task, model, count(*) as calls, sum(input_tokens) as input_tokens, sum(output_tokens) as output_tokens
            from llm_usage {where} group by task, model order by task, model""",
        params,
    )
