-- 070_report_shares.sql -- copies of models a reporter shares with the admins.
--
-- One ``report_shares`` row per issue report whose reporter shared files, one ``report_share_files``
-- row per file, one ``report_share_opens`` row per time somebody opened a copy. The bytes lie under
-- ``report_copies/<instance>/<report>/`` in storage (``ada.comms.rest.report_share``), a place no
-- listing knows. The database decides who may read a copy and whether it is still shared: a row with
-- ``ended_at`` set refuses every read, whatever still lies in storage. ``purged_at`` is set once the
-- bytes are gone; until then the deletion is tried again at ``purge_next_at``.
--
-- ``report_share_instance`` holds this database's own random id. It is part of every path, so a server
-- with another database on the same bucket never takes these copies for leftovers of its own.
--
-- The file's own name is kept here only: not in a storage key and not in a log line.

CREATE TABLE IF NOT EXISTS report_share_instance (
    one  BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (one),
    id   UUID NOT NULL DEFAULT gen_random_uuid()
);
INSERT INTO report_share_instance DEFAULT VALUES ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS report_shares (
    report_id        UUID PRIMARY KEY REFERENCES issue_reports(id) ON DELETE RESTRICT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at       TIMESTAMPTZ NOT NULL,
    issue_closed_at  TIMESTAMPTZ,
    issue_checked_at TIMESTAMPTZ,
    ended_at         TIMESTAMPTZ,
    ended_by         TEXT,
    end_reason       TEXT,
    purged_at        TIMESTAMPTZ,
    purge_next_at    TIMESTAMPTZ,
    purge_error      TEXT,
    derived_bytes    BIGINT NOT NULL DEFAULT 0,
    job_ids          TEXT[] NOT NULL DEFAULT '{}',
    post_due_at      TIMESTAMPTZ,
    post_attempts    INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT report_shares_end_reason CHECK (end_reason IN ('withdrawn', 'issue_closed', 'expired')),
    CONSTRAINT report_shares_ended CHECK ((ended_at IS NULL) = (end_reason IS NULL)),
    CONSTRAINT report_shares_purged CHECK (purged_at IS NULL OR ended_at IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS report_shares_open ON report_shares (expires_at) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS report_shares_purge_due ON report_shares (purge_next_at)
    WHERE ended_at IS NOT NULL AND purge_next_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS report_shares_post_due ON report_shares (post_due_at) WHERE post_due_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS report_share_files (
    id              UUID PRIMARY KEY,
    report_id       UUID NOT NULL REFERENCES report_shares(report_id) ON DELETE CASCADE,
    model_index     INTEGER NOT NULL,
    name            TEXT NOT NULL,
    ext             TEXT NOT NULL,
    source          TEXT NOT NULL CHECK (source IN ('stored', 'upload')),
    state           TEXT NOT NULL CHECK (state IN ('copying', 'uploading', 'shared', 'failed')),
    reason          TEXT,
    reserved_bytes  BIGINT NOT NULL DEFAULT 0,
    size            BIGINT,
    source_version  JSONB,
    incoming_key    TEXT,
    deadline        TIMESTAMPTZ,
    UNIQUE (report_id, model_index)
);

CREATE INDEX IF NOT EXISTS report_share_files_waiting ON report_share_files (deadline)
    WHERE state IN ('copying', 'uploading');

CREATE TABLE IF NOT EXISTS report_share_opens (
    id          UUID PRIMARY KEY,
    report_id   UUID NOT NULL REFERENCES report_shares(report_id) ON DELETE CASCADE,
    file_id     UUID NOT NULL REFERENCES report_share_files(id) ON DELETE CASCADE,
    user_sub    TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('view', 'download')),
    opened_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at  TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS report_share_opens_report ON report_share_opens (report_id, opened_at DESC);
