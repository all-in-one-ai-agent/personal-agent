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
