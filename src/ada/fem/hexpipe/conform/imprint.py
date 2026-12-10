"""The fuse and the local imprint of one body's cells with its neighbours' cells.

A body's cells live in a PartitionState; its neighbours come as BREP text with their rank (the
lower rank is the better body: an overlap piece goes to it).

* phase ``"fuse"`` (the first conformity of the inputs): all neighbours in one general fuse,
  adopted when it keeps the volume (fuzzy value first, then exact, then wide); else one neighbour
  at a time, taking the first value (exact, 1e-6, the fuzzy values) whose pieces SHARE a face with
  the neighbour's, then the sketch fill when a fuzzy value blew the tolerances up, then the exact
  fragment as it is;
* phase ``"imprint"`` (after cuts): local, one neighbour at a time. The body's cells the
  neighbour's cells touch, plus their face neighbours, are fused with them on copies at each value
  (exact, the fuzzy value, wide); the first result that shares a face is taken (else the first
  good one), and the same fuse is then run on the cells themselves. When nothing kept the volume:
  an imprint of the neighbour's FACES (the same cell count, the volume kept), then the sketch fill.

A result is good when its pieces have positive volumes, keep the volume within
``rtol x V + fuzzy x area``, have closed shells, and carry no tolerance above
``partition.tol_accept`` and 1.5 x the cells' own. After the imprint, micro cells are merged or
removed (:func:`.slivers.remove_micro_cells`). Every change is recorded in ``stats["conform"]``
with its algorithm id.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from ..geom.facade import Kernel
from . import ALGORITHM_FIELD, ALGORITHMS
from .slivers import bbox, contact_region, remove_micro_cells, sketch_fill


@dataclass
class ImprintJob:
    """``cells``: the body's cells as one BREP text (:meth:`Kernel.cells_to_brep`);
    ``neighbours``: ``[(rank, name, cells text)]``; ``fuzzy``: the phase's first fuzzy value (the
    fuse's), ``fuzzy2``: the run's fuzzy value (the imprint's); ``no_fill``: neighbours whose sketch
    fill did not help before; ``vetoed``: the journal's ``skip_crevice`` locators."""

    body: str
    cells: str
    neighbours: list = field(default_factory=list)
    rank: int = 0
    phase: str = "imprint"
    fuzzy: float = 0.0
    fuzzy2: float = 0.0
    no_fill: list = field(default_factory=list)
    vetoed: list = field(default_factory=list)


@dataclass
class ImprintResult:
    body: str
    cells: str  # one BREP text, the cells in id order
    stats: dict
    cells_in: int
    cells_out: int
    volume_in: float
    volume_out: float
    bbox: list
    seconds: float


def tol_blown(kernel: Kernel, pieces: list, before: list, limit: float) -> float:
    """A fuzzy fuse can leave tolerances of fractions of a millimetre on its pieces, and every later
    boolean on them loses or misplaces volume: the largest piece tolerance when it is above ``limit``
    and 1.5 x the cells' own, else 0."""
    if limit <= 0:
        return 0.0
    bk = kernel.backend
    t1 = max((bk.max_tolerance(x) for x in pieces), default=0.0)
    if t1 <= limit:
        return 0.0
    t0 = max((bk.max_tolerance(x) for x in before), default=0.0)
    return t1 if t1 > 1.5 * t0 else 0.0


def _fuse(kernel: Kernel, args: list, f: float):
    fr = kernel.backend.fragment(args, f)
    return fr.pieces, [fr.image_ids(i) for i in range(len(args))]


class _ImprintDiverged(RuntimeError):
    """Raised when the real imprint diverges from its validated copy trial."""


def _hit(a, b, pad=1e-4) -> bool:
    return not (np.any(a[:3] > b[3:] + pad) or np.any(a[3:] < b[:3] - pad))


class _Imprint:
    def __init__(self, job: ImprintJob, kernel: Kernel, cfg):
        self.job, self.k, self.cfg = job, kernel, cfg
        self.bk = kernel.backend
        self.st: dict = {}
        self.state = self.bk.partition_state(kernel.cells_from_brep(job.cells), 0.0)
        self.own = self.state.ids()
        f, f2, wide = float(job.fuzzy or 0.0), float(job.fuzzy2 or 0.0), cfg.conform.fuzzy_wide
        self.fzs = list(dict.fromkeys([f, 0.0, wide * f] if job.phase == "fuse" else [0.0, f2, wide * f2]))
        self.f2 = f2
        self.rtol = cfg.partition.vol_rtol
        self.closed = cfg.kernel.closed_check
        self.area = self.state.face_area([])
        self.info = {"cells": [len(self.own), None], "fuzzy": None, "failed": [], "overlap_given": 0.0}

    # ---- helpers
    def slack(self, f, v):
        return self.rtol * v + max(f, 1e-6) * self.area

    def blown(self, pieces, before) -> float:
        return tol_blown(self.k, pieces, before, self.cfg.partition.tol_accept)

    def record(self, kind: str, nb: str, **kw):
        self.st.setdefault("conform", []).append(
            {
                "kind": kind,
                ALGORITHM_FIELD: ALGORITHMS[kind],
                "bodies": [self.job.body, nb],
                "phase": self.job.phase,
                **kw,
            }
        )

    def fill(self, nm, objs, nb_shapes, before) -> "tuple[list, list, float] | None":
        """The sketch fill of a failed pair, then the fragment again on the filled cells. Returns (ids
        replaced, new ids, overlap volume given away) or None; the record goes to st["sketch_fills"]."""
        cc = self.cfg.conform
        if not cc.sketch_fill or nm in self.job.no_fill or nm in self.info.setdefault("sketch_tried", []):
            return None
        self.info["sketch_tried"].append(nm)
        ps, bk = self.state, self.bk
        reg = contact_region(self.k, [ps.shape(t) for t in objs], nb_shapes)
        if reg is None:
            return None
        pad = cc.fill_pad + 4e-3
        lo, hi = reg[0] - pad, reg[1] + pad
        curset = set(self.cur)
        objs2 = sorted(
            set(objs)
            | {
                t
                for t in self.cur
                if not (np.any(np.asarray(ps.bbox(t))[:3] > hi) or np.any(np.asarray(ps.bbox(t))[3:] < lo))
            }
        )
        na, nn, rec = sketch_fill(
            self.k,
            [ps.shape(t) for t in objs2],
            list(nb_shapes),
            not before,
            cc,
            (self.job.body, nm),
            self.job.vetoed,
            self.job.phase,
        )
        rec["fixed"] = False
        self.st.setdefault("sketch_fills", []).append(rec)
        if na is None:
            return None
        o2 = set(objs2)
        ring = sorted({v for t in objs2 for v in ps.neighbours(t) if v in curset and v not in o2})
        own_args = list(na) + [ps.shape(t) for t in ring]
        vnew = sum(bk.volume(x) for x in own_args)
        args = (list(nn) if before else []) + own_args + ([] if before else list(nn))
        i0 = len(nn) if before else 0
        i1 = i0 + len(own_args)
        best, why = None, []
        for f_ in self.fzs:
            try:
                shp, ims = _fuse(self.k, bk.copy_shapes(args), f_)
                ks = [k for im in ims[i0:i1] for k in im]
                ms = [bk.volume(shp[k]) for k in ks]
                good = bool(ms) and min(ms) > 0 and abs(sum(ms) - vnew) <= self.slack(f_, vnew)
                opn = sum(1 for k in ks if not bk.shell_closed(shp[k])) if good else 0
                tb = self.blown([shp[k] for k in ks], own_args) if good and not opn else 0.0
                if not good or opn or tb:
                    why.append(
                        f"fz {f_:g}: {len(ms)} pieces, min {min(ms) if ms else 0:.3g}, volume {sum(ms) - vnew:+.3g}, open {opn}"
                        + (f", tolerance {tb:.3g}" if tb else "")
                    )
                    continue
                oth = {k for im in ims[:i0] + ims[i1:] for k in im}
                shared = bk.shares_face([shp[k] for k in set(ks)], [shp[k] for k in oth - set(ks)]) or bool(
                    set(ks) & oth
                )
            except Exception as exc:  # noqa: BLE001 - a kernel failure: the next value
                why.append(f"fz {f_:g}: {str(exc)[:60]}")
                continue
            if best is None:
                best = f_
            if shared:
                best = f_
                break
        if best is None:
            rec["retry"] = "; ".join(why)[:300]
            return None
        shp, ims = _fuse(self.k, args, best)
        own_ims = ims[i0:i1]
        vol_ = {k: bk.volume(shp[k]) for im in own_ims for k in im}
        if not vol_ or min(vol_.values()) <= 0 or abs(sum(vol_.values()) - vnew) > self.slack(best, vnew):
            raise RuntimeError("the fragment after the sketch fill differs from its trial: the body keeps its cells")
        better = {k for im in ims[:i0] for k in im}
        gave = sum(vol_[k] for k in dict.fromkeys(k for im in own_ims for k in im) if k in better)
        v_old = sum(ps.volume(t) for t in objs2 + ring)
        v_keep = sum(vol_[k] for k in dict.fromkeys(k for im in own_ims for k in im) if k not in better)
        if abs(v_keep - v_old) > cc.fill_max_rel * v_old:
            rec.update(
                fixed=False, retry=f"refused: the body's cells there would go from {v_old:.6g} to {v_keep:.6g} m3"
            )
            return None
        got = ps.replace(objs2 + ring, [[shp[k] for k in im if k not in better] for im in own_ims])
        rec.update(fixed=True, fuzzy=best)
        return objs2 + ring, list(dict.fromkeys(t for v in got for t in v)), gave

    def try_fill(self, nm, objs, nb_shapes, before) -> bool:
        r = self.fill(nm, objs, nb_shapes, before)
        if r is None:
            return False
        gone = set(r[0])
        self.cur = [t for t in self.cur if t not in gone] + r[1]
        self.info["overlap_given"] = round(self.info["overlap_given"] + r[2], 9)
        self.info.setdefault("sketch_filled", []).append(nm)
        return True

    # ---- the neighbours
    def groups(self) -> list:
        ps = self.state
        OB = np.asarray([ps.bbox(t) for t in self.own], float).reshape(-1, 6)
        bb = np.concatenate([OB[:, :3].min(0), OB[:, 3:].max(0)])
        pad = 1e-4 + max(self.fzs)
        out = []
        for rk, nm, text in self.job.neighbours:
            grp = []
            for h in self.k.cells_from_brep(text):
                cb = bbox(self.k, h)
                if np.any(cb[:3] > bb[3:] + 1e-4) or np.any(cb[3:] < bb[:3] - 1e-4):
                    continue
                if not np.any(
                    np.all(cb[None, :3] <= OB[:, 3:] + pad, axis=1) & np.all(cb[None, 3:] >= OB[:, :3] - pad, axis=1)
                ):
                    continue
                grp.append((h, cb))
            if grp:
                out.append((rk, nm, grp))
        out.sort(key=lambda g: g[0])
        return out

    def local(self, groups: list) -> None:
        """The local imprint: one neighbour at a time, the cells it touches plus their face neighbours."""
        ps, bk, info = self.state, self.bk, self.info
        info["fuzzy"] = "local"
        for rk, nm, grp in groups:
            G = np.array([x[1] for x in grp])
            gb = np.concatenate([G[:, :3].min(0), G[:, 3:].max(0)])
            box = {t: np.asarray(ps.bbox(t)) for t in self.cur}
            sel = [t for t in self.cur if _hit(box[t], gb) and any(_hit(box[t], b_) for b_ in G)]
            if not sel:
                continue
            S_ = np.array([box[t] for t in sel])
            gs = [x for x in grp if any(_hit(x[1], sb) for sb in S_)]
            if not gs:
                continue
            selset, curset = set(sel), set(self.cur)
            ring = sorted({v for t in sel for v in ps.neighbours(t) if v in curset and v not in selset})
            objs = sel + ring
            vob = sum(ps.volume(t) for t in objs)
            before = rk < self.job.rank
            ghs = [x[0] for x in gs]
            args = (ghs if before else []) + [ps.shape(t) for t in objs] + ([] if before else ghs)
            i0 = len(gs) if before else 0
            i1 = i0 + len(objs)
            okg = False
            trial, blown = [], False
            info.get("why", {}).pop(nm, None)
            for f_ in self.fzs:  # (trials on copies: the first value that shares a face, else the first good one)
                if trial and f_ > max(self.f2, 0.0):
                    break
                shared = False
                try:
                    shp, ims = _fuse(self.k, bk.copy_shapes(args), f_)
                    ks = [k for im in ims[i0:i1] for k in im]
                    ms = [bk.volume(shp[k]) for k in ks]
                    good = bool(ms) and min(ms) > 0 and abs(sum(ms) - vob) <= self.slack(f_, vob)
                    opn = sum(1 for k in ks if not bk.shell_closed(shp[k])) if (good and self.closed) else 0
                    tb = self.blown([shp[k] for k in ks], [ps.shape(t) for t in objs]) if good and not opn else 0.0
                    if not good or opn or tb:
                        info.setdefault("why", {}).setdefault(nm, []).append(
                            f"fz {f_:g}: {len(objs)} cells + {len(gs)} -> {len(ms)} pieces, min {min(ms) if ms else 0:.3g}, "
                            f"volume {sum(ms) - vob:+.3g}, open {opn}" + (f", tolerance {tb:.3g}" if tb else "")
                        )
                    good = good and not opn and not tb
                    blown = blown or bool(tb)
                    if good:
                        ok_ = set(ks)
                        oth = {k for im in ims[:i0] + ims[i1:] for k in im}
                        shared = bk.shares_face([shp[k] for k in ok_], [shp[k] for k in oth - ok_]) or bool(ok_ & oth)
                except Exception:  # noqa: BLE001 - a kernel failure is a bad trial
                    good = False
                if good:
                    trial.append((f_, shared))
                    if shared:
                        break
            if not self.cfg.conform.imprint_shared:
                trial = trial[:1]
            if trial and blown and not any(s2 for _, s2 in trial):
                # (the exact fragment shares no face - the bodies are microns apart - and the fuzzy value that
                # would join them blows the tolerances up: the sketch fill joins them in clean material)
                if self.try_fill(nm, [t for t in objs if ps.has(t)], ghs, before):
                    okg, trial = True, []
                    info.get("why", {}).pop(nm, None)
                    self.record("sketch_fill", nm, status="applied")
            for f_ in [next((f2 for f2, s2 in trial if s2), trial[0][0])] if trial else []:
                shp, ims = _fuse(self.k, args, f_)
                own_ims = ims[i0:i1]
                vol_ = {k: bk.volume(shp[k]) for im in own_ims for k in im}
                if not vol_ or min(vol_.values()) <= 0 or abs(sum(vol_.values()) - vob) > self.slack(f_, vob):
                    raise RuntimeError("the fragment differs from its trial: the body keeps its cells")
                better = {k for im in ims[:i0] for k in im}  # (a piece also a better-ranked neighbour's: an overlap)
                gave = sum(vol_[k] for k in dict.fromkeys(k for im in own_ims for k in im) if k in better)
                got = ps.replace(objs, [[shp[k] for k in im if k not in better] for im in own_ims])
                mine = list(dict.fromkeys(t for v in got for t in v))
                oset = set(objs)
                self.cur = [t for t in self.cur if t not in oset] + mine
                info["overlap_given"] = round(info["overlap_given"] + gave, 9)
                okg = True
                info.get("why", {}).pop(nm, None)
                self.record("imprint_fuzzy" if f_ > 0 else "imprint", nm, fuzzy=f_, cells=[len(objs), len(mine)])
                if gave > 0:
                    self.record("overlap_given", nm, volume_delta=-round(gave, 12))
                if f_ > 0:
                    info.setdefault("fuzzy_pairs", {})[nm] = f_
            if not okg and self.cfg.conform.imprint_faces:
                okg = self.face_imprint(nm, objs, gs, vob)
            if not okg and not (blown and nm in (info.get("sketch_tried") or ())):
                okg = self.try_fill(nm, [t for t in objs if ps.has(t)], ghs, before)
                if okg:
                    info.get("why", {}).pop(nm, None)
                    self.record("sketch_fill", nm, status="applied")
            if not okg:
                info["failed"].append(nm)
                self.record("imprint_failed", nm, why=list(info.get("why", {}).get(nm, []))[:4])

    def face_imprint(self, nm, objs, gs, vob) -> bool:
        """The cells fragmented with the neighbour cells' FACES near them; only a pure imprint (the same
        number of cells, the volume kept, closed shells) is taken."""
        ps, bk = self.state, self.bk
        try:
            S6 = np.array([np.asarray(ps.bbox(t)) for t in objs])
            ob = np.concatenate([S6[:, :3].min(0), S6[:, 3:].max(0)])
            fcs = [fc for x in gs for fc in bk.faces(x[0]) if _hit(bbox(self.k, fc), ob)]
            for f_ in [self.f2, 0.0] if fcs else []:
                own_ = [ps.shape(t) for t in objs]
                try:
                    shp, ims = _fuse(self.k, bk.copy_shapes(own_) + bk.copy_shapes(fcs), f_)
                except Exception:  # noqa: BLE001 - try next fuzzy value
                    continue
                ks = [k for im in ims[: len(objs)] for k in im]
                ms = [bk.volume(shp[k]) for k in ks]
                good = len(ms) == len(objs) and min(ms) > 0 and abs(sum(ms) - vob) <= self.slack(f_, vob)
                good = good and (not self.closed or all(bk.shell_closed(shp[k]) for k in ks))
                if not good:
                    continue
                shp, ims = _fuse(self.k, own_ + bk.copy_shapes(fcs), f_)
                kept = [[shp[k] for k in im] for im in ims[: len(objs)]]
                ms = [bk.volume(x) for v in kept for x in v]
                if sum(len(v) for v in kept) != len(objs) or min(ms) <= 0 or abs(sum(ms) - vob) > self.slack(f_, vob):
                    raise _ImprintDiverged("the face imprint differs from its trial: the body keeps its cells")
                got = ps.replace(objs, kept)
                oset = set(objs)
                self.cur = [t for t in self.cur if t not in oset] + list(dict.fromkeys(t for v in got for t in v))
                self.info["face_imprints"] = self.info.get("face_imprints", 0) + 1
                self.record("face_imprint", nm, fuzzy=f_)
                return True
        except _ImprintDiverged:
            raise
        except Exception:  # noqa: BLE001 - no face imprint
            pass
        return False

    def whole(self, groups: list) -> None:
        """The fuse: all neighbours in one general fuse, else one at a time."""
        ps, bk, info = self.state, self.bk, self.info
        rk_self = self.job.rank
        vcur = sum(ps.volume(t) for t in self.own)
        rf = {"blown": False}

        def run(grps, f_, vref, need_shared=False):
            bef = [x[0] for g in grps if g[0] < rk_self for x in g[2]]
            aft = [x[0] for g in grps if g[0] >= rk_self for x in g[2]]
            args = bk.copy_shapes(bef + [ps.shape(t) for t in self.cur] + aft)  # (on copies, adopted)
            i0, i1 = len(bef), len(bef) + len(self.cur)
            try:
                shp, ims = _fuse(self.k, args, f_)
            except Exception:  # noqa: BLE001 - a kernel failure: not adopted
                return None
            mine = list(dict.fromkeys(k for im in ims[i0:i1] for k in im))
            better = {k for im in ims[:i0] for k in im}
            ms = {k: bk.volume(shp[k]) for k in mine}
            vol = sum(ms.values())
            opn = [k for k in mine if not bk.shell_closed(shp[k])] if self.closed else []
            if not mine or min(ms.values()) <= 0 or abs(vol - vref) > self.slack(f_, vref):
                return None
            if min(ms.values()) < min(1e-10, 0.5 * min(ps.volume(t) for t in self.cur)):
                return None  # (a NEW piece of no volume would spoil every later fragment of the body)
            if opn:
                return None
            if self.blown([shp[k] for k in mine], [ps.shape(t) for t in self.cur]):
                rf["blown"] = True
                return None
            if need_shared:
                oth = {k for im in ims[:i0] + ims[i1:] for k in im}
                if not (
                    bk.shares_face([shp[k] for k in mine], [shp[k] for k in oth - set(mine)]) or bool(set(mine) & oth)
                ):
                    return None
            new = [ps.add(a) for a in args[i0:i1]]  # (the copies take the cells' places, numbered in cur's order)
            for t in self.cur:
                ps.remove(t)
            got = ps.replace(new, [[shp[k] for k in im if k not in better] for im in ims[i0:i1]])
            for g in grps:
                g[2][:] = []
            self.cur = list(dict.fromkeys(t for v in got for t in v))
            return vol, sum(ms[k] for k in mine if k in better)

        done = False
        for f_ in self.fzs:
            r = run(groups, f_, vcur)
            if r is not None:
                info["fuzzy"], info["overlap_given"] = f_, round(r[1], 9)
                for g in groups:
                    self.record("imprint_fuzzy" if f_ > 0 else "imprint", g[1], fuzzy=f_)
                if r[1] > 0:
                    self.record("overlap_given", ",".join(g[1] for g in groups), volume_delta=-round(r[1], 12))
                done = True
                break
            if rf["blown"]:
                break  # (the fuzzy value blows tolerances up: one neighbour at a time)
        if done:
            return
        info["fuzzy"] = "one neighbour at a time"
        fz1 = list(dict.fromkeys([0.0, 1e-6] + [x for x in self.fzs if x > 0]))
        for g in groups:
            okg = False
            rf["blown"] = False
            for f_ in fz1:
                r = run([g], f_, vcur, need_shared=True)
                if r is not None:
                    vcur = r[0] - r[1]
                    info["overlap_given"] = round(info["overlap_given"] + r[1], 9)
                    okg = True
                    self.record("imprint_fuzzy" if f_ > 0 else "imprint", g[1], fuzzy=f_)
                    if f_ > 0:
                        info.setdefault("fuzzy_pairs", {})[g[1]] = f_
                    break
            if not okg and rf["blown"] and g[2]:
                okg = self.try_fill(g[1], list(self.cur), [x[0] for x in g[2]], g[0] < rk_self)
                if okg:
                    vcur = sum(ps.volume(t) for t in self.cur)
                    g[2][:] = []
                    self.record("sketch_fill", g[1], status="applied")
            if not okg and g[2]:
                r = run([g], 0.0, vcur)
                if r is not None:
                    vcur = r[0] - r[1]
                    info["overlap_given"] = round(info["overlap_given"] + r[1], 9)
                    okg = True
                    self.record("imprint", g[1], fuzzy=0.0, shared=False)
            if not okg and g[2]:
                okg = self.try_fill(g[1], list(self.cur), [x[0] for x in g[2]], g[0] < rk_self)
                if okg:
                    vcur = sum(ps.volume(t) for t in self.cur)
                    g[2][:] = []
                    self.record("sketch_fill", g[1], status="applied")
            if not okg:
                info["failed"].append(g[1])
                self.record("imprint_failed", g[1])

    def run(self) -> ImprintResult:
        t0 = time.perf_counter()
        ps, job = self.state, self.job
        v0 = sum(ps.volume(t) for t in self.own)
        f0 = ps.face_count([])
        e0 = sum(len(self.bk.edges(ps.shape(t))) for t in self.own)
        self.cur = list(self.own)
        groups = self.groups()
        self.info["neighbour_cells"] = sum(len(g[2]) for g in groups)
        if groups and job.phase == "imprint" and self.cfg.conform.imprint_local:
            self.local(groups)
        elif groups:
            self.whole(groups)
        if groups and self.cfg.partition.sliver_cell > 0 and (len(self.cur) > len(self.own) or job.phase == "fuse"):
            self.cur = remove_micro_cells(self.k, ps, self.cur, job.body, job.phase, self.cfg, job.vetoed, self.st)
        final = sorted(self.cur)
        vs = [ps.volume(t) for t in final]
        if any(v <= 0 for v in vs):
            raise RuntimeError("the fragment left an inverted or empty cell: the body keeps its cells")
        v1 = float(sum(vs))
        info = self.info
        info["cells"][1] = len(final)
        info["faces"] = [f0, ps.face_count(final)]
        info["edges"] = [e0, sum(len(self.bk.edges(ps.shape(t))) for t in final)]
        info["open_cells"] = sum(1 for t in final if not self.bk.shell_closed(ps.shape(t)))
        info["volume"] = [round(v0, 9), round(v1, 9)]
        self.st["imprint"] = info
        self.st["volume_change"] = round(v1 - v0, 9)
        B = np.asarray([ps.bbox(t) for t in final], float).reshape(-1, 6)
        bb = np.concatenate([B[:, :3].min(0), B[:, 3:].max(0)]).tolist() if len(B) else None
        return ImprintResult(
            job.body,
            self.k.cells_to_brep([ps.shape(t) for t in final]),
            self.st,
            len(self.own),
            len(final),
            float(v0),
            v1,
            bb,
            round(time.perf_counter() - t0, 2),
        )


def run_imprint(job: ImprintJob, kernel: "Kernel | str | None" = None, cfg=None) -> ImprintResult:
    """Imprint ``job.body``'s cells with its neighbours' (see the module doc). Raises (the caller
    keeps the old cells) when a fuse differs from its trial or leaves an empty cell."""
    from ..config import HexPipeConfig

    kernel = kernel if isinstance(kernel, Kernel) else Kernel(kernel)
    return _Imprint(job, kernel, cfg or HexPipeConfig()).run()
