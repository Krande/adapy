-- 060_attr_values_paging.sql -- value suggestions served a page at a time from the histograms.
--
-- The values endpoint (`GET .../assets/search/values`) answers pages of 50 in (count desc, value
-- asc) order with a keyset cursor, and matches a typed prefix case-insensitively. Two indexes on
-- `attr_values` serve that without reading a key's whole histogram:
--   attr_values_lower_idx -- (part_key, key, lower(value)): a prefix is the range
--     `lower(value) >= p AND lower(value) < p'`, which this btree answers whatever plan the
--     statement gets. `value` is COLLATE "C", so lower() folds ASCII only and sorts by bytes.
--   attr_values_rank_idx -- (part_key, key, n DESC, value): one partition's page in rank order,
--     the cursor a range of it.
--
-- attr_collections gains:
--   near_unique_keys -- keys whose distinct values outgrew the histogram cap AND exceed half of the
--     rows carrying them (names, ids): they keep no histogram, are searched by prefix, and are
--     never backfilled.
--   value_stats_cap -- the per-key cap the set's histograms were built with. Sets ingested before
--     this migration were built with 2000; the backfill gives their truncated keys the current cap.
--
-- Idempotent: IF NOT EXISTS throughout, so a re-run changes nothing.

ALTER TABLE attr_collections
    ADD COLUMN IF NOT EXISTS near_unique_keys  TEXT[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS value_stats_cap   INT NOT NULL DEFAULT 2000;

CREATE INDEX IF NOT EXISTS attr_values_lower_idx ON attr_values (part_key, key, lower(value));
CREATE INDEX IF NOT EXISTS attr_values_rank_idx ON attr_values (part_key, key, n DESC, value);
