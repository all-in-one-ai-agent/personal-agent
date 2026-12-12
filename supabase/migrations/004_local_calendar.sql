-- 004 (2026-12-12, #8): 로컬 캘린더 · 면접 일시 승인 종류
-- 1. LocalCalendarSink(재현용)가 쓰는 일정 표. 실제 Google 캘린더는 이 표를 쓰지 않는다 (interviews.calendar_event_id만)
create table calendar_events (
  id                    uuid primary key default gen_random_uuid(),
  title                 text not null,
  starts_at             timestamptz not null,
  ends_at               timestamptz not null check (ends_at > starts_at),
  kind                  text not null default 'personal' check (kind in ('personal', 'interview')),
  application_id        uuid references applications (id),   -- 면접 일정: 지원 하나당 하나 (일정 변경이면 옮긴다)
  interview_id          uuid references interviews (id),
  created_at            timestamptz not null default now(),
  updated_at            timestamptz not null default now()
);
create unique index calendar_events_one_per_application on calendar_events (application_id) where kind = 'interview';
alter table calendar_events enable row level security;

-- 2. 승인 종류: interview_time = 후보 일시가 여러 개이거나 연도가 없어 사용자가 일시를 정해야 함 (F-23)
alter table approvals drop constraint approvals_kind_check;
alter table approvals add constraint approvals_kind_check check (kind in
  ('ambiguous_posting', 'first_site_submit', 'submit_ready', 'calendar_conflict', 'interview_time', 'email_reply',
   'no_resume_match', 'site_login', 'offer_decision'));
