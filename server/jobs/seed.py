"""지원 조건 파일을 DB criteria에 넣는다 (데모 · 테스트용, F-01).

    python -m server.jobs.seed --config config.demo.yaml

활성 조건과 내용이 같으면 새 버전을 만들지 않는다.
"""
from __future__ import annotations

import argparse
import sys

import yaml

from server.config import ROOT, load_settings
from server.db import repo
from server.db.conn import connection

CRITERIA_FIELDS = ["keywords", "regions", "max_experience_years", "min_company_size",
                   "employment_types", "min_salary_manwon", "exclude_companies"]


def load_criteria_file(path: str) -> dict:
    data = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    return {k: data.get(k) for k in CRITERIA_FIELDS}


def seed_criteria(conn, criteria: dict) -> tuple[dict, bool]:
    """(활성 조건, 새로 만들었는지)."""
    current = repo.get_active_criteria(conn)
    if current and all((current[k] or None) == (criteria.get(k) or None) for k in CRITERIA_FIELDS):
        return current, False
    fields = {k: v for k, v in criteria.items() if v is not None}
    return repo.save_criteria(conn, **fields), True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.demo.yaml")
    s = load_settings(ap.parse_args().config)
    if not s.criteria_file:
        print("설정에 criteria_file이 없다")
        return 1
    with connection() as conn:
        row, created = seed_criteria(conn, load_criteria_file(s.criteria_file))
    print(f"criteria v{row['version']} {'새로 만듦' if created else '그대로'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())


def insert_test_postings(conn, ids: list[str]) -> dict[str, str]:
    """test_data/postings의 가상 공고를 수집된 공고처럼 넣는다 (테스트 사이트 상세 화면과 같은 칸). 채점 · 테스트용."""
    from server.jobs.collect import _detail_columns

    repo.upsert_source(conn, "test_site", "test", "http://127.0.0.1:8800")
    out = {}
    for gid in ids:
        p = yaml.safe_load((ROOT / "test_data/postings" / f"{gid}.yaml").read_text(encoding="utf-8"))
        summary = {"경력": p.get("experience_text"), "학력": p.get("education_text"), "근무형태": p.get("employment_type"),
                   "급여": p.get("salary_text"), "근무지역": p.get("location"), "사원수": p.get("company_size_text"),
                   "마감일": p.get("deadline") or "상시채용"}
        summary = {k: str(v) for k, v in summary.items() if v is not None}
        cols = _detail_columns(summary, p["detail_text"])
        row = repo.upsert_posting(conn, "test_site", p["external_id"], p["title"], p["company"],
                                  f"http://127.0.0.1:8800/zf_user/jobs/relay/view?rec_idx={p['external_id']}",
                                  raw={"summary": summary}, apply_method=p.get("apply_method", "platform"), **cols)
        out[gid] = str(row["id"])
    return out
