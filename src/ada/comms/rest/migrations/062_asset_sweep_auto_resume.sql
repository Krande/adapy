-- 062_asset_sweep_auto_resume.sql -- a restart no longer ends a sweep: another API instance adopts it.
--
-- A sweep's driver is a task in the API process that started it (routes/asset_sweeps.py). Until now
-- a rolling redeploy killed it, the run read `interrupted` once its heartbeat was 300 s old, and
-- only an admin's Resume drove it on. Now every API instance looks for such runs (at startup and
-- every half minute) and adopts them through that same resume:
--
-- * owner              -- the API instance driving the run. A driver's heartbeat stamps only a run
--                         it still owns, so a driver that lost its run (adopted elsewhere, or
--                         handed off) stops instead of driving it twice. NULL: nobody (handed off
--                         at shutdown, or a run from before this migration).
-- * resumed_count      -- every resume, manual or automatic.
-- * auto_resumed_count -- automatic resumes since the last manual one: capped, so a run that takes
--                         its API process down with it is left interrupted for a human.
-- * last_resumed_at / last_resumed_by -- the latest resume, and who (a user, or `auto: <instance>`).
--
-- On items, what a re-armed item needs to RE-ATTACH to the provider job that was in flight instead
-- of fetching the collection again from the start:
-- * fetch_key    -- where that job writes its summary (it names what it staged).
-- * fetch_target -- the target it fetched, for a sweep that runs one job per target.
--
-- Idempotent: IF NOT EXISTS throughout.

ALTER TABLE asset_sweep_runs
    ADD COLUMN IF NOT EXISTS owner              TEXT,
    ADD COLUMN IF NOT EXISTS resumed_count      INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS auto_resumed_count INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS last_resumed_at    TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS last_resumed_by    TEXT;

ALTER TABLE asset_sweep_items
    ADD COLUMN IF NOT EXISTS fetch_key    TEXT,
    ADD COLUMN IF NOT EXISTS fetch_target JSONB;

-- The adoption scan and the shutdown hand-off read running runs only.
CREATE INDEX IF NOT EXISTS asset_sweep_runs_running_idx ON asset_sweep_runs (heartbeat_at) WHERE status = 'running';
