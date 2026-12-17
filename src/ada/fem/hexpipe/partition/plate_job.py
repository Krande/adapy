"""One body's partition job, in one process: its cells in a PartitionState, the cut rules applied.

The job takes the cells as BREP text (as a worker receives them), runs the rules of its phase in
order, and returns the cells as BREP text with the job's records.

* phase ``"journal"``: the journal's extend-face planes, then its plane cuts;
* phase ``"sweep"``: for a body without a sweep direction that asks for them, the level cuts; the
  mesher's refine proposals; the mirror twin's cuts; then (unless ``mirror_only``) the sweep loop
  and the mesher loop along the sweep direction.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from ..geom.facade import Kernel
from .rules.cap_plan import cap_plan_cuts
from .rules.journal import extend_cuts, user_plane_cuts
from .rules.mesher_loop import mesher_loop
from .rules.mirror import apply_mirror_cuts
from .rules.refine import apply_refine_cuts
from .rules.solid_levels import solid_level_cuts
from .rules.sweep_loop import sweep_loop


@dataclass
class PlateJob:
    """``body``: the body's name; ``cells``: its cells as BREP text (one solid each, or one text
    holding them all); ``sweep_dir``: None for a body without a sweep direction; ``removed``: the
    journal's removed partition faces (no cut on them); ``refine_cuts``/``mirror_cuts``: the
    mesher's proposals and the twin's mirrored cuts; ``opt_budget``: the job's cap on the optional
    arc / side cuts (None: the config's); ``planes``/``plane_cuts``: the journal's ops."""

    body: str
    cells: list
    sweep_dir: tuple | None = None
    tol: float = 1e-5
    removed: list = field(default_factory=list)
    phase: str = "sweep"
    refine_cuts: list = field(default_factory=list)
    mirror_cuts: list = field(default_factory=list)
    mirror_only: bool = False
    solid_levels: bool = False
    opt_budget: int | None = None
    planes: list = field(default_factory=list)
    plane_cuts: list = field(default_factory=list)


@dataclass
class PlateJobResult:
    body: str
    cells: list  # BREP text per cell, in id order
    stats: dict
    volume_in: float
    volume_out: float
    seconds: float
    brep: str = ""  # all the cells as one BREP text, their shared faces shared (for the next job)


def _load(kernel: Kernel, texts: list) -> list:
    out = []
    for t in texts:
        s = kernel.backend.deserialize_brep(t)
        sol = kernel.backend.solids(s)
        out += sol if sol else [s]
    return out


def _sweep_phase(kernel, state, job: PlateJob, st: dict, cfg) -> None:
    pc = cfg.partition
    d = None if job.sweep_dir is None else np.asarray(job.sweep_dir, float)
    if job.solid_levels:
        solid_level_cuts(kernel, state, job.body, st, pc)
        sl = st.get("solid_levels") or {}
        d = np.asarray(sl["axis"], float) if sl.get("prism") and pc.solid_sweep and sl.get("axis") else None
    if job.refine_cuts:
        apply_refine_cuts(kernel, state, job.body, job.refine_cuts, st, d, cfg.refine)
    if job.mirror_cuts:
        apply_mirror_cuts(kernel, state, job.body, job.mirror_cuts, st, pc)
    if not job.mirror_only and d is not None:
        if not job.solid_levels:  # (a layered solid along its level axis: the mesher's cuts only)
            if pc.cap_plan:
                cap_plan_cuts(kernel, state, job.body, d, st, pc)
            sweep_loop(kernel, state, job.body, d, st, job.tol, pc, job.removed, job.opt_budget)
        mesher_loop(kernel, state, job.body, d, st, cfg, job.removed, job.opt_budget)
    if len(state.ids()) >= 2:
        from ..conform.slivers import merge_wafer_cells

        merge_wafer_cells(kernel, state, job.body, d, cfg, st)
    for k in ("refine", "mirror", "cap_plan"):
        if st.get(k):
            ss = st.setdefault("sweep_loop", {"cuts": 0, "tried": 0, "thin_rejects": 0})
            ss["cuts"] = ss.get("cuts", 0) + st[k]["cuts"]
            ss[f"{k}_cuts"] = st[k]["cuts"]


def run_plate_job(job: PlateJob, kernel: "Kernel | str | None" = None, cfg=None) -> PlateJobResult:
    """Run the job's rules on its cells; raise (the caller keeps the old cells) when the result
    loses volume or has a cell without volume. ``cfg``: a
    :class:`~ada.fem.hexpipe.config.HexPipeConfig` or None (defaults)."""
    from ..config import HexPipeConfig

    cfg = cfg or HexPipeConfig()
    kernel = kernel if isinstance(kernel, Kernel) else Kernel(kernel)
    t0 = time.perf_counter()
    shapes = _load(kernel, job.cells)
    state = kernel.backend.partition_state(shapes, 0.0)
    v_in = float(sum(state.volume(i) for i in state.ids()))
    st: dict = {}
    if job.phase == "journal":
        d = None if job.sweep_dir is None else np.asarray(job.sweep_dir, float)
        if job.planes:
            extend_cuts(kernel, state, job.body, job.planes, st, d, cfg.partition)
        if job.plane_cuts:
            user_plane_cuts(kernel, state, job.body, job.plane_cuts, st)
    elif job.phase == "sweep":
        _sweep_phase(kernel, state, job, st, cfg)
    else:
        raise ValueError(f"unknown plate job phase {job.phase!r}")
    st.pop("last_refusal", None)
    ids = state.ids()
    vs = [state.volume(i) for i in ids]
    v_out = float(sum(vs))
    rt = float(cfg.partition.phase_vol_rtol)
    if any(v <= 0 for v in vs) or not (-rt <= (v_out - v_in) / max(v_in, 1e-12) <= 10 * rt):
        raise RuntimeError(f"the job left bad cells (volume {v_in:.6g} -> {v_out:.6g}); the body keeps its cells")
    shapes = [state.shape(i) for i in ids]
    return PlateJobResult(
        job.body,
        kernel.to_brep(shapes),
        st,
        v_in,
        v_out,
        round(time.perf_counter() - t0, 2),
        kernel.cells_to_brep(shapes),
    )
