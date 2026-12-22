"""Run the heavy half of a clash job in a killable forked child -- the clash twin of ``convert.py``.

WHY. The clash handlers used to run their computation through ``loop.run_in_executor``, and a
thread cannot be killed: a user who cancelled a long contributed-checker run saw the job flip to
``cancelled`` while the worker kept computing (and then uploaded the orphaned result). The
conversion path solved exactly this with a forked child the parent can SIGTERM/SIGKILL
(``subprocess_convert.run_isolated``), polled against ``audit_log`` for cancellation, with the same
timeout and RSS watchdogs. This module puts the clash jobs on that same machinery rather than a
second copy of it. The partition runs (``fem_partition.py``) use it too.

WHERE THE I/O HAPPENS. The child inherits the parent's asyncio loop, NATS and asyncpg handles and
the obstore client, none of which survive a fork as working clients -- so the child never touches
them. Everything a handler can fetch up front (the source file, the cached result) is fetched in
the parent before forking. What it cannot -- a provider reading its own published blobs, a group
reading each member's source -- goes through :class:`ChildStorage`, a synchronous facade with the
``_SyncStorageFacade`` surface whose every call is a request the PARENT serves with its real
storage and answers through a file in the child's work dir. That beats prefetching (which blobs a
provider reads is the provider's business; core cannot list them) and beats building a fresh
storage client in the child (obstore's runtime is not fork-safe, and it would duplicate the
deployment's storage configuration). The child writes its outputs into the work dir; the parent
uploads them only after a clean exit, so a cancelled or killed job never publishes a result.

WHERE THERE IS NO FORK (Windows, a dev box, the test suite there) the same ``work`` function runs in
a thread with the parent's ``_SyncStorageFacade``. It cannot be killed mid-run, but a cancellation
that lands while it runs still stops the upload. A queue-less server runs the same handlers in a
child process of its own (``local_jobs.start_worker_job``), so they come through here as well.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import pathlib
import shutil
import tempfile
import traceback as tb_module
from typing import Any, Callable

from ada.config import logger

from .. import subprocess_convert
from ..queue import JOB_STATUS_ERROR, Job
from ..worker.audit import _audit_done
from ..worker.cancel import is_cancelled

__all__ = ["ChildAttributes", "ChildStorage", "run_clash_work", "storage_serve"]

#: ``work(out_dir, storage, progress)`` -- the heavy half of a clash job. Writes its outputs into
#: ``out_dir``; ``storage`` is a synchronous facade (or None when the job asked for none);
#: ``progress(stage, frac)`` reports a stage, and the last one reported is the stage a failure is
#: recorded against.
ClashWork = Callable[[pathlib.Path, Any, Callable[[str, float], None]], None]

#: Exceptions whose message is the whole story -- no traceback on the audit row, same as the
#: in-thread handlers recorded them.
_QUIET_ERRORS = frozenset({"SelectionExportError", "UnsupportedFormat"})


class ChildStorage:
    """``_SyncStorageFacade``'s surface, served by the parent (see the module docstring).

    Bytes cross through files in the child's work dir rather than the pipe: a manifest is small,
    but a member's source can be hundreds of MB and the pipe carries one JSON line per request.
    """

    def __init__(self, child: "subprocess_convert.IsolatedChild") -> None:
        self._child = child
        self._n = 0
        self.attributes = None  # a :class:`ChildAttributes`, when the job has a lookup

    def _scratch(self) -> pathlib.Path:
        self._n += 1
        return self._child.work_dir / f".rpc-{self._n}"

    def list_keys(self, prefix: str = "") -> list[str]:
        return list(self._child.call("list_keys", prefix=prefix) or [])

    def fetch_to_path(self, key: str, dest):
        self._child.call("fetch_to_path", key=key, dest=os.fspath(dest))
        return dest

    def get_bytes(self, key: str) -> bytes:
        tmp = self._scratch()
        try:
            self._child.call("get_bytes", key=key, dest=str(tmp))
            return tmp.read_bytes()
        finally:
            tmp.unlink(missing_ok=True)

    def provider_denial(self, key: str) -> "str | None":
        return self._child.call("provider_denial", key=key)

    def put_bytes(
        self, key: str, data: bytes, content_encoding: "str | None" = None, pre_compressed: bool = False
    ) -> None:
        tmp = self._scratch()
        try:
            tmp.write_bytes(data)
            self._child.call(
                "put_bytes", key=key, src=str(tmp), content_encoding=content_encoding, pre_compressed=pre_compressed
            )
        finally:
            tmp.unlink(missing_ok=True)


class ChildAttributes:
    """A ``NodeAttributeLookup`` served by the parent, whose lookup holds the database pool (or the
    API client) and the event loop. The answer crosses through a file, like a blob."""

    def __init__(self, child: "subprocess_convert.IsolatedChild") -> None:
        self._child = child
        self._n = 0

    def lookup(self, collection, *, node_ids=(), full_names=(), keys=None, ancestors=0):
        from ada.assets.attribute_lookup import NodeAttributes

        self._n += 1
        ask = self._child.work_dir / f".attr-{self._n}.ask"
        dest = self._child.work_dir / f".attr-{self._n}"
        try:
            ask.write_text(
                json.dumps(
                    {
                        "node_ids": list(node_ids),
                        "full_names": list(full_names),
                        "keys": None if keys is None else list(keys),
                        "ancestors": ancestors,
                    }
                ),
                encoding="utf-8",
            )
            self._child.call("attributes", collection=collection, ask=str(ask), dest=str(dest))
            return NodeAttributes.from_dict(json.loads(dest.read_text(encoding="utf-8")))
        finally:
            ask.unlink(missing_ok=True)
            dest.unlink(missing_ok=True)


def storage_serve(storage, scope, db_pool=None, attributes=None) -> "subprocess_convert.ServeFn":
    """The parent half of :class:`ChildStorage`: each op runs against the real async storage.
    ``attributes``: the lookup :class:`ChildAttributes` asks.

    Reads resolve as the API routes resolve them (``provider_reads.py``): with ``db_pool``, a
    key of a provider dataset the scope is granted, and the provider store holds, is read from the
    store. Writes land in ``scope``."""
    from ..provider_reads import ProviderReads

    reads = ProviderReads(storage, scope, db_pool)

    async def _serve(op: str, args: dict) -> Any:
        if op == "list_keys":
            return await reads.list_keys(str(args.get("prefix") or ""))
        if op == "fetch_to_path":
            await reads.stream_to_path(args["key"], args["dest"])
            return args["dest"]
        if op == "get_bytes":
            pathlib.Path(args["dest"]).write_bytes(await reads.get_bytes(args["key"]))
            return args["dest"]
        if op == "provider_denial":
            return await reads.denial(str(args["key"]))
        if op == "attributes" and attributes is not None:
            ask = json.loads(pathlib.Path(args["ask"]).read_text(encoding="utf-8"))
            # In a thread: the lookup blocks on this loop for its queries.
            answer = await asyncio.to_thread(attributes.lookup, args["collection"], **ask)
            doc = {
                "indexed": answer.indexed,
                "nodes": [dataclasses.asdict(n) for n in answer.nodes.values()],
                "ancestors": [dataclasses.asdict(n) for n in answer.ancestors.values()],
            }
            pathlib.Path(args["dest"]).write_text(json.dumps(doc, default=str), encoding="utf-8")
            return args["dest"]
        if op == "put_bytes":
            data = pathlib.Path(args["src"]).read_bytes()
            extra = {"pre_compressed": True} if args.get("pre_compressed") else {}
            await storage.put_bytes(scope, args["key"], data, content_encoding=args.get("content_encoding"), **extra)
            return None
        raise ValueError(f"unknown storage op {op!r}")

    return _serve


def _fork_available() -> bool:
    # A function (not the constant) so a test can choose the path without touching the platform.
    return subprocess_convert.HAVE_POSIX_FORK


async def _report_cancelled(queue, job_id: str, label: str) -> None:
    # The audit row is already 'cancelled' (the cancel endpoint set it, and it is what the
    # watchdog polled) -- mirror convert.py and leave it alone rather than flip it to error/done.
    logger.info("worker: %s %s cancelled by user; no result uploaded", label, job_id)
    try:
        await queue.update(job_id, status="cancelled", stage="cancelled", progress=1.0, error="cancelled by user")
    except Exception:
        logger.debug("worker: cancelled-status update failed for %s", job_id, exc_info=True)


async def run_clash_work(
    work: ClashWork,
    *,
    job: Job,
    queue,
    db_pool,
    started_at: float,
    stage: str,
    storage=None,
    scope=None,
    timeout_s: float | None = None,
    label: str = "clash check",
    attributes=None,
) -> pathlib.Path | None:
    """Run ``work`` killably and return its output dir, or None once the job's fate is reported.

    On success the caller reads/uploads what ``work`` wrote and then removes the dir
    (``shutil.rmtree``). On None, the queue entry and audit row already say what happened:
    ``cancelled`` (no upload, audit untouched), or ``error`` naming the timeout, the
    out-of-memory kill, the crash signal, or the exception ``work`` raised -- recorded against the
    last stage ``work`` reported, ``stage`` until it reports one.

    ``storage`` + ``scope`` give ``work`` a synchronous storage facade (served by the parent when
    forked); leave them None for work that needs nothing beyond what the caller fetched. Its reads
    of provider data follow the scope's grants through ``db_pool`` (``provider_reads.py``),
    so a member published to the provider store is read there when the scope may read it.

    ``attributes``: a ``NodeAttributeLookup`` of the parent's; ``work`` then finds the one it may use
    as ``storage.attributes`` (a :class:`ChildAttributes` in the child). Needs ``storage``.
    """
    job_id = job.job_id
    last_stage = stage

    async def _cancel_check() -> bool:
        return await is_cancelled(queue, db_pool, job_id)

    async def _fail(msg: str, trace: str | None, metrics: dict | None = None) -> None:
        await queue.update(job_id, status=JOB_STATUS_ERROR, stage=last_stage, error=msg)
        await _audit_done(db_pool, job_id, "error", msg, started_at, traceback=trace, metrics=metrics or None)

    if _fork_available():
        from ..worker.state import _touch_liveness

        async def _on_progress(st: str, frac: float) -> None:
            nonlocal last_stage
            last_stage = st or last_stage
            _touch_liveness()
            try:
                await queue.update(job_id, stage=last_stage, progress=frac)
            except Exception:
                logger.debug("queue.update from clash progress failed", exc_info=True)

        async def _on_sample(_sample) -> None:
            # A long check blocks this job's slot in the pull loop exactly like a conversion does.
            _touch_liveness()

        def _in_child(child) -> None:
            child_storage = ChildStorage(child) if storage is not None else None
            if attributes is not None and child_storage is not None:
                child_storage.attributes = ChildAttributes(child)
            work(child.work_dir, child_storage, child.progress)

        try:
            res = await subprocess_convert.run_isolated(
                _in_child,
                label=label,
                child_name=label,
                crash_hint="(SIGSEGV/SIGABRT typically means a native fault inside the geometry stack).",
                work_prefix="adapy-clash-",
                on_progress=_on_progress,
                on_sample=_on_sample,
                timeout_s=timeout_s,
                cancel_check=_cancel_check,
                serve=storage_serve(storage, scope, db_pool, attributes) if storage is not None else None,
            )
        except Exception as exc:
            # The parent-side machinery failed (fork, pipes): the child never ran or we lost it.
            logger.exception("worker: %s subprocess wrapper failed for job %s", label, job_id)
            await _fail(str(exc), tb_module.format_exc())
            return None

        if res.cancelled:
            res.cleanup()
            await _report_cancelled(queue, job_id, label)
            return None
        if not res.ok:
            metrics = dict(res.final_metrics)
            if res.signal_name == "TIMEOUT" and timeout_s:
                msg = f"{label} timed out after {timeout_s / 60.0:g} min (the configured timeout) and was terminated."
            elif res.error_type is not None:
                # The exception ``work`` raised, worded as the in-thread handlers always recorded it.
                msg = res.error_message or res.error or res.error_type
            else:
                msg = res.error or f"{label} subprocess produced no output"
            if res.signal_name:
                logger.warning("worker: %s child for job %s ended via %s", label, job_id, res.signal_name)
            trace = None if res.error_type in _QUIET_ERRORS else res.traceback
            await _fail(msg, trace, metrics)
            return None
        out_dir = res.work_dir
    else:
        # No fork on this platform: the same work in a thread (see the module docstring).
        from ..worker.source_nodes import _SyncStorageFacade

        loop = asyncio.get_running_loop()
        out_dir = pathlib.Path(tempfile.mkdtemp(prefix="adapy-clash-"))
        sync_storage = _SyncStorageFacade(storage, scope, loop, db_pool) if storage is not None else None
        if attributes is not None and sync_storage is not None:
            sync_storage.attributes = attributes

        def _progress(st: str, frac: float) -> None:
            nonlocal last_stage
            last_stage = st or last_stage
            asyncio.run_coroutine_threadsafe(queue.update(job_id, stage=last_stage, progress=frac), loop)

        try:
            await loop.run_in_executor(None, work, out_dir, sync_storage, _progress)
        except Exception as exc:
            shutil.rmtree(out_dir, ignore_errors=True)
            if type(exc).__name__ not in _QUIET_ERRORS:
                logger.exception("worker: %s failed for job %s", label, job_id)
            trace = None if type(exc).__name__ in _QUIET_ERRORS else tb_module.format_exc()
            await _fail(str(exc), trace)
            return None

    # A cancellation that landed after the last watchdog poll (or at any point, on the thread
    # path, which cannot be interrupted) must still keep the result from being published.
    if await _cancel_check():
        shutil.rmtree(out_dir, ignore_errors=True)
        await _report_cancelled(queue, job_id, label)
        return None
    return out_dir
