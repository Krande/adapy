"""The search query: parsing, filters and cursors."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Optional

from .base import SearchQueryError, _value_text

SEARCH_DEFAULT_LIMIT = 200
SEARCH_MAX_LIMIT = 1000
#: Most values one ``in`` filter may list, and most filters one query may carry.
SEARCH_MAX_IN_VALUES = 1000
SEARCH_MAX_WHERE = 32


# --- the search query ---------------------------------------------------------------------------


@dataclass
class SearchQuery:
    providers: Optional[list[str]] = None
    collections: Optional[list[str]] = None
    kind: Optional[list[str]] = None
    depth_eq: Optional[int] = None
    depth_min: Optional[int] = None
    depth_max: Optional[int] = None
    #: ``{"key", "op": "in"|"not_in"|"prefix"|"exists"|"missing", "values": [...]}`` -- eq is an
    #: in of one, ne a not_in of one; exists / missing carry no values.
    where: list[dict] = field(default_factory=list)
    select: Optional[list[str]] = None
    limit: int = SEARCH_DEFAULT_LIMIT
    cursor: Optional[str] = None
    #: Partitions never read, whatever ``providers`` / ``collections`` include (collections lower-case).
    exclude_providers: Optional[list[str]] = None
    exclude_collections: Optional[list[str]] = None
    #: Partitions by their ``counts`` key (:func:`_label`: ``<provider>/<collection>`` for the scope's
    #: own, ``...@<origin>`` for another scope's) -- the one filter that tells two partitions of one
    #: collection name apart. ``partitions`` includes (``None``: all), ``exclude_partitions`` leaves out.
    partitions: Optional[list[str]] = None
    exclude_partitions: Optional[list[str]] = None
    #: An ADMIN's search of every provider scope's partitions, shared here or not
    #: (:func:`admin_search_origins`). The route refuses it for anyone else; here it is only a flag.
    all_scopes: bool = False
    #: A match on the node's NAME (the ``full_name`` column -- not an attribute), parsed by
    #: :func:`_parse_name`: ``{"op": "eq"|"prefix"|"contains", "value", "ignore_case", "refs"}``.
    name: Optional[dict] = None

    def fingerprint(self) -> str:
        """What a cursor is valid for: the filters, not the page size or the projection. A filter
        added later joins the fingerprint only when set, so a cursor issued before it stays valid."""
        doc = [
            self.providers,
            self.collections,
            self.kind,
            self.depth_eq,
            self.depth_min,
            self.depth_max,
            self.where,
        ]
        if self.exclude_providers or self.exclude_collections:
            doc += [self.exclude_providers, self.exclude_collections]
        if self.partitions or self.exclude_partitions:
            doc += [{"partitions": self.partitions, "exclude_partitions": self.exclude_partitions}]
        if self.all_scopes:
            doc += [{"all_scopes": True}]
        if self.name:
            doc += [{"name": self.name}]
        return hashlib.sha1(json.dumps(doc, sort_keys=True).encode(), usedforsecurity=False).hexdigest()[:12]

    @property
    def filtered(self) -> bool:
        return (
            bool(self.kind or self.where or self.name)
            or self.depth_eq is not None
            or self.depth_min is not None
            or (self.depth_max is not None)
        )


#: The operators a ``where`` item may carry beside its ``key`` (exactly one).
_WHERE_OPS = ("eq", "in", "prefix", "ne", "not_in", "exists", "missing")
#: eq is an in of one; ne a not_in of one.
_WHERE_OP_NORMAL = {"eq": "in", "ne": "not_in"}


def _str_list(body: dict, name: str) -> Optional[list[str]]:
    v = body.get(name)
    if v is None:
        return None
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
        raise SearchQueryError(f"{name!r} must be a list of non-empty strings or null")
    return list(dict.fromkeys(v)) or None


def _lower(names: Optional[list[str]]) -> Optional[list[str]]:
    # Collections are keyed lower-case (see parse_header); a filter naming `ALPHA` means `alpha`.
    return list(dict.fromkeys(c.lower() for c in names)) if names else None


def _int(v: Any, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise SearchQueryError(f"{what} must be an integer")
    return v


def _scalar(v: Any, what: str):
    if isinstance(v, (str, bool, int, float)) and v is not None:
        return v
    raise SearchQueryError(f"{what} must be a string, number or boolean")


#: The operators a ``name`` filter may carry (exactly one), and its flags.
_NAME_OPS = ("eq", "prefix", "contains")
_NAME_FLAGS = ("ignore_case", "refs")
#: Longest name a ``name`` filter may ask for.
NAME_MAX_LEN = 500


def _parse_name(raw: Any) -> Optional[dict]:
    """``name``: ``{"eq"|"prefix"|"contains": str, "ignore_case"?: bool, "refs"?: bool}``.
    ``ignore_case`` defaults to true for ``contains`` and false otherwise."""
    if raw is None:
        return None
    shape = '\'name\' must be {"eq"|"prefix"|"contains": "...", "ignore_case": bool, "refs": bool}'
    if not isinstance(raw, dict):
        raise SearchQueryError(shape)
    ops = [op for op in _NAME_OPS if op in raw]
    if len(ops) != 1 or set(raw) - {*_NAME_OPS, *_NAME_FLAGS}:
        raise SearchQueryError(shape)
    op = ops[0]
    value = raw[op]
    if not isinstance(value, str) or not value:
        raise SearchQueryError(f"name.{op} must be a non-empty string")
    if len(value) > NAME_MAX_LEN:
        raise SearchQueryError(f"name.{op} is longer than {NAME_MAX_LEN} characters")
    flags = {}
    for flag in _NAME_FLAGS:
        v = raw.get(flag)
        if v is not None and not isinstance(v, bool):
            raise SearchQueryError(f"name.{flag} must be true or false")
        flags[flag] = v
    ignore_case = flags["ignore_case"] if flags["ignore_case"] is not None else op == "contains"
    return {"op": op, "value": value, "ignore_case": ignore_case, "refs": flags["refs"] is True}


def name_scans(name: Optional[dict]) -> bool:
    """Whether a ``name`` filter cannot be answered by the partitions' ``full_name`` btree: a
    ``contains``, any case-insensitive match, or one that also tests ``source_ref`` (unindexed)."""
    return bool(name) and (name["op"] == "contains" or name["ignore_case"] or name["refs"])


def parse_search_query(body: Any) -> SearchQuery:
    """The contract's search body, validated. Raises :class:`SearchQueryError` (a 400)."""
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise SearchQueryError("the search body must be a JSON object")
    q = SearchQuery(
        providers=_str_list(body, "providers"),
        collections=_lower(_str_list(body, "collections")),
        kind=_str_list(body, "kind"),
        select=_str_list(body, "select"),
        exclude_providers=_str_list(body, "exclude_providers"),
        exclude_collections=_lower(_str_list(body, "exclude_collections")),
        partitions=_str_list(body, "partitions"),
        exclude_partitions=_str_list(body, "exclude_partitions"),
    )
    all_scopes = body.get("all_scopes")
    if all_scopes not in (None, True, False):
        raise SearchQueryError("'all_scopes' must be true or false")
    q.all_scopes = all_scopes is True
    depth = body.get("depth")
    if depth is not None:
        if not isinstance(depth, dict) or not set(depth) <= {"eq", "min", "max"} or not depth:
            raise SearchQueryError('\'depth\' must be {"eq": n} or {"min": n, "max": m}')
        if "eq" in depth and depth["eq"] is not None:
            q.depth_eq = _int(depth["eq"], "depth.eq")
        if depth.get("min") is not None:
            q.depth_min = _int(depth["min"], "depth.min")
        if depth.get("max") is not None:
            q.depth_max = _int(depth["max"], "depth.max")
    where = body.get("where") or []
    if not isinstance(where, list):
        raise SearchQueryError(f"'where' must be a list of {{key, {'|'.join(_WHERE_OPS)}}}")
    if len(where) > SEARCH_MAX_WHERE:
        raise SearchQueryError(f"at most {SEARCH_MAX_WHERE} 'where' filters")
    for i, w in enumerate(where):
        if not isinstance(w, dict):
            raise SearchQueryError(f"where[{i}] must be an object")
        key = w.get("key")
        if not isinstance(key, str) or not key or len(key) > 200:
            raise SearchQueryError(f"where[{i}].key must be a non-empty string")
        ops = [op for op in _WHERE_OPS if op in w]
        if len(ops) != 1 or set(w) - {"key", *_WHERE_OPS}:
            raise SearchQueryError(f"where[{i}] needs exactly one of {', '.join(map(repr, _WHERE_OPS))} beside 'key'")
        op = ops[0]
        if op in ("eq", "ne"):
            values = [_scalar(w[op], f"where[{i}].{op}")]
        elif op in ("in", "not_in"):
            raw = w[op]
            if not isinstance(raw, list) or not raw:
                raise SearchQueryError(f"where[{i}].{op} must be a non-empty list")
            if len(raw) > SEARCH_MAX_IN_VALUES:
                raise SearchQueryError(f"where[{i}].{op} lists more than {SEARCH_MAX_IN_VALUES} values")
            values = list(dict.fromkeys(_scalar(v, f"where[{i}].{op}[]") for v in raw))
        elif op in ("exists", "missing"):
            if w[op] is not True:
                raise SearchQueryError(f"where[{i}].{op} must be true")
            values = []
        else:
            p = w["prefix"]
            if not isinstance(p, str) or not p:
                raise SearchQueryError(f"where[{i}].prefix must be a non-empty string")
            values = [p]
        q.where.append({"key": key, "op": _WHERE_OP_NORMAL.get(op, op), "values": values})
    q.name = _parse_name(body.get("name"))
    if name_scans(q.name) and not (
        q.providers or q.collections or q.partitions or any(w["op"] == "in" for w in q.where)
    ):
        # An unindexed name match scans every partition it reads: it must name what it reads (or
        # ride on an indexed attribute filter), and it still runs under the statement timeout.
        raise SearchQueryError(
            "a name 'contains', case-insensitive or 'refs' match scans the partitions it reads: name the "
            "'providers', 'collections' or 'partitions' to search, or add an 'eq' / 'in' attribute filter"
        )
    limit = body.get("limit")
    if limit is not None:
        q.limit = max(1, min(_int(limit, "limit"), SEARCH_MAX_LIMIT))
    cursor = body.get("cursor")
    if cursor is not None and not isinstance(cursor, str):
        raise SearchQueryError("'cursor' must be the opaque string a previous page returned")
    q.cursor = cursor or None
    return q


def _candidates(v: Any) -> list[Any]:
    """The JSON values an equality on ``v`` matches. Containment is type-exact, but a caller
    typing ``3`` into a search box means the attribute whether its provider wrote it as a number or
    a string -- and the values endpoint lists both as the text ``"3"``."""
    out: list[Any] = [v]
    if isinstance(v, bool):
        out.append("true" if v else "false")
    elif isinstance(v, (int, float)):
        out.append(_value_text(v))
    elif isinstance(v, str):
        s = v.strip()
        if s in ("true", "false"):
            out.append(s == "true")
        else:
            try:
                n = int(s)
            except ValueError:
                try:
                    n = float(s)
                except ValueError:
                    n = None
            if n is not None and n == n and n not in (float("inf"), float("-inf")):
                out.append(n)
    seen, uniq = set(), []
    for c in out:
        tag = (type(c).__name__, c)
        if tag not in seen:
            seen.add(tag)
            uniq.append(c)
    return uniq


def escape_like(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def build_filters(q: SearchQuery, first_arg: int = 1) -> tuple[str, list[Any]]:
    """``(where_sql, args)`` for one partition's rows; ``$first_arg`` on. ``TRUE`` when unfiltered.

    Equality and ``in`` become containment objects ORed per filter (each a GIN probe); prefixes
    and key presence come after them, the negations last, so the planner applies what the index
    cannot answer to what it already narrowed. ``not_in`` is ``NOT`` of exactly the probes ``in``
    would build: a node without the key, or with a value neither spelling matches, passes.
    """
    clauses: list[str] = []
    args: list[Any] = []

    def arg(v: Any, cast: str = "") -> str:
        args.append(v)
        return f"${first_arg + len(args) - 1}{cast}"

    def probes(w: dict) -> str:
        p = [
            f"attrs @> {arg(json.dumps({w['key']: c}, ensure_ascii=False), '::jsonb')}"
            for v in w["values"]
            for c in _candidates(v)
        ]
        return p[0] if len(p) == 1 else "(" + " OR ".join(p) + ")"

    def of(op: str) -> list[dict]:
        return [w for w in q.where if w["op"] == op]

    if q.kind:
        clauses.append(f"kind = ANY({arg(q.kind, '::text[]')})")
    if q.depth_eq is not None:
        clauses.append(f"depth = {arg(q.depth_eq, '::int')}")
    if q.depth_min is not None:
        clauses.append(f"depth >= {arg(q.depth_min, '::int')}")
    if q.depth_max is not None:
        clauses.append(f"depth <= {arg(q.depth_max, '::int')}")
    for w in of("in"):
        clauses.append(probes(w))
    for w in of("prefix"):
        key = arg(w["key"], "::text")
        clauses.append(f"attrs->>{key} LIKE {arg(escape_like(w['values'][0]) + '%', '::text')}")
    for w in of("exists"):
        clauses.append(f"attrs ? {arg(w['key'], '::text')}")
    for w in of("missing"):
        clauses.append(f"NOT (attrs ? {arg(w['key'], '::text')})")
    for w in of("not_in"):
        s = probes(w)
        clauses.append(f"NOT {s}" if s.startswith("(") else f"NOT ({s})")
    if q.name:
        clause = name_clause(q.name, arg)
        # the btree answers an exact / prefix name first; a scanning match refines what is left last
        clauses.insert(0 if not name_scans(q.name) else len(clauses), clause)
    return (" AND ".join(clauses) if clauses else "TRUE"), args


def name_clause(name: dict, arg) -> str:
    """The SQL of a parsed ``name`` filter; ``arg`` binds a value and returns its placeholder.

    A case-sensitive ``eq`` / ``prefix`` on ``full_name`` alone is ``=`` / ``LIKE 'x%'`` in the
    column's ``"C"`` collation, which its btree answers (the LIKE wildcards in the value escaped).
    Anything else -- ``contains``, ``ignore_case``, ``refs`` -- is a ``(I)LIKE`` scan."""
    value, op = name["value"], name["op"]
    if op == "eq" and not name["ignore_case"]:
        cols = [("full_name", '::text COLLATE "C"')] + ([("source_ref", "::text")] if name["refs"] else [])
        p = arg(value)
        parts = [f"{col} = {p}{cast}" for col, cast in cols]
    else:
        pattern = escape_like(value)
        if op == "prefix":
            pattern += "%"
        elif op == "contains":
            pattern = f"%{pattern}%"
        like = "ILIKE" if name["ignore_case"] else "LIKE"
        p = arg(pattern)
        parts = [f'full_name {like} {p}::text COLLATE "C"'] + ([f"source_ref {like} {p}::text"] if name["refs"] else [])
    return parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"


def encode_cursor(doc: dict) -> str:
    raw = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str, fingerprint: str) -> dict:
    try:
        doc = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, TypeError) as exc:
        raise SearchQueryError("'cursor' is not one this API issued") from exc
    if not isinstance(doc, dict) or doc.get("v") != 1 or not all(isinstance(doc.get(k), str) for k in "pcn"):
        raise SearchQueryError("'cursor' is not one this API issued")
    if "s" in doc and not isinstance(doc["s"], str):
        raise SearchQueryError("'cursor' is not one this API issued")
    if doc.get("f") != fingerprint:
        raise SearchQueryError("'cursor' belongs to a different query; start again without one")
    return doc
