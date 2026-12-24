-- 068_issue_bot_retries.sql -- the issue bot takes up again what it could not finish.
--
-- A row left in 'syncing' by a server that died stayed so for ever, and one that 'failed' because
-- the tracker could not be reached was never tried again. ``issue_bot_next_at`` is when a row may
-- be taken (again): for 'syncing' the end of its claim, which a running sync keeps moving on; for
-- 'failed' the next try, NULL when there is none. ``issue_bot_attempts`` counts the claims, so
-- the tries end. Rows that failed before this migration have 0 attempts and no next try: they
-- stay as they are.

ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS issue_bot_next_at TIMESTAMPTZ;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS issue_bot_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE audit_runs ADD COLUMN IF NOT EXISTS issue_bot_next_at TIMESTAMPTZ;
ALTER TABLE audit_runs ADD COLUMN IF NOT EXISTS issue_bot_attempts INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS audit_log_issue_bot_retry_idx ON audit_log (issue_bot_next_at)
    WHERE issue_bot_status = 'syncing' OR issue_bot_next_at IS NOT NULL;
