# 취업 비서 에이전트 (personal-agent)

구직자 한 명을 위한 개인 에이전트입니다. 지원 조건을 등록하면 사람인 공고를 수집하고, 조건에 맞는지 근거와 함께 판정하고, 맞는 공고에 지원하고, 결과 메일을 읽어 면접 일정을 캘린더에 올리고 면접 준비 문서를 만듭니다. 외부에 흔적이 남는 행동(제출 · 일정 등록 · 메일 발송)은 코드의 통제 함수를 거치고, 필요하면 사용자 승인을 받습니다.

2026 LangChain Personal Agent Hackathon 출품작입니다. LangChain Deep Agents로 만들었습니다.

> 현재 상태 (2026-12-10): 레포 뼈대. 통제 함수 · 에이전트 조립(호출 상한 포함) · 프롬프트 · 골든셋까지 있고, 도구 · 테스트 사이트 · 앱은 구현 전입니다.

## 구조

```text
데스크톱 앱 (Electron + React) ←WebSocket→ 에이전트 서버 (Python)
                                              ├─ 스케줄러: 수집 · 공고 처리 · 메일
                                              ├─ 메인 에이전트 (Deep Agents)
                                              │    └─ 서브에이전트: judge · apply · external_apply · mail
                                              ├─ 통제 함수 control_gate
                                              └─ Supabase (Postgres) · Claude API · LangSmith
```

## 설치 (Windows)

```powershell
git clone https://github.com/all-in-one-ai-agent/personal-agent
cd personal-agent
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
playwright install chromium
git config core.hooksPath .githooks
copy .env.example .env          # ANTHROPIC_API_KEY, DATABASE_URL 입력
copy config.example.yaml config.yaml
```

DB는 Supabase 프로젝트의 SQL Editor에서 `supabase/migrations/001_init.sql`을 실행해 만듭니다.

## 확인

```powershell
python -m pytest -q      # 통제 함수 · 에이전트 조립 · 골든셋 형식
ruff check .
```

## 재현 (심사용, 준비 중)

실제 사람인 · Gmail 계정 없이 테스트 채용 사이트와 테스트 메일 재생으로 전 흐름을 돌립니다. 설정은 `config.demo.yaml`, 가상 구직자와 테스트 데이터는 `test_data/`, 정답은 `golden/`에 있습니다. 실행 명령은 구현하면서 채웁니다.

## 개인정보

이력서 원본 · 개인 정보 · 키는 PC에만 둡니다(`.env`, `config.yaml`, 서류 폴더). LLM에는 개인 정보 항목 이름만 보이고 실제 값은 코드가 입력합니다. 레포의 예제 데이터는 전부 가상입니다.
