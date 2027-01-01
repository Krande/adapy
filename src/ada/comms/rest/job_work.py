"""The work of each core clash job kind, written once for every place it runs.

A clash check or detail runs in three places: a worker (``formats/clash_*.py``, in a killable child),
a queue-less server (which runs those same worker handlers in a child process,
``local_jobs.start_worker_job``) and the browser (``wasm_jobs``, in Pyodide). Each calls the
functions here, ``(claim, storage, progress, ctx) -> {output name: bytes}``, so the same job gives
the same document wherever it ran. What differs between the places is only what :class:`WorkContext`
carries: which pool serves a spec, what the provenance says about where it ran, and whether the
source is already on local disk.

THE CHECK AND THE DETAIL READ A SOURCE THE SAME WAY (:func:`read_members_model`). A joint's id is a
hash of its members' names, and of its place where several joints share those, and a detail can only
find the joints a check found if it reads the same members. An IFC read by another reader names its
members otherwise.

Stdlib-only at import: the browser imports this through ``wasm_jobs``, the API imports that.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

Progress = Callable[[str, float], None]

__all__ = [
    "ClashDetailError",
    "WorkContext",
    "adapy_version",
    "clash_check",
    "clash_check_asset",
    "clash_check_group",
    "clash_detail",
    "job_claim",
    "read_members_model",
]


class ClashDetailError(ValueError):
    """A detail request the reloaded model cannot answer (its message is the whole story)."""


@dataclass(frozen=True)
class WorkContext:
    """What differs between the places a job runs.

    ``capability_of(registered_spec) -> str | None``: which pool serves a spec (a worker asks the
    live heartbeats, the browser the registration). ``provenance``: stamped into a check's result.
    ``src_path``: the claim's source already on local disk (a worker downloads it before the job
    starts); None to read it through the storage facade."""

    capability_of: Callable[[Any], str | None] | None = None
    provenance: Mapping[str, Any] = field(default_factory=dict)
    src_path: pathlib.Path | None = None


def adapy_version() -> str:
    try:
        import ada

        return getattr(ada, "__version__", "unknown")
    except Exception:  # noqa: BLE001 - provenance is best-effort, never a reason to fail the job
        return "unknown"


def job_claim(job: Any) -> dict[str, Any]:
    """A queue ``Job`` in the claim shape the work functions read (the browser's claim document)."""
    return {
        "kind": job.target_format,
        "source_key": job.source_key,
        "derived_key": job.derived_key,
        "conversion_options": dict(job.conversion_options or {}),
    }


def read_members_model(src_path: pathlib.Path) -> Any:
    """The model a clash check -- and a detail of its joints -- is computed on: the members natively
    where the source is an IFC adacpp can scan, the full reader otherwise."""
    from ada.cadit.ifc.read.native_members import load_members_or_model
    from ada.cadit.load import load_source

    return load_members_or_model(src_path, src_path.suffix.lower(), load_source)


def _options(claim: Mapping) -> dict[str, Any]:
    return dict(claim.get("conversion_options") or {})


def _source_path(
    claim: Mapping, storage: Any, ctx: WorkContext, tmp: pathlib.Path, key: str | None = None
) -> pathlib.Path:
    """The claim's source as a local file with its key's extension (the readers dispatch on it)."""
    if ctx.src_path is not None:
        return ctx.src_path
    key = key or str(claim.get("source_key") or _options(claim).get("source_key") or "")
    suffix = "".join(pathlib.PurePosixPath(key).suffixes[-1:]) or ""
    path = tmp / f"source{suffix}"
    storage.fetch_to_path(key, path)
    return path


def clash_check(claim: Mapping, storage: Any, progress: Progress, ctx: WorkContext) -> dict[str, bytes]:
    """``clash_check`` over a file: ``{"result": <ada.clash result document>}``."""
    from ada.clash import ClashOptions, run_clash_check
    from ada.clash.builtin_specs import register_builtin_specs

    opts = _options(claim)
    source_key = str(opts.get("source_key") or claim.get("source_key") or "")
    options = ClashOptions.from_dict(opts.get("options") or {})
    # The spec registry is process-global and this may be a fresh process: tolerant of a repeat.
    register_builtin_specs()
    with tempfile.TemporaryDirectory(prefix="ada_clash_") as tmp:
        progress("loading", 0.15)
        src = _source_path(claim, storage, ctx, pathlib.Path(tmp))
        model = read_members_model(src)
        with open(src, "rb") as fh:  # chunked: a source can be GBs
            source_sha256 = hashlib.file_digest(fh, "sha256").hexdigest()
        progress("clash", 0.55)
        # Inside the directory: a reader may still hold the file it read.
        result = run_clash_check(
            model,
            source_key=source_key,
            options=options,
            capability_of=ctx.capability_of,
            source_sha256=source_sha256,
            provenance=dict(ctx.provenance),
        )
    doc = result.to_json()
    return {"result": doc.encode("utf-8") if isinstance(doc, str) else doc}


def clash_check_asset(claim: Mapping, storage: Any, progress: Progress, ctx: WorkContext) -> dict[str, bytes]:
    """``clash_check_asset`` over a published node, read by its provider: ``{"result": ...}``."""
    from ada.clash import ClashOptions
    from ada.clash.from_asset import clash_check_from_asset_node

    opts = _options(claim)
    collection, subject = str(opts.get("collection") or ""), str(opts.get("subject") or "")
    if not collection or not subject:
        raise ValueError(
            f"clash_check_asset needs 'collection' and 'subject' in conversion_options (got {sorted(opts)})"
        )
    progress("clash", 0.4)
    document = clash_check_from_asset_node(
        collection=collection,
        subject=subject,
        storage=storage,
        revision=opts.get("revision") or None,
        node=opts.get("node") or None,
        options=ClashOptions.from_dict(opts.get("options") or {}),
    )
    return {"result": json.dumps(document).encode("utf-8")}


def clash_check_group(claim: Mapping, storage: Any, progress: Progress, ctx: WorkContext) -> dict[str, bytes]:
    """``clash_check_group`` over a named group of members, checked as one model: ``{"result": ...}``."""
    from ada.clash import ClashOptions
    from ada.clash.group_model import clash_check_group as check_group

    opts = _options(claim)
    progress("clash", 0.4)
    document = check_group(
        dict(opts.get("group") or {}),
        token=str(opts.get("group_token") or ""),
        options=ClashOptions.from_dict(opts.get("options") or {}),
        storage=storage,
        capability_of=ctx.capability_of,
        provenance=dict(ctx.provenance),
    )
    return {"result": json.dumps(document).encode("utf-8")}


def clash_detail(
    claim: Mapping,
    storage: Any,
    progress: Progress,
    ctx: WorkContext,
    *,
    cached: Any = None,
    registered: Any = None,
) -> dict[str, bytes]:
    """``clash_detail`` / ``clash_detail_group``: rebuild the checked model, find the joints by id and
    build them with the spec. ``{"stats": ..., "glb": ...}`` (``glb`` only when the claim names a
    ``glb_key``).

    ``cached`` (the parsed clash result) and ``registered`` (the spec's registration) are read here
    when not given; a worker reads both before it starts the work, to fail a request it cannot serve
    without reading a model."""
    from ada.api.connections.spec import get_registered
    from ada.clash import ClashOptions, ClashResultError, parse_clash_result
    from ada.clash.builtin_specs import register_builtin_specs
    from ada.clash.detail import build_detail, detail_progress, joints_by_id
    from ada.clash.joint_ids import unclear_ids_message

    opts = _options(claim)
    joint_ids = [str(j) for j in (opts.get("joint_ids") or [])]
    spec_name = str(opts.get("spec") or "")
    if cached is None:
        cached = parse_clash_result(storage.get_bytes(str(opts["result_key"])))
    if registered is None:
        register_builtin_specs()
        try:
            registered = get_registered(spec_name)
        except KeyError as exc:
            raise LookupError(f"spec {spec_name!r} is not registered in this process") from exc
    options = ClashOptions.from_dict(cached.options)

    progress("loading", 0.20)
    if claim.get("kind") == "clash_detail_group":
        from ada.clash.group_model import build_group_model

        group = cached.provenance.get("group")
        if not isinstance(group, dict):
            raise ClashResultError("this clash result was not checked over a group (no provenance.group)")
        by_id = joints_by_id(build_group_model(group, storage=storage).model, options)
    else:
        with tempfile.TemporaryDirectory(prefix="ada_detail_") as tmp:
            key = str(claim.get("source_key") or cached.source_key or "")
            by_id = joints_by_id(read_members_model(_source_path(claim, storage, ctx, pathlib.Path(tmp), key)), options)
    listed = Counter(j.id for j in cached.joints)
    # Ids made of the names alone, which an older result gave to several joints (or to one of several that this
    # version finds): building any of them would be a guess.
    unclear = [jid for jid in joint_ids if jid in by_id.shared or listed[jid] > 1]
    if unclear:
        raise ClashDetailError(unclear_ids_message(unclear))
    absent = [jid for jid in joint_ids if jid not in by_id]
    if absent:
        raise ClashDetailError(
            "joint id(s) not reproducible from this source at these options: "
            f"{', '.join(absent)} -- the cached result and the source may have drifted apart"
        )
    progress("detail", 0.55)
    # Per joint from here ("detail 120/392"), then the bodies, the tessellation, the GLB and the
    # stats (`detail_progress`): a run of hundreds of joints takes minutes.
    glb, stats = build_detail(
        registered,
        spec_name=spec_name,
        joint_ids=joint_ids,
        by_id=by_id,
        gen_options=dict(opts.get("options") or {}),
        on_progress=detail_progress(progress),
    )
    out = {"stats": json.dumps(stats).encode("utf-8")}
    if opts.get("glb_key"):
        out["glb"] = glb
    return out
