"""Object-storage helpers around a job's source and derived blobs: waiting on an upstream blob,
the reduced-SIF / streamed-SIN source paths, sibling sidecars and the SIF index.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import time
from dataclasses import dataclass

from ada.config import logger

from .. import source_cache
from ..converters.keys import SIDECAR_SIBLINGS
from ..derived_cache import MadeFrom, is_usable, store_result
from ..queue import Job, JobQueue
from ..scope import Scope
from ..storage import SHARE_MARKER, ShareEnded, Storage
from . import state


async def _wait_for_blob(
    storage: "Storage",
    scope,
    key: str,
    *,
    queue: "JobQueue",
    job_id: str,
    budget_s: float,
    interval_s: float | None = None,
    waiting_stage: str | None = None,
) -> bool:
    """Poll object storage until ``key`` exists, up to ``budget_s`` (sleeping
    ``interval_s`` between checks — defaulting to the module poll interval, read at
    call time so it stays tunable). Returns ``True`` as soon as the blob is present,
    ``False`` on timeout or a graceful worker shutdown.

    Interruptible + non-busy-spinning: the between-checks wait blocks on the
    module-level shutdown event (``state._WORKER_STOP``) via ``asyncio.wait_for`` so a
    SIGTERM wakes it immediately, mirroring the keep-alive/heartbeat loops. When no
    stop event is wired (unit tests) it falls back to a plain ``asyncio.sleep``."""
    interval_s = state.STRUCTURAL_ARTIFACT_WAIT_INTERVAL_S if interval_s is None else interval_s
    deadline = time.monotonic() + budget_s
    stop = state._WORKER_STOP
    announced = False
    while True:
        try:
            if await storage.exists(scope, key):
                return True
        except Exception:
            # A transient storage error shouldn't abort the wait — retry next tick.
            logger.debug("worker: exists() check failed for %s (retrying)", key)
        if stop is not None and stop.is_set():
            return False
        if time.monotonic() >= deadline:
            return False
        if waiting_stage and not announced:
            try:
                await queue.update(job_id, stage=waiting_stage, progress=0.10)
            except Exception:
                logger.debug("worker: could not update stage while waiting for %s", key)
            announced = True
        if stop is not None:
            try:
                # Wake early when the worker is asked to shut down.
                await asyncio.wait_for(stop.wait(), timeout=interval_s)
                return False
            except asyncio.TimeoutError:
                pass
        else:
            await asyncio.sleep(interval_s)


async def _try_reduced_sif_source(
    storage: Storage,
    scope: Scope,
    source_key: str,
    step: int | None,
    src_path: pathlib.Path,
) -> bool:
    """Range-fetch just one result step of a SIF deck instead of the whole file.

    When a byte-offset index sidecar exists (built by a prior conversion), the
    bytes of every *other* step are skipped: only the target step's RV records
    plus the step-invariant mesh / RDPOINTS / control rows are fetched and
    concatenated into ``src_path`` — a smaller, still-valid SIF the normal
    reader parses. A 969 MB deck becomes a ~340 MB read, and re-picking a mode
    in the viewer stops re-downloading the whole file.

    Returns True on success; False (with ``src_path`` untouched) to fall back
    to the full streaming download. Skipped when the source is gzip-stored —
    range offsets address the *uncompressed* file.
    """
    from ada.fem.formats.sesam.results.sif_index import SifStepIndex

    from ..converter import sif_index_key_for

    index_key = sif_index_key_for(source_key)
    try:
        # The offsets of another version of the deck would cut this one anywhere.
        if not await is_usable(storage, scope, source_key, index_key):
            return False
        idx_bytes = await storage.get_bytes(scope, index_key)
    except FileNotFoundError:
        return False
    except Exception:
        logger.exception("worker: reading SIF index %s failed (non-fatal)", index_key)
        return False

    try:
        idx = SifStepIndex.from_json(idx_bytes)
    except Exception:
        logger.warning("worker: SIF index %s unreadable; full download", index_key)
        return False

    try:
        if await storage.is_gzip_stored(scope, source_key):
            return False
    except Exception:
        return False

    target = step if step is not None else idx.default_step()
    if target not in idx.steps:
        return False

    ranges = idx.include_ranges(target)
    try:
        with open(src_path, "wb") as fo:
            for s, e in ranges:
                fo.write(await storage.get_range(scope, source_key, s, e - s))
    except Exception:
        logger.exception("worker: SIF range-fetch for %s failed; full download", source_key)
        return False

    fetched = sum(e - s for s, e in ranges)
    logger.info(
        "worker: SIF reduced read %s step %s — %d/%d bytes (%.0f%%)",
        source_key,
        target,
        fetched,
        idx.size,
        100.0 * fetched / max(idx.size, 1),
    )
    return True


async def _try_sin_stream_uri(storage: Storage, scope: Scope, source_key: str) -> str | None:
    """Presigned GET URL for reading a ``.sin`` deck straight from object storage.

    The SIN reader (:func:`ada.fem.formats.sesam.results.sin_reader.open_sin`)
    range-fetches through a paged byte source, so a conversion touches only the
    pointer tables plus the target step's records — no multi-GB full download,
    and resident bytes stay capped by the reader's page cache. Returns None
    (caller falls back to the full streaming download) when the store can't
    presign (LocalStore), the blob is gzip-at-rest (range offsets address the
    uncompressed file), or the source is missing (so the download path raises
    the proper FileNotFoundError instead of the child 404ing mid-read).
    """
    try:
        if not storage.supports_presigned_uploads:
            return None
        if await storage.is_gzip_stored(scope, source_key):
            return None
        if not await storage.exists(scope, source_key):
            return None
        # TTL must outlive the conversion — the child fetches pages throughout
        # its run, not just at open. 4 h covers the longest bakes.
        return await storage.presigned_get_url(scope, source_key, expires_in_seconds=4 * 3600, internal=True)
    except Exception:
        logger.exception("worker: presigning SIN source %s failed (non-fatal); full download", source_key)
        return None


#: Local names, in the job's source directory, of a SIN's stored record index (read) and of one
#: the conversion writes after scanning the source (uploaded): see :func:`sin_index_files`.
_SIN_INDEX_IN = "source.sin_index.bin"
_SIN_INDEX_OUT = "scanned.sin_index.bin"


def _sin_index_key(source_key: str) -> str:
    from ada.fem.formats.sesam.results.sin_index import INDEX_NAME

    from ..converters.keys import fea_artefact_prefix_for

    return fea_artefact_prefix_for(source_key) + INDEX_NAME


async def sin_index_files(
    storage: Storage, scope: Scope, job: Job, src_path: pathlib.Path, sin_source_uri: str | None
) -> tuple[pathlib.Path | None, pathlib.Path | None]:
    """``(stored index, where to write one)`` for a ``.sin`` → glb conversion, as local paths
    beside ``src_path``; ``(None, None)`` for any other job.

    The record index (``_derived/<src>.fea/fea.sin_index.bin``, which a bake or the
    source-index job writes) lets the reader open the SIN without walking its pointer tables --
    over a range source, most of the file. The first is the stored index when there is one (the
    reader checks it is this source's, and scans when it is not). The second is set when the
    source is read remotely (``sin_source_uri``): a scan then writes the index there, and
    :func:`store_sin_index` puts it where the bake's goes, so the next read skips the scan.
    A failure to fetch the index is logged and the source is scanned."""
    if src_path.suffix.lower() != ".sin" or job.target_format != "glb":
        return None, None
    index_in: pathlib.Path | None = src_path.parent / _SIN_INDEX_IN
    index_key = _sin_index_key(job.source_key)
    try:
        if await is_usable(storage, scope, job.source_key, index_key):
            await storage.stream_to_path(scope, index_key, index_in)
        else:
            index_in = None
    except FileNotFoundError:
        index_in = None
    except Exception:  # noqa: BLE001 - an optimisation: the reader scans without it
        logger.warning("worker: SIN record index of %s not fetched; scanning the source", job.source_key, exc_info=True)
        index_in = None
    index_out = src_path.parent / _SIN_INDEX_OUT if sin_source_uri is not None else None
    if index_out is not None:
        index_out.unlink(missing_ok=True)
    return index_in, index_out


async def store_sin_index(
    storage: Storage, scope: Scope, job: Job, index_out: pathlib.Path | None, made_from: MadeFrom | None = None
) -> None:
    """Upload the record index the conversion wrote at ``index_out`` (it does when it scanned a
    remote SIN, see :func:`sin_index_files`). Never fails the job: a later read just scans again."""
    if index_out is None or not index_out.is_file():
        return
    key = _sin_index_key(job.source_key)
    try:
        await store_result(
            storage, scope, job.source_key, key, made_from, lambda: storage.put_path(scope, key, index_out)
        )
        logger.info("worker: stored the SIN record index of %s (%d bytes)", job.source_key, index_out.stat().st_size)
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("worker: SIN record index of %s not stored", job.source_key, exc_info=True)


async def _ensure_sif_index(
    storage: Storage, scope: Scope, source_key: str, src_path: pathlib.Path, made_from: MadeFrom | None = None
) -> None:
    """Build + upload the SIF byte-offset index sidecar if this version of the deck has none.

    One-time cheap byte scan (no float parsing) of the full local deck so later
    picks of other steps range-fetch a reduced file. Best-effort: a failure
    here never fails the job — it just means the next pick scans the whole file
    again."""
    from ada.fem.formats.sesam.results.sif_index import build_sif_index

    from ..converter import sif_index_key_for

    index_key = sif_index_key_for(source_key)
    try:
        if await is_usable(storage, scope, source_key, index_key):
            return
        idx = await asyncio.to_thread(build_sif_index, src_path)
        await store_result(
            storage, scope, source_key, index_key, made_from, lambda: storage.put_bytes(scope, index_key, idx.to_json())
        )
        logger.info("worker: built SIF index for %s (%d steps)", source_key, len(idx.steps))
    except Exception:
        logger.exception("worker: building SIF index for %s failed (non-fatal)", source_key)


@dataclass
class SourceFetch:
    """How a source-backed job's input landed on the worker's disk (audit provenance)."""

    src_suffix: str
    # A SIF deck with a cached byte-offset index range-fetches only the target step (reduced,
    # still-valid SIF) instead of the whole ~1 GB file; gates the post-convert index build.
    sif_reduced: bool = False
    # A ``.sin`` result deck is read straight from object storage via a presigned URL — the
    # reader's paged range-fetch touches only the pointer tables + one step's records.
    sin_source_uri: str | None = None
    # "cache-hit" / "cache-miss" / "direct" (None for the SIF-reduced / SIN-stream special paths).
    source_fetch_mode: str | None = None
    fetch_ms: int = 0
    fetch_bytes: int | None = None
    # A ``.sin`` FEA bake decodes while the source downloads: the download (a
    # byte_source.ProgressiveDownload, still running when fetch_source returns) fills
    # its file in the background and the reader fetches any chunk it needs first.
    # The handler reads ``progressive.path``; the job's teardown closes it (which
    # cancels it if it is still running). Its fetch mode is "progressive".
    progressive: object | None = None


#: ``fetch_source``'s mode when the source was linked where it lies in a filesystem store.
MODE_LOCAL_LINK = "local-link"


async def _link_local_source(storage: Storage, scope: Scope, key: str, dest: pathlib.Path) -> str | None:
    """Put a filesystem store's object at ``dest`` without copying it: a hard link, else a
    symlink. ``MODE_LOCAL_LINK``, or None when the store is not a filesystem, the object is not
    there or is gzip-at-rest (the reader needs the decoded bytes), or neither link can be made.

    Safe for the reason the source cache's hard links are: readers never write to their source.
    What a reader writes BESIDE it (an index, an export database) lands in the job's own temp dir,
    not in the store.
    """
    local_path = getattr(storage, "local_path", None)
    if local_path is None:
        return None
    try:
        path = local_path(scope, key)
        if path is None or not path.is_file() or await storage.is_gzip_stored(scope, key):
            return None
    except Exception:  # noqa: BLE001 -- a fast path: the plain fetch below gives the same bytes
        logger.debug("source %s: not linked from the filesystem store; fetching it", key, exc_info=True)
        return None
    for link in (os.link, os.symlink):
        try:
            dest.unlink(missing_ok=True)
            link(path, dest)
            return MODE_LOCAL_LINK
        except OSError:
            continue
    return None


async def _fetch_shared_copy(storage: Storage, scope: Scope, job: Job, src_path: pathlib.Path) -> SourceFetch:
    """The source of a job on a report's shared copy: only ever in this job's own folder, not in the cache
    that outlives it, not linked, and not through a URL that would go on working. Raises
    :class:`ShareEnded` when the sharing has ended before the download or during it."""
    t0 = time.monotonic()
    if not await storage.exists(scope, SHARE_MARKER):
        raise ShareEnded("the report's files are no longer shared")
    try:
        await storage.stream_to_path(scope, job.source_key, src_path)
    except FileNotFoundError:
        if await storage.exists(scope, SHARE_MARKER):
            raise
        raise ShareEnded("the report's files are no longer shared") from None
    if not await storage.exists(scope, SHARE_MARKER):
        raise ShareEnded("the report's files are no longer shared")
    return SourceFetch(
        progressive=None,
        src_suffix=src_path.suffix or "",
        sif_reduced=False,
        sin_source_uri=None,
        source_fetch_mode="direct",
        fetch_ms=round((time.monotonic() - t0) * 1000),
        fetch_bytes=src_path.stat().st_size,
    )


async def fetch_source(storage: Storage, scope: Scope, job: Job, src_path: pathlib.Path) -> SourceFetch:
    """Stream the job's source (+ known sibling sidecars) to ``src_path``.

    Raises ``FileNotFoundError`` when the source itself is missing; a missing sibling is silent.
    Returns the fetch provenance the audit row records.
    """
    src_suffix = src_path.suffix or ""
    job_id = job.job_id
    if scope.kind == "report":
        return await _fetch_shared_copy(storage, scope, job, src_path)
    # A SIF deck with a cached byte-offset index range-fetches only the target
    # step (reduced, still-valid SIF) instead of the whole ~1 GB file. Falls
    # back to the full stream when there's no index / it's gzip-stored / fetch
    # fails. ``sif_reduced`` gates the post-convert index build below.
    sif_reduced = False
    # A ``.sin`` result deck is read straight from object storage via a
    # presigned URL — the reader's paged range-fetch touches only the pointer
    # tables + one step's records, so the multi-GB download is skipped
    # entirely. glb is the only registry target for ``.sin`` (the FEA-result
    # route); None falls back to the full stream below.
    sin_source_uri: str | None = None
    # How the source landed on disk: "cache-hit" / "cache-miss" / "direct"
    # (None for the SIF-reduced / SIN-stream special paths). Recorded in
    # convert_meta so audit timing analysis can see the cache working —
    # fetch_ms drops to ~0 on hits.
    source_fetch_mode: str | None = None
    fetch_t0 = time.monotonic()
    if src_suffix.lower() == ".sif":
        sif_reduced = await _try_reduced_sif_source(storage, scope, job.source_key, job.step, src_path)
    elif src_suffix.lower() == ".sin" and job.target_format == "glb":
        sin_source_uri = await _try_sin_stream_uri(storage, scope, job.source_key)
    if not sif_reduced and sin_source_uri is None:
        # A filesystem store (a local viewer's): the object IS a file -- link it, never copy a
        # multi-GB deck into a temp dir and a cache. None on any other store.
        source_fetch_mode = await _link_local_source(storage, scope, job.source_key, src_path)
    progressive = None
    if source_fetch_mode is None and src_suffix.lower() == ".sin" and job.target_format == "fea_artefacts":
        # Decode while it downloads (see SourceFetch.progressive). None -- a cache
        # hit, a gzip-at-rest object -- falls through to the plain fetch below.
        try:
            from ada.fem.formats.sesam.results.byte_source import ProgressiveDownload

            progressive = await source_cache.default_cache().open_progressive(
                storage, scope, job.source_key, src_path, download_cls=ProgressiveDownload
            )
        except FileNotFoundError:
            raise
        except Exception:
            logger.exception("worker: progressive download of %s failed to start; plain download", job.source_key)
            progressive = None
        if progressive is not None:
            source_fetch_mode = "progressive"
    if not sif_reduced and sin_source_uri is None and progressive is None and source_fetch_mode is None:
        # Cross-job source cache: an audit sweep converts the same
        # source to many targets, and re-downloading a multi-hundred-
        # MB source per target costs 30-60 s each time. Falls back to
        # a plain stream on any cache error (never fails the job) and
        # still raises FileNotFoundError for a missing source.
        source_fetch_mode = await source_cache.default_cache().fetch(storage, scope, job.source_key, src_path)

    # Co-download known sibling sidecars so format-specific
    # readers find them next to the source in the worker's
    # tempdir. The code_aster ``.rmed`` reader, for instance,
    # looks for ``<basename>.adapy_fem.json`` (lineage + per-
    # line-element section / orientation) by basename via
    # ``rmed_path.with_suffix(...)``. Sidecars are optional —
    # a 404 just means a third-party source without one, in
    # which case the reader falls back to its no-sidecar path.
    sibling_suffixes = SIDECAR_SIBLINGS.get(src_suffix.lower(), ())
    for sib_suffix in sibling_suffixes:
        sib_key = job.source_key[: -len(src_suffix)] + sib_suffix
        sib_path = src_path.with_suffix(sib_suffix)
        try:
            await storage.stream_to_path(scope, sib_key, sib_path)
        except FileNotFoundError:
            pass  # optional sibling, OK to be missing
        except Exception:
            logger.exception(
                "worker: failed fetching sibling %s for job %s (non-fatal)",
                sib_key,
                job_id,
            )

    # Source (+ sidecar) download is done — snapshot the slice so the audit
    # can attribute it. ``convert_ms`` spans started_at → post-convert, so a
    # slow object-storage stream (a multi-GB SIN deck takes 50–100 s) would
    # otherwise read as a slow conversion.
    fetch_ms = round((time.monotonic() - fetch_t0) * 1000)
    try:
        fetch_bytes = progressive.size() if progressive is not None else src_path.stat().st_size
    except OSError:
        fetch_bytes = None
    return SourceFetch(
        progressive=progressive,
        src_suffix=src_suffix,
        sif_reduced=sif_reduced,
        sin_source_uri=sin_source_uri,
        source_fetch_mode=source_fetch_mode,
        fetch_ms=fetch_ms,
        fetch_bytes=fetch_bytes,
    )
