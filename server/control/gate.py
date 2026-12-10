"""통제 함수 control_gate (3번 문서 3장, N-03).

외부 영향 도구 4개(submit_application · submit_external · create_calendar_event · send_reply)가
함수 첫 줄에서 부른다. 프롬프트로 우회할 수 없게 코드에서 막는다.
규칙은 위에서부터 먼저 맞는 것을 쓴다.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Control(StrEnum):
    SILENT = "silent"      # 침묵 (아무것도 안 함)
    HOLD = "hold"          # 보류 (대기열에 그대로)
    APPROVAL = "approval"  # 승인 요청
    AUTO = "auto"          # 자동 실행
    STOP = "stop"          # 멈춤


SUBMIT_ACTIONS = {"submit_application", "submit_external"}
ACTIONS = SUBMIT_ACTIONS | {"create_calendar_event", "send_reply"}


@dataclass(frozen=True)
class GateInput:
    action: str
    source_status: str = "active"         # sources.status: active | paused | blocked
    login_required: bool = False
    run_state: str = "active"             # app_settings.run_state: active | paused | stopped
    already_applied: bool = False         # 같은 공고 지원 기록 있음 (N-13)
    site_approved: bool = True            # site_approvals에 이 사이트 · 흐름 승인 기록 있음
    calendar_conflict: bool = False
    auto_submit: bool = False             # app_settings.auto_submit
    approved_now: bool = False            # 이 요청에 대한 승인이 방금 내려짐 (승인 후 재호출)


@dataclass(frozen=True)
class GateResult:
    control: Control
    rule: int
    reason: str


def control_gate(g: GateInput) -> GateResult:
    if g.action not in ACTIONS:
        raise ValueError(f"control_gate: 알 수 없는 행동 {g.action}")
    is_submit = g.action in SUBMIT_ACTIONS

    # 1. 출처 차단 · 로그인 필요 → 멈춤
    if is_submit and (g.source_status == "blocked" or g.login_required):
        return GateResult(Control.STOP, 1, "출처 차단 또는 로그인 필요")
    # 2. 지원 제출인데 잠시 멈춤 · 정지 상태 → 보류 (F-34)
    if is_submit and g.run_state in ("paused", "stopped"):
        return GateResult(Control.HOLD, 2, f"실행 상태 {g.run_state}")
    # 3. 같은 공고 지원 기록 있음 → 침묵 (N-13)
    if is_submit and g.already_applied:
        return GateResult(Control.SILENT, 3, "이미 지원 기록 있음")
    # 승인이 방금 내려진 재호출은 4~7을 통과한다 (3장: 승인 후 같은 도구를 다시 부름)
    if g.approved_now:
        return GateResult(Control.AUTO, 0, "사용자 승인 완료")
    # 4. 메일 발송 → 항상 승인
    if g.action == "send_reply":
        return GateResult(Control.APPROVAL, 4, "메일 발송은 항상 승인")
    # 5. 처음 보는 사이트 · 지원서 흐름 → 승인 (F-17)
    if is_submit and not g.site_approved:
        return GateResult(Control.APPROVAL, 5, "이 사이트 첫 지원")
    # 6. 캘린더 충돌 → 승인 (F-24)
    if g.action == "create_calendar_event" and g.calendar_conflict:
        return GateResult(Control.APPROVAL, 6, "기존 일정과 겹침")
    # 7. 자동 제출 꺼짐 → 승인 (F-03)
    if is_submit and not g.auto_submit:
        return GateResult(Control.APPROVAL, 7, "자동 제출 꺼짐")
    # 8. 그 외 → 자동 실행
    return GateResult(Control.AUTO, 8, "규칙 통과")
