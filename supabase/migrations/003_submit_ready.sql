-- 003 (2026-12-12, #7): 자동 제출이 꺼져 있을 때 올리는 제출 승인 종류 추가
-- first_site_submit = 이 사이트 · 지원서 흐름의 첫 지원 (F-17), submit_ready = 자동 제출 꺼짐 (F-03)
alter table approvals drop constraint approvals_kind_check;
alter table approvals add constraint approvals_kind_check check (kind in
  ('ambiguous_posting', 'first_site_submit', 'submit_ready', 'calendar_conflict', 'email_reply', 'no_resume_match',
   'site_login', 'offer_decision'));
