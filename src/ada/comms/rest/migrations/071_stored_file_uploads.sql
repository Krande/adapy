-- 071_stored_file_uploads.sql -- who uploaded the file stored at a key.
--
-- One row per file of the shared scope or a project that a user uploaded. It decides who may replace the
-- file (``ada.comms.rest.replacing``); the audit log is for people to read and names no version.
--
-- ``version`` is the stored object's ETag as the upload left it. The row counts only while the object
-- still has it: once a job, an administrator's move or a deletion changed what is stored there, nobody
-- is known as its uploader, and none of them has to know of this table.
--
-- ``scope`` is the scope's storage prefix (``shared``, ``projects/<id>``). Files stored before this have
-- no row. Deleting a user deletes the rows: the uploader is then not known.

CREATE TABLE IF NOT EXISTS stored_file_uploads (
    scope        TEXT NOT NULL,
    key          TEXT NOT NULL,
    user_sub     TEXT NOT NULL REFERENCES users(sub) ON DELETE CASCADE,
    version      TEXT NOT NULL,
    uploaded_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (scope, key)
);

CREATE INDEX IF NOT EXISTS stored_file_uploads_user ON stored_file_uploads (user_sub);
