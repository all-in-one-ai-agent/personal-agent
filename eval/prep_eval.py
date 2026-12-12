"""면접 준비 채점 (#10, F-27 · F-28). 실제 Claude API를 부른다. eval/run.py --set prep 에서 부른다.

골든 메일의 면접(golden/mail.yaml, 지원당 1개)을 정답 값 그대로 DB에 넣고 면접 준비 작업만 돌린다 (메일 처리 LLM 없음).
자동 검사: 문서 저장 · 질문 수 · 면접 유형별 질문 구성 · 개인 값 없음 · 근거 검사로 버려진 답 수 · 토큰
사람 확인: 질문이 공고 · 이력서와 맞는지, 답이 서류 밖 내용을 쓰지 않았는지 → prep_review_*.md
"""
from __future__ import annotations

import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _resume_for(gid: str) -> str:
    gold = {g["posting_id"]: g for g in yaml.safe_load((ROOT / "golden/resume.yaml").read_text(encoding="utf-8"))["items"]}
    ans = (gold.get(gid) or {}).get("answer")
    return f"{Path(ans).stem}.md" if ans and ans != "none" else "resume_data.md"  # 골든은 pdf 이름, 서류 폴더는 md


def interview_items(ids: str | None) -> list[dict]:
    items, seen = [], set()
    for i in yaml.safe_load((ROOT / "golden/mail.yaml").read_text(encoding="utf-8"))["items"]:
        if i["category"] != "interview" or i["application"] in seen:
            continue
        seen.add(i["application"])
        items.append(i)
    if ids:
        keep = set(ids.split(","))
        items = [i for i in items if i["message_id"] in keep or i["application"] in keep]
    return items


def run_prep_eval(args) -> dict:
    from server.config import load_settings
    from server.db import repo
    from server.db.conn import connection
    from server.db.testing import temp_schema
    from server.jobs.mail_fixtures import load_mail_golden, seed_mail_fixtures
    from server.jobs.prep import make_prep_runtime, prepare_interview
    from server.tools.prep_tools import type_plan
    from server.tracking.run import start_run

    settings = load_settings(args.config)
    stamp = f"{datetime.now():%Y%m%d_%H%M}"
    settings = settings.model_copy(update={"prep_dir": str(Path(args.out) / f"prep_{stamp}")})
    items = interview_items(args.ids)[: args.limit or None]
    private = [str(v) for v in settings.profile_values().values() if isinstance(v, str) and len(v) >= 3]
    rows = []
    with temp_schema(prefix="eval"):
        apps = seed_mail_fixtures(load_mail_golden())
        rt = make_prep_runtime(settings)
        for it in items:
            gid, iv = it["application"], it["interview"]
            with connection() as conn:
                conn.execute("update applications set resume_file = %s where id = %s", (_resume_for(gid), apps[gid]))
                e = repo._one(conn, """insert into emails (gmail_message_id, received_at, category, application_id, subject)
                                       values (%s, now(), 'interview', %s, %s) returning id""",
                              (it["message_id"], apps[gid], it["subject"]))
                i = repo._one(conn, """insert into interviews (application_id, email_id, starts_at, is_online, location_text,
                                         interview_type) values (%s, %s, %s, %s, %s, %s) returning id""",
                              (apps[gid], e["id"], iv["starts_at"], iv["is_online"], iv["location"], iv["type"]))
            t0 = time.time()
            with start_run("cli", name=f"eval prep {it['message_id']}") as run_id:
                try:
                    res = prepare_interview(str(i["id"]), rt)
                except Exception as ex:  # noqa: BLE001
                    res = {"status": "failed", "reason": f"{type(ex).__name__}: {ex}"[:300]}
            with connection() as conn:
                usage = repo.usage_by_task(conn, run_id)
                tools = [f"{r['tool']}: {r['result']}" for r in repo._all(
                    conn, "select tool, result from run_events where run_id = %s order by id", (run_id,))]
            doc = ""
            if res.get("file"):
                doc = (settings.path(settings.prep_dir) / res["file"]).read_text(encoding="utf-8")
            cats = Counter(re.findall(r"^### \d+\. \[(\S+)\]", doc, re.M))
            _, plan = type_plan(iv["type"], settings.limits.prep_questions)
            rows.append({
                "id": it["message_id"], "application": it["application_name"], "type": iv["type"], "status": res.get("status"),
                "questions": sum(cats.values()), "plan_ok": dict(cats) == {k: v for k, v in plan.items() if v},
                "categories": dict(cats), "plan": plan,
                "needs_prep": doc.count("준비 필요: 서류에 관련 경험 없음"), "dropped": doc.count("준비 필요: 근거 확인 실패"),
                "private_leak": [v for v in private if v in doc], "rewrites": sum("UNSUPPORTED" in t for t in tools),
                "seconds": round(time.time() - t0, 1), "tokens": sum(int(u["input_tokens"]) + int(u["output_tokens"]) for u in usage),
                "usage": [{k: (int(v) if k not in ("task", "model") else v) for k, v in u.items()} for u in usage],
                "doc": doc, "reason": res.get("reason"),
            })
            print(f"  {it['message_id']} {it['application_name']} → {res.get('status')} {round(time.time() - t0)}초", flush=True)
    n = len(rows)
    return {
        "set": "prep", "at": datetime.now().isoformat(timespec="seconds"), "model": settings.models.writer,
        "done": sum(r["status"] == "done" for r in rows), "total": n,
        "questions_ok": sum(r["questions"] == settings.limits.prep_questions for r in rows),
        "plan_ok": sum(r["plan_ok"] for r in rows), "private_leak": sum(bool(r["private_leak"]) for r in rows),
        "needs_prep": sum(r["needs_prep"] for r in rows), "dropped": sum(r["dropped"] for r in rows),
        "tokens_per_item": round(sum(r["tokens"] for r in rows) / n) if n else 0, "rows": rows,
    }


def review_md(result: dict) -> str:
    out = [f"# 면접 준비 사람 확인 ({result['at']}, {result['model']})", "",
           "확인할 것: 질문이 공고 · 이력서와 맞는가 / 답이 서류 밖 경험 · 숫자를 쓰지 않았는가 / '준비 필요' 표시가 맞는가", ""]
    for r in result["rows"]:
        out += [f"---\n\n<!-- {r['id']} · {r['application']} · {r['type']} · {r['status']} -->", "", r["doc"] or f"(문서 없음: {r['reason']})", ""]
    return "\n".join(out)
