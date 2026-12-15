"""에이전트에 노출하는 도구 (3번 문서 2장, 5번 문서 7장 설명문).

구현된 도구: get_posting · get_criteria · record_judgment (#6), 서류 · 사람인 지원 8개 (#7), 메일 · 일정 7개 (#8),
외부 지원 8개 (#9), 면접 준비 2개 (#10), 서류 분석 2개 (#33).
나머지는 NOT_IMPLEMENTED를 돌려준다.
docstring이 곧 LLM이 보는 도구 설명이다. 바꾸면 5번 문서 7장도 같이 고친다.
외부 영향 도구(submit_application · submit_external · create_calendar_event · send_reply)는
구현할 때 첫 줄에서 server.control.gate.control_gate를 반드시 부른다 (N-03).
"""
from __future__ import annotations

from langchain_core.tools import tool

from server.tools import analysis_tools, apply_tools, external_tools, judge_tools, mail_tools, prep_tools
from server.tracking.tools import tracked


def _todo(name: str) -> dict:
    return {"ok": False, "data": None, "error": {"code": "NOT_IMPLEMENTED", "message": f"{name} 미구현"}}


# ---------------------------------------------------------------- 판정
@tool
@tracked("judge")
def get_posting(posting_id: str) -> dict:
    """공고 원문(제목 · 상세 요약 · 본문)을 읽는다.
    판정 · 이력서 선택 · 서술형 작성 전에 한 번 부른다. 같은 작업에서 두 번 부르지 않는다."""
    return judge_tools.get_posting(posting_id)


@tool
@tracked("judge")
def get_criteria() -> dict:
    """사용자의 현재 지원 조건을 읽는다."""
    return judge_tools.get_criteria()


@tool
@tracked("judge")
def record_judgment(posting_id: str, items: list[dict]) -> dict:
    """조건별 판정을 저장한다. items: [{criterion, result(met|violated|unknown), reason, evidence_quote}].
    근거 문장은 원문 그대로. 전체 판정은 넣지 않는다(코드가 계산)."""
    return judge_tools.record_judgment(posting_id, items)


# ---------------------------------------------------------------- 서류 · 지원
@tool
@tracked("select_resume")
def list_documents() -> dict:
    """사용자 서류 목록: 파일명 · 이력서 여부(resume) · 직무 태그 · 부분(sections). 이력서를 고르기 전에 부른다."""
    return apply_tools.list_documents()


@tool
@tracked("select_resume")
def read_document(file: str, section: str | None = None) -> dict:
    """서류 본문의 한 부분(section: list_documents의 sections 중 하나)을 읽는다.
    서술형에 필요한 부분만 요청한다. section 없이 부르면 부분 목록만 온다. 이름 · 연락처는 [profile.키]로 가려져 있다."""
    return apply_tools.read_document(file, section)


@tool
@tracked("apply")
def get_answer_table() -> dict:
    """자주 나오는 질문(입사 가능 시기, 희망 연봉 등)의 사용자 답. 서술형 전에 먼저 확인한다."""
    return apply_tools.get_answer_table()


@tool
@tracked("select_resume")
def choose_resume(posting_id: str, file: str, reason: str) -> dict:
    """이 공고에 쓸 이력서(file: resume=true인 파일)와 이유 한 문장을 저장하고 지원서에서 그 이력서로 바꾼다.
    맞는 것이 없으면 부르지 말고 request_approval(kind=no_resume_match)을 올린다."""
    return apply_tools.choose_resume(posting_id, file, reason)


@tool
@tracked("apply")
def get_form_snapshot(posting_id: str) -> dict:
    """사람인 지원서의 칸 목록. kind: resume · essay(서술형, answer_id 있으면 검사 통과) · consent_required ·
    consent_optional · select · unknown(처음 보는 칸). 동의와 지원부문은 코드가 처리한다."""
    return apply_tools.get_form_snapshot(posting_id)


@tool
@tracked("apply")
def draft_answers(posting_id: str, answers: list[dict]) -> dict:
    """서술형 답을 근거와 함께 저장하고 검사 결과를 받는다.
    answers: [{field: 서술형 칸 ref, text: 답, sources: ["파일#부분", "answers.yaml", "공고"]}].
    문장마다 숫자 · 기술 이름 · 사실이 근거에 있는지 검사한다. UNSUPPORTED가 오면 막힌 문장을 빼거나 고쳐서 한 번만 다시 부른다."""
    return apply_tools.draft_answers(posting_id, answers)


@tool
@tracked("apply")
def request_approval(kind: str, ref_id: str, summary: str) -> dict:
    """사용자 결정이 필요할 때 요청을 올린다. kind: no_resume_match · ambiguous_posting. ref_id: 공고 ID.
    summary는 사용자가 바로 판단할 수 있게 한 문장. 올린 뒤 그 건의 처리는 멈춘다."""
    return apply_tools.request_approval(kind, ref_id, summary)


@tool
@tracked("apply")
def submit_application(posting_id: str) -> dict:
    """사람인 지원서를 제출한다. 이력서를 고르고 서술형이 모두 검사를 통과한 뒤 마지막에 한 번.
    status가 approval_pending · held · silent면 그대로 보고한다. 다시 부르지 않는다."""
    return apply_tools.submit_application(posting_id)


# ---------------------------------------------------------------- 외부 지원 브라우저 (#9)
@tool
@tracked("external_apply")
def page_snapshot() -> dict:
    """지금 열린 회사 사이트 화면의 글과 요소 목록(ref · kind · label · required). 움직인 뒤에는 다시 부른다.
    kind: field(글 칸) · essay(서술형) · select · file · consent_required · consent_optional · consent_all ·
    consent_unmarked(필수 표시 없는 동의) · checkbox · radio · link · button · submit(최종 제출) · password.
    login_required가 오면 아무것도 입력하지 말고 status=manual, reason=SITE_LOGIN으로 끝낸다."""
    return external_tools.page_snapshot()


@tool
@tracked("external_apply")
def browser_click(ref: str) -> dict:
    """링크 · 이동 버튼(지원하기 진입, 다음 단계)을 누른다. kind=submit인 최종 제출 버튼은 거부된다(SUBMIT_REQUIRES_GATE)."""
    return external_tools.browser_click(ref)


@tool
@tracked("external_apply")
def list_profile_keys() -> dict:
    """채울 수 있는 개인 정보 · 답변표 항목 이름 목록(값 없음). 목록으로 채울 수 없는 필수 칸이면 status=manual."""
    return external_tools.list_profile_keys()


@tool
@tracked("external_apply")
def browser_type(ref: str, value_key: str | None = None, answer_id: str | None = None) -> dict:
    """칸에 입력한다. 글 칸은 value_key(예: profile.email, profile.education[0].school), 서술형 칸은 answer_id만.
    직접 문장 · 값을 넣을 수 없다. 실제 값은 코드가 넣는다."""
    return external_tools.browser_type(ref, value_key, answer_id)


@tool
@tracked("external_apply")
def browser_address(value_key: str, ref: str | None = None) -> dict:
    """주소 · 우편번호 칸(readonly, 주소 검색으로만 채우는 칸)을 채운다. value_key는 주소 항목(예: profile.home_address),
    ref는 '주소 검색' · '우편번호 찾기' 버튼. 코드가 검색 창에서 주소를 찾아 고르고, 사이트가 칸을 채운다."""
    return external_tools.browser_address(value_key, ref)


@tool
@tracked("external_apply")
def browser_select(ref: str, option: str | None = None, value_key: str | None = None) -> dict:
    """드롭다운을 고른다. option(선택지 글자 그대로) 또는 value_key(프로필 항목, 코드가 맞는 선택지를 고름)."""
    return external_tools.browser_select(ref, option, value_key)


@tool
@tracked("external_apply")
def browser_check(ref: str) -> dict:
    """체크박스를 체크한다. consent_required만 체크한다. consent_optional · consent_all은 거부(OPTIONAL_CONSENT).
    consent_unmarked는 비워 두고, 제출이 그 칸 때문에 막혔을 때만 체크할 수 있다."""
    return external_tools.browser_check(ref)


@tool
@tracked("external_apply")
def browser_upload(ref: str, file: str) -> dict:
    """서류를 첨부한다. 이력서 칸: file=choose_resume으로 고른 파일 (코드가 같은 이름의 원본 PDF를 올린다, .md는 안 올라간다).
    포트폴리오 · 첨부 자료 칸: file='portfolio' (고른 이력서에 맞는 묶음, 여러 파일을 못 받는 칸이면 zip).
    회사 지정 양식 파일은 없으므로 status=manual."""
    return external_tools.browser_upload(ref, file)


@tool
@tracked("external_apply")
def submit_external(posting_id: str, ref: str) -> dict:
    """회사 사이트 지원서의 최종 제출 버튼(kind=submit)을 누른다. 필수 칸 · 서술형을 모두 채운 뒤 마지막에.
    status가 approval_pending · held · silent면 그대로 보고한다. failed면 page_error를 보고 고칠 수 있을 때만 한 번 더."""
    return external_tools.submit_external(posting_id, ref)


# ---------------------------------------------------------------- 메일 · 일정
@tool
@tracked("mail")
def get_email(message_id: str) -> dict:
    """메일 제목 · 보낸 사람 · 받은 시각(KST, 요일) · 본문을 읽는다. 이름 · 연락처는 [profile.키]로 가려져 있다."""
    return mail_tools.get_email(message_id)


@tool
@tracked("mail")
def find_application(company: str, title: str | None = None, message_id: str | None = None) -> dict:
    """회사명(필수) · 직무 · 메일 ID로 지원 기록 후보를 찾는다. recommended가 있으면 그 지원에 연결한다.
    회사명이 영문이라 안 맞아도 메일 ID를 주면 같은 발신 도메인으로 찾는다."""
    return mail_tools.find_application(company, title, message_id)


@tool
@tracked("mail")
def classify_email(message_id: str, category: str, summary: str, application_id: str | None = None,
                   final_offer: bool = False, needs_reply: bool = False) -> dict:
    """분류 · 연결 지원 · 요약 한 문장 · 최종 합격 여부 · 회신 필요 여부를 저장한다. 메일당 한 번.
    category: interview · pass · reject · receipt · ad · unrelated · unclear. application_id는 find_application 후보에서만."""
    return mail_tools.classify_email(message_id, category, summary, application_id, final_offer, needs_reply)


@tool
@tracked("schedule")
def save_interview(email_id: str, fields: dict, evidence: str) -> dict:
    """면접 정보와 근거 문장(메일 원문 그대로)을 저장한다. email_id는 메일 ID.
    fields: {starts_at: ISO 시각(+09:00) 또는 null, is_online, location, interview_type, reply_due: YYYY-MM-DD}.
    확실하지 않은 값은 null. 일시가 비면 코드가 사용자에게 일시를 묻는다."""
    return mail_tools.save_interview(email_id, fields, evidence)


@tool
@tracked("schedule")
def calendar_find_conflicts(start: str, end: str) -> dict:
    """그 시간(ISO 시각)의 기존 일정을 확인한다. 등록 전에 반드시."""
    return mail_tools.calendar_find_conflicts(start, end)


@tool
@tracked("schedule")
def create_calendar_event(interview_id: str) -> dict:
    """면접을 캘린더에 등록한다. 같은 지원의 면접 일정이 있으면 옮긴다. 겹치면 승인 대기로 간다."""
    return mail_tools.create_calendar_event(interview_id)


@tool
@tracked("prep")
def get_interview(interview_id: str) -> dict:
    """면접 정보(회사 · 공고 · 일시 · 유형)와 질문 구성(question_plan: 분류별 질문 수), 제출한 이력서 파일을 본다. 처음에 한 번."""
    return prep_tools.get_interview(interview_id)


@tool
@tracked("prep")
def write_prep_doc(interview_id: str, summary: str, questions: list[dict]) -> dict:
    """면접 준비 문서를 저장한다. summary = 공고에 있는 것만으로 회사 · 직무 요약 2~3문장.
    questions = [{question, category(직무 · 경험 · 인성 · 회사), answer, sources}] 정확히 get_interview의 questions개.
    answer는 서류에 있는 경험만으로 쓴 답변 뼈대이고 sources에 근거(예: resume_data.md#프로젝트)를 적는다.
    근거가 없으면 answer를 "준비 필요: 서류에 관련 경험 없음", sources는 빈 목록으로.
    UNSUPPORTED가 오면 막힌 문장만 고쳐 한 번 더. 두 번째에 막힌 답은 코드가 '준비 필요'로 바꿔 저장한다."""
    return prep_tools.write_prep_doc(interview_id, summary, questions)


@tool
@tracked("mail")
def send_reply(email_id: str, draft: str) -> dict:
    """회신 초안을 승인 대기열에 올린다. 승인 없이 발송되지 않는다. 지원 기록에 연결된 메일에만."""
    return mail_tools.send_reply(email_id, draft)


# ---------------------------------------------------------------- 서류 분석 (#33)
@tool
@tracked("system")
def read_documents(files: list[str]) -> dict:
    """서류 여러 개의 글을 한 번에 읽는다. files: list_documents의 file(.md) 이름들. 이름 · 연락처는 [profile.키]로 가려져 있다.
    서류 하나가 길면 앞부분만 온다(truncated=true). 한 작업에서 한 번만 부른다."""
    return analysis_tools.read_documents(files)


@tool
@tracked("system")
def record_document_analysis(resumes: list[dict] | None = None, portfolio_sets: list[dict] | None = None,
                             criteria: list[dict] | None = None) -> dict:
    """서류를 근거로 한 설정 제안을 저장한다. 사용자가 앱에서 골라야 실제 설정이 바뀐다.
    resumes: [{file: 이력서 .md, tags: [직무 태그 1~5개], reason: 한 문장, quote: 그 서류의 근거 문장(글자 그대로)}]
    portfolio_sets: [{name: 묶음 이름, resumes: [이력서 .md], files: [함께 올릴 서류 파일], reason}]
    criteria: [{field, value, reason, file: 근거 서류 .md, quote: 근거 문장(글자 그대로)}]
      field: keywords(직무 키워드 목록) · regions(희망 근무지 목록, 예: 서울, 경기 성남시)
      · max_experience_years(지원할 공고의 최소 경력 상한, 년)
      · employment_types(정규직 · 계약직 · 인턴 · 파견직 · 프리랜서 · 아르바이트) · min_salary_manwon(희망 연봉 하한, 만원)
    근거가 서류에 없는 항목은 넣지 않는다. 결과의 rejected에 막힌 항목과 이유가 온다. 막힌 것만 고쳐 한 번 더 부를 수 있다.
    나눠 부를 수 있고 앞서 저장한 것에 더해진다. not_saved_yet에 아직 저장 안 한 부분이 온다."""
    return analysis_tools.record_document_analysis(resumes, portfolio_sets, criteria)


TOOLSETS = {
    "main": [get_posting, get_criteria, request_approval],
    "judge": [get_posting, get_criteria, record_judgment],
    "apply": [get_posting, list_documents, read_document, get_answer_table, choose_resume,
              get_form_snapshot, draft_answers, submit_application, request_approval],
    "external_apply": [get_posting, list_documents, read_document, get_answer_table, choose_resume,
                       draft_answers, page_snapshot, browser_click, list_profile_keys, browser_type,
                       browser_address, browser_select, browser_check, browser_upload, submit_external],
    "mail": [get_email, find_application, classify_email, save_interview, calendar_find_conflicts,
             create_calendar_event, send_reply],
    "interview_prep": [get_interview, get_posting, list_documents, read_document, write_prep_doc],
    "doc_analysis": [list_documents, read_documents, get_criteria, record_document_analysis],
}
BROWSER_TOOLS = ["page_snapshot", "browser_click", "browser_type", "browser_address", "browser_select", "browser_check",
                 "browser_upload", "submit_external"]
