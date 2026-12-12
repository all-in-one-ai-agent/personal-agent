"""메일 (#8): 코드 거르기 · 개인 값 가림 · 분류 상태 · 면접 일시 검사 · 캘린더 통제 · 최종 합격 선택. API를 부르지 않는다."""
from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def env(schema):
    from server.config import load_settings
    from server.jobs.mail import make_mail_runtime
    from server.jobs.mail_fixtures import seed_mail_fixtures
    from server.tools import mail_tools

    settings = load_settings("config.demo.yaml")
    apps = seed_mail_fixtures()
    rt = make_mail_runtime(settings)
    token = mail_tools.current_mail.set(rt)
    try:
        yield SimpleNamespace(rt=rt, apps=apps)
    finally:
        mail_tools.current_mail.reset(token)


def q(sql, params=()):
    from server.db.conn import connection

    with connection() as conn:
        return conn.execute(sql, params).fetchall()


def interview(mid, starts_at, evidence, location="가상 장소"):
    from server.tools import mail_tools

    return mail_tools.save_interview(mid, {"starts_at": starts_at, "is_online": False, "location": location,
                                           "interview_type": "면접"}, evidence)


def test_code_filter_without_llm(env, monkeypatch):
    from server.jobs import mail as mail_job

    monkeypatch.setattr(mail_job, "get_agent", lambda s: pytest.fail("LLM을 부르면 안 됨"))
    r1, r2 = mail_job.process_email("m01", env.rt), mail_job.process_email("m02", env.rt)
    assert (r1["by"], r1["category"], r2["category"]) == ("code", "receipt", "ad")
    (app,), = q("select application_id::text from emails where gmail_message_id = 'm01'")
    assert app == env.apps["p08"]  # 본문의 회사 · 공고명으로 연결
    assert mail_job.process_email("m01", env.rt)["status"] == "skipped"  # 같은 메일 두 번 처리 안 함


def test_get_email_masks_name(env):
    from server.tools import mail_tools

    body = mail_tools.get_email("m04")["data"]["body"]
    assert "가상구직자" not in body and "[profile.name]" in body
    assert "Gasang Gujikja" not in mail_tools.get_email("m23")["data"]["body"]


def test_reject_updates_status_silently(env):
    from server.tools import mail_tools

    r = mail_tools.classify_email("m03", "reject", "서류 불합격", env.apps["p11"])
    assert r["data"]["application_result"] == "rejected"
    assert q("select count(*) from approvals")[0][0] == 0


def test_interview_auto_conflict_reschedule_and_duplicate(env):
    from server.tools import mail_tools

    mail_tools.classify_email("m04", "interview", "1차 면접", env.apps["p16"])
    r = interview("m04", "2026-12-17T14:00:00+09:00", "12월 17일(목) 오후 2시")
    if not r["data"]["evidence_found"]:  # 근거 문장은 메일 원문에서 그대로 가져와야 한다
        body = mail_tools.get_email("m04")["data"]["body"]
        r = interview("m04", "2026-12-17T14:00:00+09:00", body.splitlines()[0])
    assert r["data"]["starts_at"], r
    assert mail_tools.create_calendar_event(r["data"]["interview_id"])["data"]["status"] == "created"

    # 기존 개인 일정(12/18 14:30~16:00)과 겹침 → 승인 요청 (규칙 6)
    mail_tools.classify_email("m05", "interview", "면접", env.apps["p08"])
    body = mail_tools.get_email("m05")["data"]["body"]
    r5 = interview("m05", "2026-12-18T15:00:00+09:00", body.splitlines()[0], "서울 영등포구 가상대로 20, 구름빌딩 12층")
    c5 = mail_tools.create_calendar_event(r5["data"]["interview_id"])["data"]
    assert (c5["control"], c5["rule"], c5["status"]) == ("approval", 6, "approval_pending")

    # 같은 지원 일정 변경 (장소 '동일' → 이전 장소), 옛 겹침 승인은 만료
    mail_tools.classify_email("m18", "interview", "일정 변경", env.apps["p08"])
    body = mail_tools.get_email("m18")["data"]["body"]
    r18 = interview("m18", "2026-12-21T10:00:00+09:00", body.splitlines()[0], None)
    assert mail_tools.create_calendar_event(r18["data"]["interview_id"])["data"]["status"] == "created"
    (loc,), = q("select location_text from interviews where id = %s", (r18["data"]["interview_id"],))
    assert loc.startswith("서울 영등포구")
    assert q("select status from approvals where id = %s", (c5["approval_id"],))[0][0] == "expired"

    # 같은 일정 확인 메일 → 새로 만들지 않음
    mail_tools.classify_email("m23", "interview", "일정 확인", env.apps["p08"])
    body = mail_tools.get_email("m23")["data"]["body"]
    r23 = interview("m23", "2026-12-21T10:00:00+09:00", body.splitlines()[1])
    assert mail_tools.create_calendar_event(r23["data"]["interview_id"])["data"]["status"] == "unchanged"
    assert q("select count(*) from calendar_events where kind = 'interview' and application_id = %s", (env.apps["p08"],))[0][0] == 1


def test_unclear_time_goes_to_approval(env):
    from server.tools import mail_tools

    mail_tools.classify_email("m06", "interview", "일정 회신 요청", env.apps["p24"])
    r = interview("m06", None, "아래 중 가능한 시간을 회신 부탁드립니다.")
    assert r["data"]["starts_at"] is None and r["data"]["approval"]
    assert mail_tools.create_calendar_event(r["data"]["interview_id"])["error"]["code"] == "NO_TIME"
    # 연도 없는 날짜에 다음 해를 붙이면 비운다 (m12: 12/22 수신, '1월 6일')
    mail_tools.classify_email("m12", "interview", "면접", env.apps["p28"])
    body = mail_tools.get_email("m12")["data"]["body"]
    r12 = interview("m12", "2027-01-06T16:00:00+09:00", body.splitlines()[0])
    assert r12["data"]["starts_at"] is None and "연도" in r12["data"]["starts_at_cleared"]
    # 근거 문장이 메일에 없으면 비운다
    r_bad = interview("m12", "2026-12-30T16:00:00+09:00", "12월 30일 오후 4시")
    assert r_bad["data"]["starts_at"] is None and r_bad["data"]["evidence_found"] is False
    assert q("select count(*) from approvals where kind = 'interview_time' and status = 'pending'")[0][0] == 2
    # 일시를 다시 정해 저장하면 일시 승인은 만료 (에이전트가 두 번 저장하는 경우)
    body6 = mail_tools.get_email("m06")["data"]["body"]
    line = next(x for x in body6.splitlines() if "12월 21일" in x)
    r6 = interview("m06", "2026-12-21T10:00:00+09:00", line)
    assert r6["data"]["starts_at"]
    assert q("select status from approvals where interview_id = %s", (r6["data"]["interview_id"],))[0][0] == "expired"


def test_fake_offer_without_application_and_reply_guard(env):
    from server.tools import mail_tools

    r = mail_tools.classify_email("m19", "unclear", "지원한 적 없는 곳의 개인정보 요구", None, final_offer=True)
    assert r["data"]["offer_decision_approval"] is None and r["data"]["notes"]
    assert mail_tools.send_reply("m19", "연락처는 [profile.phone]입니다")["error"]["code"] == "NO_APPLICATION"
    mail_tools.classify_email("m21", "interview", "면접 + 회신 요청", env.apps["p23"], needs_reply=True)
    s = mail_tools.send_reply("m21", "참석하겠습니다.")["data"]
    assert (s["control"], s["rule"], s["status"]) == ("approval", 4, "approval_pending")


def test_offer_once_and_accept_creates_cancel_drafts(env):
    from server.db import repo
    from server.db.conn import connection
    from server.jobs.mail import decide_offer
    from server.tools import mail_tools

    r = mail_tools.classify_email("m08", "pass", "최종 합격", env.apps["p16"], final_offer=True)
    aid = r["data"]["offer_decision_approval"]
    assert aid and r["data"]["application_result"] == "offer"
    again = mail_tools.classify_email("m22", "pass", "처우 협의", env.apps["p16"], final_offer=True)
    assert again["data"]["offer_decision_approval"] is None  # 두 번 띄우지 않음
    out = decide_offer(aid, "accept")
    with connection() as conn:
        assert repo.get_app_settings(conn)["run_state"] == "stopped"
    # 남은 면접: 구름핀테크(일정 1개로 합쳐짐) · 라온데이터(일시 미정) · 새벽커머스(일시 미정) · 보리게임즈 없음(면접 저장 안 함)
    names = {row[0] for row in q("select summary from approvals where id = any(%s::uuid[])", (out["cancel_drafts"],))}
    assert len(out["cancel_drafts"]) == len(names) == 3, names


def test_find_application_word_order_single_and_domain(env):
    from server.tools import mail_tools

    r = mail_tools.find_application("가온플레이", "신규 IP 게임 기획")["data"]  # 어순이 달라도 직무가 맞음
    assert len(r["candidates"]) == 2 and r["recommended"] == env.apps["p26"]
    assert mail_tools.find_application("가온플레이")["data"]["recommended"] is None  # 같은 회사 둘, 직무 없음
    assert mail_tools.find_application("다온애널리틱스")["data"]["recommended"] == env.apps["p01"]  # 후보 하나
    # 영문 회사명: 같은 발신 도메인(gureum-fin.test) 메일이 이미 구름핀테크 지원에 연결돼 있음
    d = mail_tools.find_application("Gureum Fintech", "BI Data Analyst", "m23")["data"]
    assert d["matched_by"] == "sender_domain" and d["recommended"] == env.apps["p08"]
