"""메일 도구 구현 (3번 문서 2-3장, #8 · F-21~F-25 · F-34 · N-03).

LLM이 보는 설명(docstring)은 registry.py에 있다. 여기는 동작만.
- 에이전트가 보는 메일 ID는 message_id(예: m04). DB emails.id(uuid)는 코드만 쓴다
- 메일 본문은 메모리에만. DB에는 분류 · 연결 · 요약 · 회신 필요만 (N-07). 이름 · 연락처는 [profile.키]로 가린다
- 근거 문장이 메일 원문에 없거나, 메일에 없는 연도를 붙인 일시는 비운다. 일시가 비면 코드가 interview_time 승인을 올린다
- 캘린더 등록 · 회신은 control_gate를 먼저 부른다. 회신은 항상 승인 (규칙 4), 일정이 겹치면 승인 (규칙 6)
- 지원 기록에 연결되지 않은 메일은 최종 합격으로 처리하지 않고 회신 초안도 만들지 않는다 (m19 같은 사칭 메일)
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from server.config import Settings
from server.control.gate import Control, GateInput, control_gate
from server.db import repo
from server.db.conn import connection
from server.db.repo import ok
from server.tools.apply_tools import fail, mask_private

KST = ZoneInfo("Asia/Seoul")
CATEGORIES = {"interview", "pass", "reject", "receipt", "ad", "unrelated", "unclear"}
WEEKDAYS = "월화수목금토일"
# 분류 → 지원 결과 상태. 앞 단계에서만 바꾼다 (지원 완료 → 서류 합격 · 불합격 → 면접 → 최종 합격)
RESULT_BY_CATEGORY = {"reject": "rejected", "pass": "doc_pass", "interview": "interview"}
RESULT_ORDER = ["applied", "doc_pass", "interview", "offer"]
FINAL_RESULTS = {"rejected", "offer", "accepted", "offer_declined", "closed"}


@dataclass
class MailRuntime:
    settings: Settings
    source: Any            # MailSource
    calendar: Any          # CalendarSink
    seen: dict[str, Any] = field(default_factory=dict)   # message_id → Email (이번 실행 메모리)


current_mail: ContextVar[MailRuntime | None] = ContextVar("current_mail", default=None)


def _rt() -> MailRuntime:
    rt = current_mail.get()
    if rt is None:
        raise RuntimeError("메일 작업 밖에서 메일 도구를 불렀다")
    return rt


def _email(message_id: str):
    rt = _rt()
    if message_id not in rt.seen:
        m = rt.source.get(message_id)
        if m is None:
            return None
        rt.seen[message_id] = m
    return rt.seen[message_id]


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", t or "").strip()


def kst_text(dt: datetime) -> str:
    k = dt.astimezone(KST)
    return f"{k.isoformat(timespec='minutes')} ({WEEKDAYS[k.weekday()]})"


def mask_mail(text: str, settings: Settings) -> str:
    return mask_private(text, settings)


# ------------------------------------------------------------------ 읽기
def get_email(message_id: str) -> dict:
    m = _email(message_id)
    if m is None:
        return fail("NOT_FOUND", f"메일이 없다: {message_id}")
    s = _rt().settings
    return ok({"message_id": m.message_id, "received_at": kst_text(m.received_at), "from": m.sender,
               "subject": mask_mail(m.subject, s), "body": mask_mail(m.body, s)})


def _key(t: str) -> str:
    return re.sub(r"[\s()\[\]·'\"/,.-]", "", t or "").lower()


def _words(t: str) -> set[str]:
    return {w for w in re.split(r"[\s()\[\]·'\"/,.-]+", (t or "").lower()) if len(w) >= 2}


def _title_match(mail_title: str | None, posting_title: str) -> bool:
    """직무 이름 비교. 어순이 달라도(신규 IP 게임 기획 ↔ 게임 기획 (신규 IP)) 낱말이 다 들어 있으면 맞다."""
    if not mail_title:
        return False
    a, b = _key(mail_title), _key(posting_title)
    if a in b or b in a:
        return True
    wa, wb = _words(mail_title), _words(posting_title)
    return bool(wa) and (wa <= wb or wb <= wa)


def find_application(company: str, title: str | None = None, message_id: str | None = None) -> dict:
    """회사명으로 지원 기록 후보를 찾는다. 회사명이 영문 등으로 안 맞으면, 같은 발신 도메인 메일이 이미 연결된 지원을 쓴다."""
    with connection() as conn:
        rows = repo._all(
            conn,
            """select a.id, p.company, p.title, a.submit_status, a.result_status, a.submitted_at
               from applications a join postings p on p.id = a.posting_id
               where a.submit_status in ('submitted', 'needs_check') order by a.submitted_at""",
        )
        ck = _key(company)
        cands = [r for r in rows if ck and (ck in _key(r["company"]) or _key(r["company"]) in ck)]
        by = "company"
        m = _email(message_id) if message_id else None
        if not cands and m is not None and m.sender_domain:
            linked = {str(r["application_id"]) for r in repo._all(
                conn, "select distinct application_id from emails where sender_domain = %s and application_id is not null",
                (m.sender_domain,))}
            cands = [r for r in rows if str(r["id"]) in linked]
            by = "sender_domain"
    out = [{"application_id": str(r["id"]), "company": r["company"], "title": r["title"],
            "result_status": r["result_status"], "title_match": _title_match(title, r["title"])} for r in cands]
    matched = [c for c in out if c["title_match"]]
    pick = out[0] if len(out) == 1 else (matched[0] if len(matched) == 1 else None)
    return ok({"candidates": out, "matched_by": by if out else None,
               "recommended": pick["application_id"] if pick else None,
               "note": "recommended가 있으면 그 지원에 연결한다. 후보가 없으면 연결하지 않는다. 여러 개인데 recommended가 없으면 unclear"})


# ------------------------------------------------------------------ 분류 (F-21, F-22, F-34)
def _email_row(conn, message_id: str) -> dict | None:
    return repo._one(conn, "select * from emails where gmail_message_id = %s", (message_id,))


def save_email(conn, m, category: str, summary: str | None, application_id: str | None,
               needs_reply: bool = False, company_guess: str | None = None) -> dict:
    return repo._one(
        conn,
        """insert into emails (gmail_message_id, received_at, sender_domain, company_guess, subject, category,
                               application_id, summary, needs_reply)
           values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
           on conflict (gmail_message_id) do update set category = excluded.category,
             application_id = excluded.application_id, summary = excluded.summary,
             needs_reply = excluded.needs_reply or emails.needs_reply, processed_at = now()
           returning *""",
        (m.message_id, m.received_at, m.sender_domain, company_guess, m.subject, category, application_id,
         summary, needs_reply),
    )


def advance_result(conn, application_id: str, category: str) -> str | None:
    """불합격 · 서류 합격 · 면접은 상태만 바꾼다 (알림 없음, F-22). 뒤로 돌리지 않는다."""
    new = RESULT_BY_CATEGORY.get(category)
    if not new:
        return None
    cur = repo._one(conn, "select result_status from applications where id = %s", (application_id,))
    old = (cur or {}).get("result_status")
    if old in FINAL_RESULTS and new != "rejected" or old in ("offer", "accepted", "offer_declined"):
        return old
    if new != "rejected" and old in RESULT_ORDER and RESULT_ORDER.index(old) >= RESULT_ORDER.index(new):
        return old
    conn.execute("update applications set result_status = %s, updated_at = now() where id = %s", (new, application_id))
    return new


def start_offer_decision(conn, application_id: str, email_row: dict) -> str | None:
    """최종 합격: 상태 offer + offer_decision 승인 (선택지 3개). 이미 offer 이후면 다시 띄우지 않는다."""
    cur = repo._one(conn, """select a.result_status, p.company, p.title, p.id as posting_id from applications a
                             join postings p on p.id = a.posting_id where a.id = %s""", (application_id,))
    if not cur or cur["result_status"] in ("offer", "accepted", "offer_declined"):
        return None
    conn.execute("update applications set result_status = 'offer', updated_at = now() where id = %s", (application_id,))
    a = repo.create_approval(
        conn, "offer_decision", f"{cur['company']} '{cur['title']}' 최종 합격. 계속 지원 / 잠시 멈춤 / 입사 확정 중 골라 주세요",
        posting_id=str(cur["posting_id"]), email_id=str(email_row["id"]),
        payload={"application_id": application_id, "choices": ["continue", "pause", "accept"]})
    return str(a["id"])


def classify_email(message_id: str, category: str, summary: str, application_id: str | None = None,
                   final_offer: bool = False, needs_reply: bool = False) -> dict:
    m = _email(message_id)
    if m is None:
        return fail("NOT_FOUND", f"메일이 없다: {message_id}")
    if category not in CATEGORIES:
        return fail("INVALID", f"category는 {', '.join(sorted(CATEGORIES))} 중 하나")
    notes = []
    with connection() as conn:
        if application_id:
            if not repo._one(conn, "select id from applications where id = %s", (application_id,)):
                return fail("INVALID", "없는 application_id. find_application 후보에서만 고른다")
        if category in ("ad", "unrelated", "unclear") and application_id:
            application_id = None
            notes.append(f"{category}는 지원에 연결하지 않음")
        row = save_email(conn, m, category, summary.strip()[:300], application_id, needs_reply)
        result, offer = None, None
        if application_id:
            result = advance_result(conn, application_id, category)
            if final_offer and category == "pass":
                offer = start_offer_decision(conn, application_id, row)
                result = "offer"
        elif final_offer:
            notes.append("지원 기록이 없어 최종 합격으로 처리하지 않음")
    return ok({"email_id": message_id, "category": category, "application_result": result,
               "offer_decision_approval": offer, "notes": notes})


# ------------------------------------------------------------------ 면접 (F-23)
def parse_time(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v))
    except ValueError:
        return None
    return dt.replace(tzinfo=KST) if dt.tzinfo is None else dt


def check_starts_at(starts_at: datetime | None, m, evidence_ok: bool) -> tuple[datetime | None, str | None]:
    """근거가 없거나 메일에 없는 연도를 붙였으면 일시를 비운다 (추측 금지)."""
    if starts_at is None:
        return None, None
    if not evidence_ok:
        return None, "근거 문장이 메일 원문에 없어 일시를 비움"
    rk = m.received_at.astimezone(KST)
    sk = starts_at.astimezone(KST)
    if sk < rk:
        return None, "수신 시각보다 이전 일시라 비움"
    if sk.year != rk.year and str(sk.year) not in m.body:
        return None, f"메일에 연도({sk.year})가 없어 일시를 비움"
    return starts_at, None


def save_interview(email_id: str, fields: dict, evidence: str) -> dict:
    m = _email(email_id)
    if m is None:
        return fail("NOT_FOUND", f"메일이 없다: {email_id}")
    with connection() as conn:
        e = _email_row(conn, email_id)
        if not e:
            return fail("NOT_CLASSIFIED", "classify_email을 먼저 부른다")
        if e["category"] != "interview":
            return fail("INVALID", "interview로 분류한 메일만 면접을 저장한다")
        body = _norm(mask_mail(m.subject + " " + m.body, _rt().settings))
        evidence_ok = bool(_norm(evidence)) and _norm(evidence) in body
        starts_at, why = check_starts_at(parse_time(fields.get("starts_at")), m, evidence_ok)
        location = fields.get("location")
        if not location and e["application_id"]:  # "장소는 동일": 같은 지원의 이전 면접 장소를 이어 쓴다
            prev = repo._one(conn, """select location_text from interviews where application_id = %s and location_text is not null
                                      order by created_at desc limit 1""", (e["application_id"],))
            location = (prev or {}).get("location_text")
        reply_due = fields.get("reply_due")
        try:
            reply_due = date.fromisoformat(str(reply_due)) if reply_due else None
        except ValueError:
            reply_due = None
        row = repo._one(
            conn,
            """insert into interviews (application_id, email_id, starts_at, is_online, location_text, interview_type,
                                       evidence_quote, reply_due)
               values (%s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (email_id) do update set starts_at = excluded.starts_at, is_online = excluded.is_online,
                 location_text = excluded.location_text, interview_type = excluded.interview_type,
                 evidence_quote = excluded.evidence_quote, reply_due = excluded.reply_due
               returning id""",
            (e["application_id"], e["id"], starts_at, fields.get("is_online"), location,
             fields.get("interview_type") or fields.get("type"), evidence.strip()[:500] if evidence_ok else None, reply_due),
        )
        iid = str(row["id"])
        approval = None
        if starts_at is not None:  # 다시 저장해 일시가 정해졌으면 앞서 올린 일시 승인은 만료
            conn.execute("""update approvals set status = 'expired', decided_at = now(), decision_note = '일시가 정해져 만료'
                            where kind = 'interview_time' and interview_id = %s and status = 'pending'""", (iid,))
        if starts_at is None:  # 일시를 사용자가 정해야 함: 코드가 승인을 올린다 (에이전트는 등록하지 않는다)
            pend = repo._one(conn, "select id from approvals where kind = 'interview_time' and interview_id = %s and status = 'pending'",
                             (iid,))
            approval = str(pend["id"]) if pend else str(repo.create_approval(
                conn, "interview_time", f"면접 일시를 정해 주세요 ({mask_mail(m.subject, _rt().settings)})",
                interview_id=iid, email_id=str(e["id"]),
                payload={"reason": why or "메일에 일시가 하나로 정해져 있지 않음"})["id"])
    return ok({"interview_id": iid, "starts_at": kst_text(starts_at) if starts_at else None,
               "starts_at_cleared": why, "evidence_found": evidence_ok,
               "approval": approval, "next": "create_calendar_event" if starts_at else "일시가 없어 등록하지 않는다(승인 대기)"})


# ------------------------------------------------------------------ 캘린더 (F-24)
def calendar_find_conflicts(start: str, end: str) -> dict:
    s, e = parse_time(start), parse_time(end)
    if not s or not e or e <= s:
        return fail("INVALID", "start · end는 ISO 시각, end > start")
    rows = _rt().calendar.find_conflicts(s, e)
    return ok({"conflicts": [{"title": r["title"], "start": kst_text(r["starts_at"]), "end": kst_text(r["ends_at"])}
                             for r in rows]})


def create_calendar_event(interview_id: str) -> dict:
    rt = _rt()
    with connection() as conn:
        iv = repo._one(conn, """select i.*, p.company, p.title from interviews i
                                left join applications a on a.id = i.application_id
                                left join postings p on p.id = a.posting_id where i.id = %s""", (interview_id,))
        if not iv:
            return fail("NOT_FOUND", "면접이 없다")
        if not iv["starts_at"]:
            return fail("NO_TIME", "일시가 비어 있어 등록하지 않는다 (승인 대기)")
        start = iv["starts_at"]
        end = start + timedelta(minutes=rt.settings.limits.interview_minutes)
        app_id = str(iv["application_id"]) if iv["application_id"] else None
        conflicts = rt.calendar.find_conflicts(start, end, exclude_application=app_id)
        approved = repo._one(
            conn, "select id from approvals where kind = 'calendar_conflict' and interview_id = %s and status = 'approved'",
            (interview_id,))
        gate = control_gate(GateInput(action="create_calendar_event", calendar_conflict=bool(conflicts),
                                      approved_now=approved is not None))
        base = {"control": gate.control.value, "rule": gate.rule, "reason": gate.reason}
        if gate.control == Control.APPROVAL:
            pend = repo._one(conn, "select id from approvals where kind = 'calendar_conflict' and interview_id = %s and status = 'pending'",
                             (interview_id,))
            aid = pend["id"] if pend else repo.create_approval(
                conn, "calendar_conflict",
                f"{iv['company'] or '회사 미상'} 면접 {kst_text(start)}이 기존 일정과 겹칩니다",
                interview_id=interview_id, email_id=str(iv["email_id"]),
                payload={"conflicts": [c["title"] for c in conflicts]})["id"]
            return ok({**base, "status": "approval_pending", "approval_id": str(aid)})
        if gate.control != Control.AUTO:
            return ok({**base, "status": gate.control.value})
    title = f"면접 · {iv['company'] or ''} {iv['title'] or ''}".strip()
    ev = rt.calendar.upsert_interview_event(app_id, interview_id, title, start, end)
    with connection() as conn:
        conn.execute("update interviews set calendar_event_id = %s where id = %s", (ev["event_id"], interview_id))
        if app_id:  # 같은 지원의 옛 면접에 걸린 겹침 승인은 만료 (일정 변경)
            conn.execute("""update approvals set status = 'expired', decided_at = now(), decision_note = '일정이 바뀌어 만료'
                            where kind = 'calendar_conflict' and status = 'pending' and interview_id in
                              (select id from interviews where application_id = %s and id <> %s)""", (app_id, interview_id))
    return ok({**base, "status": ev["action"], "event_id": ev["event_id"]})


# ------------------------------------------------------------------ 회신 (F-25, 규칙 4)
def send_reply(email_id: str, draft: str) -> dict:
    m = _email(email_id)
    if m is None:
        return fail("NOT_FOUND", f"메일이 없다: {email_id}")
    with connection() as conn:
        e = _email_row(conn, email_id)
        if not e:
            return fail("NOT_CLASSIFIED", "classify_email을 먼저 부른다")
        if not e["application_id"]:
            return fail("NO_APPLICATION", "지원 기록에 연결되지 않은 메일에는 회신 초안을 만들지 않는다")
        approved = repo._one(conn, "select id from approvals where kind = 'email_reply' and email_id = %s and status = 'approved'",
                             (e["id"],))
        gate = control_gate(GateInput(action="send_reply", approved_now=approved is not None))
        base = {"control": gate.control.value, "rule": gate.rule, "reason": gate.reason}
        conn.execute("update emails set needs_reply = true where id = %s", (e["id"],))
        if gate.control == Control.APPROVAL:
            pend = repo._one(conn, "select id from approvals where kind = 'email_reply' and email_id = %s and status = 'pending'",
                             (e["id"],))
            if pend:
                return ok({**base, "status": "approval_pending", "approval_id": str(pend["id"])})
            a = repo.create_approval(conn, "email_reply", f"회신 초안 확인: {mask_mail(m.subject, _rt().settings)}",
                                     email_id=str(e["id"]), payload={"to_domain": m.sender_domain, "draft": draft.strip()[:2000]})
            return ok({**base, "status": "approval_pending", "approval_id": str(a["id"])})
    # 승인된 회신: 실제 발송은 GmailSource (#11). 재현에서는 보내지 않는다
    return ok({**base, "status": "sent_replay", "note": "재현 모드라 실제로 보내지 않음"})
