# AGENTS.md · 취업 비서 에이전트 (LangChain Personal Agent Hackathon)

이 파일은 이 레포에서 일하는 **모든 AI 에이전트(Claude Code, Codex 등)와 사람**의 공통 규칙이다.
Claude Code는 `CLAUDE.md`가 이 파일을 불러온다. 규칙을 바꿀 때는 **이 파일만** 고친다.

설계 문서는 노션 "LangChain Agent · 기술 설계" DB에 있다 (링크 7장). 이 레포에서 일하는 에이전트가 설계 문서도 같이 관리한다.

## 1. 과제 요약

- 구직자 한 명을 위한 개인 에이전트: 조건 등록 → 공고 수집(사람인) → 판정 → 지원(사람인 즉시지원 · 홈페이지 지원) → 결과 메일 분석 → 캘린더 → 면접 준비
- **LangChain Deep Agents 필수** (미사용 시 선정 제외, 사전설명회)
- 제출 마감: **2026-12-21(월) 20:00 KST**. 제출물: 10쪽 설명서, 3분 이내 영상, 고정 커밋 + README + 예제 데이터, 핵심 실행 기록 5건 이상
- LLM: Claude API (`ANTHROPIC_API_KEY`). 2026-12-10 MonoRouter에서 변경

## 2. 절대 하지 말 것

1. `.env` · `config.yaml` · `secrets/` · `browser_profile/` · 실제 수집 데이터 · 실제 메일 · 사람 이력서를 커밋하지 않는다. `.githooks/pre-commit`이 막는다. `--no-verify`, `git add -f`로 우회하지 않는다
2. `main` · `develop`에 직접 push하지 않는다. 항상 PR (예외: 2026-12-10 저장소 초기화 빈 커밋 1개)
3. 제출 · 캘린더 등록 · 메일 발송 도구가 `server/control/gate.py`의 `control_gate`를 거치지 않게 바꾸지 않는다 (N-03)
4. 개인 값(이름 · 연락처 · 주소 등)을 LLM 입력에 넣지 않는다. 에이전트에는 프로필 키 이름만 보인다 (F-33, N-07)
5. **실제 사이트에 테스트 제출하지 않는다.** 개발 · 테스트는 `test_site/`로만
6. 서브에이전트를 추가할 때 호출 상한(`ModelCallLimitMiddleware` · `ToolCallLimitMiddleware`)을 빼지 않는다. 서브에이전트는 기본 단계 상한이 9,999라 상한이 없으면 비용이 폭주한다 (4번 문서 2장, 12/10 진단)
7. 서브에이전트에 `response_format`을 쓰지 않는다. 결과는 기록 도구로 DB에 남긴다 (12/10 진단: 같은 도구를 반복 호출)
8. 커밋 · push · PR 생성은 사용자가 요청할 때만

## 3. 레포 구조

| 위치 | 내용 |
| --- | --- |
| `server/` | 에이전트 서버 (FastAPI · WebSocket · 스케줄러) |
| `server/agents/` | `create_deep_agent` 조립, 서브에이전트 정의, 모델 선택, 호출 상한 |
| `server/prompts/` | 5번 문서 지시문 원본 (`.md`). 노션은 링크만 |
| `server/tools/` | 3번 문서 도구 |
| `server/control/` | `control_gate` (통제 함수), 승인 대기 |
| `server/adapters/` | JobSource · MailSource · CalendarSink · RouteProvider 구현체 |
| `server/jobs/` | 수집 · 공고 처리 · 메일 작업 |
| `server/tracking/` | `run_events` 래퍼, 토큰 집계, LangSmith 메타데이터 |
| `server/db/` | Postgres 연결 (psycopg) |
| `supabase/migrations/` | DB 스키마. 바꾸면 새 번호 파일 + PR |
| `test_site/` | 사람인 흉내 + 가상 회사 A · B · C형 (6번 문서 2장) |
| `test_data/` · `golden/` | 가상 구직자 · 가상 공고 · 테스트 메일 / 골든셋 정답 |
| `eval/` | 골든셋 생성 · 검사 · 채점 |
| `app/` | Electron + React |
| `tests/` | pytest |

## 4. Git 규칙

- 브랜치: `main` · `develop` · `feat|fix|docs/#이슈-내용` (영어 소문자 kebab-case). 머지는 PR + 1명 확인
- 커밋: `type(scope): 무엇을 왜` (한국어 가능). type: `feat` `fix` `refactor` `docs` `test` `chore`. scope: `agent` `tool` `control` `db` `app` `test-site` `eval` `docs` `infra`(레포 설정 · 훅 · 의존성)
- `.githooks/commit-msg`가 형식을 검사한다
- 이슈 · PR · 커밋에 요구사항 ID(F · N · X)를 적는다. 예: `feat(control): control_gate 규칙 8개 구현 (N-03)`
- 제출 커밋에 태그 `submit-final`

## 5. 명령어

```bash
python -m venv .venv && .venv\Scripts\activate      # Windows (mac/linux: source .venv/bin/activate)
pip install -e ".[dev]"
playwright install chromium
git config core.hooksPath .githooks                  # 비밀 정보 차단 훅
python -m pytest -q                                  # 테스트
ruff check .                                         # 린트
python eval/check_judge_set.py && python eval/check_other_sets.py   # 골든셋 형식 검사
```

## 6. 에이전트 작업 원칙

- 도구를 추가 · 변경하면 3번 문서 표, `server/tools/`, 테스트를 같이 고친다
- 프롬프트를 고치면 골든셋 채점 결과(점수 · 토큰)를 PR에 붙인다
- 공고 · 메일은 번호만 쓰지 않고 회사명 · 공고명 · 메일 제목을 같이 적는다
- 확인 안 된 값(상한 등)은 `config.yaml`에 두고 코드에 박지 않는다
- 사실을 지어내지 않는다. 모르면 "확인 필요"로 남긴다

## 7. 설계 문서 (노션) · 진행 기록

Claude Code가 구현과 함께 노션 문서도 관리한다. Notion MCP로 읽고 쓴다.

| 문서 | 링크 |
| --- | --- |
| 기술 설계 DB (1~7번 문서 목록) | https://app.notion.com/p/4301d1613f518160a45ff2e08e213072 |
| 1. 요구사항 명세 (+ 요구사항 목록 DB) | https://app.notion.com/p/4301d1613f518137b364dbf64bf6819b |
| 요구사항 목록 DB (F · N · X, 담당 · 구현완료) | https://app.notion.com/p/4301d1613f518114870ed20186fd7360 |
| 2. 데이터 · DB 스키마 | https://app.notion.com/p/4301d1613f5181368d5fe53346734836 |
| 3. 도구(API) 설계 | https://app.notion.com/p/4301d1613f518176ba56ce4bf5b33546 |
| 4. 에이전트 설계 | https://app.notion.com/p/4311d1613f51810980aac67a3f5ea7f7 |
| 5. 프롬프트 설계 | https://app.notion.com/p/4321d1613f51813b89a6f13e6adf636b |
| 6. 테스트 환경 · 골든셋 | https://app.notion.com/p/4301d1613f5181078c6ef1c5602062b0 |
| 7. 기술 스택 · 레포 구조 | https://app.notion.com/p/4301d1613f51811a9fe3c46fc7fcb5c5 |
| 8. 앱 화면 설계 | https://app.notion.com/p/4371d1613f5181b38edacdba1b4aae4e |
| 진행 상황 DB (이슈별 진행 기록) | https://app.notion.com/p/4301d1613f5181318281c0b922536af9 |

규칙
- **기준은 레포 코드다.** 구현하면서 설계와 달라진 점이 생기면 같은 PR 안에서 해당 노션 문서도 고친다. 고칠 때는 고친 부분만이 아니라 그 변경으로 영향을 받는 다른 문서(1~8번)도 함께 점검한다
- 노션 문서를 고치면 맨 위 회색 콜아웃에 `vX.Y (날짜) · 무엇을 왜` 한 줄을 추가하고, 문서 속성 "버전" · "날짜"를 올린다. 결정은 "결정 필요" 표에 `✅ 결정(날짜): ...`로 남긴다
- 노션 문서에서 공고 · 메일은 번호만 쓰지 않고 회사명 · 공고명 · 메일 제목을 같이 쓴다. 문장에 엠대시를 쓰지 않는다
- 실제 문자열(SQL · 프롬프트)은 레포가 원본이다. 노션 2번 8장 SQL, 5번 지시문은 레포 링크로 바꿔 나간다
- 이슈를 끝내면: PR 머지 → 이슈 닫기 → 요구사항 목록 DB에서 해당 요구사항의 "구현완료" 체크 (완료 기준을 다 만족한 것만)
- 이슈를 끝내면 진행 상황 DB에 한 장을 남긴다. 이름 = 이슈 제목 + (#번호), 번호 = 이슈 제목의 [n/9], 분류 = 개발(설계만 한 건 설계, 설명서 · 영상은 제출물), 상태 = PR 올림 "검토 중" · 머지 "확정", 날짜 = 머지한 날.
  본문: 한 줄 요약 · 한 것 · 결과 숫자(테스트 · 골든셋 점수 · 토큰 · 모델) · 설계와 달라진 점(노션 문서 버전) · 남은 것 · 확인 필요 · 링크(PR · 이슈). 숫자는 PR에 적은 것만
- 설계 문서 상태: 구현으로 검증된 문서는 "초안" → "검토 중" → 팀 확인 후 "확정"
- 실제로 확인한 사실과 추측을 구분해서 적는다. 추측에는 "(추측)"을 붙인다
- 진행 순서와 시작 방법은 `docs/HANDOFF.md`
