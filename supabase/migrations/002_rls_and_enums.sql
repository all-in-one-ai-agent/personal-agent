-- 002 (2026-12-11, #3): RLS 켜기 + 기록 enum 보강
-- 실행: Supabase SQL Editor 또는 python -m server.db.migrate

-- 1. RLS: 모든 테이블에 켜고 정책은 만들지 않는다 (7번 문서 1-3).
--    Data API(REST)는 프로젝트 생성 때 껐다. 서버는 postgres 계정으로 직접 붙고,
--    이 계정은 테이블 소유자 + BYPASSRLS라 영향을 받지 않는다 (12/11 확인).
alter table criteria       enable row level security;
alter table app_settings   enable row level security;
alter table sources        enable row level security;
alter table postings       enable row level security;
alter table judgments      enable row level security;
alter table judgment_items enable row level security;
alter table approvals      enable row level security;
alter table site_approvals enable row level security;
alter table applications   enable row level security;
alter table emails         enable row level security;
alter table interviews     enable row level security;
alter table runs           enable row level security;
alter table run_events     enable row level security;
alter table llm_usage      enable row level security;

-- 2. 메인 에이전트 · 외부 지원 · 회신 초안 기록용 값 추가 (4번 문서 에이전트 구성에 맞춤)
alter table llm_usage drop constraint llm_usage_task_check;
alter table llm_usage add constraint llm_usage_task_check check (task in
  ('main', 'judge', 'select_resume', 'write_answer', 'verify_answer', 'external_apply',
   'mail_classify', 'extract_schedule', 'reply_draft', 'interview_prep', 'other'));

alter table run_events drop constraint run_events_step_check;
alter table run_events add constraint run_events_step_check check (step in
  ('collect', 'judge', 'select_resume', 'apply', 'external_apply', 'mail', 'schedule', 'prep', 'system'));

-- 3. 단가는 계산하지 않는다 (Claude API 직접 사용, 12/10). 토큰만 집계
comment on column llm_usage.cost_credit is '비워 둠. 비용은 input_tokens · output_tokens로 집계';
