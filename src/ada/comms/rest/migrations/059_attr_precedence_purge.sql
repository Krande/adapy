-- 059_attr_precedence_purge.sql -- one copy per collection across PROVIDERS, and purging what is out of date.
--
-- Two providers may index the same collection (one exports from the design system, another from a
-- viewer's cache of it); their node ids differ by design, so the copies are matched by `full_name`
-- (falling back to `source_ref`), not by id. Everything here is idempotent: every statement is
-- IF NOT EXISTS, so a re-run (or a database that already has a column) changes nothing.
--
-- attr_collections gains:
--   source_status / source_checked_at -- what the provider's own listing said at the last sweep
--     (`listed` / `unlisted`): an `unlisted` set is one its provider no longer offers.
--   shadowed_by / shadowed_at -- a set an admin resolved in favour of another provider's copy of the
--     same collection: kept on disk, never read by search (db/attr_precedence.py).
--   truncated_keys -- high-cardinality keys whose `attr_values` histogram holds only the top values
--     (not every one): value autocomplete reads them without scanning, flagged `truncated`.
--   match_key / coverage_hint -- what the attribute-index header declared, when it did: the column
--     that identifies a node across providers, and the provider's own claim of how much of another
--     provider's copy it covers. Core reads them as hints only; coverage is always measured.
--
-- attr_provider_precedence: which provider's copy wins, per scope pattern and (optionally) per
--   collection -- the most specific rule applies. `mode` says what resolving does to the losers
--   (`shadow`: hide them; `drop`: drop them); `min_coverage` is how much of the loser the winner must
--   hold (measured, attr_overlaps) before anything is hidden or dropped.
-- attr_overlaps: the measured overlap of two providers' copies of one collection (a ~1% sample of
--   each side looked up in the other), cached because measuring reads both partitions.
-- attr_resolutions: the admin's decisions ("in this collection, provider B loses to provider A"),
--   kept after the loser is dropped so an ingest or a sweep does not bring it back.
-- db_purges: every purge preview (its exact spec and plan) and, once confirmed, what it did. The
--   confirm names the preview's token and runs that plan, nothing recomputed in between.

ALTER TABLE attr_collections
    ADD COLUMN IF NOT EXISTS source_status      TEXT,
    ADD COLUMN IF NOT EXISTS source_checked_at  TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS shadowed_by        TEXT,
    ADD COLUMN IF NOT EXISTS shadowed_at        TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS truncated_keys     TEXT[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS match_key          TEXT,
    ADD COLUMN IF NOT EXISTS coverage_hint      JSONB;

CREATE INDEX IF NOT EXISTS attr_collections_collection_idx ON attr_collections (collection);

CREATE TABLE IF NOT EXISTS attr_provider_precedence (
    id             BIGSERIAL PRIMARY KEY,
    scope_pattern  TEXT NOT NULL DEFAULT '*',
    collection     TEXT,
    providers      TEXT[] NOT NULL,
    mode           TEXT NOT NULL DEFAULT 'shadow' CHECK (mode IN ('shadow', 'drop')),
    min_coverage   DOUBLE PRECISION NOT NULL DEFAULT 0.95 CHECK (min_coverage > 0 AND min_coverage <= 1),
    set_by         TEXT,
    set_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT attr_provider_precedence_collection_lower CHECK (collection IS NULL OR collection = lower(collection))
);

CREATE UNIQUE INDEX IF NOT EXISTS attr_provider_precedence_identity
    ON attr_provider_precedence (scope_pattern, COALESCE(collection, ''));

CREATE TABLE IF NOT EXISTS attr_overlaps (
    collection      TEXT NOT NULL,
    scope_a         TEXT NOT NULL,
    provider_a      TEXT NOT NULL,
    scope_b         TEXT NOT NULL,
    provider_b      TEXT NOT NULL,
    rows_a          BIGINT NOT NULL DEFAULT 0,
    rows_b          BIGINT NOT NULL DEFAULT 0,
    bytes_a         BIGINT NOT NULL DEFAULT 0,
    bytes_b         BIGINT NOT NULL DEFAULT 0,
    revision_a      TEXT,
    revision_b      TEXT,
    ingested_a      TIMESTAMPTZ,
    ingested_b      TIMESTAMPTZ,
    sample_a        INT NOT NULL DEFAULT 0,
    sample_b        INT NOT NULL DEFAULT 0,
    a_in_b          DOUBLE PRECISION,
    b_in_a          DOUBLE PRECISION,
    match_key       TEXT,
    note            TEXT,
    computed_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (collection, scope_a, provider_a, scope_b, provider_b)
);

CREATE TABLE IF NOT EXISTS attr_resolutions (
    collection     TEXT NOT NULL,
    loser          TEXT NOT NULL,
    winner         TEXT NOT NULL,
    mode           TEXT NOT NULL CHECK (mode IN ('shadow', 'drop')),
    coverage       DOUBLE PRECISION,
    resolved_by    TEXT,
    resolved_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (collection, loser)
);

CREATE TABLE IF NOT EXISTS db_purges (
    token          TEXT PRIMARY KEY,
    spec           JSONB NOT NULL,
    plan           JSONB NOT NULL,
    created_by     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    confirmed_by   TEXT,
    confirmed_at   TIMESTAMPTZ,
    result         JSONB
);

CREATE INDEX IF NOT EXISTS db_purges_created_idx ON db_purges (created_at DESC);
