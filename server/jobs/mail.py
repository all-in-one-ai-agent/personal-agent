"""메일 작업 (4번 문서 4장 · 6장, #8 · F-21~F-25 · F-34).

메일 한 통 = 스레드 mail:{message_id}.
코드가 새 메일을 받아 사람인 접수 · 추천 메일을 제목으로 먼저 거른다 (LLM 없음)
→ 남은 메일은 메인 에이전트 → mail 서브에이전트 (분류 · 연결 · 면접 · 캘린더 · 회신 초안)
→ 결과는 DB를 보고 코드가 정한다. 최종 합격 선택(계속 · 잠시 멈춤 · 입사 확정)은 코드가 처리한다.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

from server.config import Settings
from server.db import repo
from server.db.conn import connection
from server.jobs.judge import _final_json, get_agent, thread_id
from server.tools import mail_tools
from server.tools.mail_tools import MailRuntime, kst_text
from server.tracking.usage import AGENT_TASKS, UsageCallback

log = logging.getLogger(__name__)

# 사람인 자동 메일 제목 규칙 (3번 문서 6장): 접수 완료 · 추천 공고는 LLM 없이 거른다
SARAMIN_DOMAINS = ("saramin",)
CODE_FILTER = [(re.compile(r"입사지원이 완료|지원완료"), "receipt"), (re.compile(r"추천"), "ad")]


def make_mail_runtime(settings: Settings, source: Any = None, calendar: Any = None) -> MailRuntime:
    from server.adapters.calendar import LocalCalendarSink
    from server.adapters.mail_source import ReplayMailSource
    from server.config import ROOT

    if source is None:
        source = ReplayMailSource(ROOT / settings.mail_replay_dir)
    return MailRuntime(settings=settings, source=source, calendar=calendar or LocalCalendarSink())


def code_filter(m) -> str | None:
    if not any(d in m.sender_domain for d in SARAMIN_DOMAINS):
        return None
    for pat, category in CODE_FILTER:
        if pat.search(m.subject):
            return category
    return None


def _link_receipt(m) -> str | None:
    """접수 완료 메일 본문의 회사 '공고명'으로 지원 기록을 찾는다."""
    hit = re.search(r"(\S+)\s+'([^']+)'", m.body)
    if not hit:
        return None
    cands = mail_tools.find_application(hit.group(1), hit.group(2))["data"]["candidates"]
    matched = [c for c in cands if c["title_match"]]
    return matched[0]["application_id"] if len(matched) == 1 else None


def task_message(m) -> str:
    return f"작업: mail\n대상 메일 ID: {m.message_id}\n수신 시각: {kst_text(m.received_at)}"


def process_email(message_id: str, rt: MailRuntime) -> dict:
    """메일 한 통. 이미 처리한 메일은 건너뛴다 (emails.gmail_message_id 고유)."""
    with connection() as conn:   # 처리한 메일은 본문을 다시 받지 않는다 (Gmail 호출 절약)
        if repo._one(conn, "select id from emails where gmail_message_id = %s", (message_id,)):
            return {"message_id": message_id, "status": "skipped", "reason": "이미 처리함"}
    m = rt.source.get(message_id)
    if m is None:
        return {"message_id": message_id, "status": "failed", "reason": "메일 없음"}
    out = {"message_id": message_id, "subject": m.subject}
    token = mail_tools.current_mail.set(rt)
    try:
        rt.seen[message_id] = m
        category = code_filter(m)
        if category:
            app_id = _link_receipt(m) if category == "receipt" else None
            with connection() as conn:
                mail_tools.save_email(conn, m, category, "사람인 자동 메일 (코드가 제목으로 거름)", app_id)
            return {**out, "status": "done", "by": "code", "category": category}
        agent = get_agent(rt.settings)
        state = agent.invoke(
            {"messages": [{"role": "user", "content": task_message(m)}]},
            config={"configurable": {"thread_id": thread_id("mail", message_id)},
                    "callbacks": [UsageCallback("other", AGENT_TASKS)], "recursion_limit": 60},
        )
        out["by"], out["agent"] = "agent", _final_json(state)
    except Exception as e:  # noqa: BLE001 (한 통 실패로 다음 메일을 막지 않는다)
        log.exception("process_email %s", message_id)
        out["error"] = f"{type(e).__name__}: {e}"[:300]
    finally:
        mail_tools.current_mail.reset(token)
        rt.seen.pop(message_id, None)  # 본문은 메모리에서도 지운다
    with connection() as conn:
        row = repo._one(conn, "select category from emails where gmail_message_id = %s", (message_id,))
        if not row:  # 에이전트가 분류를 남기지 못함: 애매로 기록해 사용자가 본다
            mail_tools.save_email(conn, m, "unclear", "자동 분류 실패. 직접 확인 필요", None)
            return {**out, "status": "failed", "category": "unclear"}
    return {**out, "status": "done", "category": row["category"]}


def process_new_mail(rt: MailRuntime, since: datetime | None = None, until: datetime | None = None) -> list[dict]:
    return [process_email(mid, rt) for mid in rt.source.poll(since, until)]


# ------------------------------------------------------------------ 최종 합격 선택 (F-34)
CANCEL_TEMPLATE = ("안녕하세요. {company} 채용 담당자님, '{title}' 면접 일정을 안내해 주셔서 감사합니다. "
                   "다른 회사 입사가 확정되어 이번 면접에는 참석하지 못하게 되었습니다. 양해 부탁드립니다.")


def decide_offer(approval_id: str, choice: str, days: int | None = None) -> dict:
    """계속(continue) · 잠시 멈춤 N일(pause) · 입사 확정(accept). 입사 확정이면 남은 면접마다 취소 회신 초안을 승인 대기열에."""
    if choice not in ("continue", "pause", "accept"):
        raise ValueError(choice)
    with connection() as conn:
        a = repo._one(conn, "select * from approvals where id = %s and kind = 'offer_decision'", (approval_id,))
        if not a:
            raise ValueError("offer_decision 승인이 아니다")
        repo.decide_approval(conn, approval_id, "approved", note=choice)
        app_id = (a["payload"] or {}).get("application_id")
        out = {"choice": choice, "cancel_drafts": []}
        if choice == "pause":
            until = datetime.now().astimezone() + timedelta(days=days or 7)
            repo.update_app_settings(conn, run_state="paused", paused_until=until)
            out["paused_until"] = until.isoformat(timespec="minutes")
        elif choice == "accept":
            repo.update_app_settings(conn, run_state="stopped", paused_until=None)
            conn.execute("update applications set result_status = 'accepted', updated_at = now() where id = %s", (app_id,))
            remaining = repo._all(
                conn,
                """select distinct on (i.application_id) i.id as interview_id, i.email_id, p.company, p.title
                   from interviews i
                   join applications x on x.id = i.application_id join postings p on p.id = x.posting_id
                   where i.application_id <> %s and (i.starts_at is null or i.starts_at > now())
                     and x.result_status not in ('rejected', 'closed', 'offer_declined')
                   order by i.application_id, i.created_at desc""",
                (app_id,),
            )
            for r in remaining:  # 템플릿 초안 (LLM 없음). 발송은 승인 뒤
                d = repo.create_approval(conn, "email_reply", f"{r['company']} 면접 취소 회신 초안",
                                         interview_id=str(r["interview_id"]), email_id=str(r["email_id"]),
                                         payload={"draft": CANCEL_TEMPLATE.format(**r), "reason": "입사 확정"})
                out["cancel_drafts"].append(str(d["id"]))
    return out
