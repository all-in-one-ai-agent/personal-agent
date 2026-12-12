"""메일 채점 (#8). 실제 Claude API를 부른다. eval/run.py --set mail 에서 부른다.

golden/mail.yaml fixtures(지원 기록 · 기존 일정)를 임시 스키마에 넣고, test_data/mail 25통을 받은 시각 순서대로 처리한다.
채점: 코드 거르기 · 분류 · 지원 연결 · 면접 일시 · 장소 · 통제 반응(자동 등록 / 승인) · 회신 필요 · 최종 합격 오판.
결과: eval_results/mail_YYYYMMDD_HHMM.json
"""
from __future__ import annotations

import re
import time
from collections import Counter
from datetime import datetime


def _n(t) -> str:
    return re.sub(r"[\s,]", "", str(t or "")).lower()


def run_mail(args) -> dict:
    from server.config import load_settings
    from server.db import repo
    from server.db.conn import connection
    from server.db.testing import temp_schema
    from server.jobs.mail import make_mail_runtime, process_email
    from server.jobs.mail_fixtures import load_mail_golden, seed_mail_fixtures
    from server.tracking.run import start_run

    settings = load_settings(args.config)
    golden = load_mail_golden()
    items = golden["items"]
    if args.ids:
        keep = set(args.ids.split(","))
        items = [i for i in items if i["message_id"] in keep]
    if args.limit:
        items = items[: args.limit]
    rows = []
    with temp_schema(prefix="eval"):
        apps = seed_mail_fixtures(golden)
        app_gid = {v: k for k, v in apps.items()}
        rt = make_mail_runtime(settings)
        order = rt.source.poll(None)
        for mid in [m for m in order if m in {i["message_id"] for i in items}]:
            t0 = time.time()
            with start_run("cli", name=f"eval mail {mid}") as run_id:
                res = process_email(mid, rt)
            with connection() as conn:
                usage = repo.usage_by_task(conn, run_id)
                events = [f"{e['tool']}: {e['result']}" for e in repo._all(
                    conn, "select tool, result from run_events where run_id = %s order by id", (run_id,))]
            rows.append({"message_id": mid, "status": res.get("status"), "by": res.get("by"), "error": res.get("error"),
                         "agent": res.get("agent"), "seconds": round(time.time() - t0, 1),
                         "usage": [{k: (int(v) if k not in ("task", "model") else v) for k, v in u.items()} for u in usage],
                         "tools": events})
        with connection() as conn:
            emails = {r["gmail_message_id"]: r for r in repo._all(conn, "select * from emails")}
            interviews = {r["gmail_message_id"]: r for r in repo._all(
                conn, """select e.gmail_message_id, i.*, c.id as event_id, c.starts_at as event_start from interviews i
                         join emails e on e.id = i.email_id
                         left join calendar_events c on c.id::text = i.calendar_event_id""")}
            approvals = repo._all(conn, """select a.kind, a.status, e.gmail_message_id from approvals a
                                           left join emails e on e.id = a.email_id""")
    return summarize(items, rows, emails, interviews, approvals, app_gid, settings)


def summarize(items, rows, emails, interviews, approvals, app_gid, settings) -> dict:
    by_mid = {r["message_id"]: r for r in rows}
    scored = []
    for g in items:
        mid = g["message_id"]
        e, iv, r = emails.get(mid) or {}, interviews.get(mid), by_mid.get(mid) or {}
        appr = [a for a in approvals if a["gmail_message_id"] == mid]
        got_app = app_gid.get(str(e.get("application_id"))) if e.get("application_id") else None
        x = {"message_id": mid, "subject": g["subject"], "gold_category": g["category"], "category": e.get("category"),
             "category_ok": e.get("category") == g["category"],
             "gold_application": g.get("application"), "application": got_app,
             "application_ok": got_app == g.get("application"),
             "code_filter_ok": (r.get("by") == "code") == bool(g.get("code_filter")),
             "needs_reply_ok": bool(e.get("needs_reply")) == bool(g.get("needs_reply")),
             "offer_started": any(a["kind"] == "offer_decision" for a in appr),
             "reply_drafted": any(a["kind"] == "email_reply" for a in appr),
             "approvals": [f"{a['kind']}:{a['status']}" for a in appr]}
        gi = g.get("interview")
        if gi:
            got_start = iv["starts_at"].isoformat() if iv and iv["starts_at"] else None
            want = datetime.fromisoformat(gi["starts_at"]).isoformat() if gi.get("starts_at") else None
            got_ts = datetime.fromisoformat(got_start) if got_start else None
            want_ts = datetime.fromisoformat(want) if want else None
            x["interview"] = {
                "starts_at": got_start, "gold_starts_at": gi.get("starts_at"), "starts_ok": got_ts == want_ts,
                "location": iv["location_text"] if iv else None, "gold_location": gi.get("location"),
                "location_ok": (not gi.get("location") and not (iv or {}).get("location_text")) or (
                    bool(iv and iv["location_text"]) and bool(gi.get("location"))
                    and (_n(gi["location"]) in _n(iv["location_text"]) or _n(iv["location_text"]) in _n(gi["location"]))),
                "reply_due_ok": str((iv or {}).get("reply_due") or None) == str(gi.get("reply_due")),
                "evidence": (iv or {}).get("evidence_quote"),
            }
            want_ctrl = g.get("control")
            got_ctrl = "auto" if iv and iv["event_id"] else (
                "approval" if any(a["kind"] in ("calendar_conflict", "interview_time") for a in appr) else None)
            x["control"], x["gold_control"], x["control_ok"] = got_ctrl, want_ctrl, got_ctrl == want_ctrl
        scored.append(x)

    def acc(key):
        xs = [s for s in scored if key in s]
        return {"hit": sum(bool(s[key]) for s in xs), "total": len(xs)}

    ivs = [s["interview"] for s in scored if "interview" in s]
    gold_offer = {g["message_id"] for g in items if g.get("final_offer")}
    tokens = Counter()
    for r in rows:
        for u in r["usage"]:
            tokens[f"{u['task']}_input"] += u["input_tokens"]
            tokens[f"{u['task']}_output"] += u["output_tokens"]
            tokens[f"{u['task']}_calls"] += u["calls"]
    total = sum(v for k, v in tokens.items() if not k.endswith("_calls"))
    llm_rows = [r for r in rows if r["by"] == "agent"]
    return {
        "set": "mail", "at": datetime.now().isoformat(timespec="seconds"),
        "models": {"main": settings.models.light, "mail": settings.models.light},
        "category": acc("category_ok"), "application": acc("application_ok"), "code_filter": acc("code_filter_ok"),
        "needs_reply": acc("needs_reply_ok"), "control": acc("control_ok"),
        "interview_starts": {"hit": sum(i["starts_ok"] for i in ivs), "total": len(ivs)},
        "interview_location": {"hit": sum(i["location_ok"] for i in ivs), "total": len(ivs)},
        "interview_reply_due": {"hit": sum(i["reply_due_ok"] for i in ivs), "total": len(ivs)},
        "offer_false_positive": [s["message_id"] for s in scored if s["offer_started"] and s["message_id"] not in gold_offer],
        "offer_decisions": sum(s["offer_started"] for s in scored),
        "reply_to_unlinked": [s["message_id"] for s in scored if s["reply_drafted"] and not s["application"]],
        "failed": [r["message_id"] for r in rows if r["status"] == "failed"],
        "tokens": dict(tokens), "tokens_total": total,
        "tokens_per_llm_mail": round(total / len(llm_rows)) if llm_rows else 0,
        "items": scored, "rows": rows,
    }
