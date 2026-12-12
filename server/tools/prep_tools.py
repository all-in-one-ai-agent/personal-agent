"""면접 준비 도구 (3번 문서 2-3장, #10 · F-27 · F-28).

면접 한 건 = 스레드 prep:{interview_id}. 에이전트는 공고 · 서류를 읽고 예상 질문과 답변 뼈대를 쓴다.
- 답변은 지원 서술형과 같은 근거 검사를 거친다 (숫자 · 영문 이름 코드 대조 → 검사 모델). 근거 없는 답은 저장 안 됨
- 근거가 없는 질문은 답 대신 "준비 필요: 서류에 관련 경험 없음"으로 둔다
- 면접 일시 · 장소 · 유형은 에이전트가 쓰지 않고 코드가 DB 값을 그대로 넣는다
- 문서는 로컬 파일(prep_dir/{interview_id}.md)에만 남는다. DB에는 파일 이름만 (N-07)
"""
from __future__ import annotations

import re
from typing import Any

from server.db import repo
from server.db.conn import connection
from server.db.repo import ok
from server.tools.apply_tools import (
    EM_DASH,
    ApplySession,
    _rt,
    code_check,
    fail,
    llm_verify,
    resolve_sources,
    split_sentences,
)
from server.tools.mail_tools import kst_text

NEEDS_PREP = "준비 필요: 서류에 관련 경험 없음"
CATEGORIES = ("직무", "경험", "인성", "회사")
MAX_WRITE_ATTEMPTS = 2

# 면접 유형 → 질문 구성 (F-28). 유형 글에 들어 있는 낱말로 고른다
TYPE_PLANS = [
    (re.compile(r"인성|임원|컬처|문화|최종"), "인성", {"인성": 5, "회사": 2, "경험": 2, "직무": 1}),
    (re.compile(r"실무|기술|직무|1차|과제"), "실무", {"직무": 4, "경험": 4, "회사": 1, "인성": 1}),
]
DEFAULT_PLAN = ("미정", {"직무": 3, "경험": 3, "인성": 2, "회사": 2})


def type_plan(interview_type: str | None, n: int) -> tuple[str, dict[str, int]]:
    """면접 유형 글 → (구분, 분류별 질문 수). 질문 수 합은 n에 맞춘다."""
    kind, plan = DEFAULT_PLAN
    for pat, k, p in TYPE_PLANS:
        if interview_type and pat.search(interview_type):
            kind, plan = k, p
            break
    total = sum(plan.values())
    exact = {k: v * n / total for k, v in plan.items()}   # 비율대로 나누고 남는 자리는 소수점이 큰 분류부터
    scale = {k: int(v) for k, v in exact.items()}
    for k in sorted(exact, key=lambda k: exact[k] - scale[k], reverse=True)[: n - sum(scale.values())]:
        scale[k] += 1
    return kind, scale


def _interview(conn, interview_id: str) -> dict | None:
    return repo._one(
        conn,
        """select i.*, x.posting_id, x.resume_file, p.company, p.title
           from interviews i join applications x on x.id = i.application_id join postings p on p.id = x.posting_id
           where i.id = %s""",
        (interview_id,),
    )


def get_interview(interview_id: str) -> dict:
    """면접 정보 + 질문 구성. 개인 값 없음 (장소는 회사 주소 · 화상 링크)."""
    rt = _rt()
    with connection() as conn:
        i = _interview(conn, interview_id)
    if not i:
        return fail("NOT_FOUND", f"지원에 연결된 면접이 없다: {interview_id}")
    kind, plan = type_plan(i["interview_type"], rt.settings.limits.prep_questions)
    return ok({
        "interview_id": interview_id, "posting_id": str(i["posting_id"]), "company": i["company"], "title": i["title"],
        "interview_type": i["interview_type"], "type_kind": kind, "question_plan": plan,
        "questions": rt.settings.limits.prep_questions,
        "starts_at": kst_text(i["starts_at"]) if i["starts_at"] else None, "is_online": i["is_online"],
        "submitted_resume": i["resume_file"],
    })


def _check_answers(rt, sess: ApplySession, qs: list[dict]) -> list[dict]:
    """답 문장 검사. 모든 답을 한 번에 검사 모델로 보낸다 (토큰 절약)."""
    problems, batch = [], []  # batch: (질문 번호, 문장, 근거)
    for n, q in enumerate(qs):
        answer = q["answer"]
        if answer.startswith("준비 필요"):
            continue
        evidence, missing = resolve_sources(rt, sess, q.get("sources") or [])
        if not q.get("sources"):
            problems.append({"question": n, "reason": "근거(sources)가 없다. 근거가 없으면 답 대신 준비 필요로 둔다"})
            continue
        if missing:
            problems.append({"question": n, "reason": f"근거를 찾을 수 없음: {', '.join(missing)}"})
            continue
        for s in split_sentences(answer):
            why = code_check(s, evidence)
            if why:
                problems.append({"question": n, "sentence": s, "reason": why})
            else:
                batch.append((n, s, evidence))
    if batch and not problems:
        evidence = "\n\n".join(dict.fromkeys(e for _, _, e in batch))
        out = llm_verify(rt, [s for _, s, _ in batch], evidence)
        seen = set()
        for v in out:
            k = int(v.get("index", -1))
            if 0 <= k < len(batch):
                seen.add(k)
                if v.get("verdict") == "unsupported":
                    problems.append({"question": batch[k][0], "sentence": batch[k][1], "reason": v.get("reason")})
        if len(seen) < len(batch):
            problems.append({"question": None, "reason": "검사 결과가 모자람"})
    return problems


def write_prep_doc(interview_id: str, summary: str, questions: list[dict]) -> dict:
    rt = _rt()
    n_expected = rt.settings.limits.prep_questions
    with connection() as conn:
        i = _interview(conn, interview_id)
    if not i:
        return fail("NOT_FOUND", f"지원에 연결된 면접이 없다: {interview_id}")
    qs: list[dict[str, Any]] = []
    for q in questions or []:
        qs.append({"question": str(q.get("question", "")).strip(), "category": str(q.get("category", "")).strip(),
                   "answer": str(q.get("answer", "")).strip() or NEEDS_PREP, "sources": q.get("sources") or []})
    if len(qs) != n_expected:
        return fail("INVALID", f"질문은 {n_expected}개여야 한다 (지금 {len(qs)}개)")
    bad = [k for k, q in enumerate(qs) if not q["question"] or q["category"] not in CATEGORIES]
    if bad:
        return fail("INVALID", f"질문 · 분류({'/'.join(CATEGORIES)})가 잘못된 항목: {bad}")
    if any(d in summary + "".join(q["answer"] for q in qs) for d in EM_DASH):
        return fail("INVALID", "엠대시를 쓰지 않는다")
    sess = ApplySession(str(i["posting_id"]), "", i["company"], i["title"], {"fields": []})
    attempts = rt.sessions.setdefault(f"prep:{interview_id}", sess).attempts
    posting_text = resolve_sources(rt, sess, [])[0]
    problems = [{"question": None, "sentence": s, "reason": why}
                for s in split_sentences(summary) if (why := code_check(s, posting_text))]
    try:
        problems += _check_answers(rt, sess, qs)
    except Exception as e:  # noqa: BLE001
        return fail("TRANSIENT", f"검사 모델 오류: {type(e).__name__}")
    attempts["write"] = attempts.get("write", 0) + 1
    if problems and attempts["write"] < MAX_WRITE_ATTEMPTS:
        return fail("UNSUPPORTED", "근거 없는 문장이 있다. 그 문장을 고치거나 답을 '준비 필요'로 바꿔 한 번만 다시 저장한다",
                    {"problems": problems})
    blocked = {p["question"] for p in problems if p.get("question") is not None}
    for k in blocked:  # 두 번째도 막힌 답은 버리고 준비 필요로 둔다 (지어낸 답을 남기지 않음)
        qs[k]["answer"], qs[k]["sources"] = "준비 필요: 근거 확인 실패", []
    if any(p.get("question") is None for p in problems):
        summary = "(요약 생략: 공고 근거 확인 실패)"
    path = _save(rt, i, summary, qs)
    with connection() as conn:
        conn.execute("update interviews set prep_doc_file = %s where id = %s", (path.name, interview_id))
    return ok({"file": path.name, "questions": len(qs), "needs_prep": sum(q["answer"].startswith("준비 필요") for q in qs),
               "dropped_answers": len(blocked)})


def _save(rt, i: dict, summary: str, qs: list[dict]):
    kind, _ = type_plan(i["interview_type"], len(qs))
    where = "화상" if i["is_online"] else (i["location_text"] or "확인 필요")
    lines = [
        f"# {i['company']} '{i['title']}' 면접 준비",
        "",
        "## 면접 정보",
        f"- 일시: {kst_text(i['starts_at']) if i['starts_at'] else '확인 필요'}",
        f"- 장소: {where}",
        f"- 유형: {i['interview_type'] or '확인 필요'} (질문 구성: {kind})",
        "",
        "## 회사 · 직무 요약",
        summary,
        "",
        "## 예상 질문",
    ]
    for k, q in enumerate(qs, 1):
        src = f" (근거: {', '.join(map(str, q['sources']))})" if q["sources"] else ""
        lines += [f"### {k}. [{q['category']}] {q['question']}", q["answer"] + src, ""]
    d = rt.settings.path(rt.settings.prep_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{i['id']}.md"
    path.write_bytes("\n".join(lines).encode("utf-8"))
    return path
