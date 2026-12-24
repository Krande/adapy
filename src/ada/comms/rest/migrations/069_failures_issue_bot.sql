-- 069_failures_issue_bot.sql -- post the server's own failures through the issue bot.
--
-- The ``issue_bot_*`` columns are the audit rows' (migrations 011 and 068). A failure is one row
-- however often it happens, so it also keeps its issue, and ``issue_count``: its count when it was
-- last synced, to tell that it happened again.

ALTER TABLE failures ADD COLUMN IF NOT EXISTS issue_bot_status TEXT;
ALTER TABLE failures ADD COLUMN IF NOT EXISTS issue_bot_last_error TEXT;
ALTER TABLE failures ADD COLUMN IF NOT EXISTS issue_bot_synced_at TIMESTAMPTZ;
ALTER TABLE failures ADD COLUMN IF NOT EXISTS issue_bot_next_at TIMESTAMPTZ;
ALTER TABLE failures ADD COLUMN IF NOT EXISTS issue_bot_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE failures ADD COLUMN IF NOT EXISTS issue_number INTEGER;
ALTER TABLE failures ADD COLUMN IF NOT EXISTS issue_url TEXT;
ALTER TABLE failures ADD COLUMN IF NOT EXISTS issue_opened_at TIMESTAMPTZ;
ALTER TABLE failures ADD COLUMN IF NOT EXISTS issue_count BIGINT NOT NULL DEFAULT 0;
