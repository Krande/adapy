"""The provider-neutral attribute index: ingest of ``attribute-index.ndjson.gz`` and the search
behind ``POST /scopes/{scope}/assets/search``. See migration 037 for the storage layout.

INGEST STREAMS. An index of a large collection is a gigabyte of NDJSON (a hundred megabytes
gzipped): it is decompressed as it arrives, split into lines, parsed a batch at a time on a
thread (so the worker's event loop keeps answering its heartbeats) and COPYed in batches into a
table nobody reads yet. Nothing ever holds the whole file, or all of its rows.

THE SWAP IS ONE TRANSACTION. The loaded table is indexed and analysed while it is still
standalone; then the old partition is detached and dropped and the new one renamed into its name
and attached, together. A search that started before the swap finishes against the old rows; one
that starts after it sees only the new ones. Two ingests of the same collection are serialised on
a session advisory lock keyed by the partition, which is also what makes clearing a crashed
ingest's leftover table safe.

SEARCH NEVER INTERPOLATES WHAT A CALLER SENT. Keys and values travel as bind parameters --
equality and IN as a JSON containment object (``attrs @> $n::jsonb``, which the GIN
``jsonb_path_ops`` index answers), prefix as ``attrs->>$k LIKE $p`` with the LIKE wildcards in the
prefix escaped. The only identifiers spliced into SQL are partition names this module generated,
checked against their own grammar before use.

NEGATIVE FILTERS ARE EXACT COMPLEMENTS. ``ne`` / ``not_in`` are ``NOT (<the eq/in probes>)``: they
match every node whose value differs *or that has no such key*, and a value matched by either
spelling (``3`` and ``"3"``) is excluded under both. ``exists`` / ``missing`` are ``attrs ? $k`` and
its negation. None of these can be answered by the ``jsonb_path_ops`` index; next to a positive
filter they only refine what the index narrowed, alone they scan the partition (still bounded by
the statement timeout). Excluded providers / collections are dropped when the partitions are
chosen, so they are never read at all.

A NAME IS A COLUMN, NOT AN ATTRIBUTE. ``name`` matches ``full_name`` (and with ``refs``,
``source_ref``). A case-sensitive ``eq`` / ``prefix`` of ``full_name`` is answered by its btree (the
column is ``COLLATE "C"``, so ``LIKE 'x%'`` is a range scan of it); ``contains``, ``ignore_case`` and
``refs`` are ``(I)LIKE`` scans, so the parser refuses them unless the query names what it reads
(:func:`name_scans`), and they stay under the statement timeout.

PAGINATION IS A KEYSET over (provider, collection, node_id), walked partition by partition in
that order with ``node_id > $last ORDER BY node_id`` on each -- the btree on node_id makes a page of
a broad query as cheap as a page of a narrow one. The cursor is opaque base64 carrying the last
row's position, a fingerprint of the filters (a cursor replayed against a different query is
refused rather than silently skipping rows) and the per-partition totals counted for the first
page, so later pages do not count again.

A PARTITION CAN BE SHARED INTO ANOTHER SCOPE (migration 039): a search of the target scope reads
it where it lies, beside the scope's own. The same (provider, collection) can then be read twice
-- owned here and shared from elsewhere, or shared from two scopes -- and the two are different
partitions with different rows, so everything that walks partitions keys them by (origin scope,
provider, collection): the order is (provider, collection, own before shared, origin), the cursor
carries the origin (``s``), and every row says which scope it came from. Whether the caller may
read a share is decided per request, against the ORIGIN scope (:func:`readable_share_origins`):
the share says where a partition may be read, never who may read it. A share can also name a
whole (scope, provider) group (migration 040): every partition of it, the ones a later sweep adds
included, reads as shared into the target, by the same rule.

ONE COPY PER (provider, collection, revision). The same collection swept into a project and into
the shared scope at the same revision is the same rows twice. So an ingest that finds the shared
scope already holding that (provider, collection) at the header's revision does not copy it: it
shares the shared partition into the ingesting scope instead (and folds away an older copy the
scope held), and says so (``deduplicated_into``). An ingest INTO the shared scope folds the copies
other scopes hold at the same revision the other way. Only ever toward the shared scope -- which
everyone may read, so nothing becomes visible that was not -- and only at an equal, known
revision: a project's own sweep may use its own options and credentials, and its rows never move
anywhere else on their own. ``ADA_ATTR_INDEX_DEDUP=0`` turns this off (every ingest copies).
An admin folds copies at DIFFERENT revisions by hand (:func:`fold_attr_duplicates`).
"""

from __future__ import annotations

# Kept for existing importers: the 75 names code outside this package uses, private ones included.
from .base import (  # noqa: F401
    _PARTITION_RE,
    ATTRIBUTE_INDEX_ROLE,
    ATTRIBUTE_INDEX_SCHEMA,
    DEDUP_ENV,
    PROVIDER_STORE_SCOPE,
    SEARCH_STATEMENT_TIMEOUT,
    SHARED_SCOPE,
    AttributeIndexError,
    SearchQueryError,
    _ident,
    _lock_id,
    part_key_for,
    partition_name_for,
)
from .dropping import drop_attr_collection  # noqa: F401
from .fold import FoldRefused, fold_attr_duplicates  # noqa: F401
from .ingest import ingest_attribute_index  # noqa: F401
from .ndjson import (  # noqa: F401
    VALUE_STATS_MAX_LEN,
    _DistinctSketch,
    _exclusion,
    _parse_batch,
    _ValueStats,
    header_hints,
    ndjson_lines,
    near_unique,
    read_attribute_index_header,
)
from .patch import (  # noqa: F401
    ATTRIBUTE_INDEX_PATCH_ROLE,
    ATTRIBUTE_INDEX_PATCH_SCHEMA,
    ensure_parent_index,
    expand_subtree_deletes,
    load_patch,
    parse_patch_header,
    patch_attribute_index,
    patch_refused,
    plan_patch_batch,
    subtree_expansion_sql,
)
from .prune import newest_copy, prune_attr_revisions  # noqa: F401
from .query import (  # noqa: F401
    NAME_MAX_LEN,
    SEARCH_DEFAULT_LIMIT,
    SEARCH_MAX_LIMIT,
    build_filters,
    decode_cursor,
    encode_cursor,
    name_scans,
    parse_search_query,
)
from .scopes import (  # noqa: F401
    _label,
    _order,
    _origin,
    _partitions,
    merge_granted_partitions,
    scope_wire,
)
from .search import (  # noqa: F401
    NODES_LOOKUP_MAX,
    list_attr_collections,
    list_attr_keys,
    node_attributes,
    nodes_attributes,
    search_attributes,
)
from .shares import (  # noqa: F401
    admin_search_origins,
    list_attr_provider_shares,
    list_attr_shares,
    readable_share_origins,
    share_attr_collection,
    share_attr_provider,
    unshare_attr_collection,
    unshare_attr_provider,
)
from .values import (  # noqa: F401
    _match_sql,
    _prefix_upper,
    ascii_lower,
    attr_values,
    backfill_value_histograms,
    decode_values_cursor,
    encode_values_cursor,
    list_attr_values,
    values_fingerprint,
)

# isort: split
# The other public names of the module this package was.
from .base import (  # noqa: F401
    DEDUP_SHARED_BY,
    INGEST_BATCH_ROWS,
    PATH_MAX_DEPTH,
    dedup_enabled,
)
from .dropping import DROP_VALUES_BATCH  # noqa: F401
from .ndjson import HEADER_MATCH_KEYS, NEAR_UNIQUE_RATIO, parse_header  # noqa: F401
from .patch import PatchBatch  # noqa: F401
from .query import (  # noqa: F401
    SEARCH_MAX_IN_VALUES,
    SEARCH_MAX_WHERE,
    SearchQuery,
    escape_like,
    name_clause,
)
from .values import (  # noqa: F401
    BACKFILL_STATEMENT_TIMEOUT_MS,
    VALUES_DEFAULT_LIMIT,
    VALUES_MATCH,
    VALUES_MAX_LIMIT,
    VALUES_SCAN_BUDGET_S,
    VALUES_SCAN_MAX_VALUES,
    pending_value_backfill,
)
