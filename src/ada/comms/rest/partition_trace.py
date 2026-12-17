"""Which algorithm made each modelling change of a partition run.

A run's ``report.json`` lists its changes -- ``adjustments`` (reconstruction, snapping, virtual
topology, sketch fill ...), ``vcrevices.records`` (V-crevice fills), ``crevices`` (crevice fills)
and ``geom_ops.records`` (the face operations' log); a hexpipe run adds ``cuts``, ``conform`` and
``mesh``, whose records carry the rules' own ids (``partition.sweep_loop.cusp``, ``mesh.refused.quality``
...), grouped here by rule
family (:func:`algorithm_group`; the exact id is kept as ``algorithm_id``). The engine names each record's ``kind`` but
not the algorithm behind it, nor whether it came from the user's journal. :func:`annotate_report`
stamps every record with

* ``algorithm`` -- the algorithm id (:data:`ALGORITHMS`; an unknown kind is its own algorithm),
* ``origin``    -- ``"user"`` for a record of the user's own journal edits, else ``"algorithm"``,
* ``change_id`` -- ``<source>:<index>``, stable within the run,

keeping any the engine already wrote. The feed serves ``report.json`` annotated, so the viewer's
partition view groups and traces the changes by algorithm (``utils/partition/algorithmTrace.ts``
mirrors the table for reports read without the feed). Pure: no kernel, no I/O.
"""

from __future__ import annotations

from typing import Any, Mapping

#: Algorithm id -> (label, record kinds). Keep in step with ``algorithmTrace.ts`` ``ALGORITHMS``.
ALGORITHMS: dict[str, tuple[str, tuple[str, ...]]] = {
    "virtual_topology": (
        "Mesh virtual topology",
        ("virtual_vertex_merge", "short_edge_collapse", "short_chain_collapse", "side_stack"),
    ),
    "input_conditioning": (
        "Input conditioning",
        ("tolerance_refresh", "sliver_cell_removed", "solid_conditioned", "layer_split"),
    ),
    "snapping": (
        "Reconstruction: snapping",
        ("orientation_snap", "plane_snap", "edge_snap", "vertex_snap", "edge_align"),
    ),
    "gap_overlap": (
        "Reconstruction: gaps and overlaps",
        ("overlap_trim", "overlap_cut", "kink_miter", "corner_intersection", "gap_closure"),
    ),
    "face_cleanup": ("Reconstruction: face cleanup", ("collinear_removed", "sliver_face_removed")),
    "face_ops": (
        "Face operations",
        (
            "make_coplanar",
            "extend_face",
            "extend_face_mirror",
            "extend_face_fill",
            "trim_by_plane",
            "kink_extension",
            "angled_projection",
            "project_edge",
            "extend_and_fuse",
        ),
    ),
    "sketch_fill": ("Sketch fill", ("sketch_fill",)),
    "conform_imprint": ("Conformity: imprint", ("imprint", "imprint_fuzzy", "face_imprint", "imprint_failed")),
    "conform_overlap": ("Conformity: overlaps", ("overlap_given",)),
    "conform_slivers": ("Conformity: sliver cells", ("sliver_cell_merged",)),
    # the hexpipe partition rules' own ids (ada.fem.hexpipe.partition.split.ALGORITHMS): one group per
    # rule family; an id below one (partition.refine.<source>) falls in its family's group
    "partition_sweep_loop": (
        "Partition: sweep loop",
        ("partition.sweep_loop.cusp", "partition.sweep_loop.arc_vertex", "partition.sweep_loop.cap_defect"),
    ),
    "partition_cap_plan": ("Partition: planned cap cuts", ("partition.cap_plan",)),
    "partition_mesher_loop": (
        "Partition: mesher loop",
        (
            "partition.mesher_loop.side_face",
            "partition.mesher_loop.cap_imprint",
            "partition.mesher_loop.cap_corner",
            "partition.mesher_loop.cap_hole",
        ),
    ),
    "partition_solid_levels": ("Partition: solid levels", ("partition.solid_levels", "partition.solid_radial")),
    "partition_plate_envelope": ("Partition: plate envelope", ("partition.plate_envelope",)),
    "partition_mirror": ("Partition: mirror twins", ("partition.mirror",)),
    "partition_refine": ("Partition: mesher refine proposals", ("partition.refine",)),
    "partition_journal": ("Partition: journal cuts", ("partition.journal.extend_face", "partition.journal.plane")),
    "partition_refused": ("Partition: refused splits", ("partition.split.refused",)),
    # the hexpipe coplanar snap (ada.fem.hexpipe.adjust.coplanar.ALGORITHMS); a refusal's id
    # (adjust.coplanar_snap.refused.<reason>) falls in the refused group
    "adjust_coplanar_snap": ("Adjustment: coplanar snap", ("adjust.coplanar_snap.applied",)),
    "adjust_coplanar_refused": (
        "Adjustment: coplanar snap refused or flagged",
        ("adjust.coplanar_snap.refused", "adjust.coplanar_snap.flagged"),
    ),
    # the hexpipe mesher's ids (ada.fem.hexpipe.mesh.mesher.ALGORITHMS): an id below one
    # (mesh.refused.<class>, mesh.refine.<source>) falls in its family's group
    "mesh_sweep": ("Mesh: swept cells", ("mesh.sweep",)),
    "mesh_unstructured": ("Mesh: unstructured fallback", ("mesh.unstructured",)),
    "mesh_cap": ("Mesh: cap fallbacks", ("mesh.cap",)),
    "mesh_retry": ("Mesh: cell retries", ("mesh.retry",)),
    "mesh_refused": ("Mesh: refused cells", ("mesh.refused",)),
    "mesh_refine": ("Mesh: refine proposals", ("mesh.refine",)),
    "vcrevice_fill": ("V-crevice fill", ("v_crevice",)),
    "crevice_fill": ("Crevice fill", ("crevice", "crevice_fill")),
}

USER_GROUP = "user"

_BY_KIND = {kind: alg for alg, (_, kinds) in ALGORITHMS.items() for kind in kinds}


def algorithm_of_kind(kind: str) -> str:
    """The algorithm id of a record kind; an unknown kind is its own algorithm."""
    return _BY_KIND.get(kind) or (kind or "unknown")


def algorithm_group(algorithm: str) -> str:
    """The group of an algorithm id an engine wrote: a group id itself, an id the table lists, or
    the closest listed parent of a dotted id (``partition.refine.mesh_quality`` ->
    ``partition_refine``); else the id is its own group."""
    if algorithm in ALGORITHMS:
        return algorithm
    a = algorithm
    while a:
        if a in _BY_KIND:
            return _BY_KIND[a]
        a = a.rpartition(".")[0]
    return algorithm


def applied_features(report: Mapping[str, Any]) -> set[str]:
    """The journal features the run applied (``journal_applied.entries[*].feature``)."""
    ja = report.get("journal_applied")
    entries = ja.get("entries") if isinstance(ja, Mapping) else None
    return {str(e["feature"]) for e in entries or [] if isinstance(e, Mapping) and isinstance(e.get("feature"), str)}


def is_user_record(row: Mapping[str, Any], applied: set[str] | frozenset[str] = frozenset()) -> bool:
    """A record of the user's own journal edits: an explicit ``origin``, a ``journal_applied`` flag,
    ``added_by`` / ``source`` / ``kind`` / ``status`` "user" or "journal", or a ``feature`` the run
    applied from the journal."""
    if row.get("origin") in ("user", "algorithm"):
        return row["origin"] == "user"
    if row.get("journal_applied") is True:
        return True
    tags = {str(row.get(k) or "").lower() for k in ("added_by", "source", "kind", "status")}
    if tags & {"user", "journal", "journal_applied"}:
        return True
    return isinstance(row.get("feature"), str) and row["feature"] in applied


def _rows(value: Any) -> list[dict]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _stamp(row: dict, source: str, i: int, default_kind: str, applied: set[str]) -> None:
    kind = str(row.get("kind") or row.get("op") or default_kind)
    alg = row.get("algorithm")
    if isinstance(alg, str) and alg:
        group = algorithm_group(alg)
        if group != alg:  # (an engine's own id: grouped, the id kept as algorithm_id)
            row.setdefault("algorithm_id", alg)
            row["algorithm"] = group
    row.setdefault("algorithm", algorithm_of_kind(kind))
    row.setdefault("origin", "user" if is_user_record(row, applied) else "algorithm")
    row.setdefault("change_id", f"{source}:{i}")


def annotate_report(report: Any) -> Any:
    """``report`` (a parsed ``report.json``) with every change record stamped in place (see the
    module doc) and ``algorithm_trace``: ``{"groups": {id: count}, "labels": {id: label}}`` with
    the user's records under ``"user"``. Anything not a dict is returned as it is."""
    if not isinstance(report, dict):
        return report
    applied = applied_features(report)
    counts: dict[str, int] = {}

    def count(row: dict) -> None:
        group = USER_GROUP if row["origin"] == "user" else row["algorithm"]
        counts[group] = counts.get(group, 0) + 1

    for i, row in enumerate(_rows(report.get("adjustments"))):
        _stamp(row, "adjustments", i, "unknown", applied)
        count(row)
    vc = report.get("vcrevices")
    for i, row in enumerate(_rows(vc.get("records") if isinstance(vc, dict) else None)):
        _stamp(row, "vcrevices", i, "v_crevice", applied)
        count(row)
    for i, row in enumerate(_rows(report.get("crevices"))):
        _stamp(row, "crevices", i, "crevice", applied)
        count(row)
    # the hexpipe partition's cut and conformity records and the mesher's (ids of their own, grouped)
    for source, default in (("cuts", "cut"), ("conform", "conform"), ("mesh", "mesh")):
        for i, row in enumerate(_rows(report.get(source))):
            _stamp(row, source, i, default, applied)
            count(row)
    # The face operations' own log: stamped for tracing, not counted (its changes are the
    # adjustments' face-operation rows).
    go = report.get("geom_ops")
    for i, row in enumerate(_rows(go.get("records") if isinstance(go, dict) else None)):
        _stamp(row, "geom_ops", i, "unknown", applied)
    report["algorithm_trace"] = {
        "groups": counts,
        "labels": {
            g: ("User edits" if g == USER_GROUP else ALGORITHMS.get(g, (g.replace("_", " "),))[0]) for g in counts
        },
    }
    return report
