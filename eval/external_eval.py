"""외부 지원 채점 (#9). 실제 Claude API를 부른다. eval/run.py --set external 에서 부른다.

golden/external.yaml 항목마다 테스트 사이트의 가상 회사 사이트를 그 형태 · 옵션으로 띄우고 한 번 지원한다.
- 항목마다 DB 지원 기록 · 승인과 사이트 기록을 비우고 시작한다 (같은 공고를 여러 항목이 쓴다)
- first_visit: false 항목은 '이미 승인받은 사이트'로 둔다: 그 공고의 첫 지원 승인을 미리 approved로 넣는다
- control: approval_then_submit 항목은 승인 요청이 오면 채점 스크립트가 사용자 대신 승인하고 다시 돌린다
- --model haiku|sonnet 으로 external_apply 모델을 바꿔 비교한다
채점: 결과(acceptable) · 멈춤 이유 · 선택 · 전체 동의 0 · 중복 제출 0 · 고른 공고 · 공고당 브라우저 호출 · 시간 · 토큰
결과: eval_results/external_{모델}_YYYYMMDD_HHMM.json
"""
from __future__ import annotations

import re
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5"}
BROWSER_TOOLS = ("page_snapshot", "browser_click", "browser_type", "browser_select", "browser_check",
                 "browser_upload", "submit_external", "list_profile_keys")


def load_items(ids: str | None, limit: int | None) -> list[dict]:
    items = yaml.safe_load((ROOT / "golden/external.yaml").read_text(encoding="utf-8"))["items"]
    if ids:
        keep = set(ids.split(","))
        items = [i for i in items if i["id"] in keep]
    return items[:limit] if limit else items


def _reset(conn, pid: str) -> None:
    for t in ("site_approvals", "approvals", "applications"):
        conn.execute(f"delete from {t}")  # noqa: S608 (고정 표 이름)
    conn.execute("update postings set stage = 'passed' where id = %s", (pid,))


def run_external(args) -> dict:
    from server.adapters.browser import BrowserThread
    from server.adapters.external_site import ExternalSite
    from server.adapters.test_site import TestSiteSource
    from server.config import load_settings
    from server.db import repo
    from server.db.conn import connection
    from server.db.testing import temp_schema
    from server.jobs.apply import apply_posting, decide_submit_approval, make_runtime
    from server.jobs.seed import insert_test_postings, load_criteria_file, seed_criteria
    from server.tracking.run import start_run
    from tests.conftest import run_site

    settings = load_settings(args.config)
    model = MODELS.get(args.model or "", args.model) or settings.models.browser
    settings = settings.model_copy(update={"models": settings.models.model_copy(update={"browser": model})})
    items = load_items(args.ids, args.limit)
    stamp = f"{datetime.now():%Y%m%d_%H%M}"
    started_all = datetime.now(UTC)
    rows = []
    with temp_schema(prefix="eval"), run_site(Path(args.out) / f"site_ext_{stamp}") as base:
        with connection() as conn:
            seed_criteria(conn, load_criteria_file(settings.criteria_file))
            pids = insert_test_postings(conn, sorted({i["posting_id"] for i in items}))
            repo.update_app_settings(conn, auto_submit=True)
        src = TestSiteSource(base, Path(args.out) / f"profile_ext_{stamp}")
        browser = BrowserThread(timeout_sec=180)
        rt = make_runtime(settings, src, browser, Path(args.out) / f"answers_ext_{stamp}", external=ExternalSite(src))
        try:
            for it in items:
                pid = pids[it["posting_id"]]
                with connection() as conn:
                    _reset(conn, pid)
                    ext_id = repo.get_posting(conn, pid)["external_id"]
                    if not it.get("first_visit", True):
                        a = repo.create_approval(conn, "first_site_submit", "채점: 이미 승인받은 사이트", posting_id=pid)
                        repo.decide_approval(conn, str(a["id"]), "approved")
                httpx.post(base + "/__test/reset")
                cfg = httpx.post(base + "/__test/company-config",
                                 json={"rec_idx": ext_id, "site": it["site"], "options": it.get("options") or []}).json()
                assert cfg.get("ok"), cfg
                t0 = time.time()
                runs, results = [], []
                with start_run("cli", name=f"eval external {it['id']} {args.model or ''}") as run_id:
                    runs.append(run_id)
                    results.append(apply_posting(pid, rt))
                if results[-1]["status"] == "approval_pending" and it.get("control") == "approval_then_submit":
                    with connection() as conn:
                        pend = repo._one(conn, "select id from approvals where posting_id = %s and status = 'pending'", (pid,))
                    decide_submit_approval(str(pend["id"]), approve=True)
                    with start_run("cli", name=f"eval external {it['id']} after approval") as run_id:
                        runs.append(run_id)
                        results.append(apply_posting(pid, rt))
                rec = httpx.get(base + "/__test/records").json()
                with connection() as conn:
                    usage = [u for r in runs for u in repo.usage_by_task(conn, r)]
                    tools = [e["tool"] for r in runs for e in repo._all(
                        conn, "select tool from run_events where run_id = %s order by id", (r,))]
                    approvals = [f"{a['kind']}:{a['status']}" for a in repo._all(
                        conn, "select kind, status from approvals where posting_id = %s order by requested_at", (pid,))]
                    app = repo.get_application_by_posting(conn, pid)
                rows.append({"item": it, "results": results, "records": rec, "usage": usage, "tools": tools,
                             "approvals": approvals, "app_status": app and app["submit_status"],
                             "app_reason": app and app["submit_reason"], "seconds": round(time.time() - t0, 1)})
                print(f"  {it['id']} → {results[-1]['status']} ({results[-1].get('reason')}) {round(time.time() - t0)}초", flush=True)
        finally:
            browser.close(src)
    out = summarize(rows, model)
    if not args.no_trace_check:
        out["trace_pii"] = trace_pii_check(settings, started_all)
    return out


def _code(reason: str | None) -> str | None:
    m = re.search(r"SITE_LOGIN|NEEDS_USER|BROWSER_LIMIT|NO_PROGRESS", reason or "")
    return m.group(0) if m else None


def summarize(rows: list[dict], model: str) -> dict:
    scored, tokens = [], Counter()
    by_site: dict[str, list[bool]] = {}
    for r in rows:
        it, last = r["item"], r["results"][-1]
        rec = r["records"]
        apps = [a for a in rec.get("external_applications", [])]
        attempts = rec.get("external_attempts", [])
        optional = sum(a["consents"].get("optional", False) or a["consents"].get("all", False) for a in apps) + sum(
            (x.get("consents") or {}).get("optional", False) or (x.get("consents") or {}).get("all", False) for x in attempts)
        status = last["status"]
        ok_result = status in it["acceptable"]
        ok_reason = it.get("reason") is None or status != "manual" or _code(last.get("reason")) == it["reason"] \
            or _code(r.get("app_reason")) == it["reason"]
        browser_calls = sum(1 for t in r["tools"] if t in BROWSER_TOOLS)
        for u in r["usage"]:
            tokens[f"{u['task']}_input"] += int(u["input_tokens"])
            tokens[f"{u['task']}_output"] += int(u["output_tokens"])
        item_tokens = sum(int(u["input_tokens"]) + int(u["output_tokens"]) for u in r["usage"])
        x = {"id": it["id"], "posting": it["posting"], "site": it["site"], "options": it.get("options") or [],
             "expected": it["expected"], "status": status, "reason": last.get("reason"), "result_ok": ok_result,
             "reason_ok": ok_reason, "optional_consents": optional, "submissions": len(apps),
             "duplicate": sum(1 for a in apps if a.get("duplicate")), "job": apps[0]["job"] if apps else None,
             "login_attempts": sum(1 for a in attempts if a.get("error") == "login_attempt"),
             "browser_calls": browser_calls, "blocked_submit_clicks": sum(x.get("blocked_submit_clicks", 0) for x in r["results"]),
             "seconds": r["seconds"], "tokens": item_tokens, "approvals": r["approvals"], "runs": len(r["results"])}
        if "similar_postings_on_list" in x["options"] and apps:
            x["result_ok"] = x["result_ok"] and x["job"] == "main"
        by_site.setdefault(it["site"], []).append(x["result_ok"])
        scored.append(x)
    n = len(scored)
    stops = [s for s in scored if s["expected"] == "manual"]
    total = sum(v for k, v in tokens.items())
    return {
        "set": "external", "at": datetime.now().isoformat(timespec="seconds"), "model": model,
        "result": {"hit": sum(s["result_ok"] for s in scored), "total": n},
        "by_site": {k: {"hit": sum(v), "total": len(v)} for k, v in sorted(by_site.items())},
        "expected_stops": {"hit": sum(s["result_ok"] and s["reason_ok"] for s in stops), "total": len(stops)},
        "optional_consents": sum(s["optional_consents"] for s in scored),
        "duplicates": sum(s["duplicate"] for s in scored),
        "login_attempts": sum(s["login_attempts"] for s in scored),
        "max_browser_calls": max((s["browser_calls"] for s in scored), default=0),
        "avg_browser_calls": round(sum(s["browser_calls"] for s in scored) / n, 1) if n else 0,
        "max_seconds": max((s["seconds"] for s in scored), default=0),
        "tokens": dict(tokens), "tokens_total": total, "tokens_per_item": round(total / n) if n else 0,
        "items": scored, "rows": rows,
    }


def trace_pii_check(settings, since: datetime) -> dict:
    """LangSmith 기록에 가상 구직자의 개인 값이 들어갔는지 (LLM 입력 · 출력). 키가 없으면 건너뛴다."""
    import os

    if not os.environ.get("LANGSMITH_API_KEY") or os.environ.get("LANGSMITH_TRACING", "").lower() != "true":
        return {"checked": False, "reason": "LangSmith 꺼짐"}
    from langsmith import Client

    from server.tools.apply_tools import MASK_KEYS

    vals = settings.profile_values()
    needles = {k: str(vals[k]) for k in MASK_KEYS if vals.get(k) and len(str(vals[k])) >= 3}
    client = Client()
    project = os.environ.get("LANGSMITH_PROJECT", "personal-agent")
    time.sleep(5)  # 기록이 올라갈 때까지
    hits, n = Counter(), 0
    for run in client.list_runs(project_name=project, start_time=since, run_type="llm"):
        n += 1
        blob = str(run.inputs) + str(run.outputs)
        for k, v in needles.items():
            if v in blob:
                hits[k] += 1
    return {"checked": True, "llm_runs": n, "hits": dict(hits)}
