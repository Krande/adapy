"""One frozen configuration for the hex partition and mesher.

:class:`HexPipeConfig` groups every setting in nested sections (``kernel``, ``reconstruct``, ``adjust``,
``partition``, ``conform``, ``classify``, ``mesh``, ``refine``, ``report``). The defaults are the
reference run's settings. The pipeline never reads the environment: :meth:`HexPipeConfig.from_env`
is the one place that maps the legacy environment switches of the prototype onto the fields, so a
prototype run and a port run can be set up the same way and compared. Each field names its legacy
switch in its ``metadata["env"]``; :data:`LEGACY_ENV` is that map. The switches of the parts that
are not ported are listed in :data:`DROPPED_ENV`.

This module imports nothing from the rest of the package (and no CAD kernel).
"""

from __future__ import annotations

import dataclasses
import json
import os
import types
import typing
from dataclasses import dataclass, field, fields
from typing import Any, Mapping


def _f(default, env: str | tuple[str, ...] | None = None, doc: str = ""):
    """A field with its legacy env name(s); with several names the last one set wins."""
    meta = {"doc": doc}
    if env:
        meta["env"] = (env,) if isinstance(env, str) else tuple(env)
    if isinstance(default, (list, dict, set)):
        raise TypeError("use tuples for sequence defaults (the config is frozen)")
    return field(default=default, metadata=meta)


@dataclass(frozen=True)
class KernelConfig:
    backend: str = _f("adacpp", "HEXPIPE_BACKEND", "CadBackend name")
    native: bool = _f(True, "CAE_NATIVE", "partition on the backend's PartitionState")
    native_imprint: bool = _f(True, "CAE_NATIVE_IMPRINT", "local imprint on the backend")
    native_fuse: bool = _f(True, "CAE_NATIVE_FUSE", "one-part fuse on the backend")
    native_classifier: bool = _f(True, "NC_CLASSIFIER", "classify cells from the backend's topology")
    section: str = _f("native", "NC_SECTION", "section mode for per-cell analysis")
    section_sliver: float = _f(2e-3, "NC_SECTION_SLIVER")
    safe: bool = _f(True, "CAE_SAFE", "refuse splits that change the volume or open the shell")
    closed_check: bool = _f(True, "HEXPIPE_CLOSED_CHECK", "check that every split piece is closed")


@dataclass(frozen=True)
class ReconstructConfig:
    input: str = _f("reconstructed", "HEXPIPE_INPUT", "reconstructed | asgiven")
    fuzzy: float = _f(1e-4, "HEXPIPE_FUZZY", "fuse fuzzy value")
    contact: float = _f(1e-4, "HEXPIPE_CONTACT", "contact distance")
    heal: float = _f(1e-5, "HEXPIPE_HEAL", "heal tolerance")
    tol: float = _f(0.003, "RC_TOL")
    align_tol: float = _f(0.0, "RC_ALIGN_TOL")
    angled_tol: float = _f(0.03, "RC_ANGLED_TOL")
    collinear: float = _f(2e-5, "RC_COLLINEAR")
    par: float = _f(1e-4, "RC_PAR")
    perp: float = _f(2e-3, "RC_PERP")
    vertex_snap: float = _f(1.5e-3, "RC_VERTEX_SNAP")
    edge_snap: bool = _f(True, "RC_EDGE_SNAP")
    rot_max: float = _f(0.01, "RC_ROT_MAX")
    rot_mode: str = _f("multi", "RC_ROT_MODE")
    rot_open: float = _f(1e-6, "RC_ROT_OPEN")
    journal_move: float = _f(0.02, "RC_JOURNAL_MOVE", "largest move a journal op may make")
    layers: bool = _f(True, "RC_LAYERS", "layer split")
    micro_edge: float = _f(1e-5, "RC_MICRO_EDGE")
    sliver_face: float = _f(5e-5, "RC_SLIVER_FACE")
    overlap: float = _f(0.006, "RC_OVERLAP")
    overlap_rule: str = _f("thicker", "RC_OVERLAP_RULE")
    resolve_overlaps: bool = _f(True, "RC_RESOLVE_OVERLAPS")
    kink_miter_deg: float = _f(
        40.0,
        None,
        "two plates that overlap at a kink share the overlap along the mitre plane (their outer line to their "
        "inner line) when each end then leans at most this many degrees from its plate's normal; 0: the overlap "
        "goes to one plate and the other is notched around it",
    )
    fit_solids: bool = _f(True, "RC_FIT_SOLIDS", "exact arc refit of faceted bodies")
    condition_solids: bool = _f(True, "RC_CONDITION_SOLIDS")
    contact_check: bool = _f(True, "RC_CONTACT_CHECK")
    contact_eps: float = _f(1e-6, "RC_CONTACT_EPS")
    contact_rigid: tuple[str, ...] = _f(("orientation_snap", "plane_snap", "edge_align"), "RC_CONTACT_RIGID")
    contact_sites: int = _f(4, "RC_CONTACT_SITES")
    fuse_fuzzy: float = _f(0.0, "RC_FUSE_FUZZY")
    condition_micro: float = _f(2e-9, "CAE_INPUT_MICRO")
    condition_sliver: float = _f(0.0, "CAE_INPUT_SLIVER")
    condition_tol_bad: float = _f(5e-5, "CAE_TOL_BAD")
    condition_tol_max: float = _f(2e-5, "CAE_TOL_MAX")
    unite_overlaps: bool = _f(True, "CAE_UNITE_OVERLAPS")


@dataclass(frozen=True)
class AdjustConfig:
    """Input adjustments that are not in the prototype (no legacy switches).

    Coplanar snap (the adjust package's coplanar module): planar faces whose planes differ by at
    most ``coplanar_angle`` (rad, either orientation) and whose vertices lie within
    ``coplanar_offset`` of each other's plane (over the whole face, not only at the centroid) are
    snapped onto their area-weighted plane (by the backend's face move where it has one, else by
    moving the vertices and rebuilding the planar faces). A cluster whose snap moves a vertex more than
    ``coplanar_max_move`` is flagged and left alone; a body whose rebuilt solid fails the validity
    gate is reverted (the volume may change by at most ``coplanar_volume_rtol``)."""

    coplanar_snap: bool = _f(True, None, "snap almost coplanar planar faces onto one plane")
    coplanar_angle: float = _f(1e-3, None, "largest angle (rad) between two faces' planes in a cluster")
    coplanar_offset: float = _f(1e-3, None, "largest distance of a face's vertices from a cluster's plane")
    coplanar_exact: float = _f(1e-7, None, "a face this close to its cluster's plane is not moved")
    coplanar_max_move: float = _f(3e-3, None, "a cluster that moves a vertex further is flagged, not snapped")
    coplanar_volume_rtol: float = _f(1e-2, None, "largest relative volume change of a snapped body")
    coplanar_min_area: float = _f(0.0, None, "faces of a smaller area take no part")
    coplanar_contact: float = _f(1e-4, None, "bodies this close are in contact; a snap must keep the contact")
    coplanar_native: bool = _f(True, None, "move faces with the backend's replace_face_plane where it has one")


@dataclass(frozen=True)
class PartitionConfig:
    passes: int = _f(8, "HEXPIPE_PASSES")
    min_cut: float = _f(0.005, "HEXPIPE_MIN_CUT", "smallest cut spacing")
    sweep_rounds: int = _f(12, "CAE_PAR_SWEEP_ROUNDS")
    procs: int | None = _f(None, "CAE_PAR_PROCS", "None: half the CPUs, 2 to 24")
    worker_seconds: float = _f(900.0, "CAE_WORKER_SECONDS")
    budget_seconds: float = _f(0.0, "CAE_BUDGET_SECONDS", "0: no budget")
    loop_seconds: float = _f(0.0, "CAE_LOOP_SECONDS", "0: no limit")
    opt_budget: float = _f(-1.0, "CAE_OPT_BUDGET", "-1: no limit")
    sweeploop: bool = _f(True, "CAE_SWEEPLOOP")
    sweep_iters: int = _f(6, "CAE_SWEEP_ITERS")
    sweep_min: float = _f(2e-3, "CAE_SWEEP_MIN")
    sweep_dirty: bool = _f(True, "CAE_SWEEP_DIRTY", "re-sweep only the plates that changed")
    loop_passes: int = _f(6, "CAE_PASSES")
    cross: bool = _f(True, "CAE_CROSS")
    pretest: bool = _f(True, "CAE_PRETEST")
    selfcheck: bool = _f(True, "CAE_SELFCHECK")
    analyse_cache: bool = _f(True, "CAE_ANALYSE_CACHE")
    reshare: bool = _f(True, "CAE_RESHARE")
    arc_cuts: bool = _f(False, "CAE_ARC_CUTS")
    cusp_cuts: bool = _f(True, "CAE_CUSP_CUTS")
    cusp_deg: float = _f(12.0, "CAE_CUSP_DEG")
    cusp_gap: float = _f(0.010, "CAE_CUSP_GAP")
    ring_test: bool = _f(True, "CAE_RING_TEST")
    extend_min: float = _f(1e-3, "CAE_EXTEND_MIN")
    split_fuzzy: float = _f(0.0, "CAE_SPLIT_FUZZY")
    vol_rtol: float = _f(5e-5, "CAE_VOL_RTOL")
    phase_vol_rtol: float = _f(1e-3, "CAE_PHASE_VOL_RTOL")
    tol_accept: float = _f(1e-4, "CAE_TOL_ACCEPT")
    sliver_cell: float = _f(1e-9, "CAE_SLIVER_CELL")
    sliver_merge: bool = _f(True, "CAE_SLIVER_MERGE")
    mirror: bool = _f(True, "CAE_MIRROR")
    mirror_feature: float = _f(0.05, "CAE_MIRROR_FEATURE")
    mirror_near: float = _f(0.9, "CAE_MIRROR_NEAR")
    mirror_tol: float = _f(5e-4, "CAE_MIRROR_TOL")
    cap_corner_deg: float = _f(8.0, "CAE_CAP_CORNER_DEG")
    cap_corner_min_vol: float = _f(1e-4, "CAE_CAP_CORNER_MIN_VOL")
    cap_corner_width: float = _f(5e-3, "CAE_CAP_CORNER_WIDTH")
    cap_imprint_cuts: bool = _f(True, "CAE_CAP_IMPRINT_CUTS")
    side_iters: int = _f(4, "CAE_SIDE_ITERS")
    side_min: float = _f(5e-3, "CAE_SIDE_MIN")
    side_cut_beside: float = _f(
        0.015,
        None,
        "a side-face cut of the mesher loop that would run closer than this beside a parallel cap edge of "
        "its cell (an imprint line inside the cell, not the cell's end) is made along that edge instead; 0: off",
    )
    side_min_vol: float = _f(2e-6, "CAE_SIDE_MIN_VOL")
    side_seconds: float = _f(300.0, "CAE_SIDE_SECONDS")
    solid_levels: bool = _f(True, "CAE_SOLID_LEVELS")
    solid_level_deg: float = _f(1.0, "CAE_SOLID_LEVEL_DEG")
    solid_level_max: int = _f(12, "CAE_SOLID_LEVEL_MAX")
    solid_level_min: float = _f(2e-3, "CAE_SOLID_LEVEL_MIN")
    solid_radial: bool = _f(True, None, "cut prismatic solids along axial planes of cap imprints")
    solid_radial_max: int = _f(12, None, "largest number of axial imprint planes cut on a prismatic solid")
    solid_sweep: bool = _f(False, "CAE_SOLID_SWEEP")
    solid_refine: bool = _f(False, "CAE_SOLID_REFINE")
    many_to_one_cap: int = _f(
        64,
        None,
        "source-cap face limit for clean many-to-one prisms (single target face) during partitioning",
    )
    cap_minority: bool = _f(
        True,
        None,
        "a cell whose two caps both carry imprints is cut along the imprints of the cap with fewer unmatched "
        "vertices only; False: along the edges of either cap, most unmatched vertices first",
    )
    cap_plan: bool = _f(
        False,
        None,
        "a cell whose two flat caps both carry imprints is cut in one split along the imprint edges of one cap, "
        "each cut as long as its edge (partition.cap_plan), before the sweep loop",
    )
    plate_envelope_cuts: bool = _f(
        True,
        None,
        "pre-partition directly touching cells along neighbouring plates' front/back planes",
    )
    plate_envelope_mode: str = _f(
        "layered",
        None,
        "which bodies receive flat plate-envelope cuts: 'layered' (multi-layer plates only) or 'all'",
    )
    plate_envelope_transitions: bool = _f(
        True,
        None,
        "use edge-to-edge tapered cuts across a through-plate between opposing plates of differing thickness",
    )
    plate_envelope_max_taper_deg: float = _f(
        20.0,
        None,
        "maximum taper angle (deg) from through-plate normal for edge-to-edge thickness transition cuts",
    )
    plate_envelope_collars: bool = _f(
        True,
        None,
        "slice beam/tube solids along the front/back planes of thin collar/flange plates welded to their sides",
    )
    plate_envelope_beam_perp: bool = _f(
        False,
        None,
        "cut thick extruded solids along the front/back planes of thin plates landing on their planar side "
        "faces (off: the sweep and mesher loops cut only the cells that need it)",
    )
    plate_envelope_span: float = _f(
        0.60,
        None,
        "minimum fraction of a touched cell's in-plane span covered by a plate for an envelope cut",
    )
    plate_envelope_rounds: int = _f(
        2,
        None,
        "hierarchical passes of localized plate-envelope cuts before sweep_loop",
    )
    plate_envelope_arc_localize: bool = _f(
        False,
        None,
        "localize curved-arm cells near cylindrical cutouts before applying front/back plate cuts",
    )
    small_plate: float = _f(0.012, "CAE_SMALL_PLATE")
    small_plate_cuts: int = _f(6, "CAE_SMALL_PLATE_CUTS")
    mesher_test: bool = _f(True, "CAE_MESHER_TEST", "test each cell with the mesher's sweep check")


@dataclass(frozen=True)
class ConformConfig:
    fuzzy: float = _f(1e-5, "CAE_FUZZY")
    fuzzy_wide: float = _f(10.0, "CAE_FUZZY_WIDE", "wide fuzzy step, x the fuzzy value")
    imprint_fuzzy: float | None = _f(None, "CAE_IMPRINT_FUZZY", "None: the run's fuzzy value")
    imprint_local: bool = _f(True, "CAE_IMPRINT_LOCAL")
    imprint_shared: bool = _f(True, "CAE_IMPRINT_SHARED")
    imprint_faces: bool = _f(True, "CAE_IMPRINT_FACES")
    imprint_edges: bool = _f(False, "CAE_IMPRINT_EDGES")
    imprint_lean: bool = _f(True, "CAE_IMPRINT_LEAN")
    vcrevice_fill: bool = _f(True, "HEXPIPE_VCREVICE")
    sketch_fill: bool = _f(True, "CAE_SKETCH_FILL")
    self_fill: bool = _f(True, "CAE_SELF_FILL")
    fill_both: bool = _f(False, "CAE_FILL_BOTH")
    fill_clear: float = _f(1e-3, "CAE_FILL_CLEAR")
    fill_lost: float = _f(2e-5, "CAE_FILL_LOST")
    fill_max_cells: int = _f(800, "CAE_FILL_MAX_CELLS")
    fill_max_curved: int = _f(16, "CAE_FILL_MAX_CURVED")
    fill_max_rel: float = _f(0.02, "CAE_FILL_MAX_REL")
    fill_max_work: int = _f(3000, "CAE_FILL_MAX_WORK")
    fill_pad: float = _f(6e-3, "CAE_FILL_PAD")
    fill_seconds: float = _f(25.0, "CAE_FILL_SECONDS")
    fill_tol: float = _f(2.5e-4, "CAE_FILL_TOL")


@dataclass(frozen=True)
class ClassifyConfig:
    dirs: int = _f(3, "HEXPIPE_CLASSIFY_DIRS")
    seconds: float = _f(900.0, "HEXPIPE_CLASSIFY_SECONDS")


@dataclass(frozen=True)
class MeshConfig:
    element_size: float = _f(0.05, "CAE_MESH_SIZE")
    min_layers: int = _f(2, "CAE_MESH_LAYERS")
    layer_size: float | None = _f(None, "CAE_MESH_LAYER_SIZE", "None: the element size")
    vt: float | None = _f(None, ("CAE_MESH_VT", "TOPO_VT"), "virtual-topology merge distance; None: vt_rel x size")
    vt_rel: float = _f(0.1, "TOPO_VT_REL")
    vt_default: float = _f(1e-3, None, "merge distance when no size is known")
    ar_inplane: float = _f(3.0, "TOPO_AR_INPLANE")
    side_tilt_deg: float = _f(25.0, "TOPO_SIDE_TILT_DEG")
    weld_rel: float = _f(0.2, "TOPO_WELD_REL")
    max_source_faces: int = _f(8, "TOPO_MAX_SOURCE_FACES")
    short_edge_rel: float = _f(0.1, "TOPO_SHORT_EDGE_REL")
    cap_repair_q: float = _f(0.25, "TOPO_CAP_REPAIR_Q")
    cusp_align: float = _f(
        0.12,
        None,
        "cap outline cusps: nodes face each other across a sliver narrower than this many element sizes; 0: off",
    )
    cap_polish_q: float = _f(
        0.75,
        None,
        "free caps: inner nodes are moved to raise the worst corner sine of the elements below this; 0: off",
    )
    seam_deg: float = _f(45.0, "TOPO_SEAM_DEG")
    flat_corner_deg: float = _f(0.0, "TOPO_FLAT_CORNER_DEG")
    min_scaled_jacobian: float = _f(0.1, "TOPO_MIN_SJ")
    sharp_corner_min_sj: float = _f(
        0.01,
        None,
        "strict-positive scaled Jacobian floor for final retry on irreducible sharp CAD corners (0 disables)",
    )
    max_aspect_ratio: float = _f(50.0, "TOPO_MAX_AR")
    cap_precheck: bool = _f(True, "TOPO_CAP_PRECHECK")
    cap_smoothing: bool = _f(True, "TOPO_CAP_SMOOTHING")
    cell_retry: bool = _f(True, "TOPO_CELL_RETRY")
    cell_retry_tri: bool = _f(True, "TOPO_CELL_RETRY_TRI")
    tet_fallback: bool = _f(
        False,
        None,
        "conformally fill remaining non-sweepable cells with pyramid and tet elements in the final pass",
    )
    even_caps: bool = _f(
        True,
        None,
        "raise one seed of a cap whose boundary count is odd (no all-quad mesh exists) when that leaves fewer odd caps",
    )
    ladder_caps: bool = _f(
        True, None, "mesh a narrow free cap (no room for inner nodes) as a ladder of rungs, without gmsh"
    )
    ladder_caps_width: float = _f(
        1.2, None, "a cap is narrow when 2 x area / perimeter is at most this many boundary intervals"
    )
    ladder_caps_q: float = _f(0.7, None, "smallest corner sine of the ladder for it to be taken")
    even_caps_min: int = _f(8, None, "caps with this many boundary intervals or fewer keep an odd count")
    even_caps_max_added: int = _f(48, None, "largest number of intervals one parity change may add over all edges")
    odd_cap_ear: bool = _f(
        True,
        None,
        "a free cap left with an odd boundary count gives up one triangle at a square corner, so the rest has an "
        "all-quad mesh",
    )
    close_gap: bool = _f(True, "TOPO_CLOSE_GAP")
    side_stack: bool = _f(True, "TOPO_SIDE_STACK")
    refine_cuts: bool = _f(True, "TOPO_REFINE_CUTS", "turn mesher refusals into cut proposals")
    order: int = _f(2, None, "2: second order (hex20 / wedge15, serendipity); 1: linear")
    surface_algorithm: int = _f(6, None, "gmsh Mesh.Algorithm of the free cap meshes")
    recombine_algorithm: int = _f(2, None, "gmsh Mesh.RecombinationAlgorithm of the free cap meshes")
    cap_size_from_boundary: bool = _f(
        True,
        None,
        "A free cap mesh takes its inner element size from the seeds on its boundary (gmsh "
        "Mesh.MeshSizeExtendFromBoundary). Off: the inside of a cap is meshed at the cell's size whatever its "
        "boundary carries, which gives fewer elements in a large cap with many short edges and a faster change "
        "of size next to them.",
    )
    threads: int = _f(1, None, "gmsh threads")
    interface_check: typing.Literal["geometric", "shared_face"] = _f(
        "geometric",
        None,
        "the strict node check after meshing: geometric = an unpaired element face whose outside lies in another"
        " meshed cell; shared_face = only on the faces two cells share in the topology (the prototype's check)",
    )

    def __post_init__(self):
        _check_literal(self, "interface_check")


@dataclass(frozen=True)
class RefineConfig:
    rounds: int = _f(4, "HEXPIPE_REFINE_ROUNDS")
    seconds: float = _f(1500.0, "HEXPIPE_REFINE_SECONDS")
    patience: int = _f(1, "HEXPIPE_REFINE_PATIENCE")
    min_size: float = _f(5e-3, "CAE_REFINE_MIN")
    min_vol: float = _f(2e-5, "CAE_REFINE_MIN_VOL")
    extent_pad: float = _f(2e-3, "CAE_REFINE_EXTENT_PAD")


@dataclass(frozen=True)
class ReportConfig:
    dump_dir: str | None = _f(None, "CAE_DUMP")
    split_dump_dir: str | None = _f(None, "HEXPIPE_DUMP_SPLITS")
    progress_log: str | None = _f(None, "CAE_PROGRESS")
    progress_all: bool = _f(False, "CAE_PROGRESS_ALL")
    trace: bool = _f(False, "NC_TRACE")


SECTIONS: dict[str, type] = {
    "kernel": KernelConfig,
    "reconstruct": ReconstructConfig,
    "adjust": AdjustConfig,
    "partition": PartitionConfig,
    "conform": ConformConfig,
    "classify": ClassifyConfig,
    "mesh": MeshConfig,
    "refine": RefineConfig,
    "report": ReportConfig,
}


def _legacy_env() -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for sec, cls in SECTIONS.items():
        for f in fields(cls):
            for name in f.metadata.get("env", ()):
                if name in out:
                    raise RuntimeError(f"{name} is mapped twice")
                out[name] = (sec, f.name)
    return out


#: Legacy env switch -> (section, field). Several names may feed one field (the later wins).
LEGACY_ENV: dict[str, tuple[str, str]] = _legacy_env()

#: The legacy switches that are not carried, by reason.
DROPPED_ENV: dict[str, tuple[str, ...]] = {
    "run plumbing (paths, roots, resume and restart state; cli arguments or case settings instead)": (
        "ADAX_ROOT",
        "J2F_ROOT",
        "J2F_SPECS",
        "J2F_SUBSET",
        "PYTHONPATH",
        "RC_OUT",
        "RC_BODIES",
        "RC_PART",
        "CAE_START",
        "CAE_REFINE",
        "CAE_RESUME",
        "HEXPIPE_DUMP",
    ),
    "journal transport (the journal documents go through adjust.journal)": (
        "HEXPIPE_FEEDBACK",
        "HEXPIPE_GEOM_OPS",
        "HEXPIPE_GEOM_OPS_DONE",
        "HEXPIPE_FILL_CREVICE",
        "HEXPIPE_REMOVE_FACES",
        "HEXPIPE_PLANE_CUTS",
        "HEXPIPE_SNAP_VETOED",
        "RC_GEOM_OPS",
        "RC_PROJECTIONS",
        "RC_VETOED",
    ),
    "closure, cellbuild, patch weld, cross-body snap": (
        "CLOSURE_DBG",
        "CLOSURE_L1_OFF",
        "CLOSURE_L2_OFF",
        "CLOSURE_NOSORT",
        "PROVENANCE_DBG",
        "CELLBUILD_BEVEL_FRAGMENT",
        "CELLBUILD_DBG",
        "CELLBUILD_LEVELS_ALL",
        "CELLBUILD_RADIAL",
        "CELLBUILD_STATIONS_LATE",
        "HEXPIPE_CAE_CLEAN",
        "HEXPIPE_CELLBUILD",
        "HEXPIPE_CROSS_SNAP",
        "HEXPIPE_DEFEATURE_PLANES",
        "HEXPIPE_FOREIGN_AS_STATIONS",
        "HEXPIPE_FOREIGN_CUTS",
        "HEXPIPE_LEVEL_CUTS",
        "HEXPIPE_PATCH_REFINE",
        "HEXPIPE_PATCH_WELD",
        "HEXPIPE_SLANT_PLANES",
        "HEXPIPE_STATIONS",
        "HEXPIPE_STRICT_PATCHES",
        "HEXPIPE_TRANSFER_PASSES",
    ),
    "glue, contact extension and the per-plate split loop": (
        "HEXPIPE_GLUE_SECONDS",
        "HEXPIPE_GLUE_STRICT",
        "HEXPIPE_IMPRINT_SECONDS",
        "HEXPIPE_FALLBACK_SECONDS",
        "CONTACT_EXT_DEPTH",
        "CONTACT_EXT_TOL",
        "HEXPIPE_CONTACT_EXT",
        "HEXPIPE_PP_EDGEEXT",
        "HEXPIPE_PP_REGIONS",
        "HEXPIPE_PP_TBT",
        "HEXPIPE_PP_TOL",
        "HEXPIPE_REFINE_PASS",
        "CAE_ALL_BODIES",
    ),
    "dead or off paths (minimise, station chords, tools phase, global fuse, old modes)": (
        "CAE_MINIMISE",
        "CAE_MIN_PASSES",
        "CAE_MIN_SECONDS",
        "CAE_DROP_STATION_CHORDS",
        "CAE_TOOLS",
        "CAE_TOOL_SNAP",
        "CAE_TOOL_SNAP_REACH",
        "CAE_FUSE",
        "CAE_PAR",
        "CAE_CANON",
        "HEXPIPE_PARTITION",
        "HEXPIPE_STOP",
        "HEXPIPE_CAE",
        "HEXPIPE_TOPOSWEEP",
        "HEXPIPE_CUTTER_EXTEND",
        "HEXPIPE_NO_STRETCH",
        "HEXPIPE_GRID_CLOSEST",
        "RC_MICRO_SNAP",
        "RC_MICRO_HEAL",
        "RC_MICRO_DEBUG",
        "RC_VERTEX_INSERT",
        "RC_CUTTER_SNAP",
        "TOPO_CAP_RETRY",
        "TOPO_CAP_SMART_SMOOTH",
        "TOPO_CELL_RETRY_LONG",
    ),
    "no effect on the reconstructed input (checked A/B)": ("CAE_CONDITION", "CAE_TOL_TRACK"),
    "debug switches": (
        "CAE_CHECK_EACH",
        "CAE_IMPRINT_DEBUG",
        "CAE_PAR_KEEP",
        "CAE_PAR_ONLY",
        "CAE_PAR_STOP",
        "CAE_FILL_TRACE",
        "HEXPIPE_DEBUG",
        "HEXPIPE_GMSH_VERBOSE",
        "RC_DUMP_BUILT",
        "TOPO_DEBUG_CELL",
        "TOPO_FAIL_DIAG",
    ),
}

_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off", "")


def _strip_optional(tp):
    if typing.get_origin(tp) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        return args[0], True
    return tp, False


def _parse(tp, raw: str, name: str):
    base, optional = _strip_optional(tp)
    text = raw.strip()
    if optional and text in ("", "none", "None"):
        return None
    if base is bool:
        low = text.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise ValueError(f"{name}={raw!r}: not a boolean")
    if base is int:
        return int(float(text)) if text not in ("",) else 0
    if base is float:
        return float(text)
    if typing.get_origin(base) is tuple:
        if text.startswith("["):
            return tuple(json.loads(text))
        return tuple(s.strip() for s in text.split(",") if s.strip())
    return text


def _check_literal(obj, name: str) -> None:
    allowed = typing.get_args(typing.get_type_hints(type(obj))[name])
    if getattr(obj, name) not in allowed:
        raise ValueError(f"{type(obj).__name__}.{name}={getattr(obj, name)!r}: one of {list(allowed)}")


def _coerce(tp, value):
    base, optional = _strip_optional(tp)
    if value is None:
        if optional:
            return None
        raise ValueError("None for a required value")
    if base is bool:
        return bool(value)
    if base is int:
        return int(value)
    if base is float:
        return float(value)
    if typing.get_origin(base) is tuple:
        return tuple(value)
    return value


@dataclass(frozen=True)
class HexPipeConfig:
    """Every setting of one run; the defaults are the reference run's."""

    kernel: KernelConfig = field(default_factory=KernelConfig)
    reconstruct: ReconstructConfig = field(default_factory=ReconstructConfig)
    adjust: AdjustConfig = field(default_factory=AdjustConfig)
    partition: PartitionConfig = field(default_factory=PartitionConfig)
    conform: ConformConfig = field(default_factory=ConformConfig)
    classify: ClassifyConfig = field(default_factory=ClassifyConfig)
    mesh: MeshConfig = field(default_factory=MeshConfig)
    refine: RefineConfig = field(default_factory=RefineConfig)
    report: ReportConfig = field(default_factory=ReportConfig)

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return {
            sec: {f.name: _plain(getattr(getattr(self, sec), f.name)) for f in fields(cls)}
            for sec, cls in SECTIONS.items()
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Mapping[str, Any]]) -> HexPipeConfig:
        """Build from a (partial) nested dict; unknown sections or keys raise."""
        unknown = set(data) - set(SECTIONS)
        if unknown:
            raise KeyError(f"unknown config sections: {sorted(unknown)}")
        parts = {}
        for sec, sec_cls in SECTIONS.items():
            values = dict(data.get(sec) or {})
            hints = typing.get_type_hints(sec_cls)
            bad = set(values) - set(hints)
            if bad:
                raise KeyError(f"unknown {sec} keys: {sorted(bad)}")
            parts[sec] = sec_cls(**{k: _coerce(hints[k], v) for k, v in values.items()})
        return cls(**parts)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, base: HexPipeConfig | None = None) -> HexPipeConfig:
        """The config with the legacy env switches applied on top of ``base`` (default: the defaults)."""
        env = os.environ if environ is None else environ
        base = base or cls()
        changes: dict[str, dict[str, Any]] = {}
        hints = {sec: typing.get_type_hints(c) for sec, c in SECTIONS.items()}
        for name, (sec, key) in LEGACY_ENV.items():
            if name in env:
                changes.setdefault(sec, {})[key] = _parse(hints[sec][key], env[name], name)
        return base.replace(**changes)

    def replace(self, **sections: Mapping[str, Any]) -> HexPipeConfig:
        """A copy with ``section={field: value}`` changes."""
        new = {}
        for sec, values in sections.items():
            if sec not in SECTIONS:
                raise KeyError(f"unknown config section {sec!r}")
            new[sec] = dataclasses.replace(getattr(self, sec), **values)
        return dataclasses.replace(self, **new)


def _plain(v):
    return list(v) if isinstance(v, tuple) else v


__all__ = [
    "HexPipeConfig",
    "KernelConfig",
    "ReconstructConfig",
    "PartitionConfig",
    "ConformConfig",
    "ClassifyConfig",
    "MeshConfig",
    "RefineConfig",
    "ReportConfig",
    "LEGACY_ENV",
    "DROPPED_ENV",
    "SECTIONS",
]
