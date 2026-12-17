-- 065_feedback.sql -- the Feedback panel: a category per report, and the reporter's own log.
--
-- The Feedback panel (``POST /api/feedback``, routes/feedback.py) stores into the issue-report log
-- of migration 064: a feedback item is an ``issue_reports`` row with a ``category`` (bug, feature,
-- question, performance, docs; the rows Help > Report an issue filed before are bugs). For a
-- category other than bug, ``what_happened`` holds the reporter's notes and ``expected`` is empty.
--
-- ``user_sub`` is indexed so a user's own log (``GET /api/feedback/mine``) and the per-user rate
-- limit read one index range.

ALTER TABLE issue_reports ADD COLUMN IF NOT EXISTS category TEXT NOT NULL DEFAULT 'bug';

CREATE INDEX IF NOT EXISTS issue_reports_user_created ON issue_reports (user_sub, created_at DESC);
