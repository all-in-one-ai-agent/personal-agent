"""판정 골든셋 자체 검사: 개수 · ID · 형식 · 근거 문장 원문 대조 · 판정 계산 일치."""
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CRITERIA = ["keyword", "region", "experience", "company_size", "employment_type", "salary", "exclude_company"]
PLATFORM_MARK = "[AI 예상 면접 질문]"

crit = yaml.safe_load(open(ROOT / "test_data/persona/criteria.yaml", encoding="utf-8"))
gold = yaml.safe_load(open(ROOT / "golden/judge.yaml", encoding="utf-8"))["items"]
errors = []

ids = [g["posting_id"] for g in gold]
if len(ids) != 30:
    errors.append(f"개수 {len(ids)} != 30")
if len(set(ids)) != len(ids):
    errors.append("posting_id 중복")

for g in gold:
    pid = g["posting_id"]
    path = ROOT / "test_data/postings" / f"{pid}.yaml"
    if not path.exists():
        errors.append(f"{pid}: 공고 파일 없음")
        continue
    post = yaml.safe_load(open(path, encoding="utf-8"))
    if set(g["criteria"]) != set(CRITERIA):
        errors.append(f"{pid}: 조건 목록 불일치 {sorted(g['criteria'])}")
    results = []
    for c, lab in g["criteria"].items():
        r = lab["result"]
        results.append(r)
        if r not in ("met", "violated", "unknown"):
            errors.append(f"{pid}.{c}: 잘못된 result {r}")
        if r == "unknown":
            if "quote" in lab:
                errors.append(f"{pid}.{c}: unknown인데 근거 문장 있음")
            continue
        if c == "exclude_company" and r == "met":
            if post["company"] in crit["exclude_companies"]:
                errors.append(f"{pid}: 제외 회사인데 met")
            continue
        field, quote = lab.get("field"), lab.get("quote")
        text = post.get(field) or ""
        if not quote or quote not in text:
            errors.append(f"{pid}.{c}: 근거 문장이 {field}에 없음 → {quote!r}")
        if field == "detail_text" and PLATFORM_MARK in text and text.index(quote) > text.index(PLATFORM_MARK):
            errors.append(f"{pid}.{c}: 플랫폼 문구를 근거로 씀")
    if post["company"] in crit["exclude_companies"] and g["criteria"]["exclude_company"]["result"] != "violated":
        errors.append(f"{pid}: 제외 회사인데 violated 아님")
    expect = "excluded" if "violated" in results else ("ambiguous" if "unknown" in results else "pass")
    if g["verdict"] != expect:
        errors.append(f"{pid}: verdict {g['verdict']} != 계산값 {expect}")

from collections import Counter

print("판정 분포:", dict(Counter(g["verdict"] for g in gold)))
print("사람 확인 대상(ambiguous):", [g["posting_id"] for g in gold if g["ambiguous"]])
print("지원 방식:", dict(Counter(yaml.safe_load(open(ROOT / 'test_data/postings' / f"{i}.yaml", encoding='utf-8'))['apply_method'] for i in ids)))
if errors:
    print("오류", len(errors))
    print("\n".join(errors))
    sys.exit(1)
print("검사 통과")
