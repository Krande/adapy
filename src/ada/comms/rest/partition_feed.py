"""The partition run feed: runs of a partition algorithm, watched in ADA Studio's FEM > Partition
mode while the algorithm is developed outside adapy, and the user's feedback written back.

DEV ONLY. Active only when ``ADA_PARTITION_FEED_DIR`` names a folder (there is no default); the
viewer then mounts ``/api/dev/partition-feed`` (:mod:`.routes.partition_feed`). The folder is the
whole contract, so the algorithm never touches the viewer:

``<root>/runs/<run_id>/``
    ``partition.json``  ``ada.hexpipe/partition@1``
    ``topo.glb``        the ``ada.topo@1`` topology GLB (:mod:`ada.cadit.topo_glb`)
    ``report.json``     stage reports, per-cell status / reason, coverage, quality (see below)
    ``mesh.npz``        optional
    ``mesh.glb``        optional: the hex mesh for the third pane (Studio layout, ``mesh:<cell id>``)
    ``input.glb``       optional: the input solids, for the first pane
    ``DONE``            written LAST: a run without it is still being written and is ignored

``report.json`` (every field optional)::

    {"coverage": 0.93,                      # swept volume fraction, 0..1
     "stages": [{"stage", "ok", "message", "stats"}],
     "cells": [{"id", "status", "reason"}],  # per partition@1 cell id
     "quality": {...}}

``<root>/journal/<run_id>/<seq>.json``
    One file per save in the UI, ``seq`` = ``0001``, ``0002``...: schema
    ``ada.hexpipe/partition-feedback@1`` with the journal operations, notes on entities (id +
    locator + text) and the copy-reference text. Written atomically (temp file, then rename).
"""

from __future__ import annotations

import json
import os
import pathlib
import re
from datetime import datetime, timezone
from typing import Any, Mapping

#: The environment variable naming the feed folder. Unset: no feed, no routes.
FEED_ENV = "ADA_PARTITION_FEED_DIR"
DONE = "DONE"
#: The files a run may serve, and their media types.
RUN_FILES: dict[str, str] = {
    "partition.json": "application/json",
    "topo.glb": "model/gltf-binary",
    "report.json": "application/json",
    "mesh.npz": "application/octet-stream",
    "mesh.glb": "model/gltf-binary",
    "input.glb": "model/gltf-binary",
}
FEEDBACK_SCHEMA = "ada.hexpipe/partition-feedback@1"
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
#: The largest feedback body accepted (bytes of JSON).
MAX_FEEDBACK_BYTES = 2_000_000


class FeedError(ValueError):
    """A request the feed refuses; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def feed_root(env: Mapping[str, str] | None = None) -> pathlib.Path | None:
    """The feed folder, or None when ``ADA_PARTITION_FEED_DIR`` is unset or empty."""
    value = (env if env is not None else os.environ).get(FEED_ENV, "").strip()
    return pathlib.Path(value) if value else None


def _run_dir(root: pathlib.Path, run_id: str) -> pathlib.Path:
    if not _RUN_ID.match(run_id or ""):
        raise FeedError(f"not a run id: {run_id!r}")
    d = root / "runs" / run_id
    if not (d / DONE).is_file():
        raise FeedError(f"no finished run {run_id!r}", status=404)
    return d


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _read_json(path: pathlib.Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def summarise_run(run_dir: pathlib.Path) -> dict:
    """One run's listing row: id, when it finished, which files it has, coverage and counts."""
    done = run_dir / DONE
    row: dict[str, Any] = {
        "run_id": run_dir.name,
        "finished_at": _iso(done.stat().st_mtime),
        "files": sorted(n for n in RUN_FILES if (run_dir / n).is_file()),
    }
    report = _read_json(run_dir / "report.json") if (run_dir / "report.json").is_file() else None
    partition = _read_json(run_dir / "partition.json") if (run_dir / "partition.json").is_file() else None
    cells = partition.get("cells", []) if isinstance(partition, dict) else []
    if cells:
        row["cells"] = len(cells)
        row["unmeshed"] = sum(1 for c in cells if isinstance(c, dict) and c.get("technique") != "sweep")
    coverage = report.get("coverage") if isinstance(report, dict) else None
    if not isinstance(coverage, (int, float)) and cells:
        # Swept volume fraction from the partition itself.
        vol = [float(c.get("volume") or 0.0) for c in cells if isinstance(c, dict)]
        swept = [float(c.get("volume") or 0.0) for c in cells if isinstance(c, dict) and c.get("technique") == "sweep"]
        coverage = sum(swept) / sum(vol) if sum(vol) > 0 else None
    if isinstance(coverage, (int, float)):
        row["coverage"] = float(coverage)
    if isinstance(report, dict) and isinstance(report.get("stages"), list):
        row["failed_stages"] = sum(1 for s in report["stages"] if isinstance(s, dict) and s.get("ok") is False)
    return row


def list_runs(root: pathlib.Path) -> list[dict]:
    """Every finished run (with ``DONE``), newest first."""
    runs_dir = root / "runs"
    if not runs_dir.is_dir():
        return []
    found = []
    for d in runs_dir.iterdir():
        if d.is_dir() and _RUN_ID.match(d.name) and (d / DONE).is_file():
            found.append(((d / DONE).stat().st_mtime_ns, d.name, summarise_run(d)))
    found.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [row for _, _, row in found]


def run_file(root: pathlib.Path, run_id: str, name: str) -> tuple[pathlib.Path, str]:
    """A finished run's file and its media type; only the contract's file names are served."""
    if name not in RUN_FILES:
        raise FeedError(f"not a run file: {name!r}", status=404)
    path = _run_dir(root, run_id) / name
    if not path.is_file():
        raise FeedError(f"run {run_id!r} has no {name}", status=404)
    return path, RUN_FILES[name]


def write_feedback(root: pathlib.Path, run_id: str, body: Mapping, user: str | None = None) -> dict:
    """Write one save's feedback as ``journal/<run_id>/<seq>.json``; returns ``{seq, path}``
    (the path relative to the feed root)."""
    _run_dir(root, run_id)
    if not isinstance(body, Mapping):
        raise FeedError("feedback must be a JSON object")
    doc = {
        "schema": FEEDBACK_SCHEMA,
        "run_id": run_id,
        "saved_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        **({"saved_by": user} if user else {}),
        "build": body.get("build"),
        "journal": body.get("journal") if isinstance(body.get("journal"), list) else [],
        "notes": body.get("notes") if isinstance(body.get("notes"), list) else [],
        "reference": body.get("reference") if isinstance(body.get("reference"), str) else "",
    }
    text = json.dumps(doc, indent=2)
    if len(text.encode()) > MAX_FEEDBACK_BYTES:
        raise FeedError("feedback too large", status=413)
    out_dir = root / "journal" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    taken = [int(p.stem) for p in out_dir.glob("*.json") if p.stem.isdigit()]
    seq = max(taken, default=0) + 1
    path = out_dir / f"{seq:04d}.json"
    tmp = out_dir / f".{seq:04d}.json.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return {"seq": seq, "path": path.relative_to(root).as_posix()}
