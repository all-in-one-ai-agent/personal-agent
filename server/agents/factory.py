"""메인 에이전트 + 서브에이전트 6개 조립 (4번 문서 1장). doc_analysis는 #33에서 추가.

12/10 Claude API 진단에서 확인한 두 가지를 기본으로 넣었다.
- 서브에이전트는 자기 recursion_limit(9,999)가 부모 설정보다 우선한다 → 모든 서브에이전트에 호출 상한 미들웨어를 건다
- 서브에이전트에 response_format을 붙이면 같은 도구를 반복 호출했다 → 쓰지 않는다
"""
from __future__ import annotations

import os
from pathlib import Path

from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware

from server.config import Settings
from server.tools.registry import BROWSER_TOOLS, TOOLSETS

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"

# Deep Agents 기본 도구 중 이 에이전트가 쓰지 않는 것. 도구 설명이 입력 토큰을 늘리고 상한 밖 경로가 된다
UNUSED_HARNESS_TOOLS = frozenset({"write_todos", "delete", "ls", "read_file", "write_file", "edit_file", "glob", "grep", "execute"})
_profile_registered = False


def register_profile() -> None:
    """Anthropic 모델용 하네스 프로필 (12/12, #6).
    - 자동으로 붙는 general-purpose 서브에이전트를 끈다: 호출 상한이 없는 경로라서 (AGENTS.md 2-6)
    - 파일 · 실행 · 할 일 도구를 뺀다: 서브에이전트 위임(task)과 우리 도구만 쓴다
    """
    global _profile_registered
    if _profile_registered:
        return
    from deepagents import GeneralPurposeSubagentProfile, HarnessProfile, register_harness_profile

    register_harness_profile("anthropic", HarnessProfile(
        general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
        excluded_tools=UNUSED_HARNESS_TOOLS,
    ))
    _profile_registered = True


def load_prompt(name: str, settings: Settings) -> str:
    parts = [(PROMPTS / "common.md").read_text(encoding="utf-8")]
    if name in ("apply", "external_apply", "interview_prep"):
        style = {"tone": "존댓말", "max_chars": 500} | settings.writing_style
        rules = (PROMPTS / "writing_rules.md").read_text(encoding="utf-8")
        parts.append(rules.replace("{tone}", str(style["tone"])).replace("{max_chars}", str(style["max_chars"])))
    parts.append((PROMPTS / f"{name}.md").read_text(encoding="utf-8"))
    return "\n\n".join(parts)


def make_model(model: str, max_tokens: int = 2048, timeout: int = 60):
    from langchain_anthropic import ChatAnthropic
    return ChatAnthropic(model=model, api_key=os.environ.get("ANTHROPIC_API_KEY") or "missing",
                         max_tokens=max_tokens, timeout=timeout, max_retries=1)


def limits_for(calls: int, extra: list | None = None) -> list:
    """모든 서브에이전트에 거는 호출 상한. 넘으면 그 실행만 끝난다(exit_behavior=end)."""
    mws = [ModelCallLimitMiddleware(run_limit=calls, exit_behavior="end"),
           ToolCallLimitMiddleware(run_limit=calls * 2, exit_behavior="end")]
    return mws + (extra or [])


# 긴 결과를 쓰는 서브에이전트의 출력 토큰 상한. 서류 분석은 서류가 많으면 기록 도구 입력이 길어진다 (#35)
OUT_TOKENS = {"interview_prep": lambda lim: 8192, "doc_analysis": lambda lim: lim.analysis_max_tokens}


def build_subagents(settings: Settings) -> list[dict]:
    m, lim = settings.models, settings.limits
    browser_caps = [ToolCallLimitMiddleware(tool_name=t, run_limit=lim.browser_calls_per_posting, exit_behavior="end")
                    for t in BROWSER_TOOLS]
    specs = [
        ("judge", "규칙 판정으로 안 끝난 조건을 공고 원문 근거로 판정한다. 공고 판정 작업에만 쓴다.",
         m.light, lim.judge_model_calls, None),
        ("apply", "사람인 즉시지원 공고에 이력서를 고르고 서술형 답을 써서 제출한다. 지원서는 코드가 이미 열어 두었다.",
         m.writer, lim.apply_model_calls, None),
        ("external_apply", "사람인 '홈페이지 지원' 공고를 회사 · 채용 사이트에서 지원한다. 화면을 읽고 이동 · 입력 · 체크 · 첨부 · 제출.",
         m.browser, lim.browser_calls_per_posting, browser_caps),
        ("mail", "지원 관련 메일 한 통을 분류하고, 지원 기록에 연결하고, 면접이면 일정을 등록한다.",
         m.light, lim.mail_model_calls, None),
        ("interview_prep", "면접 한 건의 예상 질문과 답변 뼈대 문서를 공고 · 서류 근거로 만든다. 면접 준비 작업에만 쓴다.",
         m.writer, lim.prep_model_calls, None),
        ("doc_analysis", "사용자 서류를 읽고 이력서 태그 · 포트폴리오 묶음 · 지원 조건을 근거와 함께 제안한다. 서류 분석 작업에만 쓴다.",
         m.light, lim.analysis_model_calls, None),
    ]
    subs = []
    for name, desc, model, calls, extra in specs:
        subs.append({
            "name": name,
            "description": desc,
            "system_prompt": load_prompt(name, settings),
            "tools": TOOLSETS[name],
            "model": make_model(model, max_tokens=OUT_TOKENS[name](lim), timeout=180)
            if name in OUT_TOKENS else make_model(model),
            "middleware": limits_for(calls, extra),
            # response_format 쓰지 않음 (AGENTS.md 2-7)
        })
    return subs


def build_agent(settings: Settings, checkpointer=None):
    """메인 에이전트. 작업 한 건 = 스레드 하나 (posting:{id} · mail:{message_id})."""
    from deepagents import create_deep_agent

    register_profile()
    return create_deep_agent(
        model=make_model(settings.models.light),
        tools=TOOLSETS["main"],
        system_prompt=load_prompt("main", settings),
        subagents=build_subagents(settings),
        middleware=limits_for(settings.limits.main_model_calls),
        checkpointer=checkpointer,
        name="job_assistant",
    )
