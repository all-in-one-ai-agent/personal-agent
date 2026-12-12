"""핵심 실행 기록 뽑기 (#10 완료 기준, 대회 제출물: 실행 기록 5건 이상).

    python eval/export_runs.py --schema demo

시연(server.cli demo)이 남긴 demo 스키마에서 통제 반응별 대표 장면을 하나씩 골라 마크다운으로 남긴다.
행동(auto) · 침묵(silent) · 보류(hold) · 승인 요청(approval) · 멈춤(stop) · 사용자 거절(rejected).
장면마다 그 공고 · 메일의 도구 호출을 시간순으로 붙이고, LangSmith trace ID가 있으면 같이 적는다. 개인 값은 이미 가려져 있다.
"""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KINDS = [("auto", "행동 (자동 실행)"), ("silent", "침묵"), ("hold", "보류"), ("approval", "승인 요청"), ("stop", "멈춤")]


def _timeline(conn, posting_id, run_id) -> list[str]:
    from server.db import repo

    rows = repo._all(conn, """select ts, step, tool, input_summary, result, control from run_events
                              where run_id = %s and (posting_id = %s or %s::uuid is null) order by id""",
                     (run_id, posting_id, posting_id))
    return [f"| {r['ts']:%H:%M:%S} | {r['step']} | `{r['tool']}` | {(r['input_summary'] or '')[:80]} | "
            f"{(r['result'] or '')[:80]} | {r['control'] or ''} |" for r in rows]


def export(schema: str) -> str:
    from server.db import repo
    from server.db.conn import connection, database_url, init_pool

    init_pool(database_url(), min_size=1, max_size=2, search_path=schema)
    out = [f"# 핵심 실행 기록 ({datetime.now():%Y-%m-%d %H:%M}, 스키마 {schema})", "",
           "시연 스크립트 `python -m server.cli demo --config config.demo.yaml`이 로컬 테스트 사이트 · 재생 메일로 돌린 기록이다.", ""]
    found = 0
    with connection() as conn:
        picks = []
        for control, label in KINDS:
            e = repo._one(conn, """select e.*, p.company, p.title, r.langsmith_trace_id from run_events e
                                   join runs r on r.id = e.run_id left join postings p on p.id = e.posting_id
                                   where e.control = %s order by e.id limit 1""", (control,))
            if e:
                picks.append((label, e))
        rej = repo._one(conn, """select a.*, p.company, p.title from approvals a left join postings p on p.id = a.posting_id
                                 where a.status = 'rejected' order by a.decided_at limit 1""")
        for k, (label, e) in enumerate(picks, 1):
            found += 1
            target = f"{e['company']} '{e['title']}'" if e["company"] else "(공고 없음)"
            out += [f"## {k}. {label}: {target}", "",
                    f"- 도구 `{e['tool']}` → {e['result']}", f"- 실행 ID `{e['run_id']}`"
                    + (f" · LangSmith trace `{e['langsmith_trace_id']}`" if e["langsmith_trace_id"] else ""), "",
                    "| 시각 | 단계 | 도구 | 입력 요약 | 결과 | 통제 |", "| --- | --- | --- | --- | --- | --- |",
                    *_timeline(conn, e["posting_id"], e["run_id"]), ""]
        if rej:
            found += 1
            out += [f"## {len(picks) + 1}. 사용자 거절: {rej['company']} '{rej['title']}'", "",
                    f"- 승인 종류 `{rej['kind']}` · 요청 {rej['requested_at']:%H:%M:%S} · 거절 {rej['decided_at']:%H:%M:%S}",
                    f"- 메모: {rej['decision_note'] or ''}", f"- 요약: {rej['summary']}", ""]
        usage = repo.usage_by_task(conn)
    missing = [label for c, label in KINDS if label not in {lbl for lbl, _ in picks}]
    out += ["## 토큰", "", "| task | 모델 | 호출 | 입력 | 출력 |", "| --- | --- | --- | --- | --- |",
            *[f"| {u['task']} | {u['model']} | {u['calls']} | {u['input_tokens']} | {u['output_tokens']} |" for u in usage], "",
            f"뽑은 장면 {found}건." + (f" 이번 시연에 없던 반응: {', '.join(missing)}" if missing else "")]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--schema", default="demo")
    ap.add_argument("--out", default=str(ROOT / "eval_results"))
    a = ap.parse_args()
    text = export(a.schema)
    path = Path(a.out) / f"run_records_{datetime.now():%Y%m%d_%H%M}.md"
    path.write_text(text, encoding="utf-8")
    print(text[-600:])
    print(f"저장: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
