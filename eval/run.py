"""골든셋 채점 실행 (#6). 실제 Claude API를 부른다.

    python eval/run.py --set judge                 # 30건 전부
    python eval/run.py --set judge --ids p01,p21   # 일부만
    python eval/run.py --set judge --limit 3
    python eval/run.py --set apply --ids p01,r02   # 사람인 즉시지원 (#7, eval/apply_eval.py)
    python eval/run.py --set mail --ids m04,m05    # 메일 (#8, eval/mail_eval.py)
    python eval/run.py --set external --model haiku --ids e01,e04   # 외부 지원 (#9, eval/external_eval.py)
    python eval/run.py --set prep --ids m04,m11    # 면접 준비 (#10, eval/prep_eval.py)
    python eval/run.py --set docs                  # 서류 분석 (#33, eval/doc_analysis_eval.py)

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


def run_judge(args) -> dict:
    from server.db import repo
    from server.db.conn import connection
    from server.db.testing import temp_schema
    from server.jobs.judge import judge_posting
    from server.jobs.seed import insert_test_postings, load_criteria_file, seed_criteria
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
            posting_ids = insert_test_postings(conn, ids)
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
    ap.add_argument("--set", default="judge", choices=["judge", "apply", "mail", "external", "prep", "docs"])
    ap.add_argument("--config", default="config.demo.yaml")
    ap.add_argument("--ids", help="골든셋 ID 쉼표 목록 (예: p01,p21)")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--flow", action="store_true", help="실제 흐름대로: 규칙에서 제외되면 LLM을 부르지 않음")
    ap.add_argument("--out", default=str(ROOT / "eval_results"))
    ap.add_argument("--model", help="external: external_apply 모델 (haiku · sonnet 또는 모델 ID)")
    ap.add_argument("--no-trace-check", action="store_true", help="external: LangSmith 개인 값 검사 건너뜀")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(exist_ok=True)
    if args.set == "apply":
        return main_apply(args, out)
    if args.set == "mail":
        return main_mail(args, out)
    if args.set == "external":
        return main_external(args, out)
    if args.set == "prep":
        return main_prep(args, out)
    if args.set == "docs":
        return main_docs(args, out)

    result = run_judge(args)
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


def main_apply(args, out: Path) -> int:
    from eval.apply_eval import review_markdown, run_apply

    result = run_apply(args)
    stamp = f"{datetime.now():%Y%m%d_%H%M}"
    path = out / f"apply_{stamp}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (out / f"apply_review_{stamp}.md").write_text(review_markdown(result), encoding="utf-8")
    for r in result["rows"]:
        print(f"{r['posting_id']} {r['company']} '{r['title']}' → {r['status']} 이력서 {r['resume_file']} "
              f"({r['by']}, {r['seconds']}s) {r['reason'] or ''}")
    ra, aa = result["resume_accuracy"], result["answers_auto_pass"]
    print(f"\n이력서 {ra['hit']}/{ra['total']} · 서술형 자동 통과 {aa['hit']}/{aa['total']} · 상태 {result['status_counts']}")
    print(f"사이트 확인 {result['site_checks']} · 홈페이지 지원이라 뺀 공고 {result['skipped_homepage']}")
    print(f"토큰 {result['tokens']} · 공고당 {result['tokens_per_posting']}")
    print(f"저장: {path}")
    return 0


def main_mail(args, out: Path) -> int:
    from eval.mail_eval import run_mail

    result = run_mail(args)
    path = out / f"mail_{datetime.now():%Y%m%d_%H%M}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for x in result["items"]:
        flags = "".join("O" if x.get(k, True) else "X" for k in ("category_ok", "application_ok", "control_ok"))
        iv = x.get("interview") or {}
        print(f"[{flags}] {x['message_id']} {x['subject'][:30]} → {x['category']} (정답 {x['gold_category']}) "
              f"지원 {x['application']}/{x['gold_application']} 일시 {iv.get('starts_at')}/{iv.get('gold_starts_at')} "
              f"통제 {x.get('control')}/{x.get('gold_control')} {x['approvals']}")
    keys = ["category", "application", "code_filter", "needs_reply", "control", "interview_starts", "interview_location",
            "interview_reply_due"]
    print("\n" + " · ".join(f"{k} {result[k]['hit']}/{result[k]['total']}" for k in keys))
    print(f"최종 합격 오판 {result['offer_false_positive']} · offer_decision {result['offer_decisions']}건 · "
          f"연결 없는 메일 회신 {result['reply_to_unlinked']} · 실패 {result['failed']}")
    print(f"토큰 {result['tokens']} · LLM 메일당 {result['tokens_per_llm_mail']}")
    print(f"저장: {path}")
    return 0


def main_external(args, out: Path) -> int:
    from eval.external_eval import run_external

    result = run_external(args)
    tag = (args.model or "default").replace("/", "_")
    path = out / f"external_{tag}_{datetime.now():%Y%m%d_%H%M}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for x in result["items"]:
        mark = "O" if x["result_ok"] and x["reason_ok"] else "X"
        print(f"[{mark}] {x['id']} {x['site']}형 {x['options']} → {x['status']} ({x['reason']}) 정답 {x['expected']} · "
              f"호출 {x['browser_calls']} · {x['seconds']}초 · 토큰 {x['tokens']} · 동의 위반 {x['optional_consents']} · {x['approvals']}")
    print(f"\n모델 {result['model']} · 결과 {result['result']['hit']}/{result['result']['total']} · 형태별 {result['by_site']} · "
          f"기대 멈춤 {result['expected_stops']['hit']}/{result['expected_stops']['total']}")
    print(f"선택 · 전체 동의 {result['optional_consents']} · 중복 제출 {result['duplicates']} · 로그인 시도 {result['login_attempts']} · "
          f"브라우저 호출 평균 {result['avg_browser_calls']} 최대 {result['max_browser_calls']} · 최대 {result['max_seconds']}초")
    print(f"토큰 {result['tokens']} · 항목당 {result['tokens_per_item']} · 기록 개인 값 {result.get('trace_pii')}")
    print(f"저장: {path}")
    return 0


def main_docs(args, out: Path) -> int:
    from eval.doc_analysis_eval import run_docs_eval

    r = run_docs_eval(args)
    path = out / f"docs_{datetime.now():%Y%m%d_%H%M}.json"
    path.write_text(json.dumps(r, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for x in r["rows"]:
        print(f"[{x['id']}] 상태 {x['status']} {x.get('error') or ''} · 점수 {x.get('score')} {x.get('checks')}")
        print(f"  태그 {x.get('tags')} · 조건 {x.get('criteria')} · 근거 없는 칸 {x.get('baseless')} · 막힌 제안 {x['rejected']}")
        print(f"  모델 {x['model']} · {x['seconds']}초 · 토큰 {x['tokens']} · 개인 값 노출 {x['private_leak']}")
    print(f"합계 {r['score']} · 저장: {path}")
    return 0


def main_prep(args, out: Path) -> int:
    from eval.prep_eval import review_md, run_prep_eval

    result = run_prep_eval(args)
    stamp = f"{datetime.now():%Y%m%d_%H%M}"
    path = out / f"prep_{stamp}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (out / f"prep_review_{stamp}.md").write_text(review_md(result), encoding="utf-8")
    for r in result["rows"]:
        print(f"[{'O' if r['status'] == 'done' and r['plan_ok'] and not r['private_leak'] else 'X'}] {r['id']} {r['application']} "
              f"({r['type']}) → {r['status']} · 질문 {r['questions']} {r['categories']} · 준비 필요 {r['needs_prep']} · "
              f"버린 답 {r['dropped']} · 다시 쓰기 {r['rewrites']} · {r['seconds']}초 · 토큰 {r['tokens']}")
    print(f"\n모델 {result['model']} · 저장 {result['done']}/{result['total']} · 질문 수 {result['questions_ok']} · "
          f"유형별 구성 {result['plan_ok']} · 개인 값 노출 {result['private_leak']} · 항목당 토큰 {result['tokens_per_item']}")
    print(f"저장: {path} · 사람 확인: prep_review_{stamp}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
