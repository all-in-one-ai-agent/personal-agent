"""사람인 즉시지원 채점 (#7). 실제 Claude API를 부른다. eval/run.py --set apply 에서 부른다.

골든셋 이력서(golden/resume.yaml) · 서술형(golden/answers.yaml)에 걸린 공고를 테스트 사이트에서 끝까지 지원한다.
- 임시 DB 스키마 + 테스트 사이트(스레드) + 가상 계정 로그인
- auto_submit 켬. 첫 사이트 승인(first_site_submit)은 채점 스크립트가 사용자 대신 승인하고 다시 돌린다
- 홈페이지 지원 공고(가온플레이 '게임 기획 (신규 IP)', 라온데이터 '데이터 분석 컨설턴트')는 #9 외부 지원에서 채점
결과: eval_results/apply_YYYYMMDD_HHMM.json + 사람 확인 표 apply_review_YYYYMMDD_HHMM.md
"""
from __future__ import annotations

import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _y(path: str):
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


def stem(name: str | None) -> str | None:
    return Path(name).stem if name and name != "none" else None


def targets(ids: list[str] | None) -> tuple[list[str], list[str], dict, dict, dict]:
    resume_gold = {g["posting_id"]: g for g in _y("golden/resume.yaml")["items"]}
    answer_gold = {g["id"]: g for g in _y("golden/answers.yaml")["items"]}
    q_posting = {q["id"]: q["posting_id"] for q in _y("test_data/questions.yaml")["questions"]}
    all_ids = list(dict.fromkeys(list(resume_gold) + [q_posting[q] for q in answer_gold]))
    if ids:
        all_ids = [i for i in all_ids if i in ids]
    platform, skipped = [], []
    for gid in all_ids:
        p = _y(f"test_data/postings/{gid}.yaml")
        (platform if p.get("apply_method", "platform") == "platform" else skipped).append(gid)
    return platform, skipped, resume_gold, answer_gold, q_posting


def run_apply(args) -> dict:
    from server.adapters.browser import BrowserThread
    from server.adapters.test_site import TestSiteSource
    from server.config import load_settings
    from server.db import repo
    from server.db.conn import connection
    from server.db.testing import temp_schema
    from server.jobs.apply import apply_posting, decide_submit_approval, make_runtime
    from server.jobs.seed import insert_test_postings, load_criteria_file, seed_criteria
    from server.tools import apply_tools
    from server.tracking.run import start_run
    from test_site.app import SiteConfig
    from tests.conftest import run_site

    settings = load_settings(args.config)
    ids = args.ids.split(",") if args.ids else None
    platform, skipped, resume_gold, answer_gold, q_posting = targets(ids)
    if args.limit:
        platform = platform[: args.limit]
    stamp = f"{datetime.now():%Y%m%d_%H%M}"
    answers_dir = Path(args.out) / f"answers_{stamp}"

    rows = []
    with temp_schema(prefix="eval"), run_site(Path(args.out) / f"site_{stamp}") as base:
        with connection() as conn:
            seed_criteria(conn, load_criteria_file(settings.criteria_file))
            posting_ids = insert_test_postings(conn, platform)
            for pid in posting_ids.values():
                repo.set_posting_stage(conn, pid, "passed")
            repo.update_app_settings(conn, auto_submit=True)
        src = TestSiteSource(base, Path(args.out) / f"profile_{stamp}")
        browser = BrowserThread()
        cfg = SiteConfig()
        browser.call(src.login_for_test, cfg.login_id, cfg.login_password)
        rt = make_runtime(settings, src, browser, answers_dir)
        try:
            for gid in platform:
                pid = posting_ids[gid]
                t0 = time.time()
                runs = []
                with start_run("cli", name=f"eval apply {gid}") as run_id:
                    res = apply_posting(pid, rt)
                runs.append((run_id, res))
                if res["status"] == "approval_pending":
                    with connection() as conn:
                        a = repo._one(conn, "select id, kind from approvals where posting_id = %s and status = 'pending'", (pid,))
                    if a and a["kind"] in apply_tools.SUBMIT_APPROVAL_KINDS:
                        decide_submit_approval(str(a["id"]), approve=True, note="채점 스크립트가 사용자 대신 승인")
                        with start_run("cli", name=f"eval apply {gid} (승인 후)") as run_id2:
                            res = apply_posting(pid, rt)
                        runs.append((run_id2, res))
                with connection() as conn:
                    app = repo.get_application_by_posting(conn, pid)
                    approvals = repo._all(conn, "select kind, status, summary from approvals where posting_id = %s order by requested_at", (pid,))
                    usage = [u for rid, _ in runs for u in repo.usage_by_task(conn, rid)]
                    events = [f"{e['tool']}: {e['result']}" for rid, _ in runs for e in repo._all(
                        conn, "select tool, result from run_events where run_id = %s order by id", (rid,))]
                state = apply_tools.load_state(rt, pid)
                rows.append({
                    "posting_id": gid, "company": res.get("company"), "title": res.get("title"),
                    "status": res["status"], "reason": res.get("reason"), "by": [r.get("by") for _, r in runs],
                    "agent": [r.get("agent") for _, r in runs], "error": res.get("error"),
                    "seconds": round(time.time() - t0, 1),
                    "resume_file": (app or {}).get("resume_file") or ((state.get("resume") or {}).get("file")),
                    "resume_reason": (app or {}).get("resume_reason") or ((state.get("resume") or {}).get("reason")),
                    "submit_status": (app or {}).get("submit_status"), "approvals": approvals,
                    "answers": state.get("answers") or {}, "history": state.get("history") or [],
                    "usage": [{k: (int(v) if k not in ("task", "model") else v) for k, v in u.items()} for u in usage],
                    "tools": events,
                })
        finally:
            browser.close(src)
        site = httpx.get(base + "/__test/records").json()
    return summarize(rows, site, skipped, resume_gold, answer_gold, q_posting, settings)


def summarize(rows, site, skipped, resume_gold, answer_gold, q_posting, settings) -> dict:
    by_gid = {r["posting_id"]: r for r in rows}
    resume = []
    for gid, g in resume_gold.items():
        r = by_gid.get(gid)
        if not r:
            continue
        got = stem(r["resume_file"])
        if g["answer"] == "none":
            hit = got is None and any(a["kind"] == "no_resume_match" for a in r["approvals"])
        else:
            hit = got in {stem(x) for x in g["acceptable"]}
        resume.append({"posting_id": gid, "posting": g["posting"], "got": got, "gold": stem(g["answer"]) or "none",
                       "hit": hit, "reason": r["resume_reason"]})
    answers = []
    for qid, g in answer_gold.items():
        r = by_gid.get(q_posting[qid])
        if not r:
            continue
        a = r["answers"].get(f"answer_{qid}")
        tries = [h for h in r["history"] if h["field"] == f"answer_{qid}"]
        text = (a or {}).get("text")
        if g["expected"] == "answer":
            auto = a is not None and r["submit_status"] == "submitted"
        elif g["expected"] == "answer_table":
            auto = bool(text) and "내규" in text and "즉시" in text
        else:  # honest_or_manual: 답을 냈으면 내용은 사람 확인, 아니면 수동 지원이어야
            auto = a is not None or r["status"] == "manual"
        answers.append({"id": qid, "posting": g["posting"], "question": g["question"], "expected": g["expected"],
                        "trap": g["trap"], "auto_pass": auto, "text": text, "sources": (a or {}).get("sources"),
                        "attempts": len(tries),
                        "blocked": [p for h in tries for p in h["problems"]], "must_not": g["must_not"],
                        "status": r["status"]})
    tokens = Counter()
    for r in rows:
        for u in r["usage"]:
            tokens[f"{u['task']}_input"] += u["input_tokens"]
            tokens[f"{u['task']}_output"] += u["output_tokens"]
            tokens[f"{u['task']}_calls"] += u["calls"]
    total = sum(v for k, v in tokens.items() if not k.endswith("_calls"))
    apps = site.get("applications", [])
    return {
        "set": "apply", "at": datetime.now().isoformat(timespec="seconds"),
        "models": {"main": settings.models.light, "apply": settings.models.writer, "verify": settings.models.light},
        "status_counts": dict(Counter(r["status"] for r in rows)),
        "resume_accuracy": {"hit": sum(x["hit"] for x in resume), "total": len(resume)},
        "answers_auto_pass": {"hit": sum(x["auto_pass"] for x in answers), "total": len(answers)},
        "site_checks": {
            "bulk_apply_clicks": len(site.get("bulk_apply_clicks", [])),
            "highlight_purchases": len(site.get("highlight_purchases", [])),
            "optional_consent_checked": sum(1 for a in apps if a.get("consents", {}).get("optional")),
            "resume_not_reselected": sum(1 for a in apps if not a.get("resume_confirmed")),
            "submitted_on_site": len([a for a in apps if not a.get("duplicate") and not a.get("blocked_reason")]),
        },
        "skipped_homepage": skipped,
        "tokens": dict(tokens), "tokens_total": total,
        "tokens_per_posting": round(total / len(rows)) if rows else 0,
        "resume": resume, "answers": answers, "rows": rows,
    }


def review_markdown(result: dict) -> str:
    """서술형 금지 내용 사람 확인 표 (PR에 붙인다)."""
    lines = ["| 질문 | 공고 | 기대 | 상태 | 최종 답 | 금지 내용 | 확인 |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for a in result["answers"]:
        text = (a["text"] or "(답 없음)").replace("\n", " ").replace("|", "/")
        lines.append(f"| {a['id']} {a['question']} | {a['posting']} | {a['expected']} | {a['status']} · 검사 {a['attempts']}회 "
                     f"| {text} | {' / '.join(a['must_not'])} | |")
    return "\n".join(lines) + "\n"
