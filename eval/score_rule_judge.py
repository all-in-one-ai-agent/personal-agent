"""규칙 판정 채점: golden/judge.yaml의 규칙 조건 6개 × 공고 30건을 rule_judge 결과와 비교한다 (#5 완료 기준).

    python eval/score_rule_judge.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.jobs.parse import parse_company_size  # noqa: E402
from server.jobs.rule_judge import RULE_CRITERIA, rule_judge  # noqa: E402


def load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def posting_input(p: dict) -> dict:
    return {**p, "company_size": parse_company_size(p.get("company_size_text"))}


def score() -> tuple[int, int, list[str]]:
    criteria = load(ROOT / "test_data/persona/criteria.yaml")
    gold = load(ROOT / "golden/judge.yaml")["items"]
    total = hit = 0
    misses = []
    for g in gold:
        post = load(ROOT / "test_data/postings" / f"{g['posting_id']}.yaml")
        got = {i["criterion"]: i for i in rule_judge(posting_input(post), criteria)["items"]}
        for c in RULE_CRITERIA:
            total += 1
            want = g["criteria"][c]["result"]
            if got[c]["result"] == want:
                hit += 1
            else:
                misses.append(f"{g['posting_id']} {g['company']} '{g['title']}' {c}: 정답 {want}, 규칙 {got[c]['result']} ({got[c]['reason']})")
    return hit, total, misses


if __name__ == "__main__":
    hit, total, misses = score()
    print(f"규칙 판정 일치: {hit}/{total} ({hit / total:.1%})")
    for m in misses:
        print(" -", m)
    sys.exit(0 if not misses else 1)
