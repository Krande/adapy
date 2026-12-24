-- 066_failures.sql -- failures of the server itself, one row per fingerprint.
--
-- A route that raises, a 5xx answer and the death of a server were only lines in a log. Each is
-- now counted in one row per fingerprint (``audit_issue.fingerprint``, the audit rows' own).
--
-- The columns are an allow-list (``ada.comms.rest.failures``): a route TEMPLATE, never a path;
-- an exception's type, never its message; ``frames`` holds this package's own modules and
-- functions. Nothing says who met a failure: ``users`` is only a number, and an approximate one
-- (the ids are kept in memory for the day, so a restart or a new day counts somebody again).
--
-- kind: 'route_error', 'server_death', 'server_restarted' (a stop by SIGTERM and a start of the
-- same instance right after) or 'over_cap' (how many failures did not fit the queue in memory).
-- ``post``: false for what is only listed. ``rss_kb``, ``in_flight`` and ``instance`` are the last
-- readings of a server that died or was restarted.

CREATE TABLE IF NOT EXISTS failures (
    fp          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    route       TEXT,
    method      TEXT,
    status      INTEGER,
    exc_type    TEXT,
    frames      JSONB NOT NULL DEFAULT '[]'::jsonb,
    version     TEXT,
    post        BOOLEAN NOT NULL DEFAULT TRUE,
    count       BIGINT NOT NULL DEFAULT 0,
    users       BIGINT NOT NULL DEFAULT 0,
    first_seen  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    instance    TEXT,
    rss_kb      BIGINT,
    in_flight   JSONB
);

CREATE INDEX IF NOT EXISTS failures_last_seen ON failures (last_seen DESC);
