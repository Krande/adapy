"""Names every part of the attribute index shares: schema and scope constants, errors, partition naming."""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any, Optional

ATTRIBUTE_INDEX_SCHEMA = "ada.assets/attribute-index@1"
#: The staged role (its filename under ``assets/_staging/<id>/``) a provider stages the index as.
ATTRIBUTE_INDEX_ROLE = "attribute-index.ndjson.gz"

#: Lines parsed and COPYed per round trip. Bounds memory at a batch, not a file.
INGEST_BATCH_ROWS = 20_000

#: Ceiling on any one search statement: a pathological query fails instead of holding a
#: connection of the API's pool.
SEARCH_STATEMENT_TIMEOUT = "30s"
#: Ancestor walks stop here; a parent cycle in a provider's data ends instead of spinning.
PATH_MAX_DEPTH = 256

#: The scope every caller may read: the one copy a duplicated index is folded into.
SHARED_SCOPE = "shared"
#: Env switch for the one-copy rule at ingest (module docstring); anything but 0/false/no/off is on.
DEDUP_ENV = "ADA_ATTR_INDEX_DEDUP"
#: ``shared_by`` of the shares an ingest makes on its own.
DEDUP_SHARED_BY = "system:dedup"


def dedup_enabled() -> bool:
    """Whether an ingest keeps one copy per (provider, collection, revision). Read per ingest."""
    return os.environ.get(DEDUP_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


_PARTITION_RE = re.compile(r"^attr_p_[a-z0-9_]{1,40}_[0-9a-f]{16}$")

_NODE_COLUMNS = ("node_id", "parent_id", "full_name", "source_ref", "kind", "depth", "attrs")


class AttributeIndexError(ValueError):
    """The staged index is not an ``ada.assets/attribute-index@1`` file core can ingest."""


class SearchQueryError(ValueError):
    """A search body (or cursor) that cannot be answered as asked -- a 400, worded for the caller."""


# --- naming -----------------------------------------------------------------------------------


def part_key_for(scope: str, provider: str, collection: str) -> str:
    """The partition's list value: stable per (scope, provider, collection), opaque, fixed length.

    A hash rather than the names themselves because a scope key carries project ids and user subs
    that have no business in a table name, and because a collection name is whatever its provider
    calls it -- any length, any alphabet.
    """
    raw = "\x00".join((scope, provider, collection)).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def partition_name_for(provider: str, collection: str, part_key: str) -> str:
    """``attr_p_<readable slug>_<part_key>``: the slug is for a human reading ``\\d+``, the hash
    makes it unique. Lower-case ``[a-z0-9_]`` only and at most 63 bytes, so it is a valid
    identifier quoted or not and never truncated by Postgres into a collision."""
    slug = re.sub(r"[^a-z0-9]+", "_", f"{provider}_{collection}".lower()).strip("_")[:40] or "x"
    return f"attr_p_{slug}_{part_key}"


def _ident(name: str) -> str:
    """A partition name this module generated, quoted. Anything else is refused: the one place a
    name is spliced into SQL is guarded by the grammar that produced it."""
    if not (_PARTITION_RE.match(name) or re.match(r"^attr_n_[0-9a-f]{16}_[0-9a-f]{8}$", name)):
        raise ValueError(f"not an attribute-index table name: {name!r}")
    return f'"{name}"'


def _lock_id(part_key: str) -> int:
    """A signed int8 advisory-lock key for one partition."""
    n = int(part_key, 16)
    return n - (1 << 64) if n >= (1 << 63) else n


def _value_text(v: Any) -> str:
    """A value as ``attrs->>key`` renders it -- what the values endpoint lists and matches."""
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


def _str_or_none(v: Any) -> Optional[str]:
    return None if v is None else str(v)


#: The provider store's prefix (``Scope.providers().prefix()``), as ``attr_collections.scope`` holds it.
PROVIDER_STORE_SCOPE = "providers"


def _iso(v) -> Optional[str]:
    return v.isoformat() if v is not None else None
