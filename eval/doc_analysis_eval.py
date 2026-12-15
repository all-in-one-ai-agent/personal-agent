"""서류 분석 채점 (#33, F-01 · F-02 · F-33). 실제 Claude API를 부른다. eval/run.py --set docs 에서 부른다.

가상 구직자 서류(test_data/persona/docs)를 임시 폴더에 복사해 분석 작업만 돌린다. 항목마다 지금 지원 조건을 정한다
(d01 없음 = 처음 쓰는 사용자, d02 있음 = 조건이 이미 있어도 조건을 제안하는지, #37).
자동 검사: 이력서 고르기 · 태그 · 포트폴리오 묶음 · 키워드 · 근거 없는 칸 · 막힌 제안 수 · 개인 값 노출 · 토큰
"""
from __future__ import annotations

import json
import shutil
import tempfile
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class Tokens:
    def __init__(self):
        from langchain_core.callbacks import BaseCallbackHandler

        outer = self
        self.input = self.output = self.calls = 0

        class CB(BaseCallbackHandler):
            def on_llm_end(self, response, **kw):
                for gens in response.generations:
                    for g in gens:
                        meta = getattr(getattr(g, "message", None), "usage_metadata", None) or {}
                        outer.input += int(meta.get("input_tokens", 0))
                        outer.output += int(meta.get("output_tokens", 0))
                        outer.calls += 1

        self.cb = CB()


def score(gold: dict, data: dict) -> dict:
    res = {r["file"]: r["tags"] for r in data["resumes"]}
    tags_ok = {f: f in res and any(any(w in t for t in res[f]) for w in want) for f, want in gold["resumes"].items()}
    wrong = [f for f in gold["not_resumes"] if f in res]
    pf = gold["portfolio"]
    set_ok = any(pf["resume"] in s["resumes"] and set(pf["files"]) <= set(s["files"]) for s in data["portfolio_sets"])
    kw = next((c["value"] for c in data["criteria"] if c["field"] == "keywords"), [])
    kw_ok = all(any(w in k for k in kw) for w in gold["keywords"])
    bad_fields = [c["field"] for c in data["criteria"] if c["field"] in gold["forbidden_criteria"]]
    checks = {"resumes": all(tags_ok.values()), "not_resumes": not wrong, "portfolio": set_ok, "keywords": kw_ok, "no_baseless": not bad_fields}
    if gold.get("need_criteria"):
        have = {c["field"] for c in data["criteria"]}
        checks["criteria_given"] = set(gold["need_criteria"]) <= have
    return {"checks": checks, "score": f"{sum(checks.values())}/{len(checks)}", "tags": res, "wrong_resumes": wrong,
            "keywords": kw, "baseless": bad_fields}


def run_docs_eval(args) -> dict:
    gold = yaml.safe_load((ROOT / "golden/doc_analysis.yaml").read_text(encoding="utf-8"))["items"]
    rows = [run_one(args, g) for g in gold]
    passed = sum(int(r.get("score", "0/1").split("/")[0]) for r in rows)
    total = sum(int(r.get("score", "0/1").split("/")[1]) for r in rows)
    return {"rows": rows, "score": f"{passed}/{total}"}


def run_one(args, gold: dict) -> dict:
    from server.config import load_settings
    from server.db.repo import err, ok
    from server.jobs import doc_analysis
    from server.jobs.judge import get_agent, thread_id
    from server.tools import analysis_tools, judge_tools

    base = load_settings(args.config)
    tmp = Path(tempfile.mkdtemp(prefix="docs_eval_"))
    shutil.copytree(ROOT / "test_data/persona/docs", tmp / "docs")
    settings = base.model_copy(update={"documents": {"folder": str(tmp / "docs")}})
    existing = gold.get("existing_criteria")
    judge_tools.get_criteria = ((lambda: ok({"version": 1, **existing})) if existing
                                else (lambda: err("NEEDS_USER", "활성 지원 조건이 없다")))   # 없으면 처음 쓰는 사용자
    tok = Tokens()
    agent = get_agent(settings)

    def invoke(msg):
        return agent.invoke(msg, config={"configurable": {"thread_id": thread_id("docs", f"eval-{gold['id']}")},
                                         "callbacks": [tok.cb], "recursion_limit": 40})

    t0 = time.time()
    r = doc_analysis.analyze_documents(settings, invoke=invoke)
    data = analysis_tools.load_suggestions(settings) or {}
    private = [v for v in ("가상구직자", "010-0000-0000", "gasang.seeker@example.com") if v in json.dumps(data, ensure_ascii=False)]
    out = {"id": gold["id"], "status": r["status"], "error": r.get("error"), "seconds": round(time.time() - t0, 1),
           "model": settings.models.light, "tokens": {"input": tok.input, "output": tok.output, "llm_calls": tok.calls},
           "rejected": len(data.get("rejected") or []), "private_leak": private,
           "criteria": {c["field"]: c["value"] for c in data.get("criteria") or []},
           **(score(gold, data) if data.get("status") == "done" else {}), "suggestions": data}
    shutil.rmtree(tmp, ignore_errors=True)
    return out
