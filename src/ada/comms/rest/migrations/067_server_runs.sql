-- 067_server_runs.sql -- one row per run of the server, to tell when one died.
--
-- A run writes a heartbeat every 15 s (``ada.comms.rest.server_runs``): its memory use and the
-- templates of the routes it is answering. ``beats`` counts them, so another run sees that a
-- heartbeat stands still without comparing clocks. ``stopping_at`` is written the moment the
-- server is told to stop, ``ended_at`` when it has shut down.
--
-- state: 'running', 'ended', 'dead' (went silent without being told to stop) or 'restarted' (told
-- to stop by SIGTERM, and the same instance started again right after). ``failure_fp``: the row of
-- ``failures`` a dead run was counted in, to take it back if the run turns out to be alive.
--
-- ``failures.settle_at``: a death is not posted before then, for the same reason.

CREATE TABLE IF NOT EXISTS server_runs (
    run_id      UUID PRIMARY KEY,
    instance    TEXT NOT NULL,
    version     TEXT,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    beat_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    beats       BIGINT NOT NULL DEFAULT 0,
    rss_kb      BIGINT,
    in_flight   JSONB NOT NULL DEFAULT '{}'::jsonb,
    stopping_at TIMESTAMPTZ,
    stop_signal TEXT,
    ended_at    TIMESTAMPTZ,
    state       TEXT NOT NULL DEFAULT 'running',
    failure_fp  TEXT,
    CONSTRAINT server_runs_state CHECK (state IN ('running', 'ended', 'dead', 'restarted'))
);

CREATE INDEX IF NOT EXISTS server_runs_running ON server_runs (beat_at) WHERE state = 'running';

ALTER TABLE failures ADD COLUMN IF NOT EXISTS settle_at TIMESTAMPTZ;
