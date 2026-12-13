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

DB는 Supabase Postgres입니다. `DATABASE_URL`에는 대시보드 Connect → Direct → **Session pooler** 연결 문자열을 넣습니다 (직접 연결은 IPv6 전용, 트랜잭션 풀러는 advisory lock이 풀림). 스키마는 아래 명령으로 `supabase/migrations/`를 순서대로 적용합니다 (이미 적용한 것은 건너뜀).

```powershell
python -m server.db.migrate
```

재현용 지원 조건(`test_data/persona/criteria.yaml`)은 `python -m server.jobs.seed --config config.demo.yaml`로 DB에 넣습니다.

`DATABASE_URL`이 있으면 `pytest`가 임시 스키마를 만들어 DB 테스트를 돌리고 지웁니다. 없으면 DB 테스트는 건너뜁니다.

## 확인

```powershell
python -m pytest -q      # 통제 함수 · 에이전트 조립 · 골든셋 형식
ruff check .
```

골든셋 채점 (규칙 판정은 API 없이, 판정 에이전트는 Claude API를 부릅니다):

```powershell
python eval/score_rule_judge.py              # 규칙 조건 6개 × 30건
python eval/run.py --set judge               # judge 에이전트 30건 → eval_results/judge_*.json
python eval/run.py --set judge --ids p01,p21 # 일부만
python eval/run.py --set apply               # 사람인 즉시지원 9건 (로컬 테스트 사이트에만 제출) → apply_*.json · apply_review_*.md
python eval/run.py --set mail                # 메일 25통 재생 (분류 · 지원 연결 · 면접 · 캘린더 · 회신 승인) → mail_*.json
python eval/run.py --set external            # 외부 지원 10건 (가상 회사 사이트 A · B · C형, 로컬에만 제출) → external_*.json
python eval/run.py --set external --model sonnet --ids e03,e04   # 모델 비교
python eval/run.py --set prep --ids m04,m11  # 면접 준비 (면접 유형별 질문 구성 · 근거 검사) → prep_*.json · prep_review_*.md
```

## 서버 · CLI

```bash
python -m server.cli serve                   # 앱 서버 (127.0.0.1:8765, HTTP + WebSocket /ws) + 스케줄러
python -m server.cli serve --no-scheduler    # 스케줄러 없이
python -m server.cli collect                 # 수집 → 상세 · 판정 → 지원 한 회차
python -m server.cli process --apply-limit 3 # 이미 모은 공고만 처리
python -m server.cli mail                    # 메일 처리
python -m server.cli prep                    # 면접 준비 문서 (prep/)
python -m server.cli approvals               # 대기 중인 승인 요청
python -m server.cli approve <승인 ID> approve|reject
```

앱 접속 토큰은 환경 변수 `AGENT_SERVER_TOKEN` 또는 처음 켤 때 만드는 `secrets/server_token`입니다. 스케줄: 수집 `collect_interval_min`(기본 90분), 메일 · 면접 준비 10분, 애매 공고 묶음 알림 20:00, 멈춤 기한 확인 10분, 마감 지난 공고 원문 정리 04:00.

## 실제 연결 (사람인 · Gmail · Google 캘린더)

`config.yaml`에서 `sources: [saramin]`, `mail: gmail`, `calendar: google`로 둡니다. 처음 한 번만 아래를 직접 합니다.

```bash
python -m server.cli saramin-login   # 에이전트 크롬 창에서 '구글로 로그인'을 직접 누른다 (구글 로그인이 프로필에 남는다)
python -m server.cli google-login    # Gmail 읽기 · 캘린더 일정 동의 (secrets/google_client.json 필요)
```

- 사람인은 PC에 깔린 크롬을 보이는 창으로 씁니다. 사람인 로그인은 창을 닫으면 풀리므로, 서버가 창을 다시 열 때 에이전트가 '구글로 로그인'을 누릅니다. 구글이 계정 선택 · 비밀번호를 물으면 멈추고 앱에 알립니다 (`source.login_required`)
- Google OAuth 클라이언트: Google Cloud 콘솔에서 Gmail API · Calendar API를 켜고 "데스크톱 앱" OAuth 클라이언트를 만들어 `secrets/google_client.json`으로 저장합니다. 토큰이 만료되면 앱에 `google.reauth_required`가 오고 `google-login`으로 다시 연결합니다
- 실제 제출은 사이트별 첫 제출을 승인 카드로 확인한 뒤에 합니다 (N-03 규칙 5)

## 재현 (심사용)

실제 사람인 · Gmail 계정 없이 테스트 채용 사이트와 테스트 메일 재생으로 전 흐름을 돌립니다. 설정은 `config.demo.yaml`, 가상 구직자와 테스트 데이터는 `test_data/`, 정답은 `golden/`에 있습니다.

```bash
python -m server.cli demo --config config.demo.yaml   # 공고 8건 · 메일 7통: 수집 → 판정 → 지원(승인 · 거절) → 메일 → 면접 준비 (Claude API 약 80만 토큰)
python eval/export_runs.py --schema demo              # 통제 반응별 핵심 실행 기록 → eval_results/run_records_*.md
```

시연은 공유 DB의 `demo` 스키마를 새로 만들어 쓰고, 로컬 테스트 사이트에만 제출합니다.

## 개인정보

이력서 원본 · 개인 정보 · 키는 PC에만 둡니다(`.env`, `config.yaml`, 서류 폴더). LLM에는 개인 정보 항목 이름만 보이고 실제 값은 코드가 입력합니다. 레포의 예제 데이터는 전부 가상입니다.
