# Attribute index: one copy per collection across providers, and purging out-of-date data

Code: `src/ada/comms/rest/db/attr_precedence.py`, `db/db_purge.py`, `db/attribute_index.py`;
routes in `routes/admin_db.py`; schema in migration `059_attr_precedence_purge.sql`.

## The attribute-index header: optional cross-provider hints

An `ada.assets/attribute-index@1` header may carry two OPTIONAL fields. Core reads them when
present and ignores them (with an ingest warning) when malformed; a provider that sends neither
loses nothing.

```json
{
  "schema": "ada.assets/attribute-index@1",
  "provider": "provider-a",
  "collection": "collection-x",
  "revision": "...",
  "match_key": "full_name",
  "coverage": {"provider-b": 0.98}
}
```

| field       | type                                | meaning |
|-------------|-------------------------------------|---------|
| `match_key` | `"full_name"` or `"source_ref"`     | The column that identifies one of this collection's nodes across providers. Node ids differ between providers by design, so overlap detection compares this column first and falls back to the other. Absent: `full_name` first. |
| `coverage`  | object: provider id -> number 0..1  | The provider's own claim of how much of that provider's copy of the same collection this copy holds. Shown beside the measured coverage in Admin -> Database; it never hides or drops anything on its own. |

Both are stored on the set's catalogue row (`attr_collections.match_key`, `coverage_hint`).

## Overlap, precedence, resolving

* `GET /api/admin/db/attr-overlaps?refresh=1` measures, for every collection indexed by two or
  more providers (outside personal scopes and corpora), a ~1% `TABLESAMPLE` of each partition
  looked up in the other (`full_name` btree; `source_ref` fallback under a statement timeout), and
  caches the result in `attr_overlaps`: coverage A-in-B and B-in-A, rows, bytes, revisions.
* `GET/PUT /api/admin/db/attr-precedence`: rules `{scope_pattern, collection?, providers, mode,
  min_coverage}`. The most specific rule wins: a collection rule over a scope-wide one, then an
  exact scope over a glob (`projects/*`) over the global `*`.
* At query time a partition is skipped when it is `shadowed_by` a provider whose partition of the
  same collection is readable in the same request, or when a rule ranks another readable provider
  first AND the measured coverage reaches `min_coverage`. A caller who cannot read the winner keeps
  reading the loser; naming only the loser's provider still reads it.
* `POST /api/admin/db/attr-resolve {collections | all, keep_provider, mode, min_coverage?, scope?,
  dry_run}` makes every other provider's copy lose to `keep_provider`'s. A loser in a scope that
  cannot read the winner yet (a project, with the winner in the provider store) is resolved
  together with the per-collection provider grant (attributes + geometry) that makes the winner
  readable there -- created first, in the same transaction that shadows the loser. The dry run
  lists those grants and the rows / bytes per collection; a loser below `min_coverage` is refused.
  The decision is kept in `attr_resolutions`.
* An ingest of a covered collection is skipped (`shadowed_by` in its result), and a sweep or
  apply-changes run marks such a collection `skipped (covered by <provider>)`, so a resolved copy
  does not come back.

## Purge out-of-date

`POST /api/admin/db/purge {kinds, scope?, provider?, collection?, older_than_days?, dry_run}`.
Kinds: `unlisted`, `shadowed`, `asset_revisions`, `staging`, `zombie_runs`, `build_tables` (see
`db/db_purge.py`). The preview returns counts and bytes per kind and per collection plus a
`token`; the confirm resends the identical spec with `dry_run: false` and the token, and runs
that stored plan once, each item re-checked just before it goes.

## Value suggestions

A key with at most 10,000 distinct values keeps its whole histogram in `attr_values`. One with
more is either near-unique -- its distinct values exceed half the rows carrying it (names, ids):
no histogram, listed in `near_unique_keys` -- or a large category that keeps a top-2000
histogram (`truncated_keys`).

`GET .../assets/search/values?key=&prefix=&match=&limit=&cursor=` answers one page (50 by
default, at most 200) as `{values, next_cursor, mode, complete, truncated, partial}`, ordered by
count desc, then value, with counts summed over partitions and scopes. The cursor is a keyset
position. The prefix matches case-insensitively, by a range on `lower(value)` (migration 060).
`mode: "browse"` keys page through their histograms. `mode: "search"` keys (truncated,
near-unique, or with no histogram) answer nothing without a prefix. With one, the partitions
without a whole histogram are scanned within a time budget, and the answer says `partial` when
they could not all be read. `POST /api/admin/db/attr-values-backfill` brings older sets to these
rules, a bounded slice per call: it covers keys with no histogram, and truncated keys of sets
built under the old 2000 cap (`value_stats_cap`).
