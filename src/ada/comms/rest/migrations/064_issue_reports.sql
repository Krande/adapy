-- 064_issue_reports.sql -- the admin issue-report log: issues users report from the viewer.
--
-- One row per report (Help > Report an issue, ``POST /api/issue-reports``). It holds what an admin
-- needs to reproduce the report: the user's own account (summary, what happened, what was expected,
-- steps), the viewer's and the server's versions (``env``), the undo/redo history leading up to it
-- (``trail``), console errors, the open models (``model``), and the attachments stored as files in
-- an admin-only corpus (``assets``: name -> {key, size}).
--
-- Read only under /api/admin (Admin > Reports). The issue tracker gets a short summary and a deep
-- link to the row (``ada.comms.rest.issue_report.report_issue_body``); ``post_status`` records how
-- that went: 'pending' (not tried yet), 'posted', 'skipped' (no tracker configured), 'failed'.

CREATE TABLE IF NOT EXISTS issue_reports (
    id              UUID PRIMARY KEY,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    user_sub        TEXT NOT NULL,
    user_name       TEXT,
    user_email      TEXT,
    summary         TEXT NOT NULL,
    what_happened   TEXT NOT NULL,
    expected        TEXT NOT NULL,
    steps           TEXT NOT NULL DEFAULT '',
    trail           JSONB NOT NULL DEFAULT '[]'::jsonb,
    console_errors  JSONB NOT NULL DEFAULT '[]'::jsonb,
    env             JSONB NOT NULL DEFAULT '{}'::jsonb,
    model           JSONB,
    assets          JSONB NOT NULL DEFAULT '{}'::jsonb,
    post_status     TEXT NOT NULL DEFAULT 'pending',
    post_error      TEXT,
    issue_number    INTEGER,
    issue_url       TEXT,
    CONSTRAINT issue_reports_post_status CHECK (post_status IN ('pending', 'posted', 'skipped', 'failed'))
);

CREATE INDEX IF NOT EXISTS issue_reports_created_at ON issue_reports (created_at DESC);
