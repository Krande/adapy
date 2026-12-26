"""Reading a staged attribute index: gunzip, lines, header, and a batch of rows with its value statistics."""

from __future__ import annotations

import heapq
import json
import zlib
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, AsyncIterable, AsyncIterator, Iterable, Optional

from .base import ATTRIBUTE_INDEX_SCHEMA, AttributeIndexError, _value_text

#: A key with at most this many distinct values keeps its WHOLE histogram in ``attr_values``: value
#: suggestions of it are exact and page through every value. One with more is ``high_card_keys``.
VALUE_STATS_MAX_DISTINCT = 10_000
#: What a key that outgrew :data:`VALUE_STATS_MAX_DISTINCT` keeps (``truncated_keys``): its commonest
#: values. Counted lossily in at most twice this, so ingest memory stays at keys x the larger cap.
VALUE_STATS_TOP_N = 2_000
#: A key is NEAR-UNIQUE -- a per-element name or id, not a category -- when its distinct values
#: exceed this share of the rows carrying it (and :data:`NEAR_UNIQUE_MIN_DISTINCT`). Its values are
#: searched by prefix, never listed; one that outgrows the cap stores no histogram at all
#: (``near_unique_keys``), since a top-N of values seen once each says nothing.
NEAR_UNIQUE_RATIO = 0.5
NEAR_UNIQUE_MIN_DISTINCT = 500
#: A value longer than this is never a useful autocomplete entry; its key is treated as high-card.
VALUE_STATS_MAX_LEN = 200


_GZIP_MAGIC = b"\x1f\x8b"


# --- reading the staged file ------------------------------------------------------------------


async def _gunzip(chunks: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    """Decompress a gzip byte stream as it arrives (every member of a multi-member file); bytes
    that do not start with the gzip magic pass through untouched, so applying this twice peels a
    file the store compressed again at rest and costs nothing on one it did not. A stream that
    ends inside a member is an error: a truncated upload must not ingest as a shorter index."""
    it = chunks.__aiter__()
    buf = b""
    exhausted = False

    async def fill(n: int) -> None:
        nonlocal buf, exhausted
        while len(buf) < n and not exhausted:
            try:
                buf += bytes(await it.__anext__())
            except StopAsyncIteration:
                exhausted = True

    await fill(2)
    if buf[:2] != _GZIP_MAGIC:
        if buf:
            yield buf
        async for chunk in it:
            yield bytes(chunk)
        return

    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    while True:
        if not buf:
            await fill(1)
            if not buf:
                break
        if d.eof:
            # One member ended; what follows is the next member, or trailing padding.
            await fill(2)
            if buf[:2] != _GZIP_MAGIC:
                return
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out = d.decompress(buf)
        if out:
            yield out
        buf = d.unused_data if d.eof else b""
    if not d.eof:
        raise AttributeIndexError("the attribute index ends inside a gzip member (truncated upload?)")


async def _lines(chunks: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    """Non-blank lines of a byte stream, without holding more than one partial line."""
    buf = b""
    async for chunk in chunks:
        buf += chunk
        if b"\n" not in chunk:
            continue
        *complete, buf = buf.split(b"\n")
        for line in complete:
            if line.strip():
                yield line
    if buf.strip():
        yield buf


def ndjson_lines(chunks: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    """The lines of a (possibly gzipped, possibly twice) NDJSON byte stream."""
    return _lines(_gunzip(_gunzip(chunks)))


def parse_header(line: bytes) -> dict:
    try:
        header = json.loads(line)
    except ValueError as exc:
        raise AttributeIndexError(f"the first line of the attribute index is not JSON: {exc}") from exc
    if not isinstance(header, dict) or header.get("schema") != ATTRIBUTE_INDEX_SCHEMA:
        got = header.get("schema") if isinstance(header, dict) else type(header).__name__
        raise AttributeIndexError(f"the attribute index header names schema {got!r}, not {ATTRIBUTE_INDEX_SCHEMA!r}")
    collection = header.get("collection")
    if not isinstance(collection, str) or not collection.strip():
        raise AttributeIndexError("the attribute index header names no 'collection'")
    # Collections are case-insensitive and keyed lower-case, as the asset tree and
    # `assets/_options/<collection>.json` key them: one provider writing `alpha` and another `ALPHA`
    # name the same collection. Attribute KEYS stay verbatim -- they are case-sensitive.
    header["collection"] = collection.strip().lower()
    exclude = header.get("index_exclude") or []
    if not isinstance(exclude, list) or not all(isinstance(e, str) for e in exclude):
        raise AttributeIndexError("'index_exclude' must be a list of key names or 'prefix*' patterns")
    return header


#: Columns a header may name as ``match_key`` (see :func:`header_hints`).
HEADER_MATCH_KEYS = ("full_name", "source_ref")


def header_hints(header: dict) -> tuple[Optional[str], Optional[dict], list[str]]:
    """The OPTIONAL cross-provider hints of an ``attribute-index@1`` header, checked:

    * ``match_key``: ``"full_name"`` or ``"source_ref"`` -- the column that identifies one of this
      collection's nodes across providers (node ids differ by design). Overlap detection compares
      it first (``db/attr_precedence.py``); absent, ``full_name`` is compared first.
    * ``coverage``: ``{"<other provider>": fraction}`` -- the provider's own claim of how much of
      that provider's copy of the collection this one holds. Shown beside the MEASURED coverage;
      it never decides anything on its own.

    ``(match_key, coverage, warnings)``: a malformed hint is ignored with a warning, never fatal."""
    warnings: list[str] = []
    match_key = header.get("match_key")
    if match_key is not None and match_key not in HEADER_MATCH_KEYS:
        warnings.append(f"header 'match_key' {match_key!r} ignored: one of {', '.join(HEADER_MATCH_KEYS)}")
        match_key = None
    coverage = header.get("coverage")
    if coverage is not None:
        ok = isinstance(coverage, dict) and all(
            isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1
            for k, v in coverage.items()
        )
        if not ok:
            warnings.append("header 'coverage' ignored: an object of provider -> fraction in [0, 1]")
            coverage = None
    return match_key, coverage, warnings


async def read_attribute_index_header(chunks: AsyncIterable[bytes]) -> dict:
    """Just the header line -- what a dry run reports, without reading the rest."""
    lines = ndjson_lines(chunks)
    try:
        first = await lines.__anext__()
    except StopAsyncIteration:
        raise AttributeIndexError("the attribute index is empty") from None
    finally:
        await lines.aclose()
    return parse_header(first)


def _exclusion(patterns: Iterable[str]):
    exact = {p for p in patterns if not p.endswith("*")}
    prefixes = tuple(p[:-1] for p in patterns if p.endswith("*"))

    def excluded(key: str) -> bool:
        return key in exact or (bool(prefixes) and key.startswith(prefixes))

    return excluded


def near_unique(distinct: int, rows: int) -> bool:
    """Whether ``distinct`` values over ``rows`` carrying the key make it a per-element key."""
    return distinct >= NEAR_UNIQUE_MIN_DISTINCT and distinct > NEAR_UNIQUE_RATIO * max(rows, 1)


class _DistinctSketch:
    """A k-minimum-values estimate of how many distinct strings were added: memory k hashes,
    whatever the count; exact below k, about 3% off above it (k = 1024)."""

    __slots__ = ("k", "heap", "members")
    _SPACE = float(1 << 64)

    def __init__(self, k: int = 1024) -> None:
        self.k = k
        self.heap: list[int] = []  # the k smallest hashes, negated (a max-heap)
        self.members: set[int] = set()

    def add(self, text: str) -> None:
        h = hash(text) & 0xFFFFFFFFFFFFFFFF
        if h in self.members:
            return
        if len(self.heap) < self.k:
            heapq.heappush(self.heap, -h)
            self.members.add(h)
        elif h < -self.heap[0]:
            self.members.discard(-heapq.heapreplace(self.heap, -h))
            self.members.add(h)

    def estimate(self) -> int:
        if len(self.heap) < self.k:
            return len(self.heap)
        return int((self.k - 1) * self._SPACE / (-self.heap[0] + 1))


@dataclass
class _ValueStats:
    """Per-key value histogram, bounded.

    * Up to :data:`VALUE_STATS_MAX_DISTINCT` distinct values a key keeps every one (complete).
    * A key that outgrows it goes to ``high`` (its histogram is not every value) and is counted
      lossily from then on -- at twice :data:`VALUE_STATS_TOP_N` values the tail is dropped and
      counting goes on -- while a :class:`_DistinctSketch` keeps estimating its distinct values.
      At the end (:meth:`finish`) it is NEAR-UNIQUE (:func:`near_unique` over the rows carrying it:
      no histogram, ``near_unique``) or a large category (``truncated``: its top N).
    * A value longer than :data:`VALUE_STATS_MAX_LEN` makes its key ``high`` and ``truncated``.

    Memory stays at keys x the cap, whatever the collection's size."""

    keys: Counter = field(default_factory=Counter)
    values: dict[str, Counter] = field(default_factory=dict)
    high: set[str] = field(default_factory=set)
    truncated: set[str] = field(default_factory=set)
    near_unique: set[str] = field(default_factory=set)
    sketches: dict[str, _DistinctSketch] = field(default_factory=dict)

    def add(self, attrs: dict) -> None:
        cap, top_n = VALUE_STATS_MAX_DISTINCT, VALUE_STATS_TOP_N
        for k, v in attrs.items():
            self.keys[k] += 1
            text = _value_text(v)
            if len(text) > VALUE_STATS_MAX_LEN:
                self.high.add(k)
                self.truncated.add(k)
                continue
            counter = self.values.setdefault(k, Counter())
            counter[text] += 1
            sketch = self.sketches.get(k)
            if sketch is not None:
                sketch.add(text)
            if k in self.truncated:
                if len(counter) >= 2 * top_n:
                    self.values[k] = Counter(dict(counter.most_common(top_n)))
            elif len(counter) > cap:
                self.high.add(k)
                self.truncated.add(k)
                if sketch is None:
                    sketch = self.sketches[k] = _DistinctSketch()
                    for seen in counter:
                        sketch.add(seen)
                self.values[k] = Counter(dict(counter.most_common(top_n)))

    def finish(self) -> None:
        """Tell the near-unique keys from the large categories, once every row was counted."""
        for k, sketch in self.sketches.items():
            if near_unique(sketch.estimate(), self.keys[k]):
                self.near_unique.add(k)
                self.truncated.discard(k)
                self.values.pop(k, None)
        self.sketches.clear()

    def records(self, part_key: str) -> list[tuple]:
        """The ``attr_values`` rows: every value of a complete key, the top N of a truncated one,
        nothing of a near-unique one."""
        out: list[tuple] = []
        for k, counter in self.values.items():
            items = counter.most_common(VALUE_STATS_TOP_N) if k in self.truncated else counter.items()
            out.extend((part_key, k, v, n) for v, n in items)
        return out


def _clean_text(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = v if isinstance(v, str) else str(v)
    return s.replace("\x00", "") if "\x00" in s else s


def _parse_batch(lines: list[bytes], excluded, stats: _ValueStats) -> tuple[list[tuple], int]:
    """Lines -> COPY records. Runs on a thread. Malformed lines are counted, not fatal: one bad
    node in a million is the provider's bug to fix, not a reason to leave the collection unsearchable."""
    records: list[tuple] = []
    skipped = 0
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if not isinstance(obj, dict):
            skipped += 1
            continue
        node_id = obj.get("node_id")
        if not isinstance(node_id, str) or not node_id:
            skipped += 1
            continue
        raw = obj.get("attrs")
        attrs = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if v is None or v == "" or excluded(k):
                    continue
                attrs[k] = v
        stats.add(attrs)
        depth = obj.get("depth")
        if isinstance(depth, bool) or not isinstance(depth, (int, float)):
            depth = None
        doc = json.dumps(attrs, ensure_ascii=False, separators=(",", ":"))
        if "\\u0000" in doc:  # jsonb refuses NUL; a provider string carrying one loses it
            doc = doc.replace("\\u0000", "")
        records.append(
            (
                _clean_text(node_id),
                _clean_text(obj.get("parent_id")),
                _clean_text(obj.get("full_name")),
                _clean_text(obj.get("source_ref")),
                _clean_text(obj.get("kind")),
                int(depth) if depth is not None else None,
                doc,
            )
        )
    return records, skipped
