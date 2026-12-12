"""Where a partition case's documents live: the :class:`FeedStore` protocol and the folder store.

A store holds one case: its finished runs (the contract files of
:mod:`ada.comms.rest.partition_feed`), the excludes list, the journal saves per run and the
geometry-op list. The pipeline core never touches a store; the command line and the worker load
the documents once and hand them over. :class:`DirFeedStore` is the feed folder layout::

    <root>/runs/<run_id>/{DONE, partition.json, ...}
    <root>/excludes.json
    <root>/journal/<run_id>/<seq>.json
    <root>/geom_ops.json
"""

from __future__ import annotations

import json
import os
import pathlib
from typing import Any, Mapping, Protocol, runtime_checkable

GEOM_OPS_FILE = "geom_ops.json"


def _pf():
    """The feed's file layout (:mod:`ada.comms.rest.partition_feed`), imported on use: model code does
    not import ada.comms at module level."""
    from ada.comms.rest import partition_feed

    return partition_feed


@runtime_checkable
class FeedStore(Protocol):
    """One case's documents, independent of where they are kept."""

    def list_runs(self) -> list[dict]:
        """Every finished run's listing row, newest first."""

    def read_run_file(self, run_id: str, name: str) -> bytes:
        """A finished run's contract file."""

    def put_run_file(self, run_id: str, name: str, data: bytes) -> None:
        """Write one contract file of a run (the run is listed once :meth:`finish_run` is called)."""

    def finish_run(self, run_id: str) -> None:
        """Mark a run finished."""

    def read_excludes(self) -> dict:
        """The excludes document (an empty one when there is none)."""

    def update_excludes(self, body: Mapping, user: str | None = None) -> dict:
        """Apply ``{upsert, remove}`` to the latest excludes document; returns the new document."""

    def journal_runs(self) -> list[str]:
        """The run ids that have journal documents, sorted."""

    def read_journal(self, run_id: str) -> list[tuple[str, dict]]:
        """One run's journal documents as ``(name, document)``, in save order."""

    def write_journal(self, run_id: str, body: Mapping, user: str | None = None) -> dict:
        """Save one journal document for a finished run; returns ``{seq, path}``."""

    def read_geom_ops(self) -> list[dict]:
        """The case's geometry-op list (empty when there is none)."""


def _check_run_id(run_id: str) -> None:
    if not _pf()._RUN_ID.match(run_id or ""):
        raise _pf().FeedError(f"not a run id: {run_id!r}")


def _atomic_write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class DirFeedStore:
    """The feed folder (the dev feed and tests): a thin layer over :mod:`ada.comms.rest.partition_feed`."""

    def __init__(self, root: str | os.PathLike):
        self.root = pathlib.Path(root)

    def __repr__(self) -> str:
        return f"DirFeedStore({str(self.root)!r})"

    def list_runs(self) -> list[dict]:
        return _pf().list_runs(self.root)

    def read_run_file(self, run_id: str, name: str) -> bytes:
        path, _ = _pf().run_file(self.root, run_id, name)
        return path.read_bytes()

    def put_run_file(self, run_id: str, name: str, data: bytes) -> None:
        _check_run_id(run_id)
        if name not in _pf().RUN_FILES:
            raise _pf().FeedError(f"not a run file: {name!r}")
        _atomic_write(self.root / "runs" / run_id / name, bytes(data))

    def finish_run(self, run_id: str) -> None:
        _check_run_id(run_id)
        _atomic_write(self.root / "runs" / run_id / _pf().DONE, b"")

    def read_excludes(self) -> dict:
        return _pf().read_excludes(self.root)

    def update_excludes(self, body: Mapping, user: str | None = None) -> dict:
        return _pf().update_excludes(self.root, body, user)

    def journal_runs(self) -> list[str]:
        jroot = self.root / "journal"
        if not jroot.is_dir():
            return []
        return sorted(
            p.name for p in jroot.iterdir() if p.is_dir() and _pf()._RUN_ID.match(p.name) and any(p.glob("*.json"))
        )

    def read_journal(self, run_id: str) -> list[tuple[str, dict]]:
        _check_run_id(run_id)
        d = self.root / "journal" / run_id
        if not d.is_dir():
            return []
        out = []
        for f in sorted(d.glob("*.json")):
            doc = _read(f)
            if doc is not None:
                out.append((f.name, doc))
        return out

    def write_journal(self, run_id: str, body: Mapping, user: str | None = None) -> dict:
        return _pf().write_feedback(self.root, run_id, body, user)

    def read_geom_ops(self) -> list[dict]:
        doc = _read(self.root / GEOM_OPS_FILE)
        if isinstance(doc, Mapping):
            doc = doc.get("journal")
        return [o for o in doc if isinstance(o, dict)] if isinstance(doc, list) else []


def _read(path: pathlib.Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


__all__ = ["FeedStore", "DirFeedStore", "GEOM_OPS_FILE"]
