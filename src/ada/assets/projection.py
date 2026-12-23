"""``hierarchy.json`` -- the browser-readable spine. Columnar, name-indexed, depth-bounded.

Columnar because the numbers demand it: a spine is ~64 bytes per node in this form, so a 41k-node
tree is one 2.6 MB fetch instead of tens of thousands of per-node objects. The browser expands
lazily from one slice rather than walking the store.

Three rules, each of which exists because breaking it has bitten the prior art:

1. **Refuse an unknown schema.** Never read the columns you recognise out of a future document.
2. **Index columns by NAME, never by position.** ``cols`` is a header; adding a column must not
   silently reinterpret existing rows for an older reader.
3. **Accept ``leaf`` as 1 or true.** Producers have emitted both; a strict reader turns every
   node into a branch and the tree quietly stops being expandable at the right places.

``delivery`` on a row is the CLAIM for that node -- "" (none), "mesh" or "build". It travels with
the spine so the browser can render an actionable row without a per-node round trip.
"""

from __future__ import annotations

import gzip
import json
import re
import sys
import zlib
from array import array
from dataclasses import dataclass
from typing import Any, Iterator, Mapping, Sequence

from ada.assets.compact import CompactRecords, JsonMemberReader

__all__ = [
    "HIERARCHY_SCHEMA",
    "BASE_COLS",
    "OPTIONAL_COLS",
    "HierarchyError",
    "HierarchyMemory",
    "HierarchyReader",
    "HierarchySlice",
    "build_hierarchy",
    "head_has_rows",
    "parse_hierarchy",
]

HIERARCHY_SCHEMA = "ada.assets/hierarchy@1"

# The columns every slice carries. A provider may add its own, and a reader that does not know a
# column ignores it.
BASE_COLS = ("id", "parent", "label", "kind", "leaf", "delivery")

# Optional columns core DOES know about.
#
# ``provider`` is the one that makes a MIXED tree first class: a collection is not required to come
# from a single source. One branch may be fed by a provider whose source is one format and a
# sibling branch by a provider using another, each with its own build capability, inside one
# hierarchy the browser renders as one tree. The per-node manifest has always recorded which
# provider produced a subject-revision; this column is how that reaches the spine, so the browser
# can label and filter by origin without a round trip per node. Absent means "the slice's
# provider", which is what a single-source collection wants and costs it nothing.
OPTIONAL_COLS = ("path", "provider")

_DELIVERY_VALUES = ("", "mesh", "build")


class HierarchyError(ValueError):
    """A hierarchy document that cannot be read."""


class HierarchyMemory(Exception):
    """The document takes more memory (``args[0]`` bytes so far) than its reader was given."""


def _as_leaf(value: Any) -> bool:
    """1 | true | "1" | "true" -> True. Producers have emitted all of these."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes")
    return False


@dataclass(frozen=True)
class HierarchySlice:
    provider: str
    collection: str
    produced_at: str
    cols: tuple[str, ...]
    rows: Sequence[tuple]
    root: str | None = None  # None = the collection index (depth 1 below the declared roots)
    depth: int = 1
    schema: str = HIERARCHY_SCHEMA
    #: The provider's suggestions for DRAWING the collection -- ``flatten_kinds`` (kinds whose
    #: rows are skipped, their children taking their place) and ``root_kinds`` (the kinds shown at
    #: the top level). Published on a collection index, read by the browser as defaults a scope may
    #: override. Additive at hierarchy@1: a reader that does not know it ignores it, so it carries
    #: no schema bump. Core never branches on the kinds named; they are the provider's vocabulary.
    view: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        missing = [c for c in BASE_COLS if c not in self.cols]
        if missing:
            raise HierarchyError(f"hierarchy is missing required column(s): {', '.join(missing)}")
        if isinstance(self.rows, CompactRecords):
            return  # checked as they were read (HierarchyReader)
        width = len(self.cols)
        for i, row in enumerate(self.rows):
            if len(row) != width:
                raise HierarchyError(
                    f"row {i} has {len(row)} values but there are {width} columns -- "
                    f"rows are positional against 'cols', so a short row is unreadable"
                )

    def column(self, name: str) -> int:
        """Index of a column BY NAME. The only sanctioned way to reach into a row."""
        try:
            return self.cols.index(name)
        except ValueError:
            raise HierarchyError(f"no column {name!r} in this slice; it has {self.cols}") from None

    def records(self) -> Iterator[dict]:
        """Rows as name-keyed dicts, with ``leaf`` normalised to bool and ``provider`` always
        present -- falling back to the slice's provider when the column is absent, so a reader
        never has to care whether a collection is single-source or mixed."""
        idx = {name: i for i, name in enumerate(self.cols)}
        leaf_at = idx["leaf"]
        provider_at = idx.get("provider")
        for row in self.rows:
            rec = {name: row[i] for name, i in idx.items()}
            rec["leaf"] = _as_leaf(row[leaf_at])
            rec["provider"] = (row[provider_at] or self.provider) if provider_at is not None else self.provider
            yield rec

    @property
    def is_mixed(self) -> bool:
        """True when this slice's nodes name more than one producing provider."""
        return len({r["provider"] for r in self.records()}) > 1

    def node_ids(self) -> tuple[str, ...]:
        at = self.column("id")
        return tuple(str(r[at]) for r in self.rows)

    def to_json(self) -> bytes:
        doc = {
            "schema": self.schema,
            "provider": self.provider,
            "collection": self.collection,
            "root": self.root,
            "produced_at": self.produced_at,
            "depth": self.depth,
            "cols": list(self.cols),
            "rows": [list(r) for r in self.rows],
        }
        if self.view:
            doc["view"] = dict(self.view)
        return json.dumps(doc, separators=(",", ":")).encode("utf-8")


def build_hierarchy(
    *,
    provider: str,
    collection: str,
    produced_at: str,
    nodes: Sequence[Mapping[str, Any]],
    root: str | None = None,
    depth: int = 1,
    extra_cols: Sequence[str] = (),
    view: Mapping[str, Any] | None = None,
) -> HierarchySlice:
    """Compose a slice from name-keyed node dicts. Validates the delivery vocabulary, which is
    core's, unlike ``kind`` and ``label`` which are the provider's to choose.

    A ``provider`` key on any node adds the ``provider`` column automatically -- that is how a
    mixed collection declares per-branch origin without the caller having to ask for the column.

    ``view`` is the provider's drawing suggestion (see :attr:`HierarchySlice.view`); only its two
    known keys are kept, each a list of kinds.
    """
    if any(n.get("provider") for n in nodes) and "provider" not in extra_cols:
        extra_cols = tuple(extra_cols) + ("provider",)
    cols = tuple(BASE_COLS) + tuple(c for c in extra_cols if c not in BASE_COLS)
    rows = []
    for n in nodes:
        delivery = n.get("delivery", "") or ""
        if delivery not in _DELIVERY_VALUES:
            raise HierarchyError(
                f"node {n.get('id')!r}: delivery {delivery!r} not in {_DELIVERY_VALUES} "
                f"(that vocabulary is core's; 'kind' and 'label' are yours)"
            )
        rows.append(
            tuple(
                [
                    n.get("id"),
                    n.get("parent"),
                    n.get("label"),
                    n.get("kind"),
                    1 if _as_leaf(n.get("leaf")) else 0,
                    delivery,
                ]
                + [n.get(c) for c in cols[len(BASE_COLS) :]]
            )
        )
    return HierarchySlice(
        provider=provider,
        collection=collection,
        produced_at=produced_at,
        cols=cols,
        rows=tuple(rows),
        root=root,
        depth=depth,
        view=_clean_view(view),
    )


def _clean_view(raw: Any) -> dict | None:
    """The two known ``view`` keys, each a list of non-empty strings; None when neither is there.
    Lenient on read for the reason the browser is: a malformed suggestion must not cost the tree."""
    if not isinstance(raw, Mapping):
        return None
    out: dict[str, list[str]] = {}
    for key in ("flatten_kinds", "root_kinds"):
        value = raw.get(key)
        if isinstance(value, (list, tuple)):
            kinds = [str(k).strip() for k in value if isinstance(k, str) and k.strip()]
            if kinds:
                out[key] = kinds
    return out or None


def parse_hierarchy(doc: bytes | str) -> HierarchySlice:
    """Read a hierarchy document. Gzip-compressed bytes are accepted transparently: core stores
    published spines gzip AT REST, and a reader handed the stored bytes as they are (an in-memory
    store, a provider reading its own publish) must not need to know that."""
    if isinstance(doc, (bytes, bytearray, memoryview)) and bytes(doc[:2]) == b"\x1f\x8b":
        try:
            doc = gzip.decompress(bytes(doc))
        except (OSError, EOFError) as exc:
            raise HierarchyError(f"hierarchy is gzip-framed but does not decompress: {exc}") from exc
    try:
        raw = json.loads(doc)
    except (ValueError, TypeError) as exc:
        raise HierarchyError(f"hierarchy is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise HierarchyError(f"hierarchy must be a JSON object, got {type(raw).__name__}")

    _check_header(raw)
    cols = tuple(raw["cols"])
    rows = tuple(tuple(r) for r in raw["rows"])
    return _slice(raw, cols, rows)


def _check_header(raw: Mapping[str, Any]) -> None:
    schema = raw.get("schema")
    if schema != HIERARCHY_SCHEMA:
        raise HierarchyError(
            f"unknown hierarchy schema {schema!r}: this core reads {HIERARCHY_SCHEMA!r} only. "
            f"Refusing rather than reading the columns it recognises."
        )
    for required in ("provider", "collection", "produced_at", "cols", "rows"):
        if required not in raw:
            raise HierarchyError(f"hierarchy missing required field {required!r}")


def _slice(raw: Mapping[str, Any], cols: tuple, rows: Sequence[tuple]) -> HierarchySlice:
    return HierarchySlice(
        schema=raw["schema"],
        provider=str(raw["provider"]),
        collection=str(raw["collection"]),
        produced_at=str(raw["produced_at"]),
        cols=cols,
        rows=rows,
        root=raw.get("root"),
        depth=int(raw.get("depth", 1)),
        view=_clean_view(raw.get("view")),
    )


class HierarchyReader:
    """Reads a stored hierarchy document piece by piece (``feed``, ``finish``), as
    :func:`parse_hierarchy` reads a whole one, but with its rows kept as text
    (:class:`~ada.assets.compact.CompactRecords`): the slice takes little more than the document,
    where parsed rows take 4 to 6 times as much.

    ``ids`` and ``ups`` are the hash of each row's id and parent, ``tops`` the rows with no parent.
    ``keep=False`` only checks the document and counts its rows, in a fixed amount of memory.
    ``max_held`` is the most :attr:`held_bytes` may become (:class:`HierarchyMemory`).

    :meth:`close` it after use, also after an error: what it read stays with whoever took it, and is
    gone at once when nobody did. The traceback of an error would keep the reader itself."""

    #: What :class:`~ada.assets.compact.HashIndex` adds per row, when the rows are indexed.
    INDEX_BYTES = 12

    def __init__(self, *, keep: bool = True, max_held: int | None = None) -> None:
        self.rows, self.ids, self.ups, self.tops = CompactRecords(), array("q"), array("q"), array("I")
        self.count = 0
        self.slice_: HierarchySlice | None = None  # after `finish`
        self._keep, self._max_held = keep, max_held
        self._width: int | None = None
        self._at: tuple[int, int] | None = None
        self._reader = JsonMemberReader("rows", self._row, on_raw=self._check)

    @property
    def held_bytes(self) -> int:
        arrays = sum(sys.getsizeof(a) for a in (self.ids, self.ups, self.tops))
        return self.rows.held_bytes + arrays + self.INDEX_BYTES * len(self.rows)

    def _check(self, _raw_bytes: int) -> None:
        if self._max_held is not None and self.held_bytes > self._max_held:
            raise HierarchyMemory(self.held_bytes)

    def _row(self, key, row, text: str) -> None:
        if key is not None or not isinstance(row, list):
            raise HierarchyError("hierarchy 'rows' must be an array of arrays")
        if self.count == 0:
            cols = self._reader.header.get("cols")
            if isinstance(cols, list) and all(c in cols for c in BASE_COLS):
                self._width, self._at = len(cols), (cols.index("id"), cols.index("parent"))
            else:  # 'cols' comes after the rows, or is not usable: `finish` finds out
                self._width = len(row)
        if len(row) != self._width:
            raise HierarchyError(
                f"row {self.count} has {len(row)} values but there are {self._width} columns -- "
                f"rows are positional against 'cols', so a short row is unreadable"
            )
        if self._keep:
            self.rows.append(text.encode("utf-8", "surrogatepass"))
            if self._at is not None:
                self._index(row)
        self.count += 1

    def _index(self, row) -> None:
        node, up = row[self._at[0]], row[self._at[1]]
        self.ids.append(hash(str(node)))
        if up is None:
            self.tops.append(len(self.ups))
            self.ups.append(0)
        else:
            self.ups.append(hash(str(up)))

    def feed(self, stored: bytes) -> None:
        self._guard(self._reader.feed, stored)

    def finish(self) -> HierarchySlice:
        raw = self._guard(self._reader.finish)
        _check_header(raw)
        cols = tuple(raw["cols"])
        if self.count and self._width != len(cols):
            raise HierarchyError(f"rows have {self._width} values but there are {len(cols)} columns")
        self.slice_ = slice_ = _slice(raw, cols, self.rows)
        if self._at is None and self._keep:
            self._at = (slice_.column("id"), slice_.column("parent"))
            for row in self.rows:
                self._index(row)
        self._check(0)
        return slice_

    def _guard(self, step, *args):
        try:
            return step(*args)
        except (HierarchyError, HierarchyMemory):
            raise
        except ValueError as exc:
            raise HierarchyError(f"hierarchy is not valid JSON: {exc}") from exc

    def close(self) -> None:
        self._reader.close()
        self.rows = self.ids = self.ups = self.tops = self.slice_ = None


_JSON_WS = re.compile(r"[ \t\r\n]*")


def head_has_rows(head: bytes) -> bool | None:
    """Whether a hierarchy document holds any row, from the first bytes of it (as stored: gzip or
    plain) -- or None when they do not say, and the whole document has to be read.

    :meth:`HierarchySlice.to_json` writes the header fields first, so a few KB answer for a document
    of tens of MB. The answer is given only for a header :func:`parse_hierarchy` accepts, and for a
    first row that fits its columns. What comes after the head is not checked: a document that is
    damaged further on still reads as one with rows.
    """
    if head[:2] == b"\x1f\x8b":
        try:
            head = zlib.decompressobj(zlib.MAX_WBITS | 16).decompress(head, 256 * 1024)
        except zlib.error:
            return None
    text = head.decode("utf-8", errors="ignore")
    decode = json.JSONDecoder().raw_decode

    def skip(at: int) -> int:
        return _JSON_WS.match(text, at).end()

    seen: dict[str, Any] = {}
    try:
        at = skip(0)
        if text[at] != "{":
            return None
        at += 1
        while True:
            key, at = decode(text, skip(at))
            at = skip(at)
            if text[at] != ":":
                return None
            at = skip(at + 1)
            if key == "rows":
                break
            seen[key], at = decode(text, at)
            at = skip(at)
            if text[at] != ",":
                return None
            at += 1
        cols = seen.get("cols")
        if (
            seen.get("schema") != HIERARCHY_SCHEMA
            or any(k not in seen for k in ("provider", "collection", "produced_at"))
            or not isinstance(cols, list)
            or any(c not in cols for c in BASE_COLS)
            or text[at] != "["
        ):
            return None
        at = skip(at + 1)
        if text[at] == "]":
            return False
        first, _ = decode(text, at)
    except (IndexError, ValueError, TypeError):
        return None  # cut off before the answer, or not JSON
    return True if isinstance(first, list) and len(first) == len(cols) else None
