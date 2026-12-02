-- 061_attr_overlaps_exact.sql -- exact cross-provider coverage, cached beside the sampled one.
--
-- attr_overlaps.a_in_b / b_in_a are estimates from a row sample. Before an admin DROPS a loser's
-- copy (attr_precedence.resolve, mode=drop) the coverage of the loser in the kept copy is counted
-- over ALL the loser's rows instead, and cached here per direction:
--   exact_a_in_b / exact_b_in_a          -- the share of A's rows B holds (and the reverse)
--   exact_a_in_b_key / exact_b_in_a_key  -- the two partitions (table, revision, ingest) it was
--                                          counted on; a value whose key no longer matches is stale
--   exact_at                             -- when the last exact count was stored
--
-- Idempotent: IF NOT EXISTS throughout, so a re-run changes nothing.

ALTER TABLE attr_overlaps
    ADD COLUMN IF NOT EXISTS exact_a_in_b      DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS exact_b_in_a      DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS exact_a_in_b_key  TEXT,
    ADD COLUMN IF NOT EXISTS exact_b_in_a_key  TEXT,
    ADD COLUMN IF NOT EXISTS exact_at          TIMESTAMPTZ;
