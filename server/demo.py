"""시연 스크립트 (#10 완료 기준, 6번 문서 7장): config.demo.yaml로 수집 → 판정 → 지원 → 메일 → 면접 준비를 한 번에.

    python -m server.cli demo --config config.demo.yaml

- DB는 공유 DB의 demo 스키마(매번 새로 만듦). 기본 스키마는 건드리지 않는다. 끝난 뒤에도 남겨 실행 기록을 뽑는다
- 로컬 테스트 사이트를 스레드로 띄우고 시연용 공고만 목록에 둔다. 실제 사이트로는 제출하지 않는다
- 사용자 역할(승인 · 거절)은 스크립트가 대신한다: 사람인 지원 승인 요청은 모두 승인, 외부 사이트 첫 지원은 1건 거절
- 메일은 재생 메일 중 시연용 몇 통만 (지원한 공고와 이어지는 메일 위주)
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from server.config import ROOT, Settings

log = logging.getLogger(__name__)

# 통과 4(사람인 3 · 홈페이지 1) + 로그인 필요 홈페이지 1 + 애매 1 + 제외 2 (규칙 · 프롬프트 주입)
DEMO_POSTINGS = ["p01", "p08", "p16", "p18", "p26", "p02", "p03", "p21"]
# 구름핀테크 접수 · 추천 광고 · 미리내게임즈 면접(자동 등록) · 구름핀테크 면접(승인) · 미리내게임즈 합격 · 너울미디어 면접 · 애매
DEMO_MAILS = ["m01", "m02", "m04", "m05", "m07", "m11", "m14"]


def _decide_first(kind: str, method: str, decision: str) -> dict | None:
    from server import approvals
    from server.db import repo
    from server.db.conn import connection

    with connection() as conn:
        a = repo._one(conn, """select a.id, p.company, p.title from approvals a join postings p on p.id = a.posting_id
                               where a.kind = %s and a.status = 'pending' and p.apply_method = %s
                               order by a.requested_at limit 1""", (kind, method))
    if not a:
        return None
    r = approvals.decide(str(a["id"]), decision, note="시연: 스크립트가 사용자 대신 결정")
    return {"company": a["company"], "title": a["title"], **r}


def run_demo(settings: Settings, *, postings: list[str] | None = None, mails: list[str] | None = None,
             apply_limit: int | None = None, schema: str = "demo") -> dict[str, Any]:
    from server.core import Core
    from server.db import repo
    from server.db.conn import connection
    from server.db.testing import use_schema
    from server.jobs.process import recover
    from server.jobs.seed import load_criteria_file, seed_criteria
    from test_site.runner import run_site

    if settings.profile_name != "demo" or "test_site" not in settings.sources:
        raise SystemExit("시연은 config.demo.yaml(테스트 사이트 · 재생 메일)로만 돈다")
    postings = postings or DEMO_POSTINGS
    keep = set(mails or DEMO_MAILS)
    use_schema(schema, reset=True)
    with connection() as conn:
        seed_criteria(conn, load_criteria_file(settings.criteria_file))
        repo.update_app_settings(conn, auto_submit=True, apply_interval_sec=3, page_delay_sec=1)
    recover()
    out: dict[str, Any] = {"schema": schema, "postings": postings, "mails": sorted(keep)}
    state = Path(ROOT / "eval_results" / "demo_site")
    with run_site(state, only_postings=tuple(postings)) as base:
        core = Core(settings, test_site_url=base).open()
        if core.mail_rt.source is not None:  # 시연용 메일만 남긴다
            core.mail_rt.source.mails = {k: v for k, v in core.mail_rt.source.mails.items() if k in keep}
        try:
            log.info("1. 수집 → 상세 · 판정 → 지원")
            out["collect"] = core.collect("cli", then_process=False)
            out["process_1"] = core.process("cli", apply_limit=apply_limit)
            log.info("2. 사용자 역할: 사람인 첫 지원 승인 · 외부 사이트 첫 지원 거절")
            out["approve"] = []
            while (r := _decide_first("first_site_submit", "platform", "approve")) is not None:  # 사람인 공고는 모두 승인
                out["approve"].append(r)
            out["reject"] = _decide_first("first_site_submit", "homepage", "reject")
            out["process_2"] = core.process("cli", apply_limit=apply_limit)
            log.info("3. 메일 → 면접 준비")
            out["mail"] = core.mail("cli")
            out["prep"] = core.prep("cli", limit=2)
        finally:
            core.close()
    with connection() as conn:
        out["stages"] = {r["stage"]: r["n"] for r in repo._all(conn, "select stage, count(*) as n from postings group by stage")}
        out["applications"] = repo._all(conn, """select p.company, p.title, a.submit_status, a.submit_reason, a.result_status
                                                 from applications a join postings p on p.id = a.posting_id order by p.company""")
        out["pending_approvals"] = [{"kind": r["kind"], "summary": r["summary"]} for r in repo.list_pending_approvals(conn)]
        out["tokens"] = repo.usage_by_task(conn)
    return out
