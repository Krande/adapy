"""A SIN's record index, persisted: open the file again without scanning it.

Opening a SIN means decoding every superelement's type blocks: each block's pointer table
(where every record is), checked record by record (each record's NFIELD word), and, for the
result tables, every record's case (its first word). On a large deck those words sit on almost
every page of the file, so opening it over a range source -- the browser, reading a presigned
URL -- costs one pass over the whole file before a single value is read.

A base bake does that pass anyway. It writes what the pass found as an artefact next to its
manifest (``fea.sin_index.bin``, listed as the manifest's ``source_index``), and a later reader
of the same source -- the bake of one case on request -- opens the SIN from it
(:func:`open_with_index`): no block header, pointer table or record word is read again, and
only the records the reader then asks for are fetched.

Format (little-endian): ``b"ASIX"``, uint32 format version, uint32 length of a JSON header,
the JSON, then the arrays it lists, each zlib-compressed, back to back. The JSON holds the
source's identity (:func:`source_identity`), the header records, every superelement's block
directory and blocks (their header fields, and per block the offsets of its arrays: the
pointer table; for an RV* table its records grouped by case and each record's NFIELD; for the
static result tables their record words).

An index is only used for the source it was made from: a different identity, an unknown
format version or an index that cannot be read is refused (:class:`IndexMismatch`), and the
caller opens the file by scanning it, as without one.
"""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from typing import Any

INDEX_MAGIC = b"ASIX"
#: Bump when what is written changes meaning.
INDEX_VERSION = 1
#: The artefact's file name, next to the manifest.
INDEX_NAME = "fea.sin_index.bin"
#: The manifest's ``source_index.format``.
INDEX_FORMAT = "adapy-sin-index"

#: Bytes of the source's start and end its identity hashes.
_IDENTITY_SPAN = 64 << 10


class IndexMismatch(ValueError):
    """The index is not one for this source (or not one this reader understands)."""


def source_identity(source) -> dict:
    """What identifies the source an index belongs to: its size, and sha256 digests of its
    first and last 64 KiB -- two reads, whatever its size. A deck solved again under the same
    name changes its size, its header (dates, run ids) or its last records."""
    size = int(source.size())
    head = source.read(0, min(_IDENTITY_SPAN, size)) if size else b""
    tail_start = max(0, size - _IDENTITY_SPAN)
    tail = source.read(tail_start, size - tail_start) if size else b""
    return {
        "size": size,
        "head_sha256": hashlib.sha256(bytes(head)).hexdigest(),
        "tail_sha256": hashlib.sha256(bytes(tail)).hexdigest(),
    }


def _record_words(source, ptrs):
    """``(slots, n_data, words)`` of a whole table's records, as a whole-table read yields them."""
    import numpy as np

    file_end = source.size()
    keep = (ptrs != 0) & (ptrs >= 1) & ((ptrs - 1) * 4 + 4 <= file_end)
    pos = np.flatnonzero(keep)
    if not pos.size:
        return pos, np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float32)
    p = ptrs[pos]
    n_data = source.gather_f32(p - 1).astype(np.int64) - 1
    ok = (n_data > 0) & (p * 4 + n_data * 4 <= file_end)
    pos, p, n_data = pos[ok], p[ok], n_data[ok]
    nd = n_data.astype(np.intp)
    offsets = np.cumsum(nd) - nd
    within = np.arange(int(nd.sum()), dtype=np.int64) - np.repeat(offsets, nd)
    words = source.gather_f32(np.repeat(p, nd) + within) if nd.size else np.empty(0, dtype=np.float32)
    return pos, n_data, np.asarray(words, dtype=np.float32)


class _Writer:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.offset = 0

    def put(self, arr) -> dict:
        import numpy as np

        arr = np.ascontiguousarray(arr)
        raw = zlib.compress(arr.tobytes(), 1)  # fast: written in the browser, before the mesh
        entry = {"dtype": arr.dtype.str, "shape": list(arr.shape), "offset": self.offset, "nbytes": len(raw)}
        self.chunks.append(raw)
        self.offset += len(raw)
        return entry


def _narrow(ptrs):
    import numpy as np

    ptrs = np.asarray(ptrs, dtype=np.int64)
    if ptrs.size == 0 or (int(ptrs.max()) <= np.iinfo(np.int32).max and int(ptrs.min()) >= 0):
        return ptrs.astype(np.int32)
    return ptrs


def build_index(sin, *, identity: "dict | None" = None) -> bytes:
    """The index of an open :class:`~.sin_reader.SinFile`.

    ``identity``: :func:`source_identity` of its source, taken already -- a caller that has let
    go of the source's cached pages since passes it so the head and tail are not read again.

    Built by adacpp (``adacpp.fea.sin.build_index``, :func:`_build_native`) when the installed
    adacpp has it and the source holds its bytes as a buffer (a mapped file, bytes in memory),
    else here (:func:`_build_python`). Both write the same bytes. One line is logged (INFO)
    naming the builder that ran and, for Python, why adacpp did not."""
    import time

    from ada.config import logger

    t0 = time.perf_counter()
    data, why = _try_native(sin)
    if data is not None:
        logger.info(
            "SIN record index: built natively (adacpp), %d bytes in %.0f ms",
            len(data),
            1e3 * (time.perf_counter() - t0),
        )
        return data
    t0 = time.perf_counter()
    data = _build_python(sin, identity=identity)
    logger.info(
        "SIN record index: built in Python (%s), %d bytes in %.0f ms", why, len(data), 1e3 * (time.perf_counter() - t0)
    )
    return data


def _build_native(sin) -> "bytes | None":
    """adacpp's index of ``sin``'s source, or None where it cannot build one (see :func:`_try_native`)."""
    return _try_native(sin)[0]


def _try_native(sin) -> "tuple[bytes | None, str]":
    """``(adacpp's index of sin's source, "")``, or ``(None, why not)``: no ``build_index`` in
    the installed adacpp (or ``ADA_SIN_NATIVE=0``), or a source without a buffer to view -- a
    range-streamed one, which is never read whole for this. A file that adacpp refuses is left
    to the Python builder, which raises or not on its own terms.

    The native builder opens the file itself, so the superelement this reader has selected
    is passed on as the index's default, as the Python builder records it."""
    import os

    from ada.fem.results import sin_native

    native = sin_native.kernels()
    if native is None:
        off = os.environ.get("ADA_SIN_NATIVE", "1") == "0"
        return None, "ADA_SIN_NATIVE=0" if off else "no adacpp.fea.sin"
    build = getattr(native, "build_index", None)
    if build is None:
        return None, "this adacpp has no fea.sin.build_index (needs ada-cpp >= 0.50)"
    buf = sin_native.buffer(sin.source)
    if buf is None:
        return None, "a range-streamed source"
    active = sin._active_iref
    try:
        return bytes(build(buf, None if active is None else int(active))), ""
    except Exception as exc:  # noqa: BLE001 - the Python builder is the reference; let it decide
        return None, f"adacpp refused the file: {exc}"


def _build_python(sin, *, identity: "dict | None" = None) -> bytes:
    """The index of an open :class:`~.sin_reader.SinFile`, built from it: every superelement
    decoded (here, if it is not yet), each RV* table's records grouped by case, the static
    result tables' records read -- from what the range-source open kept where it did, from
    the source otherwise."""
    import numpy as np

    from .sin_reader import _PREFETCH_TABLES, _CaseIndex

    irefs = [ir for ir, b in sin.super_element_refs if sin._is_ptab(b)]
    active = sin._active_iref
    sin.decode_super_elements(irefs)
    w = _Writer()
    blocks_meta = []
    for iref in irefs:
        blocks = sin.super_elements.get(iref) or {}
        for name, b in blocks.items():
            entry: dict[str, Any] = {
                "iref": int(iref),
                "preamble_offset": int(b.preamble_offset),
                "name": b.name,
                "nfield": int(b.nfield),
                "type_flag": int(b.type_flag),
                "ptr_table_word": int(b.ptr_table_word),
                "ndim": int(b.ndim),
                "dims": [int(d) for d in b.dims],
                "capacity": [int(c) for c in b.capacity],
                "pointer_table_offset": int(b.pointer_table_offset),
                "records_start": int(b.records_start),
                "pointer_table": w.put(_narrow(b.pointer_table)),
            }
            ptrs = np.asarray(b.pointer_table, dtype=np.int64)
            if name.startswith("RV") and ptrs.size:
                idx = getattr(b, "_case_index", None)
                if not isinstance(idx, _CaseIndex):
                    idx = _CaseIndex.build(sin.source, ptrs)
                keys = np.fromiter(idx.spans.keys(), dtype=np.int64, count=len(idx.spans))
                spans = np.array([idx.spans[int(k)] for k in keys], dtype=np.int64).reshape(-1, 2)
                entry["case_index"] = {
                    "pointers": w.put(_narrow(idx.pointers)),
                    "keys": w.put(keys),
                    "spans": w.put(spans),
                    "nfield": idx.nfield,
                    "min_pointer": idx.min_pointer,
                    **({"nfields": w.put(np.asarray(idx.nfields, dtype=np.uint16))} if idx.nfields is not None else {}),
                }
            elif name in _PREFETCH_TABLES and ptrs.size:
                cache = getattr(b, "_record_cache", None)
                if cache is None:
                    cache = _record_words(sin.source, ptrs)
                slots, n_data, words = cache
                nfields = getattr(b, "_nfields", None)
                if nfields is None or np.asarray(nfields).size != ptrs.size:
                    # Every slot's NFIELD (NaN where there is no record), as the range open keeps it.
                    file_end = sin.source.size()
                    nfields = np.full(ptrs.size, np.nan, dtype=np.float32)
                    keep = (ptrs > 0) & (ptrs <= file_end // 4)
                    if keep.any():
                        nfields[keep] = sin.source.gather_f32(ptrs[keep] - 1)
                entry["records"] = {
                    "slots": w.put(_narrow(slots)),
                    "n_data": w.put(np.asarray(n_data, dtype=np.uint16)),
                    "words": w.put(np.asarray(words, dtype=np.float32)),
                    "nfields": w.put(np.asarray(nfields, dtype=np.float32)),
                }
            blocks_meta.append(entry)
    if active is not None:
        sin.use_super_element(active)
    meta = {
        "format": INDEX_FORMAT,
        "version": INDEX_VERSION,
        "identity": identity if identity is not None else source_identity(sin.source),
        "header_blocks": [[int(o), str(n)] for o, n in sin.header_blocks],
        "super_element_refs": [[int(i), int(b)] for i, b in sin.super_element_refs],
        # From the decoded blocks, not a walk of each PTAB again (one page per block read).
        "directories": {
            str(i): {n: int(b.preamble_offset) for n, b in (sin.super_elements.get(i) or {}).items()} for i in irefs
        },
        "default_iref": None if active is None else int(active),
        "blocks": blocks_meta,
    }
    head = json.dumps(meta, separators=(",", ":")).encode("utf-8")
    return INDEX_MAGIC + struct.pack("<II", INDEX_VERSION, len(head)) + head + b"".join(w.chunks)


class SinIndex:
    """A read index: its JSON header, and its arrays decompressed on demand."""

    def __init__(self, data: bytes) -> None:
        data = bytes(data)
        if len(data) < 12 or data[:4] != INDEX_MAGIC:
            raise IndexMismatch("not a SIN record index")
        version, n = struct.unpack_from("<II", data, 4)
        if version != INDEX_VERSION:
            raise IndexMismatch(f"SIN record index version {version}, this reader reads {INDEX_VERSION}")
        try:
            self.meta = json.loads(data[12 : 12 + n].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise IndexMismatch("SIN record index header unreadable") from exc
        self._data = data
        self._base = 12 + n

    @property
    def data(self) -> bytes:
        """The index as it was read: what :data:`INDEX_NAME` holds."""
        return self._data

    def array(self, entry: dict):
        import numpy as np

        start = self._base + int(entry["offset"])
        raw = zlib.decompress(self._data[start : start + int(entry["nbytes"])])
        return np.frombuffer(raw, dtype=np.dtype(entry["dtype"])).reshape(entry["shape"]).copy()

    def check(self, source) -> None:
        """Raise :class:`IndexMismatch` unless this index was made from ``source``."""
        mine = self.meta.get("identity") or {}
        size = int(source.size())
        if int(mine.get("size", -1)) != size:
            raise IndexMismatch(f"SIN record index is for a {mine.get('size')}-byte source, this one is {size}")
        theirs = source_identity(source)
        if mine != theirs:
            raise IndexMismatch("SIN record index is for another version of this source")


def read_index(fetcher_or_bytes) -> SinIndex:
    """A :class:`SinIndex` from bytes, or from a range fetcher (``size()`` / ``fetch``)."""
    if isinstance(fetcher_or_bytes, (bytes, bytearray, memoryview)):
        return SinIndex(bytes(fetcher_or_bytes))
    # One request for the whole index: a server that answers a range with the whole object
    # (200, not 206) still gives the right bytes.
    size = int(fetcher_or_bytes.size())
    data = bytes(fetcher_or_bytes.fetch(0, size)) if size else b""
    if len(data) != size:
        raise IndexMismatch(f"SIN record index read {len(data)} of {size} bytes")
    return SinIndex(data)


def open_with_index(source, index: SinIndex, **kwargs):
    """A :class:`~.sin_reader.SinFile` over ``source`` opened from ``index``: no block decoded,
    no record word read. Raises :class:`IndexMismatch` when ``index`` is not this source's."""
    import numpy as np

    from .sin_reader import SinFile, TypeBlock, _CaseIndex

    index.check(source)
    meta = index.meta
    sin = SinFile(source=source, _decode_default=False, **kwargs)
    sin.header_blocks = [(int(o), str(n)) for o, n in meta["header_blocks"]]
    sin.super_element_refs = [(int(i), int(b)) for i, b in meta["super_element_refs"]]
    sin._directories = {int(i): {k: int(v) for k, v in d.items()} for i, d in meta["directories"].items()}
    supers: dict[int, dict[str, TypeBlock]] = {int(i): {} for i in meta["directories"]}
    for e in meta["blocks"]:
        ptrs = index.array(e["pointer_table"]).astype(np.int64)
        block = TypeBlock(
            preamble_offset=int(e["preamble_offset"]),
            name=e["name"],
            nfield=int(e["nfield"]),
            type_flag=int(e["type_flag"]),
            ptr_table_word=int(e["ptr_table_word"]),
            ndim=int(e["ndim"]),
            dims=tuple(e["dims"]),
            capacity=tuple(e["capacity"]),
            pointer_table_offset=int(e["pointer_table_offset"]),
            pointer_table=ptrs,
            records_start=int(e["records_start"]),
        )
        ci = e.get("case_index")
        if ci is not None:
            keys = index.array(ci["keys"])
            spans = index.array(ci["spans"]).reshape(-1, 2)
            block._case_index = _CaseIndex(
                index.array(ci["pointers"]),
                {int(k): (int(s), int(t)) for k, (s, t) in zip(keys.tolist(), spans.tolist())},
                ci.get("nfield"),
                ci.get("min_pointer"),
                index.array(ci["nfields"]) if "nfields" in ci else None,
            )
        rec = e.get("records")
        if rec is not None:
            block._record_cache = (
                index.array(rec["slots"]).astype(np.int64),
                index.array(rec["n_data"]).astype(np.int64),
                index.array(rec["words"]),
            )
            if "nfields" in rec:
                block._nfields = index.array(rec["nfields"])
        supers.setdefault(int(e["iref"]), {})[block.name] = block
    sin.super_elements = supers
    default = meta.get("default_iref")
    if default is not None and int(default) in supers:
        sin.use_super_element(int(default))
    return sin


def open_sin_once(path, *, index: "SinIndex | None" = None, prefetch_case=None):
    """Open the SIN at ``path`` (a local path or an ``s3://`` / ``http(s)://`` URI) for a
    single read: ``(SinFile, opened from the index)``.

    With ``index`` (this source's record index), it is opened from the index: no block header,
    pointer table or record word is read. An index of another source, or one this reader does
    not understand or cannot use, is logged and the file is scanned, as without one.

    A scan is :func:`~.sin_reader.open_sin`'s, and the same blocks come of it, but
    ``prefetch_case`` (a case number, or ``"first"``: see ``SinFile.prefetch_case``) keeps that
    case's records as the pass over the pointer tables meets them: a caller that goes on to
    read that case from the returned file finds it read already, instead of fetching its pages
    a second time. The scanned file can then be indexed (:func:`build_index`) without reading
    the source again.
    """
    from .sin_reader import SinFile, _open_sin_file

    # The source alone (and the header records, a page): no pointer table is read yet.
    shell = _open_sin_file(path, page_kib=1024, max_resident_mb=256, s3_client=None, decode_default=False)
    owned = {"source": shell.source, "path": shell.path, "_fh": shell._fh}
    try:
        if index is not None:
            try:
                return open_with_index(shell.source, index, path=shell.path, _fh=shell._fh), True
            except Exception as why:  # noqa: BLE001 - a damaged index is no index: scan, as without one
                from ada.config import logger

                if not isinstance(why, IndexMismatch):
                    why = f"{type(why).__name__}: {why}"
                logger.warning("SIN record index not used (%s); scanning the source", why)
        return SinFile(**owned, prefetch_case=prefetch_case), False
    except BaseException:
        shell.close()
        raise


#: The page a prefetch plan is aligned to: the browser keeps its copy of a source in pages of
#: this size (pyodide_worker.js SOURCE_CACHE_PAGE, and PagedByteSource's page).
PREFETCH_PAGE = 1 << 20

#: How far past its start a record of a table whose record widths the index does not hold (a
#: model table: nodes, elements, properties) is assumed to run, at most, when the next record
#: does not start sooner.
_STATIC_RECORD_SPAN = 64 << 10


def stored_cases(index: SinIndex) -> list[int]:
    """The result cases the source stores as RV* records, ascending: every RV* table's case
    keys, as :meth:`SinStreamReader.stored_steps` gives them from an index-opened reader."""
    import numpy as np

    cases: set[int] = set()
    for e in index.meta.get("blocks", []):
        ci = e.get("case_index")
        if ci is not None:
            cases |= {int(k) for k in np.asarray(index.array(ci["keys"])).tolist()}
    return sorted(cases)


def prefetch_ranges(index, *, case: "int | str | None" = "first", page: int = PREFETCH_PAGE) -> list[tuple[int, int]]:
    """The byte ranges ``[start, end)`` of the source that a bake opened from ``index`` reads,
    as whole ``page``-aligned runs, merged and ascending: what a host can download in parallel
    before the bake starts, instead of the bake fetching them a page at a time.

    Read from the index alone, no byte of the source: every record of each model table (one
    whose record words the index does not already hold) and, of each RV* result table, the
    records of ``case`` (``"first"``: the first stored case, which a base bake reads; None: no
    result records). A plan, not a promise: a read it misses is fetched as before, and a page
    it names that the bake never reads costs only its download.
    """
    import numpy as np

    idx = index if isinstance(index, SinIndex) else SinIndex(bytes(index))
    size = int((idx.meta.get("identity") or {}).get("size", 0))
    if size <= 0:
        return []
    word_end = size // 4
    if case == "first":
        stored = stored_cases(idx)
        case = stored[0] if stored else None
    starts: list = []
    ends: list = []
    for e in idx.meta.get("blocks", []):
        if e.get("records") is not None:
            continue  # its record words are in the index: never read
        ci = e.get("case_index")
        if ci is not None:
            if case is None:
                continue
            keys = np.asarray(idx.array(ci["keys"]), dtype=np.int64)
            hit = np.flatnonzero(keys == int(case))
            if not hit.size:
                continue
            s, t = (int(v) for v in np.asarray(idx.array(ci["spans"])).reshape(-1, 2)[hit[0]])
            ptrs = np.asarray(idx.array(ci["pointers"]), dtype=np.int64)[s:t]
            if "nfields" in ci:
                widths = np.asarray(idx.array(ci["nfields"]), dtype=np.int64)[s:t]
            elif ci.get("nfield"):
                widths = np.full(ptrs.size, int(ci["nfield"]), dtype=np.int64)
            else:
                widths = np.full(ptrs.size, _STATIC_RECORD_SPAN // 4, dtype=np.int64)
            ok = (ptrs >= 1) & (ptrs <= word_end)
            ptrs, widths = ptrs[ok], widths[ok]
            # NFIELD at word p-1, then its data words: [(p-1)*4, (p-1+nfield)*4).
            starts.append((ptrs - 1) * 4)
            ends.append((ptrs - 1 + np.maximum(widths, 1)) * 4)
            continue
        ptrs = np.asarray(idx.array(e["pointer_table"]), dtype=np.int64)
        ptrs = np.unique(ptrs[(ptrs >= 1) & (ptrs <= word_end)])
        if not ptrs.size:
            continue
        s = (ptrs - 1) * 4
        # A model table's records follow one another: each runs to the next one's start, and
        # at most _STATIC_RECORD_SPAN.
        nxt = np.append(s[1:], s[-1] + _STATIC_RECORD_SPAN)
        starts.append(s)
        ends.append(np.minimum(nxt, s + _STATIC_RECORD_SPAN))
    if not starts:
        return []
    s = np.concatenate(starts)
    e = np.minimum(np.concatenate(ends), size)
    first_page = s // page
    last_page = np.maximum(e - 1, s) // page
    # Every page from each record's first to its last. The repeat counts are intp: int32 on
    # wasm32 (Pyodide), where numpy refuses int64 ones.
    n = (last_page - first_page + 1).astype(np.intp)
    offsets = (np.cumsum(n) - n).astype(np.int64)
    within = np.arange(int(n.sum()), dtype=np.int64) - np.repeat(offsets, n)
    pages = np.unique(np.repeat(first_page.astype(np.int64), n) + within)
    if not pages.size:
        return []
    breaks = np.flatnonzero(np.diff(pages) != 1)
    run_start = np.concatenate(([pages[0]], pages[breaks + 1]))
    run_end = np.concatenate((pages[breaks], [pages[-1]])) + 1
    return [(int(a) * page, min(size, int(b) * page)) for a, b in zip(run_start, run_end)]


def index_manifest_entry(nbytes: int) -> dict:
    """The manifest's ``source_index``: where the index is and what it is."""
    return {"url": INDEX_NAME, "format": INDEX_FORMAT, "version": INDEX_VERSION, "bytes": int(nbytes)}


def write_index_artefact(sin, out_dir) -> "tuple[object, dict] | None":
    """Write ``sin``'s index as :data:`INDEX_NAME` into ``out_dir``: ``(path, manifest entry)``,
    or None (logged) when it cannot be built -- a bake goes on without one."""
    import pathlib

    try:
        data = build_index(sin)
    except Exception:  # noqa: BLE001 - an optimisation for later readers, never a failed bake
        from ada.config import logger

        logger.warning("SIN record index not written", exc_info=True)
        return None
    path = pathlib.Path(out_dir) / INDEX_NAME
    path.write_bytes(data)
    return path, index_manifest_entry(len(data))


__all__ = [
    "INDEX_FORMAT",
    "INDEX_NAME",
    "INDEX_VERSION",
    "IndexMismatch",
    "SinIndex",
    "build_index",
    "PREFETCH_PAGE",
    "index_manifest_entry",
    "open_sin_once",
    "open_with_index",
    "prefetch_ranges",
    "stored_cases",
    "read_index",
    "source_identity",
    "write_index_artefact",
]
