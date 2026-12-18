"""The partition scheduler: the bodies' jobs in a process pool, phase by phase.

The state is ``{body: its cells as one BREP text}``. Each phase runs one job per body in a worker
(the kernel is rebuilt there from the backend's name; shapes travel as BREP text), and the results
are taken in body-name order, so the run is deterministic whatever the pool's timing:

1. ``fuse`` (not on a continued run): every body imprinted by its neighbours (fuzzy), overlaps
   given to the better-ranked body;
2. ``journal``: the journal's extend-face planes and plane cuts, then an imprint of the bodies cut;
3. ``sweep`` rounds (``partition.sweep_rounds``): per body the solid levels, the mesher's refine
   proposals, the mirror twin's cuts, the sweep and mesher loops; after each round an imprint of the
   bodies cut and their neighbours; only those sweep again. Small bodies (``partition.small_plate``)
   get at most ``partition.small_plate_cuts`` optional cuts over all rounds;
4. the mirror twins take the last round's cuts.

A worker that fails or runs over ``partition.worker_seconds`` leaves its body as it was (recorded in
``stats["par_failed"]``); a result without cells is refused. ``procs`` <= 1, or a pool that cannot
start, runs the jobs in this process, in the same order.

The body rank (:func:`rank_bodies`) decides who keeps an overlap. It is geometric: the larger body
first by volume at 3 significant digits, then by its box and centre at 1 mm, then the name -- so
two bodies of nearly the same volume keep their order when the inputs move by microns.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field

import numpy as np

from ..conform.imprint import ImprintJob, run_imprint
from ..geom.facade import Kernel
from .plate_job import PlateJob, run_plate_job
from .split import ALGORITHM_FIELD, ALGORITHMS

#: Cut algorithms that count against a small body's cap (the optional arc / side / cap cuts).
OPTIONAL_CUTS = (ALGORITHMS["arc"], ALGORITHMS["side_face"], ALGORITHMS["cap_imprint"])

_W: dict = {}


def _init_worker(backend: str, cfg) -> None:
    _W["kernel"] = Kernel(backend)
    _W["cfg"] = cfg


def _work(task):
    kind, job = task
    t0 = time.perf_counter()
    try:
        if kind == "imprint":
            res = run_imprint(job, _W["kernel"], _W["cfg"])
        else:
            res = run_plate_job(job, _W["kernel"], _W["cfg"])
        return res, None, round(time.perf_counter() - t0, 2)
    except Exception as exc:  # noqa: BLE001 - a failed job leaves its body as it was, recorded
        return None, f"{type(exc).__name__}: {exc}"[:300], round(time.perf_counter() - t0, 2)


def _sig(x: float, digits: int) -> float:
    return float(f"{x:.{digits}g}")


def rank_bodies(kernel: Kernel, bodies: dict) -> dict[str, int]:
    """``{body: rank}`` (0 = best): larger volume first at 3 significant digits, then the larger box
    diagonal, then the centre (x, y, z), both at 1 mm, then the name. ``bodies``: ``{name: cells text or
    shapes}``."""
    keys = {}
    for s, cs in bodies.items():
        shapes = kernel.cells_from_brep(cs) if isinstance(cs, str) else list(cs)
        mp = kernel.mass_props(shapes)
        v = float(np.sum(mp.volumes))
        c = (mp.centroids * mp.volumes[:, None]).sum(0) / v if v > 0 else np.zeros(3)
        B = np.asarray(mp.bboxes, float)
        diag = float(np.linalg.norm(B[:, 3:].max(0) - B[:, :3].min(0)))
        keys[s] = (-_sig(v, 3), -round(diag, 3), *(round(float(x), 3) for x in c), s)
    return {s: i for i, s in enumerate(sorted(bodies, key=lambda s: keys[s]))}


@dataclass
class PartitionRun:
    """The scheduler's result: ``cells`` ``{body: cells text}``, ``bbox``/``count``/``volume`` per
    body, the run's ``stats`` and the body ``rank``."""

    cells: dict
    bbox: dict
    count: dict
    volume: dict
    stats: dict
    rank: dict
    seconds: float = 0.0
    phase_seconds: dict = field(default_factory=dict)


class _Pool:
    def __init__(self, kernel: Kernel, cfg, procs: int):
        self.kernel, self.cfg, self.procs = kernel, cfg, procs
        self.ex = None
        if procs > 1:
            try:
                import multiprocessing as mp

                self.ex = ProcessPoolExecutor(procs, mp.get_context("spawn"), _init_worker, (kernel.name, cfg))
            except Exception:  # noqa: BLE001 - no pool: this process
                self.ex = None

    def run(self, kind: str, jobs: dict) -> dict:
        """``{body: (result | None, error | None, seconds)}`` in body-name order."""
        names = sorted(jobs)
        if self.ex is None:
            _W.update(kernel=self.kernel, cfg=self.cfg)
            return {s: _work((kind, jobs[s])) for s in names}
        futs = {s: self.ex.submit(_work, (kind, jobs[s])) for s in names}
        out = {}
        budget = float(self.cfg.partition.worker_seconds)
        t0 = time.perf_counter()
        for s in names:
            left = max(1.0, budget - (time.perf_counter() - t0)) if budget > 0 else None
            try:
                out[s] = futs[s].result(timeout=left)
            except FutureTimeout:
                out[s] = (None, f"budget {budget:.0f} s exceeded", budget)
            except Exception as exc:  # noqa: BLE001 - a dead worker: the body keeps its cells, recorded
                out[s] = (None, f"worker: {type(exc).__name__}: {exc}"[:300], 0.0)
        return out

    def close(self):
        if self.ex is not None:
            self.ex.shutdown(wait=True, cancel_futures=True)


def default_procs(cfg) -> int:
    p = cfg.partition.procs
    return int(p) if p else max(2, min(24, (os.cpu_count() or 4) // 2))


def partition(
    bodies: dict,
    kernel: "Kernel | str | None" = None,
    cfg=None,
    *,
    dirs: dict | None = None,
    rank: dict | None = None,
    fuzzy: float | None = None,
    tol: float = 1e-5,
    planes: list | None = None,
    plane_cuts: list | None = None,
    removed: list | None = None,
    mirror_pairs: list | None = None,
    refine: dict | None = None,
    start: bool = False,
    fresh: bool = False,
    vetoed: list | None = None,
    procs: int | None = None,
    pool: _Pool | None = None,
) -> PartitionRun:
    """Partition ``bodies`` (``{name: cells BREP text}``). ``dirs``: the sweep direction per body
    (None: a solid without one); ``rank``: the body rank (default :func:`rank_bodies`); ``fuzzy``: the
    fuse's fuzzy value (default ``conform.fuzzy``); ``start``: the cells are a finished partition
    (no fuse; the journal only when ``fresh``); ``refine``: ``{body: the mesher's cut proposals}``
    (with ``start``: only those bodies sweep, their twins follow); ``vetoed``: the journal's
    ``skip_crevice`` locators."""
    from ..config import HexPipeConfig

    cfg = cfg or HexPipeConfig()
    kernel = kernel if isinstance(kernel, Kernel) else Kernel(kernel)
    pc = cfg.partition
    t_start = time.perf_counter()
    dirs = dict(dirs or {})
    fuzzy = cfg.conform.fuzzy if fuzzy is None else float(fuzzy)
    fz_imprint = fuzzy if cfg.conform.imprint_fuzzy is None else float(cfg.conform.imprint_fuzzy)
    removed, vetoed = list(removed or []), list(vetoed or [])
    rank = dict(rank) if rank else rank_bodies(kernel, bodies)
    st: dict = {"rank": dict(rank)}
    ph = st.setdefault("phase_seconds", {})
    state = {}
    for s, text in bodies.items():
        mp = kernel.mass_props(kernel.cells_from_brep(text))
        B = np.asarray(mp.bboxes, float)
        state[s] = {
            "cells": text,
            "bbox": np.concatenate([B[:, :3].min(0), B[:, 3:].max(0)]),
            "count": len(B),
            "volume": float(np.sum(mp.volumes)),
        }
    cut: set = set()
    nofill: dict = {}
    retry: dict = {}
    owns_pool = pool is None
    if owns_pool:
        pool = _Pool(kernel, cfg, default_procs(cfg) if procs is None else int(procs))

    def take(res: dict, phase: str):
        _merge_stats(st, res, phase)
        for s, (r, err, _sec) in res.items():
            if r is None:
                continue
            n_out = r.cells_out if phase in ("fuse", "imprint") else len(r.cells)
            n_in = r.cells_in if phase in ("fuse", "imprint") else state[s]["count"]
            if phase in ("journal", "sweep") and n_out != n_in:
                cut.add(s)
            if n_out == 0 and state[s]["count"]:
                st.setdefault("refused_empty", []).append([s, phase])  # (no cells: the body keeps its state)
                continue
            if phase in ("fuse", "imprint"):
                state[s] = {"cells": r.cells, "bbox": np.asarray(r.bbox, float), "count": n_out, "volume": r.volume_out}
            else:
                mp = kernel.mass_props(kernel.cells_from_brep(r.brep))
                B = np.asarray(mp.bboxes, float)
                state[s] = {
                    "cells": r.brep,
                    "bbox": np.concatenate([B[:, :3].min(0), B[:, 3:].max(0)]),
                    "count": n_out,
                    "volume": r.volume_out,
                }

    def imprint(key: str, phase: str = "imprint", fz: float | None = None, changed: set | None = None) -> dict:
        t = time.perf_counter()
        fz = fz_imprint if fz is None else fz
        jobs = {}
        for s in sorted(state):
            bb = state[s]["bbox"]
            nbs = [
                (rank[o], o, state[o]["cells"])
                for o in sorted(state)
                if o != s
                and (changed is None or s in changed or o in changed or o in retry.get(s, ()))
                and not (np.any(state[o]["bbox"][:3] > bb[3:] + 1e-4) or np.any(state[o]["bbox"][3:] < bb[:3] - 1e-4))
            ]
            if nbs or phase == "fuse":
                jobs[s] = ImprintJob(
                    s, state[s]["cells"], nbs, rank[s], phase, fz, fuzzy, sorted(nofill.get(s, ())), vetoed
                )
        res = pool.run("imprint", jobs)
        info = {}
        for s, (r, _e, _sec) in res.items():
            if r is None:
                continue
            for f_ in r.stats.get("sketch_fills") or []:  # (a pair whose fill did not help is not filled again)
                if not f_.get("fixed") and len(f_.get("bodies") or []) == 2:
                    nofill.setdefault(s, set()).add(f_["bodies"][1])
            info[s] = r.stats.get("imprint")
        take(res, phase)
        for s, i in info.items():  # (a failed pair is tried again at the next imprint, whatever was cut)
            retry[s] = set((i or {}).get("failed") or [])
        st.setdefault("imprints", []).append(
            {
                "after": key,
                "bodies": len(jobs),
                "cell_count_changed": {s: i["cells"] for s, i in info.items() if i and i["cells"][0] != i["cells"][1]},
                "fuzzy_pairs": {s: i["fuzzy_pairs"] for s, i in info.items() if i and i.get("fuzzy_pairs")},
                "failed_pairs": {s: i["failed"] for s, i in info.items() if i and i.get("failed")},
                "failed_workers": sorted(s for s, (r, e, _) in res.items() if e),
                "open_cells": {s: i["open_cells"] for s, i in info.items() if i and i.get("open_cells")},
                "overlap_given": round(sum(i.get("overlap_given", 0.0) for i in info.values() if i), 9),
                "seconds": round(time.perf_counter() - t, 2),
            }
        )

        def _changed(r) -> bool:
            ii = (r.stats or {}).get("imprint") or {}
            cells_ = ii.get("cells")
            faces_ = ii.get("faces")
            edges_ = ii.get("edges")
            if cells_ and cells_[0] != cells_[1]:
                return True
            if faces_ and faces_[0] != faces_[1]:
                return True
            if edges_ and edges_[0] != edges_[1]:
                return True
            return bool(ii.get("overlap_given", 0.0) or ii.get("sketch_filled"))

        return {s: r for s, (r, _e, _sec) in res.items() if r is not None and _changed(r)}

    def dirof(s):
        return None if dirs.get(s) is None else tuple(float(x) for x in dirs[s])

    # mirror twins: each takes the other's cuts, mirrored
    from .rules.mirror import mirror_cut

    twin, pending = {}, {}
    for m in mirror_pairs or []:
        if pc.mirror and m["a"] in state and m["b"] in state:
            twin[m["a"]] = (m["b"], m["axis"], m["c"])
            twin[m["b"]] = (m["a"], m["axis"], m["c"])
    ncut = [0]

    def queue_mirror():
        cs = st.get("cuts") or []
        for c in cs[ncut[0] :]:
            s = c.get("plate")
            # (a planned cap cut is one of several rectangles that divide a cell only together: the twin
            # plans its own)
            if s in twin and c.get(ALGORITHM_FIELD) not in (ALGORITHMS["mirror"], ALGORITHMS["cap_plan"]):
                o, ax, cc = twin[s]
                pending.setdefault(o, []).append(mirror_cut(c, ax, cc, o))
        ncut[0] = len(cs)

    def capped(s, cuts, left, small):
        """A small body's refine proposals count against its cap (the most valuable first)."""
        if not cuts or (state[s]["volume"] or 1.0) >= small or s in twin:
            return cuts
        keep = sorted(cuts, key=lambda c: (c.get("confidence") == "low", c.get("priority", 0)))[: max(0, left)]
        if len(keep) < len(cuts):
            st.setdefault("refine_capped", {})[s] = [len(cuts), len(keep)]
        return keep or None

    refine = {s: list(v) for s, v in (refine or {}).items() if s in state} if start else {}
    try:
        if not start:
            t = time.perf_counter()
            imprint("inputs", "fuse", fuzzy)
            ph["fuse"] = round(time.perf_counter() - t, 2)
            st["fused_cells"] = sum(v["count"] for v in state.values())
            st["fused_volume"] = round(sum(v["volume"] for v in state.values()), 6)
        cut.clear()
        if (planes or plane_cuts) and (not start or fresh):
            t = time.perf_counter()
            jobs = {
                s: PlateJob(
                    s,
                    [state[s]["cells"]],
                    dirof(s),
                    tol,
                    removed,
                    "journal",
                    planes=list(planes or []),
                    plane_cuts=list(plane_cuts or []),
                )
                for s in state
            }
            n0 = len(st.get("cuts") or [])
            take(pool.run("plate", jobs), "journal")
            ph["journal"] = round(time.perf_counter() - t, 2)
            if len(st.get("cuts") or []) > n0:
                imprint("journal", changed=set(cut))
            cut.clear()
        if (not start or fresh) and pc.plate_envelope_cuts:
            from .rules.plate_envelope import apply_plate_envelope_cuts

            t = time.perf_counter()
            cur_bodies = {s: v["cells"] for s, v in state.items()}
            env_bodies, env_changed, env_st = apply_plate_envelope_cuts(kernel, cur_bodies, dirs, cfg)
            for s in sorted(env_changed):
                shs_s = kernel.cells_from_brep(env_bodies[s])
                if not shs_s:
                    continue
                mp = kernel.mass_props(shs_s)
                B = np.asarray(mp.bboxes, float)
                state[s] = {
                    "cells": env_bodies[s],
                    "bbox": np.concatenate([B[:, :3].min(0), B[:, 3:].max(0)]),
                    "count": len(B),
                    "volume": float(np.sum(mp.volumes)),
                }
            for c_rec in env_st.pop("records", ()):
                c_rec = dict(c_rec, id=len(st.setdefault("cuts", [])))
                st["cuts"].append(c_rec)
            env_st["seconds"] = round(time.perf_counter() - t, 2)
            st["plate_envelope"] = env_st
            ph["plate_envelope"] = env_st["seconds"]
            if env_changed:
                imprint("plate_envelope", changed=set(env_changed))
        if pc.sweeploop:
            t = time.perf_counter()
            used = 0
            need = set(refine) if refine else None
            last = {}
            for rd in range(pc.sweep_rounds):
                if pc.budget_seconds and time.perf_counter() - t_start > pc.budget_seconds:
                    st["budget_stop"] = f"sweep round {rd} not started"
                    break
                n0 = (st.get("sweep_loop") or {}).get("cuts", 0)
                queue_mirror()
                opt = {}
                for c in st.get("cuts") or []:
                    a = str(c.get(ALGORITHM_FIELD))
                    if a in OPTIONAL_CUTS or a.startswith(ALGORITHMS["refine"] + ".mesh_"):
                        opt[c.get("plate")] = opt.get(c.get("plate"), 0) + 1
                small, small_cuts = pc.small_plate, pc.small_plate_cuts
                jobs = {}
                for s in sorted(state):
                    if dirof(s) is not None and (need is None or s in need or s in pending):
                        is_small = (state[s]["volume"] or 1.0) < small and s not in twin
                        jobs[s] = PlateJob(
                            s,
                            [state[s]["cells"]],
                            dirof(s),
                            tol,
                            removed,
                            "sweep",
                            refine_cuts=capped(s, refine.pop(s, None), small_cuts - opt.get(s, 0), small) or [],
                            mirror_cuts=pending.pop(s, None) or [],
                            opt_budget=max(0, small_cuts - opt.get(s, 0)) if is_small else -1,
                        )
                    elif dirof(s) is None and pc.solid_levels and (need is None or s in need):
                        jobs[s] = PlateJob(
                            s,
                            [state[s]["cells"]],
                            None,
                            tol,
                            removed,
                            "sweep",
                            refine_cuts=(refine.pop(s, None) or []) if pc.solid_refine else [],
                            solid_levels=True,
                        )
                res = pool.run("plate", jobs)
                take(res, "sweep")
                queue_mirror()
                last.update(res)
                used = rd + 1
                n1 = (st.get("sweep_loop") or {}).get("cuts", 0)
                if n1 == n0:
                    if cut:
                        imprint(f"sweep round {rd}", changed=set(cut))
                        cut.clear()
                    break
                need = set(cut)
                need |= set(imprint(f"sweep round {rd}", changed=set(cut)))
                if not pc.sweep_dirty:
                    need = None
                cut.clear()
            if pending:  # (a stopped loop: the twins still take the last round's cuts)
                jobs = {
                    s: PlateJob(
                        s,
                        [state[s]["cells"]],
                        dirof(s),
                        tol,
                        removed,
                        "sweep",
                        mirror_cuts=pending.pop(s),
                        mirror_only=True,
                    )
                    for s in sorted(pending)
                    if dirof(s) is not None
                }
                take(pool.run("plate", jobs), "sweep")
                ncut[0] = len(st.get("cuts") or [])
                imprint("mirror", changed=set(cut))
                cut.clear()
            ss = st.setdefault("sweep_loop", {"cuts": 0, "tried": 0, "thin_rejects": 0})
            lo = [((r.stats if r is not None else {}).get("sweep_loop") or {}) for r, _e, _s in last.values()]
            ss.update(
                rounds=used,
                leftovers=sum(o.get("leftovers", 0) for o in lo),
                leftover_volume=round(sum(o.get("leftover_volume", 0.0) for o in lo), 6),
                seconds=round(time.perf_counter() - t, 2),
            )
            ph["sweep"] = ss["seconds"]
    finally:
        if owns_pool:
            pool.close()
    return PartitionRun(
        {s: v["cells"] for s, v in state.items()},
        {s: v["bbox"].tolist() for s, v in state.items()},
        {s: v["count"] for s, v in state.items()},
        {s: v["volume"] for s, v in state.items()},
        st,
        rank,
        round(time.perf_counter() - t_start, 2),
        dict(ph),
    )


_SUM = ("splits", "splits_refused", "volume_lost")


def _merge_stats(st: dict, results: dict, phase: str) -> None:
    """Fold the workers' stats into the run's, in body-name order (cut ids follow that order)."""
    for s in sorted(results):
        r, err, sec = results[s]
        if err:
            st.setdefault("par_failed", []).append({"plate": s, "phase": phase, "why": err[:300], "seconds": sec})
        if r is None:
            continue
        w = r.stats or {}
        for k in ("sliver_cells", "sketch_fills", "conform", "volume_lost"):
            if w.get(k):
                st.setdefault(k, []).extend(w[k])
        for c in w.get("cuts") or []:
            c = dict(c, id=len(st.setdefault("cuts", [])))
            st["cuts"].append(c)
        if phase == "sweep":
            o = w.get("sweep_loop") or {}
            ss = st.setdefault("sweep_loop", {"cuts": 0, "tried": 0, "thin_rejects": 0})
            for k in (
                "cuts",
                "tried",
                "thin_rejects",
                "arc_cuts",
                "cusp_cuts",
                "side_cuts",
                "cap_cuts",
                "mirror_cuts",
                "refine_cuts",
            ):
                if k in o:
                    ss[k] = ss.get(k, 0) + o[k]
            ml = w.get("mesher_loop")
            if ml:
                m = st.setdefault("mesher_loop", {})
                for k in ("cuts", "side_cuts", "cap_cuts", "tried"):
                    m[k] = m.get(k, 0) + ml.get(k, 0)
            for key, fields in (
                ("refine", ("asked", "cuts", "already", "no_cell", "refused", "small")),
                ("mirror", ("asked", "cuts", "already", "no_cell", "refused")),
                ("cap_plan", ("cells", "cuts", "pieces", "edges", "curved", "mismatch", "refused")),
            ):
                if w.get(key):
                    acc = st.setdefault(key, {f: 0 for f in fields})
                    for f in fields:
                        acc[f] += w[key].get(f, 0)
            if w.get("solid_levels"):
                st.setdefault("solid_levels", {})[s] = w["solid_levels"]
