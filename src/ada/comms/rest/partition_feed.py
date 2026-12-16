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
    ``input.step``      optional: the partitioned input bodies as STEP (``input_regularised.step``
                        + ``.json`` with their names, for a reconstructed run)
    ``input_all.step``  optional: every input body, the ignored ones too, + ``input_all.json``
                        (``{"bodies": [{"index", "name"}]}``): the "with ignored" export
    ``DONE``            written LAST: a run without it is still being written and is ignored

``report.json`` (every field optional)::

    {"coverage": 0.93,                      # swept volume fraction, 0..1
     "stages": [{"stage", "ok", "message", "stats"}],
     "cells": [{"id", "status", "reason"}],  # per partition@1 cell id
     "bodies": [{"name", "status", "reason"}],  # per input body: e.g. "excluded" / "dropped"
     "quality": {...}}

``<root>/excludes.json``
    The bodies the algorithm leaves out, read at the start of every run; schema
    ``ada.hexpipe/excludes@1``: ``{schema, entries: [{match: "name" | "prefix" | "cell_locator",
    value, reason, added_by, added_at}]}``. The UI changes it by entry (keyed by ``match`` +
    ``value``): it adds or updates its own and removes only what it was told to, so entries others
    added in between are kept.

``<root>/journal/<run_id>/<seq>.json``
    One file per save in the UI, ``seq`` = ``0001``, ``0002``...: schema
    ``ada.hexpipe/partition-feedback@1`` with the journal operations, notes on entities (id +
    locator + text) and the copy-reference text. Written atomically (temp file, then rename).

    A journal op may name input geometry in ``params.input_refs``: a list of stable input ids
    ``<body>:F<k>`` / ``<body>:E<k>`` / ``<body>:V<k>`` from the run's ``input_topo.glb`` (k is the
    entity's index after sorting that body's faces / edges / vertices by a rounded geometric key,
    so the id stays the same in every run while the body is unchanged). ``make_coplanar`` carries
    ``params = {control: {run, face, locator, normal}, targets: [{run, face, locator}],
    mode: "fill_and_cut", input_refs?}``: ``face`` is a partition face id (``F<n>``, valid in that
    run's build) or an input id, ``locator`` a point on the face. ``remove_partition_face`` carries
    ``params = {run, face, locator, normal, cells: ["C<a>", "C<b>"]}``: the internal face between two
    cells is dropped and the cells merge into one (the UI shows the result as a draft over the run).
    ``partition_cells_by_plane`` (Abaqus "Partition Cell: Define Cutting Plane") carries
    ``params = {run, method: "point_normal" | "three_points" | "normal_to_edge", point: [x, y, z],
    normal: [x, y, z], points?: [[x, y, z] * 3], edge?: {run, edge, locator, param},
    cells: [{run, cell, locator}]}``: each cell (found again by its locator, a point inside it) is cut
    by the plane through ``point`` with ``normal`` -- always the resolved plane, whatever the method;
    ``points`` / ``edge`` (``param`` = 0..1 by arc length) only record how it was picked. The UI
    splits the cells as a draft (curved faces by their tessellation); the engine splits every listed
    cell exactly on its next run.
    ``trim_by_plane`` carries ``params = {control: {run, face, locator, normal}, bodies: [...],
    remove_side: {cells: [{run, cell, locator}]}, input_refs?}``: the listed bodies are cut at the
    control face's plane and the cells on the remove side are dropped (the UI drops them as a
    draft). ``merge_cells`` carries ``params = {run, cells: [{cell, locator}], faces: [{face,
    locator, normal}]}``: every face between the cells is removed and they become one cell (one
    journal entry); a face that no longer resolves is skipped.
    Ops are stored as sent.

``input_topo.glb`` (optional)
    The input bodies' topology, ``ada.topo@1`` with one cell per body (``sources: [body]``) and each
    face / edge / vertex's stable id in ``attrs.sid`` (see :func:`ada.cadit.topo_glb.assign_input_ids`).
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
    # The volume mesh the quality inspector measures (ada.hexpipe/mesh-vol@1, see the frontend's
    # utils/partition/meshVol.ts): nodes and per-cell element blocks.
    "mesh.vol.bin": "application/octet-stream",
    "input.glb": "model/gltf-binary",
    # The adjusted/healed input solids before partitioning, for the Adjusted solids pane.
    "input_adjusted.glb": "model/gltf-binary",
    # The input bodies' topology with stable face / edge / vertex ids (``attrs.sid``).
    "input_topo.glb": "model/gltf-binary",
    # The adjusted input bodies' topology with stable face / edge / vertex ids (``attrs.sid``).
    "input_adjusted_topo.glb": "model/gltf-binary",
    # The input as STEP, the regularised input (what the engine partitioned), and the finished
    # non-manifold partitioned cells compound as STEP: read by the CAE bridge.
    "input.step": "model/step",
    "input_regularised.step": "model/step",
    "input_regularised.json": "application/json",
    "partition.step": "model/step",
    "partition.sat": "text/plain",
    # Every input body, the ignored ones too (exact B-reps, one solid per body) and their names
    # (``{"bodies": [{"index", "name"}]}``): what "Download input as STEP / IFC" exports when the
    # ignored bodies are included (:mod:`.partition_export`).
    "input_all.step": "model/step",
    "input_all.json": "application/json",
    # Saved FEA setup (loads, boundary conditions, couplings, material) for this run.
    "fea_setup.json": "application/json",
    # Latest FEA solve summary (with uploaded .odb/.rmed storage keys and solver metrics).
    "fea_solve_summary.json": "application/json",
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


def _contained(root: pathlib.Path, *parts: str) -> pathlib.Path:
    """``root`` joined with ``parts``, refused unless the result stays inside ``root``.

    Both sides are resolved (``os.path.realpath``: ``..`` collapsed, symlinks followed) before the
    prefix check, so neither ``..``, an absolute part nor a symlink pointing out of the feed folder
    can reach a file outside it. Every path built from a request value goes through here."""
    base = os.path.realpath(root)
    for part in parts:
        if not part or "\x00" in part or os.path.isabs(part):
            raise FeedError(f"not a feed path: {part!r}")
    full = os.path.realpath(os.path.join(base, *parts))
    if not full.startswith(base + os.sep):
        raise FeedError(f"not a feed path: {'/'.join(parts)!r}")
    return pathlib.Path(full)


def _run_dir(root: pathlib.Path, run_id: str) -> pathlib.Path:
    if not _RUN_ID.match(run_id or ""):
        raise FeedError(f"not a run id: {run_id!r}")
    d = _contained(root, "runs", run_id)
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
    scope = report.get("scope") if isinstance(report, dict) else None
    if isinstance(scope, dict):
        # A run over a subset of the input bodies (the picker's "Subset: 8 of 294 plates").
        # The denominator is the bodies the full node partitions: the algorithm's count with the
        # excludes applied when it gives one, else the frontend takes the run's excluded bodies off.
        keys = ("kind", "n_bodies", "n_input_bodies", "n_eligible_bodies", "excludes_applied")
        row["scope"] = {k: scope[k] for k in keys if k in scope}
        excludes = report.get("excludes")
        if isinstance(excludes, list):
            resolved = {str(b) for e in excludes if isinstance(e, dict) for b in (e.get("resolved") or [])}
            row["scope"]["n_excluded"] = len(resolved)
    bodies = report.get("bodies") if isinstance(report, dict) else None
    if isinstance(bodies, list):
        row["bodies"] = {
            "total": len(bodies),
            "excluded": sum(1 for b in bodies if isinstance(b, dict) and b.get("status") == "excluded"),
        }
    return row


def _subset_denominators(rows: list[dict]) -> None:
    """A subset run without the algorithm's count of eligible bodies takes its ignored bodies from
    the newest whole run over the same input (its report lists every body, excluded ones marked):
    the excludes rules alone resolve only part of what a whole run leaves out."""
    for row in rows:
        scope = row.get("scope")
        if not isinstance(scope, dict) or scope.get("kind") != "subset" or "n_eligible_bodies" in scope:
            continue
        n_input = scope.get("n_input_bodies")
        for other in rows:
            sc = other.get("scope")
            if isinstance(sc, dict) and sc.get("kind") == "subset":
                continue
            if other.get("bodies", {}).get("total") == n_input:
                scope["n_excluded"] = other["bodies"]["excluded"]
                scope["excluded_from"] = other["run_id"]
                break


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
    rows = [row for _, _, row in found]
    _subset_denominators(rows)
    return rows


def run_file(root: pathlib.Path, run_id: str, name: str) -> tuple[pathlib.Path, str]:
    """A finished run's file and its media type; only the contract's file names are served."""
    if name not in RUN_FILES:
        raise FeedError(f"not a run file: {name!r}", status=404)
    path = _contained(_run_dir(root, run_id), name)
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
    out_dir = _contained(root, "journal", run_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    taken = [int(p.stem) for p in out_dir.glob("*.json") if p.stem.isdigit()]
    seq = max(taken, default=0) + 1
    path = out_dir / f"{seq:04d}.json"
    tmp = out_dir / f".{seq:04d}.json.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return {"seq": seq, "path": f"journal/{run_id}/{path.name}"}


EXCLUDES_FILE = "excludes.json"
EXCLUDES_SCHEMA = "ada.hexpipe/excludes@1"
EXCLUDE_MATCHES = ("name", "prefix", "cell_locator")


def _entry_key(e: Mapping) -> tuple[str, str]:
    return (str(e.get("match")), json.dumps(e.get("value"), sort_keys=True))


def read_excludes(root: pathlib.Path) -> dict:
    """The excludes document; an empty one when there is none (or it cannot be read)."""
    doc = _read_json(root / EXCLUDES_FILE) if (root / EXCLUDES_FILE).is_file() else None
    entries = doc.get("entries") if isinstance(doc, dict) and isinstance(doc.get("entries"), list) else []
    return {"schema": EXCLUDES_SCHEMA, "entries": [e for e in entries if isinstance(e, dict)]}


def update_excludes(root: pathlib.Path, body: Mapping, user: str | None = None) -> dict:
    """Apply ``{upsert: [entries], remove: [{match, value}]}`` to the LATEST document on disk and
    write it atomically; returns it. An upserted entry keeps its ``added_by`` / ``added_at`` when it
    exists (only its reason changes); a new one gets the caller and now."""
    if not isinstance(body, Mapping):
        raise FeedError("excludes change must be a JSON object")
    upsert = body.get("upsert") or []
    remove = body.get("remove") or []
    if not isinstance(upsert, list) or not isinstance(remove, list):
        raise FeedError("upsert and remove must be lists")
    for e in [*upsert, *remove]:
        if not isinstance(e, Mapping) or e.get("match") not in EXCLUDE_MATCHES or e.get("value") in (None, ""):
            raise FeedError(f"not an exclude entry: {e!r}")
    doc = read_excludes(root)
    gone = {_entry_key(e) for e in remove}
    entries = [e for e in doc["entries"] if _entry_key(e) not in gone]
    by_key = {_entry_key(e): e for e in entries}
    now = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
    for e in upsert:
        k = _entry_key(e)
        if k in by_key:
            by_key[k]["reason"] = str(e.get("reason") or "")
            continue
        new = {
            "match": e["match"],
            "value": e["value"],
            "reason": str(e.get("reason") or ""),
            "added_by": user or "",
            "added_at": now,
        }
        entries.append(new)
        by_key[k] = new
    out = {"schema": EXCLUDES_SCHEMA, "entries": entries}
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f".{EXCLUDES_FILE}.tmp"
    tmp.write_text(json.dumps(out, indent=2), encoding="utf-8")
    os.replace(tmp, root / EXCLUDES_FILE)
    return out


FEA_SETUP_FILE = "fea_setup.json"
FEA_SETUP_SCHEMA = "ada.hexpipe/fea-setup@1"
MAX_FEA_SETUP_BYTES = 5_000_000


def read_fea_setup(root: pathlib.Path, run_id: str) -> dict | None:
    """Read the saved FEA setup document beside ``run_id``, or None when absent."""
    run_dir = _run_dir(root, run_id)
    path = run_dir / FEA_SETUP_FILE
    if not path.is_file():
        return None
    doc = _read_json(path)
    return doc if isinstance(doc, dict) else None


def write_fea_setup(root: pathlib.Path, run_id: str, body: Mapping, user: str | None = None) -> dict:
    """Atomically save an ``ada.hexpipe/fea-setup@1`` document beside ``run_id``."""
    run_dir = _run_dir(root, run_id)
    if not isinstance(body, Mapping):
        raise FeedError("FEA setup body must be a JSON object")
    if body.get("schema") != FEA_SETUP_SCHEMA:
        raise FeedError(f"unsupported FEA setup schema: {body.get('schema')!r}")
    out = dict(body)
    out["runId"] = run_id
    out["updatedAt"] = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
    if user:
        out["updatedBy"] = user
    text = json.dumps(out, indent=2)
    if len(text.encode()) > MAX_FEA_SETUP_BYTES:
        raise FeedError("FEA setup document too large", status=413)
    path = run_dir / FEA_SETUP_FILE
    tmp = run_dir / f".{FEA_SETUP_FILE}.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return {"path": f"runs/{run_id}/{FEA_SETUP_FILE}", "doc": out}


FEA_SOLVE_SUMMARY_FILE = "fea_solve_summary.json"


def read_fea_solve_summary(root: pathlib.Path, run_id: str) -> dict | None:
    """Read the latest FEA solve summary saved beside ``run_id``, or None when absent."""
    run_dir = _run_dir(root, run_id)
    path = run_dir / FEA_SOLVE_SUMMARY_FILE
    if not path.is_file():
        return None
    doc = _read_json(path)
    return doc if isinstance(doc, dict) else None


def write_fea_solve_summary(root: pathlib.Path, run_id: str, body: Mapping) -> dict:
    """Atomically save a solve summary JSON (metrics + uploaded storage keys) beside ``run_id``."""
    run_dir = _run_dir(root, run_id)
    if not isinstance(body, Mapping):
        raise FeedError("FEA solve summary body must be a JSON object")
    out = dict(body)
    out["run_id"] = run_id
    out["updated_at"] = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
    text = json.dumps(out, indent=2)
    if len(text.encode()) > MAX_FEA_SETUP_BYTES:
        raise FeedError("FEA solve summary too large", status=413)
    path = run_dir / FEA_SOLVE_SUMMARY_FILE
    tmp = run_dir / f".{FEA_SOLVE_SUMMARY_FILE}.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return {"path": f"runs/{run_id}/{FEA_SOLVE_SUMMARY_FILE}", "summary": out}
