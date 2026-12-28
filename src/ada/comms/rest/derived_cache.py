"""May a stored conversion result (``_derived/<source>.<target>``) still be used for its source?

A derived key names its source, not which version of it, and a source is replaced under the same
name all the time. So every result has a small RECORD beside it, ``<result key>.madefrom.json``::

    {"schema": 1, "source": "<etag>", "beside": {"<key>": "<etag>" | ""}, "result": "<etag>"}

``source``: the source version the conversion STARTED from. ``beside``: the versions of the files a
conversion also reads from beside its source (:func:`neighbours_of`; "" = there was none).
``result``: the version of the stored result itself. Other keys may be added (who made it, say):
readers ignore what they do not know.

:func:`result_state` is the one place that decides, for the server's routes, the workers and, through
``GET /scopes/{scope}/derived``, the browser. A result is used only when the record names both the
source and the result that are stored now. In doubt it is not used and the source is converted again.

* The record is an object of its own because a filesystem store keeps no attributes on an object,
  and because a key beside the result is renamed, purged and deleted by the prefix they share.
* It names the result's version too, so the two cannot disagree: whatever a crash or a second writer
  leaves behind, a record beside a result it was not written for does not fit it. The version comes
  from the write itself (``Storage.put_bytes`` / ``put_path``), never from a look afterwards.
* :func:`store_result` writes a record without a result first, then the result, then the full
  record. A process that dies in between leaves a result that is not used.
* A result stored before there were records has none. It is used only when it is strictly newer than
  its source; the same or an unknown time does not tell which came first.
* A STEP result that is right by all this is still not used when its writer is one that can leave a
  file without readable solids (:mod:`.step_result_check`), unless its record says it was checked.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ada.config import logger

from .converters.engine_record import MAX_WARNING_CHARS, MAX_WARNINGS
from .converters.keys import (
    RECORD_SUFFIX,
    SIDECAR_SIBLINGS,
    fea_artefact_manifest_key_for,
    file_meta_record_key,
    file_sidecar_keys,
    is_fea_result_key,
    is_record_key,
    sestra_lis_keys,
    stats_sidecar_key,
)
from .scope import Scope
from .step_result_check import stored_step_fault
from .storage import Storage

RECORD_SCHEMA = 1

#: The key of a full record with what its result lacks of the source.
WARNINGS_KEY = "warnings"

#: How often one job converts again because its source was replaced while it ran, before it gives up.
MAX_ATTEMPTS = 3

# Why a result is not used. The first three are also what GET /derived answered before records.
NO_SOURCE = "source not found"
NOT_STORED = "not stored"
OLDER = "older than its source"
UNKNOWN = "not known which version of its source it was made from"
OTHER_VERSION = "made from another version of its source"
UNFINISHED = "not the result its record was written for"


class SourceReplaced(RuntimeError):
    """The source is no longer the version a conversion read, so its result must not be used."""


@dataclass(frozen=True)
class MadeFrom:
    """The versions a conversion reads: its source (None: not known) and the files beside it."""

    source: str | None
    beside: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ResultState:
    usable: bool
    reason: str | None
    source_head: dict | None = None
    result_head: dict | None = None
    record: dict | None = None
    #: The versions stored now, for a conversion that starts because the result is not usable.
    current: MadeFrom | None = None

    @property
    def warnings(self) -> list[str]:
        """What the result lacks of its source, for whoever is given it; none of a result not used."""
        return warnings_entry((self.record or {}).get(WARNINGS_KEY)).get(WARNINGS_KEY, []) if self.usable else []

    def being_made_by(self) -> str | None:
        """The job making this result from the source as it is now, if its record says so."""
        rec = self.record
        if self.usable or not rec or rec.get("result") or not rec.get("job") or self.current is None:
            return None
        return str(rec["job"]) if _fits(rec, self.current) else None


def warnings_entry(lines: Any) -> dict[str, list[str]]:
    """What a record keeps of what a conversion has to tell the user (``Job.warnings``), so that whoever
    opens the stored result later is told too. Bounded: a browser sends its own."""
    kept = [s[:MAX_WARNING_CHARS] for s in lines if isinstance(s, str) and s] if isinstance(lines, list) else []
    return {WARNINGS_KEY: kept[:MAX_WARNINGS]} if kept else {}


def record_key(result_key: str) -> str:
    return result_key + RECORD_SUFFIX


def version_of(head: dict | None) -> str | None:
    """The version in a ``Storage.head`` (or a put's answer): its ETag. A size and a time are none,
    since a file can be replaced by one of the same size within the clock's resolution."""
    etag = (head or {}).get("e_tag")
    return str(etag).removeprefix("W/").strip('"') or None if etag else None


def neighbours_of(source: str, result_key: str) -> list[str]:
    """The stored files beside ``source`` that the conversion to ``result_key`` also reads."""
    manifest = fea_artefact_manifest_key_for(source)
    tree = manifest.rsplit("/", 1)[0]
    if result_key.startswith((f"{tree}/cases/", f"{tree}/envelopes/")):
        return [manifest]  # combined from the base bake's blobs
    stem, dot, ext = source.rpartition(".")
    keys = [stem + s for s in SIDECAR_SIBLINGS.get(dot + ext.lower(), ())]
    if ext.lower() == "sin" and result_key == manifest:
        keys += sestra_lis_keys(source)
    return keys


def is_recorded(source: str, key: str) -> bool:
    """Is ``key`` a result of ``source`` that keeps its place when the source is replaced, and so has
    a record? Not the files a manifest names, nor results with a hash of their inputs in the key."""
    from .converter import target_formats

    prefix = f"_derived/{source.strip('/')}."
    if not key.startswith(prefix) or is_record_key(key):
        return False
    rest = key[len(prefix) :]
    if rest in ("meta.json", "sifindex.json", "fea/fea.manifest.json", "fea/fea.sin_index.bin"):
        return True
    if re.fullmatch(r"fea/cases/[^/]+/fea\.case\.json|fea/envelopes/[^/]+/fea\.envelope\.json", rest):
        return True
    if rest in target_formats():
        return True
    picked = re.fullmatch(r"s\d+\.[^/]+\.([^./]+)", rest)
    return bool(picked) and is_fea_result_key(source) and picked[1] in target_formats()


def _when(head: dict | None) -> datetime | None:
    value = (head or {}).get("last_modified")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _fits(record: dict, now: MadeFrom) -> bool:
    if record.get("schema") != RECORD_SCHEMA or not now.source or record.get("source") != now.source:
        return False
    beside = record.get("beside")
    return isinstance(beside, dict) and all(beside.get(k) == v for k, v in now.beside.items())


async def _read_record(storage: Storage, scope: Scope, key: str) -> dict | None:
    """The record at ``key``; None when there is none, ``{}`` (fits nothing) when it is unreadable."""
    try:
        doc = json.loads(await storage.get_bytes(scope, key))
    except FileNotFoundError:
        return None
    except Exception:  # noqa: BLE001 - what cannot be read vouches for nothing
        logger.warning("record %s is unreadable; its result is not used", key, exc_info=True)
        return {}
    return doc if isinstance(doc, dict) else {}


async def _heads(storage: Storage, scope: Scope, keys: Iterable[str]) -> list[dict | None]:
    return list(await asyncio.gather(*(storage.head(scope, k) for k in keys)))


def _made_from(source_head: dict | None, beside: list[str], heads: list[dict | None]) -> MadeFrom:
    # A neighbour whose store gives no version is "?": equal to itself, never to "" (absent).
    return MadeFrom(
        version_of(source_head), {k: "" if h is None else version_of(h) or "?" for k, h in zip(beside, heads)}
    )


async def read_versions(storage: Storage, scope: Scope, source: str, result_key: str) -> MadeFrom | None:
    """What a conversion of ``source`` to ``result_key`` that starts now reads; None: no source.
    Taken BEFORE the source is fetched: a version read later could be newer than the bytes."""
    beside = neighbours_of(source, result_key)
    head, *heads = await _heads(storage, scope, [source, *beside])
    return None if head is None else _made_from(head, beside, heads)


async def result_state(
    storage: Storage,
    scope: Scope,
    source: str,
    result_key: str,
    *,
    record_at: str | None = None,
    remakable: bool = True,
) -> ResultState:
    """Whether the result stored at ``result_key`` may be used for ``source`` as it is stored now.

    ``record_at``: where its record is, when not beside it. ``remakable=False``: nothing can make
    the result again, so one without a record is refused only when it is older than its source."""
    beside = neighbours_of(source, result_key)
    record, src, res, *heads = await asyncio.gather(
        _read_record(storage, scope, record_at or record_key(result_key)),
        *(storage.head(scope, k) for k in (source, result_key, *beside)),
    )
    now = None if src is None else _made_from(src, beside, heads)

    def answer(reason: str | None) -> ResultState:
        return ResultState(reason is None, reason, src, res, record, now)

    async def answer_by_content() -> ResultState:
        # Asked last: it reads the first bytes of a STEP result (nothing of any other).
        if not res.get("size"):
            return answer(None)
        try:
            return answer(await stored_step_fault(storage, scope, result_key, record))
        except FileNotFoundError:
            return answer(NOT_STORED)  # removed since the look at it

    if now is None:
        return answer(NO_SOURCE)
    if res is None:
        return answer(NOT_STORED)
    if record is not None:
        if not record.get("source"):
            return answer(UNKNOWN)
        if not _fits(record, now):
            return answer(OTHER_VERSION)
        if not record.get("result") or record["result"] != version_of(res):
            return answer(UNFINISHED)
        return await answer_by_content()
    made = _when(res)
    inputs = [_when(h) for h in (src, *heads) if h is not None]
    if made is not None and any(t is not None and t > made for t in inputs):
        return answer(OLDER)
    if remakable and (made is None or any(t is None or t == made for t in inputs)):
        return answer(UNKNOWN)
    return await answer_by_content()


async def is_usable(storage: Storage, scope: Scope, source: str, result_key: str) -> bool:
    return (await result_state(storage, scope, source, result_key)).usable


async def derived_cache_state(storage: Storage, scope: Scope, source: str, derived_key: str) -> dict:
    """:func:`result_state` as ``GET /scopes/{scope}/derived`` answers it. ``source_etag`` is the
    source version the caller hands back with its upload."""
    st = await result_state(storage, scope, source, derived_key)
    src, res = st.source_head or {}, st.result_head if st.source_head is not None else None
    return {
        "key": derived_key,
        "source": source,
        "source_exists": st.source_head is not None,
        "source_etag": src.get("e_tag"),
        "source_last_modified": src.get("last_modified"),
        "exists": res is not None,
        "valid": st.usable,
        "size": (res or {}).get("size"),
        "last_modified": (res or {}).get("last_modified"),
        "reason": st.reason,
        "warnings": st.warnings,
    }


async def ensure_current(storage: Storage, scope: Scope, source: str, made_from: MadeFrom | None) -> None:
    """Raise :class:`SourceReplaced` when what is stored is no longer what ``made_from`` names."""
    if made_from is None or made_from.source is None:
        return
    head, *heads = await _heads(storage, scope, [source, *made_from.beside])
    if _made_from(head, list(made_from.beside), heads) != made_from:
        raise SourceReplaced(f"{source} was replaced while it was converted")


async def write_record(
    storage: Storage,
    scope: Scope,
    result_key: str,
    made_from: MadeFrom,
    result: str | None,
    *,
    job_id: str | None = None,
    record_at: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Record what the result at ``result_key`` was made from. ``result`` None: it is still being
    made (by ``job_id``), and until the full record is there nothing at that key is used.
    ``extra``: what else the full record says of the result."""
    doc = dict(extra or {}) if result else {}
    doc |= {"schema": RECORD_SCHEMA, "source": made_from.source, "beside": made_from.beside, "result": result}
    if job_id:
        doc["job"] = job_id
    await storage.put_bytes(scope, record_at or record_key(result_key), json.dumps(doc).encode("utf-8"))


async def store_result(
    storage: Storage,
    scope: Scope,
    source: str,
    result_key: str,
    made_from: MadeFrom | None,
    put: Callable[[], Awaitable[dict | None]],
    *,
    job_id: str | None = None,
    extra: Mapping[str, Any] | None = None,
):
    """Store a result (``put``: writes it and returns what the storage answered) with its record.

    Raises :class:`SourceReplaced` when the source changed since ``made_from`` was read: before the
    write, so an old conversion does not land over a new one, and again after it, so the caller does
    not hand out what it just stored. ``made_from`` None: a result that has no record; just stored.
    ``extra``: see :func:`write_record`."""
    if made_from is None:
        return await put()
    await ensure_current(storage, scope, source, made_from)
    await write_record(storage, scope, result_key, made_from, None, job_id=job_id)
    stored = await put()
    version = version_of(stored) if isinstance(stored, dict) else None
    if version is None:
        version = version_of(await storage.head(scope, result_key))
    await write_record(storage, scope, result_key, made_from, version, job_id=job_id, extra=extra)
    await ensure_current(storage, scope, source, made_from)
    return stored


async def make_way(
    storage: Storage, scope: Scope, source: str, result_key: str, is_alive: Callable[[str], Awaitable[bool]]
) -> None:
    """Before a job is queued to make ``result_key``: remove a result that may not be used, and its record.

    A worker of an earlier version takes any stored result for made, and writes one without a
    record: the old result would be the answer, and beside the old record its own never be used.

    What a job that ``is_alive`` is making from the source as it is now stays: it is about to
    vouch for it, and the one who asked for it to read it."""
    if not is_recorded(source, result_key):
        return
    state = await result_state(storage, scope, source, result_key)
    maker = state.being_made_by()
    if maker is not None:
        if await is_alive(maker):
            return
        # It has ended, perhaps since the look at its record, and writes no more: look again.
        state = await result_state(storage, scope, source, result_key)
    if state.usable or state.source_head is None:
        return
    # The result first: without its record it could pass for one from before there were records.
    for key, there in ((result_key, state.result_head), (record_key(result_key), state.record)):
        if there is not None:
            try:
                await storage.delete(scope, key)
            except FileNotFoundError:
                pass  # another request's


async def drop_takeoff_sidecar(storage: Storage, scope: Scope, glb_key: str) -> None:
    """Remove the quantity take-off stored beside a GLB that is about to be replaced by one without."""
    key = stats_sidecar_key(glb_key)
    try:
        if key != glb_key and await storage.exists(scope, key):
            await storage.delete(scope, key)
    except Exception:  # noqa: BLE001 - statistics are an extra: never the conversion's failure
        logger.warning("take-off %s not removed", key, exc_info=True)


async def uploaded_from(
    storage: Storage, scope: Scope, source: str, result_key: str, etag: str | None
) -> MadeFrom | None:
    """What a client's upload was made from: the source version it names (``etag``). Raises
    :class:`SourceReplaced` when that is not the stored one. Without an ``etag`` the version is not
    known, and the record says so: the upload is kept, and not used. None: no source."""
    now = await read_versions(storage, scope, source, result_key)
    if now is None or not etag:
        return now and MadeFrom(None, now.beside)
    if version_of({"e_tag": etag}) != now.source:
        raise SourceReplaced(f"source changed since it was converted: {source}")
    return now


async def record_file_meta(storage: Storage, scope: Scope, key: str) -> None:
    """Record that the provenance sidecar beside ``key`` (and its thumbnail) describes ``key`` as it
    is stored now. Called by whoever wrote both."""
    meta = file_sidecar_keys(key)[0]
    file_head, meta_head = await _heads(storage, scope, [key, meta])
    if file_head is not None and meta_head is not None:
        made_from = MadeFrom(version_of(file_head))
        await write_record(storage, scope, meta, made_from, version_of(meta_head), record_at=file_meta_record_key(key))


async def file_meta_usable(storage: Storage, scope: Scope, key: str) -> bool:
    """Does the sidecar beside ``key`` describe the file that is there now? Nothing can make a sidecar
    again, so one from before there were records is refused only when it is older than the file."""
    meta = file_sidecar_keys(key)[0]
    state = await result_state(storage, scope, key, meta, record_at=file_meta_record_key(key), remakable=False)
    return state.usable or state.reason == NO_SOURCE  # no file there: nothing it could contradict


async def disown_leftovers(storage: Storage, scope: Scope, source: str, live_keys: Iterable[str]) -> None:
    """Before a file is moved or copied to ``source``: results still stored for an earlier file of
    that name are not its own. A move or copy can keep an old time, so theirs would not tell."""
    live = set(live_keys)
    for key in [k for k in live if is_recorded(source, k) and record_key(k) not in live]:
        await write_record(storage, scope, key, MadeFrom(None), None)
