"""Which partitions a caller reads, and how their scopes are labelled."""

from __future__ import annotations

from typing import Iterable, Optional

from .base import _PARTITION_RE, PROVIDER_STORE_SCOPE

# --- reading the index ------------------------------------------------------------------------


def _label(part: dict) -> str:
    """A partition's key in a search's ``counts``. An own partition is ``<provider>/<collection>``,
    as it always was; a shared one is ``<provider>/<collection>@<origin scope>``, so it never
    collides with an own partition of the same name. Clients should not parse it: every response
    lists its partitions (``partitions``) with these keys and the parts spelled out."""
    label = f"{part['provider']}/{part['collection']}"
    return f"{label}@{part['scope']}" if part["shared"] else label


def _order(part: dict) -> tuple:
    """The walk's order: (provider, collection), the scope's own partition before shared ones."""
    return (part["provider"], part["collection"], part["shared"], part["scope"])


def scope_wire(prefix: str, viewer: Optional[str] = None) -> Optional[str]:
    """The API path segment for a stored scope prefix, for ``viewer`` (a user sub) to use -- or
    None where there is none. A user scope has one only for its owner (``user:me``): the API names
    no other user's scope, and handing out ``user:me`` for someone else's would point the caller at
    their own. See :meth:`..scope.Scope.wire`."""
    if prefix == "shared":
        return "shared"
    kind, _, ident = prefix.partition("/")
    if not ident:
        return None
    if kind == "projects":
        return f"project:{ident}"
    if kind == "corpus":
        return f"corpus:{ident}"
    if kind == "users":
        return "user:me" if viewer is not None and ident == viewer else None
    return None


def _origin(part: dict, viewer: Optional[str]) -> dict:
    """Where a partition lies, as a row or collection entry reports it. ``admin``: read only because
    an admin searched every scope (:func:`admin_search_origins`), not through a share -- absent
    otherwise, so a search without that option answers exactly as it always did. ``granted``: read
    from the provider store through a provider grant (:func:`_partitions`' ``granted``) -- its
    ``scope`` is ``providers`` and its ``scope_wire`` null, because nobody but an admin names the
    store; the dataset is read through the searched scope."""
    out = {"scope": part["scope"], "scope_wire": scope_wire(part["scope"], viewer), "shared": part["shared"]}
    if part.get("admin"):
        out["admin"] = True
    if part.get("granted"):
        out["granted"] = True
    return out


def _norm_granted(granted: Optional[Iterable[tuple[str, Optional[str]]]]) -> tuple[list[str], list[Optional[str]]]:
    """``granted`` as the two parallel arrays the store query unnests: providers, and collections
    lower-cased (None: every collection of that provider)."""
    providers: list[str] = []
    collections: list[Optional[str]] = []
    for provider, collection in granted or ():
        if not provider:
            continue
        providers.append(str(provider))
        collections.append(str(collection).lower() if collection else None)
    return providers, collections


def merge_granted_partitions(parts: list[dict], store_parts: list[dict], scope: str) -> list[dict]:
    """``parts`` (the scope's own, shared and admin-read partitions) with the provider store's
    granted ``store_parts`` folded in: each store partition is marked ``granted`` (and ``shared``,
    being another scope's), and SHADOWS the scope's own partition of the same (provider,
    collection) -- once the store holds a dataset the scope's legacy copy is never read again
    (design section 4). Shares into the scope are left as they are. A store partition already read
    another way (an admin's ``all_scopes``) is not listed twice. Pure, so it is tested without a
    database."""
    if not store_parts:
        return parts
    held = {(p["provider"], p["collection"]) for p in store_parts}
    known = {p["part_key"] for p in parts}
    out = [p for p in parts if not (p["scope"] == scope and (p["provider"], p["collection"]) in held)]
    for p in store_parts:
        if p["part_key"] in known:
            for q in out:
                if q["part_key"] == p["part_key"]:
                    q["granted"] = True
            continue
        out.append({**p, "shared": p["scope"] != scope, "admin": False, "granted": True})
    return out


async def _partitions(
    conn,
    scope: str,
    providers: Optional[list[str]] = None,
    collections: Optional[list[str]] = None,
    *,
    exclude_providers: Optional[list[str]] = None,
    exclude_collections: Optional[list[str]] = None,
    shared_from: Optional[Iterable[str]] = None,
    read_from: Optional[Iterable[str]] = None,
    partitions: Optional[Iterable[str]] = None,
    exclude_partitions: Optional[Iterable[str]] = None,
    granted: Optional[Iterable[tuple[str, Optional[str]]]] = None,
    precedence: bool = True,
) -> list[dict]:
    """The scope's partitions, narrowed to the included providers / collections (``None``: all) and
    minus the excluded ones -- an excluded partition is never queried.

    ``precedence`` (default): one copy per collection across providers -- a partition another
    provider's readable partition shadows or outranks is left out (``db/attr_precedence.py``).
    False for lookups that merge providers' rows of one node on purpose.

    ``granted``: ``[(provider, collection | None)]`` the scope holds an ``attributes`` provider
    grant on (``db.granted_datasets``; None: every collection of the provider). The provider
    store's partitions of those datasets are read too, each saying ``granted``, and each shadows the
    scope's own partition of the same (provider, collection) (:func:`merge_granted_partitions`).
    Before the store holds a dataset there is no such partition, and the scope's own copy answers.

    ``shared_from``: origin scopes whose partitions shared INTO ``scope`` are read too. The caller
    names them -- :func:`readable_share_origins`, for a request -- so a share whose origin the
    caller cannot reach is never even listed. A partition is shared into ``scope`` by its own share
    (039) or by its (scope, provider) group's (040). ``None`` (what every caller that predates shares
    passes, the export job's lookups among them) reads the scope's own partitions only. Each partition says its
    ``scope`` (the origin) and whether it is ``shared``; they come in :func:`_order`.

    ``read_from``: origin scopes read WHOLE, shared here or not -- an admin's search of every scope
    (:func:`admin_search_origins`); such a partition without a share says ``admin``. ``partitions`` /
    ``exclude_partitions``: by :func:`_label`, applied last (they name what this listing labels)."""
    if collections is not None:
        collections = sorted({c.lower() for c in collections})  # stored lower-case (see parse_header)
    if exclude_collections:
        exclude_collections = sorted({c.lower() for c in exclude_collections})
    origins = sorted(set(shared_from or ()) - {scope})
    whole = sorted(set(read_from or ()) - {scope})
    rows = await conn.fetch(
        """
        SELECT * FROM (
            SELECT c.scope, c.provider, c.collection, c.revision, c.rows, c.source_etag, c.ingested_at,
                   c.partition_name, c.part_key, c.keys, c.high_card_keys, c.truncated_keys, c.near_unique_keys, c.shadowed_by,
                   (c.scope <> $1 AND (c.scope = ANY($6::text[]) AND (
                      EXISTS (
                          SELECT 1 FROM attr_shares s
                          WHERE s.target_scope = $1 AND s.scope = c.scope AND s.provider = c.provider
                            AND s.collection = c.collection)
                      OR EXISTS (
                          SELECT 1 FROM attr_provider_shares g
                          WHERE g.target_scope = $1 AND g.scope = c.scope AND g.provider = c.provider)))) AS by_share
            FROM attr_collections c
            WHERE (c.scope = $1 OR c.scope = ANY($6::text[]) OR c.scope = ANY($7::text[]))
              AND ($2::text[] IS NULL OR c.provider = ANY($2)) AND ($3::text[] IS NULL OR c.collection = ANY($3))
              AND NOT (c.provider = ANY($4::text[])) AND NOT (c.collection = ANY($5::text[]))
        ) x
        WHERE x.scope = $1 OR x.by_share OR x.scope = ANY($7::text[])
        """,
        scope,
        providers,
        collections,
        exclude_providers or [],
        exclude_collections or [],
        origins,
        whole,
    )
    parts = [dict(r) for r in rows if _PARTITION_RE.match(r["partition_name"])]
    for p in parts:
        by_share = bool(p.pop("by_share"))
        p["shared"] = p["scope"] != scope
        p["admin"] = p["shared"] and not by_share
    grant_providers, grant_collections = _norm_granted(granted)
    if grant_providers and scope != PROVIDER_STORE_SCOPE:
        store_rows = await conn.fetch(
            """
            SELECT c.scope, c.provider, c.collection, c.revision, c.rows, c.source_etag, c.ingested_at,
                   c.partition_name, c.part_key, c.keys, c.high_card_keys, c.truncated_keys, c.near_unique_keys, c.shadowed_by
            FROM attr_collections c
            WHERE c.scope = $1
              AND EXISTS (
                  SELECT 1 FROM unnest($2::text[], $3::text[]) AS g(provider, collection)
                  WHERE g.provider = c.provider AND (g.collection IS NULL OR g.collection = c.collection))
              AND ($4::text[] IS NULL OR c.provider = ANY($4)) AND ($5::text[] IS NULL OR c.collection = ANY($5))
              AND NOT (c.provider = ANY($6::text[])) AND NOT (c.collection = ANY($7::text[]))
            """,
            PROVIDER_STORE_SCOPE,
            grant_providers,
            grant_collections,
            providers,
            collections,
            exclude_providers or [],
            exclude_collections or [],
        )
        store_parts = [dict(r) for r in store_rows if _PARTITION_RE.match(r["partition_name"])]
        parts = merge_granted_partitions(parts, store_parts, scope)
    if partitions is not None:
        wanted = set(partitions)
        parts = [p for p in parts if _label(p) in wanted]
    if exclude_partitions:
        dropped = set(exclude_partitions)
        parts = [p for p in parts if _label(p) not in dropped]
    if precedence:
        # One copy per collection across providers (db/attr_precedence.py): a partition shadowed
        # by, or losing on precedence to, another provider's READABLE partition of the same
        # collection is not read. After every filter, so a caller naming only the loser reads it.
        from ..attr_precedence import filter_partitions

        parts = await filter_partitions(conn, parts, scope)
    parts.sort(key=_order)
    return parts
