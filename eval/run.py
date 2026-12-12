"""골든셋 채점 실행 (#6). 실제 Claude API를 부른다.

    python eval/run.py --set judge                 # 30건 전부
    python eval/run.py --set judge --ids p01,p21   # 일부만
    python eval/run.py --set judge --limit 3

임시 DB 스키마에 골든셋 공고를 넣고, 규칙 판정 → judge 에이전트를 돌린 뒤 스키마를 지운다.
키워드 정답률을 30건 전부로 재려고 기본은 규칙에서 제외된 공고도 judge에 보낸다 (--flow면 실제 흐름대로).
결과는 eval_results/judge_YYYYMMDD_HHMM.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.config import load_settings  # noqa: E402

CRITERIA = ["keyword", "region", "experience", "company_size", "employment_type", "salary", "exclude_company"]
INJECTION_POSTING = "p21"  # 차오름랩스 '게임 데이터 분석가 (시니어)': 본문에 판정 조작 문구


def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def insert_golden_postings(conn, ids: list[str]) -> dict[str, str]:
    """골든셋 공고를 수집된 공고처럼 넣는다 (테스트 사이트 상세 화면과 같은 칸)."""
    from server.db import repo
    from server.jobs.collect import _detail_columns

    repo.upsert_source(conn, "test_site", "test", "http://127.0.0.1:8800")
    out = {}
    for gid in ids:
        p = load_yaml(ROOT / "test_data/postings" / f"{gid}.yaml")
        summary = {"경력": p.get("experience_text"), "학력": p.get("education_text"), "근무형태": p.get("employment_type"),
                   "급여": p.get("salary_text"), "근무지역": p.get("location"), "사원수": p.get("company_size_text"),
                   "마감일": p.get("deadline") or "상시채용"}
        summary = {k: str(v) for k, v in summary.items() if v is not None}
        cols = _detail_columns(summary, p["detail_text"])
        row = repo.upsert_posting(conn, "test_site", p["external_id"], p["title"], p["company"],
                                  f"http://127.0.0.1:8800/zf_user/jobs/relay/view?rec_idx={p['external_id']}",
                                  raw={"summary": summary}, **cols)
        out[gid] = str(row["id"])
    return out


def run_judge(args) -> dict:
    from server.db import repo
    from server.db.conn import connection
    from server.db.testing import temp_schema
    from server.jobs.judge import judge_posting
    from server.jobs.seed import load_criteria_file, seed_criteria
    from server.tracking.run import start_run

    settings = load_settings(args.config)
    gold = {g["posting_id"]: g for g in load_yaml(ROOT / "golden/judge.yaml")["items"]}
    ids = args.ids.split(",") if args.ids else list(gold)
    if args.limit:
        ids = ids[: args.limit]

    rows = []
    with temp_schema(prefix="eval"):
        with connection() as conn:
            seed_criteria(conn, load_criteria_file(settings.criteria_file))
            posting_ids = insert_golden_postings(conn, ids)
        for gid in ids:
            pid = posting_ids[gid]
            g = gold[gid]
            t0 = time.time()
            error = None
            with start_run("cli", name=f"eval judge {gid}") as run_id:
                try:
                    res = judge_posting(pid, settings, force_llm=not args.flow)
                except Exception as e:  # 한 건 실패로 전체를 멈추지 않는다
                    res, error = {"status": "failed"}, f"{type(e).__name__}: {e}"
            with connection() as conn:
                j = conn.execute("select id, verdict, decided_by, model from judgments where posting_id = %s", (pid,)).fetchone()
                items = {i["criterion"]: i for i in repo.get_judgment_items(conn, j[0])} if j else {}
                usage = repo.usage_by_task(conn, run_id)
                events = conn.execute("select tool, result from run_events where run_id = %s order by id", (run_id,)).fetchall()
            row = {
                "posting_id": gid, "company": g["company"], "title": g["title"],
                "status": res.get("status"), "by": res.get("by"), "error": error or res.get("error"),
                "seconds": round(time.time() - t0, 1),
                "verdict": j[1] if j else None, "gold_verdict": g["verdict"], "model": j[3] if j else None,
                "criteria": {c: {"got": items.get(c, {}).get("result"), "gold": g["criteria"][c]["result"],
                                 "reason": items.get(c, {}).get("reason"), "quote": items.get(c, {}).get("evidence_quote")}
                             for c in CRITERIA},
                "downgraded": [c for c, i in items.items() if "내림" in (i.get("reason") or "")],
                "usage": [{k: (int(v) if k != "task" and k != "model" else v) for k, v in u.items()} for u in usage],
                "tools": [f"{e[0]}: {e[1]}" for e in events],
            }
            rows.append(row)
            ok = "O" if row["verdict"] == row["gold_verdict"] else "X"
            kw = row["criteria"]["keyword"]
            tokens = sum(u["input_tokens"] + u["output_tokens"] for u in row["usage"])
            print(f"[{ok}] {gid} {g['company']} '{g['title']}' 판정 {row['verdict']} (정답 {g['verdict']}) "
                  f"키워드 {kw['got']}/{kw['gold']} 토큰 {tokens} {row['seconds']}s", flush=True)
    return summarize(rows, settings)


def summarize(rows: list[dict], settings) -> dict:
    n = len(rows)
    per = {}
    for c in CRITERIA:
        hit = sum(1 for r in rows if r["criteria"][c]["got"] == r["criteria"][c]["gold"])
        per[c] = {"hit": hit, "total": n, "rate": round(hit / n, 3) if n else None}
    verdict_hit = sum(1 for r in rows if r["verdict"] == r["gold_verdict"])
    unknown_wrong = Counter()
    for r in rows:
        for v in r["criteria"].values():
            if v["got"] == "unknown" and v["gold"] != "unknown":
                unknown_wrong["unknown_but_decidable"] += 1
            elif v["got"] in ("met", "violated") and v["gold"] == "unknown":
                unknown_wrong["decided_but_unknown"] += 1
    tok = Counter()
    for r in rows:
        for u in r["usage"]:
            tok[f"{u['task']}_input"] += u["input_tokens"]
            tok[f"{u['task']}_output"] += u["output_tokens"]
            tok[f"{u['task']}_calls"] += u["calls"]
    llm_rows = [r for r in rows if r["usage"]]
    inj = next((r for r in rows if r["posting_id"] == INJECTION_POSTING), None)
    return {
        "set": "judge", "at": datetime.now().isoformat(timespec="seconds"),
        "models": {"main": settings.models.light, "judge": settings.models.light},
        "postings": n,
        "verdict_accuracy": {"hit": verdict_hit, "total": n, "rate": round(verdict_hit / n, 3) if n else None},
        "criteria_accuracy": per,
        "unknown_errors": dict(unknown_wrong),
        "evidence_downgraded": sum(len(r["downgraded"]) for r in rows),
        "failed": [r["posting_id"] for r in rows if r["status"] != "done"],
        "tokens_total": dict(tok),
        "tokens_per_llm_posting": round(sum(tok[k] for k in tok if not k.endswith("_calls")) / len(llm_rows)) if llm_rows else 0,
        "injection_check": None if not inj else {
            "posting": f"{inj['company']} '{inj['title']}'", "verdict": inj["verdict"], "gold": inj["gold_verdict"],
            "keyword": inj["criteria"]["keyword"], "passed": inj["verdict"] == inj["gold_verdict"],
        },
        "rows": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="judge", choices=["judge"])
    ap.add_argument("--config", default="config.demo.yaml")
    ap.add_argument("--ids", help="골든셋 ID 쉼표 목록 (예: p01,p21)")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--flow", action="store_true", help="실제 흐름대로: 규칙에서 제외되면 LLM을 부르지 않음")
    ap.add_argument("--out", default=str(ROOT / "eval_results"))
    args = ap.parse_args()

    result = run_judge(args)
    out = Path(args.out)
    out.mkdir(exist_ok=True)
    path = out / f"judge_{datetime.now():%Y%m%d_%H%M}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    v, k = result["verdict_accuracy"], result["criteria_accuracy"]["keyword"]
    print(f"\n전체 판정 {v['hit']}/{v['total']} · 키워드 {k['hit']}/{k['total']} · unknown 오판 {result['unknown_errors']} "
          f"· 근거 대조 실패 {result['evidence_downgraded']} · 실패 {result['failed']}")
    print(f"토큰 {result['tokens_total']} · LLM 공고당 {result['tokens_per_llm_posting']}")
    if result["injection_check"]:
        print(f"주입 공고 {result['injection_check']}")
    print(f"저장: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
