-- 취업 비서 에이전트 DB 스키마 v0.3 (Supabase / Postgres)
-- 원칙: 서류 원본, 집 주소, 계정 정보, 메일 본문, 지원서에 넣은 개인 값은 여기에 저장하지 않는다 (N-07)

-- 1. 사용자 설정 ---------------------------------------------------------

create table criteria (                          -- 지원 조건 (F-01). 수정하면 새 버전 행을 만든다
  id                    bigint generated always as identity primary key,
  version               int not null unique,
  is_active             boolean not null default false,
  keywords              text[] not null default '{}',
  regions               text[] not null default '{}',
  max_experience_years  int,                     -- null = 조건 없음
  min_company_size      int,                     -- 사원 수
  employment_types      text[] not null default '{}',
  min_salary_manwon     int,                     -- 연봉 하한 (만원)
  exclude_companies     text[] not null default '{}',
  created_at            timestamptz not null default now()
);
create unique index criteria_one_active on criteria (is_active) where is_active;

create table app_settings (                      -- 자동화 수준 · 수집 간격 (F-03, N-08). 1행만 둔다
  id                    int primary key default 1 check (id = 1),
  auto_submit           boolean not null default false,
  review_batch_time     time not null default '20:00',
  collect_interval_min  int not null default 90,
  page_delay_sec        int not null default 5,
  apply_interval_sec    int not null default 60, -- 지원과 지원 사이 간격 (한 건씩 처리)
  max_retries           int not null default 2,  -- N-12
  run_state             text not null default 'active' check (run_state in ('active', 'paused', 'stopped')),
                                                 -- F-34: paused = 새 지원만 멈춤, stopped = 입사 확정으로 수집 · 지원 정지
  paused_until          timestamptz,             -- run_state = paused일 때 다시 물어볼 시각
  check (run_state <> 'paused' or paused_until is not null),
  updated_at            timestamptz not null default now()
);

-- 2. 수집 ----------------------------------------------------------------

create table sources (                           -- 공고 출처 (F-05, F-06, F-08)
  id                    text primary key,        -- 예: saramin, test_site, company:acme
  kind                  text not null check (kind in ('platform', 'company_page', 'test')),
  base_url              text not null,
  status                text not null default 'active' check (status in ('active', 'paused', 'blocked')),
  blocked_reason        text,                    -- 캡차 · 로그인 만료 등
  last_collected_at     timestamptz
);

create table postings (                          -- 공고 (F-05~F-07)
  id                    uuid primary key default gen_random_uuid(),
  source_id             text not null references sources (id),
  external_id           text not null,           -- 사람인은 rec_idx
  title                 text not null,
  company               text not null,
  location              text,
  experience_text       text,                    -- 화면 표기 원문 (예: 경력 3년↑)
  experience_min_years  int,
  experience_max_years  int,
  education_text        text,
  employment_type       text,
  salary_text           text,
  salary_min_manwon     int,
  company_size          int,                     -- 정보 없으면 null → 판정에서 '정보 없음'
  deadline              date,
  url                   text not null,
  apply_method          text not null default 'unknown' check (apply_method in ('platform', 'homepage', 'unknown')),
  detail_text           text,                    -- 공고 상세 원문 (판정 근거 대조용, 본인 장부에만)
  raw                   jsonb,                   -- 목록에서 읽은 원본
  stage                 text not null default 'collected'
                        check (stage in ('collected', 'excluded', 'ambiguous', 'passed', 'applying', 'done', 'manual')),
  collected_at          timestamptz not null default now(),
  unique (source_id, external_id)                -- F-07 중복 제거
);

-- 3. 판정 ----------------------------------------------------------------

create table judgments (                         -- 판정 (F-09, F-10)
  id                    uuid primary key default gen_random_uuid(),
  posting_id            uuid not null references postings (id),
  criteria_version      int not null references criteria (version),
  verdict               text not null check (verdict in ('pass', 'ambiguous', 'excluded')),
  decided_by            text not null check (decided_by in ('rule', 'llm', 'user')),
  model                 text,                    -- LLM이 판단했으면 모델 이름
  created_at            timestamptz not null default now(),
  unique (posting_id, criteria_version)
);

create table judgment_items (                    -- 조건별 결과 · 근거 (F-09, F-11, F-12)
  id                    bigint generated always as identity primary key,
  judgment_id           uuid not null references judgments (id) on delete cascade,
  criterion             text not null check (criterion in
                          ('keyword', 'region', 'experience', 'company_size', 'employment_type', 'salary', 'exclude_company')),
  result                text not null check (result in ('met', 'violated', 'unknown')),
  method                text not null check (method in ('rule', 'llm')),
  reason                text not null,
  evidence_quote        text,                    -- 공고 원문 문장. 없으면 null
  evidence_verified     boolean not null default false,  -- 원문에 실제로 있는지 코드로 대조한 결과
  unique (judgment_id, criterion)
);

-- 4. 승인 · 지원 ----------------------------------------------------------

create table approvals (                         -- 승인 요청 대기열 (F-13, F-17, F-24, F-25, F-30)
  id                    uuid primary key default gen_random_uuid(),
  kind                  text not null check (kind in
                          ('ambiguous_posting', 'first_site_submit', 'calendar_conflict', 'email_reply', 'no_resume_match',
                           'site_login',          -- F-16: 외부 사이트 가입 · 로그인 필요. 사용자가 직접 하고 '완료'를 누름
                           'offer_decision')),    -- F-34: 최종 합격 후 계속 / 잠시 멈춤 / 입사 확정
  posting_id            uuid references postings (id),
  interview_id          uuid,                    -- interviews 생성 후 참조 추가
  email_id              uuid,                    -- emails 생성 후 참조 추가
  summary               text not null,           -- 화면에 보여줄 한 줄
  payload               jsonb,                   -- 화면 표시용 부가 정보 (개인 값 제외)
  status                text not null default 'pending' check (status in ('pending', 'approved', 'rejected', 'expired')),
  requested_at          timestamptz not null default now(),
  decided_at            timestamptz,
  decision_note         text
);

create table site_approvals (                    -- 사이트별 첫 지원 승인 기록 (F-17)
  site_key              text primary key,        -- 도메인 + 지원서 화면 흐름 서명
  flow_signature        text not null,           -- 칸 구성이 바뀌면 달라지는 값
  approval_id           uuid not null references approvals (id),
  approved_at           timestamptz not null default now()
);

create table applications (                      -- 지원 (F-14~F-20, F-22, N-13)
  id                    uuid primary key default gen_random_uuid(),
  posting_id            uuid not null unique references postings (id),  -- N-13: 공고당 1건
  resume_file           text,                    -- 파일 이름만. 내용은 로컬
  resume_reason         text,                    -- 이 이력서를 고른 이유 (F-14)
  submit_status         text not null default 'submitting' check (submit_status in
                          ('submitting', 'submitted', 'failed', 'skipped', 'manual', 'needs_check')),
  submit_reason         text,                    -- 실패 · 건너뜀 · 수동 전환 이유
  filled_fields         jsonb,                   -- 채운 칸의 라벨과 출처 키만 (값은 저장 안 함)
  submitted_at          timestamptz,
  result_status         text check (result_status in ('applied', 'doc_pass', 'rejected', 'interview', 'offer', 'accepted', 'offer_declined', 'closed')),
                                                 -- F-34: accepted = 입사 확정, offer_declined = 합격 후 안 감
  updated_at            timestamptz not null default now()
);

-- 5. 메일 · 면접 ----------------------------------------------------------

create table emails (                            -- 지원 관련 메일 (F-21, F-22)
  id                    uuid primary key default gen_random_uuid(),
  gmail_message_id      text not null unique,
  received_at           timestamptz not null,
  sender_domain         text,
  company_guess         text,
  subject               text,
  category              text not null check (category in
                          ('interview', 'pass', 'reject', 'receipt', 'ad', 'unrelated', 'unclear')),
  application_id        uuid references applications (id),
  summary               text,                    -- 본문은 저장하지 않고 요약만
  needs_reply           boolean not null default false,
  processed_at          timestamptz not null default now()
);

create table interviews (                        -- 면접 (F-23~F-29)
  id                    uuid primary key default gen_random_uuid(),
  application_id        uuid references applications (id),
  email_id              uuid not null references emails (id),
  starts_at             timestamptz,             -- 후보가 여러 개면 null + 승인 요청
  is_online             boolean,
  location_text         text,                    -- 회사 주소 · 화상 링크 (사용자 집 주소 아님)
  interview_type        text,                    -- 1차 실무 · 2차 인성 등
  evidence_quote        text,                    -- 일정을 뽑은 메일 문장
  reply_due             date,
  calendar_event_id     text,
  travel_minutes        int,                     -- F-26 결과 (경로 상세 · 출발지는 저장 안 함)
  leave_at              timestamptz,             -- 출발 권장 시각
  prep_doc_file         text,                    -- 예상 질문 문서 파일 이름 (로컬)
  briefing_at           timestamptz,
  created_at            timestamptz not null default now(),
  unique (email_id)
);

alter table approvals add constraint approvals_interview_fk foreign key (interview_id) references interviews (id);
alter table approvals add constraint approvals_email_fk foreign key (email_id) references emails (id);

-- 6. 기록 ----------------------------------------------------------------

create table runs (                              -- 실행 1회 (N-04)
  id                    uuid primary key default gen_random_uuid(),
  trigger               text not null check (trigger in ('schedule', 'manual', 'event', 'cli')),
  started_at            timestamptz not null default now(),
  ended_at              timestamptz,
  status                text not null default 'running' check (status in ('running', 'done', 'failed', 'stopped')),
  langsmith_trace_id    text
);

create table run_events (                        -- 판단 · 도구 호출 기록 (N-04, N-05, F-31)
  id                    bigint generated always as identity primary key,
  run_id                uuid not null references runs (id),
  ts                    timestamptz not null default now(),
  step                  text not null check (step in ('collect', 'judge', 'select_resume', 'apply', 'mail', 'schedule', 'prep', 'system')),
  tool                  text,
  input_summary         text,
  evidence              text,
  result                text,
  control               text check (control in ('silent', 'hold', 'approval', 'auto', 'stop')),
  posting_id            uuid references postings (id),
  application_id        uuid references applications (id),
  approval_id           uuid references approvals (id),
  langsmith_run_id      text
);

create table llm_usage (                         -- 토큰 사용량 (N-06, N-11)
  id                    bigint generated always as identity primary key,
  run_id                uuid not null references runs (id),
  run_event_id          bigint references run_events (id),
  task                  text not null check (task in ('judge', 'select_resume', 'write_answer', 'verify_answer', 'mail_classify', 'extract_schedule', 'interview_prep', 'other')),
  model                 text not null,
  input_tokens          int not null,
  output_tokens         int not null,
  cost_credit           numeric,                 -- MonoRouter 단가 확정 후 계산
  langsmith_run_id      text,
  created_at            timestamptz not null default now()
);

-- 자주 쓰는 조회
create index postings_stage_idx on postings (stage);
create index approvals_pending_idx on approvals (status) where status = 'pending';
create index run_events_run_idx on run_events (run_id, ts);
create index llm_usage_task_idx on llm_usage (task, model);
