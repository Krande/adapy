"""The hex mesh of a partition: the topological sweep test on one virtual topology of all cells,
then the morphing sweep mesher (:mod:`.sweep_mesher`), the strict interface node check, the
quality report and the refine proposals for the refused cells (:mod:`.refusals`).

Geometry comes from the CAD backend only (``geom.facade.Kernel``): the cells' shared topology,
curve samples (``edge_samples``) and point classification. gmsh meshes the free caps.

Every decision and fallback is a record with a stable ``algorithm`` id (:data:`ALGORITHMS`):
the swept cells, the source flip, the cell retries, the free cap's recombination fallback, the
refusals by class and the refine proposals.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from ..classify.prism import _max_side_tilt, best_prism, candidate_dirs
from ..classify.topo_sweep import (
    MAX_MOVE_REL,
    SweepRule,
    _runs,
    classify_rounds,
    topo_prism,
)
from ..classify.topology import CellTopology
from ..geom.facade import POINT_ON, Kernel
from ..models import CellOutcome, Cut, CutSource, MeshReport
from .export import SECOND, raise_order, write_inp
from .gmsh_session import gmsh_session
from .quality import _EDGES, _fan_area, conformity, scaled_jacobian, skin_groups
from .refusals import refine_cuts
from .sweep_mesher import Mesher, _dist, cap_in_several_planes

#: The record field naming the algorithm behind a mesher decision (as the partition's).
ALGORITHM_FIELD = "algorithm"

#: Stable algorithm ids of the mesher's decisions and fallbacks.
ALGORITHMS = {
    "sweep": "mesh.sweep",  # a cell meshed by the morphing sweep (its source cap as classified)
    "sweep_flip": "mesh.sweep.flip",  # ... from the other cap (the first source gave distorted elements)
    "recombine_fallback": "mesh.cap.recombine_fallback",  # a free cap's quad recombination failed: gmsh's simple one
    "retry_repair": "mesh.retry.repair",  # the cell retry: its source cap repaired in the plane
    "retry_algorithm": "mesh.retry.algorithm",  # ... another cap algorithm, then repaired
    "retry_tri": "mesh.retry.tri",  # ... a triangle cap (a wedge cell)
    "retry_sharp": "mesh.retry.sharp_corner",  # ... irreducible sharp CAD corner accepted with strictly positive SJ
    "unstructured": "mesh.unstructured",  # conformal pyramid + tet fallback on a non-sweepable cell
    "refused": "mesh.refused",  # mesh.refused.<class>: a cell left unmeshed (see REFUSAL_CLASSES)
    "refine": "mesh.refine",  # mesh.refine.<source>: a cut proposed for a refused cell
}

#: The refusal classes (``mesh.refused.<class>``).
REFUSAL_CLASSES = (
    "no_direction",  # the cell has no sweep direction (a solid body)
    "topology",  # the topological sweep test failed
    "seed_cycle",  # its seed counts cannot be balanced
    "seed",  # a side face's seeds do not balance
    "quality",  # elements below the quality gate
    "caps",  # the target cap: several planes, or a neighbour's mesh not reproduced
    "nonconformal",  # removed: its mesh did not match a neighbour's node for node
    "other",
)

INTERFACE_PROBE_REL = 2e-4  # the interface check probes this x the element size off an element face


@dataclass
class MeshCell:
    """A cell as the mesher sees it: ``id`` (its index), ``body``, ``volume``, ``centroid``."""

    id: int
    body: str
    volume: float
    centroid: np.ndarray
    sweep_dir: tuple | None = None
    bbox: np.ndarray | None = None


@dataclass
class HexMesh:
    """The mesh: ``nodes`` (n, 3) with their ``node_ids``, ``blocks`` {type: (element ids, connectivity,
    cell ids)}, the ``cells``, the run's ``stats`` and its ``records`` (decisions, each with an
    ``algorithm`` id)."""

    nodes: np.ndarray
    node_ids: np.ndarray
    blocks: dict
    cells: list
    stats: dict = field(default_factory=dict)
    records: list = field(default_factory=list)

    @property
    def meshed_fraction(self) -> float:
        return float(self.stats.get("meshed_volume_fraction", 0.0))

    def report(self) -> MeshReport:
        """The typed summary: per-cell outcomes, refusals, refine proposals as cuts."""
        n_el = defaultdict(int)
        for _, (_ids, _conn, cid) in self.blocks.items():
            for c, k in zip(*np.unique(cid, return_counts=True)):
                n_el[int(c)] += int(k)
        outcome = {}
        tech = {}
        for r in self.records:
            if r.get("cell") is None:
                continue
            a = r[ALGORITHM_FIELD]
            if a.startswith(ALGORITHMS["refused"] + "."):
                outcome[r["cell"]] = (
                    "refused:" + a.rsplit(".", 1)[1],
                    r.get("why", ""),
                )
            elif a == ALGORITHMS["sweep"]:
                outcome.setdefault(r["cell"], ("meshed", ""))
                tech.setdefault(r["cell"], "sweep")
            elif a == ALGORITHMS["unstructured"]:
                outcome.setdefault(r["cell"], ("meshed", ""))
                tech.setdefault(r["cell"], "unstructured")
        cells = tuple(
            CellOutcome(
                cell=str(c.id),
                body=c.body,
                outcome=outcome.get(c.id, ("unmeshed", ""))[0],
                technique=tech.get(c.id, "sweep"),
                elements=n_el.get(c.id, 0),
                reason=str(outcome.get(c.id, ("", ""))[1])[:200],
            )
            for c in self.cells
        )
        cuts = tuple(
            Cut(
                body=str(p["plate"]),
                cell_locator=tuple(p["locator"]),
                origin=tuple(p["point"]),
                normal=tuple(p["normal"]),
                extent=None if p.get("extent") is None else (float(p["extent"]),),
                source=CutSource.REFINE,
                rule=str(p["source"]),
                priority=int(p.get("priority", 0)),
                confidence=0.5 if p.get("confidence") == "low" else 1.0,
                why=str(p.get("why", ""))[:200],
            )
            for p in self.stats.get("refine_cuts", [])
        )
        q = self.stats.get("distributions", {})
        quality = {k: float(v) for k, v in (q.get("scaled_jacobian") or {}).items()}
        return MeshReport(
            meshed_fraction=self.meshed_fraction,
            cells=cells,
            refusals=tuple(c for c in cells if c.outcome != "meshed"),
            refine_proposals=cuts,
            quality={f"scaled_jacobian_{k}": v for k, v in quality.items()},
        )


def _refusal_class(kind, defect, why) -> str:
    if kind == "quality":
        return "quality"
    if kind in ("seed", "seed_cycle"):
        return kind
    if kind in ("planes", "capnodes"):
        return "caps"
    if str(why or "").startswith("removed:"):
        return "nonconformal"
    if defect is not None or why:
        return "topology"
    return "other"


_CREASED = "target cap in several planes"


def _target_creased(vt, tp) -> bool:
    """Whether the cap the cell must be swept onto (``source_top`` fixes it) lies in several planes."""
    pr = tp.prism
    if pr is None or tp.source_top is None:
        return False
    faces = pr.bottom if tp.source_top else pr.top
    return bool(faces) and cap_in_several_planes(vt, pr, faces)


def _body_chain_pairs(vt, tp_body, tp_alt) -> list:
    """The seed equalities a cell swept in another direction keeps from its body direction: for each of its
    caps that runs between the body direction's two cap planes as a four-sided face (bottom chain, rail, top
    chain, rail), the two chains as a pair of equal count. Such a cap is then a structured strip, as it would
    be as a side face of the body direction, and not a row of quads and triangles."""
    pr = getattr(tp_body, "prism", None)
    if pr is None:
        return []
    on = []
    for faces in (pr.bottom, pr.top):
        es = set()
        for f in faces:
            vf = vt.vface.get(f)
            if vf is not None:
                es.update(e for loop in vt.loops[vt.vf_face[vf]] for e, _ in loop)
        on.append(es)
    if not on[0] or not on[1] or on[0] & on[1]:
        return []
    pairs = []
    for f in tp_alt.bottom + tp_alt.top:
        loops = vt.loops[vt.vf_face[f]]
        if len(loops) != 1:
            continue
        loop = loops[0]
        labels = ["B" if e in on[0] else "T" if e in on[1] else "R" for e, _ in loop]
        runs, _order = _runs(labels)
        if runs is None or [r[0] for r in runs] != ["B", "R", "T", "R"]:
            continue
        b, t = (tuple(int(loop[i][0]) for i in runs[k][1]) for k in (0, 2))
        if b != t and not set(b) & set(t):
            pairs.append((b, t))
    return pairs


def _load(kernel: Kernel, bodies: dict):
    """(shapes, MeshCell list) in body-name order, each body's cells in its own order."""
    shapes, cells = [], []
    for b in sorted(bodies):
        cs = bodies[b]
        if isinstance(cs, str):
            sh = kernel.cells_from_brep(cs)
        else:
            sh = [kernel.from_brep([s])[0] if isinstance(s, str) else s for s in cs]
        shapes += sh
        cells += [b] * len(sh)
    mp = kernel.mass_props(shapes) if shapes else None
    out = [
        MeshCell(
            i,
            b,
            float(mp.volumes[i]),
            np.asarray(mp.centroids[i], float),
            bbox=np.asarray(mp.bboxes[i], float),
        )
        for i, b in enumerate(cells)
    ]
    return shapes, out


def _skin(blocks: dict, pos: np.ndarray, sg: dict | None = None):
    """The mesh skin's faces: (centres (m, 3), outward unit normals (m, 3), owner cell ids (m,), skin_groups)."""
    sg = skin_groups(blocks, pos) if sg is None else sg
    C, N, O = [], [], []
    for F, own, ectr in sg.values():
        P = pos[F]
        cf = P.mean(1)
        n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
        if F.shape[1] == 4:
            n = n + np.cross(P[:, 2] - P[:, 0], P[:, 3] - P[:, 0])
        n = n / np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
        n[np.einsum("ij,ij->i", cf - ectr, n) < 0] *= -1
        C.append(cf)
        N.append(n)
        O.append(np.asarray(own, np.int64))
    if not C:
        return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, np.int64), sg
    return np.concatenate(C), np.concatenate(N), np.concatenate(O), sg


def _on_faces(topo: CellTopology, fids, eps: float, plane_tol: float = 1e-6):
    """points -> bool: on one of the topology faces ``fids`` (planar: within ``plane_tol`` of its plane;
    every face: inside its boundary's box, ``eps`` wide). The solid classifier alone also answers ON
    for a point in the plane of a face but off it (seen on OCCT 8), so the shared faces are tested too.
    """
    boxes = []
    for f in fids:
        face = topo.faces[f]
        pts = []
        for e in face.edges:
            te = topo.edges[e]
            pts += [p for p in (te.start, te.end, te.mid) if p is not None]
        if not pts:
            continue
        X = np.asarray(pts, float).reshape(-1, 3)
        ref = face.centroid if face.centroid is not None else face.point
        n = None if face.normal is None or ref is None else (np.asarray(face.normal, float), np.asarray(ref, float))
        boxes.append((X.min(0) - eps, X.max(0) + eps, n))

    def test(P):
        P = np.asarray(P, float).reshape(-1, 3)
        ok = np.zeros(len(P), bool)
        for lo, hi, n in boxes:
            m = np.all(P >= lo, axis=1) & np.all(P <= hi, axis=1)
            if n is not None:
                m &= np.abs((P - n[1]) @ n[0]) <= plane_tol
            ok |= m
        return ok

    return test


def interface_check(
    blocks,
    pos,
    meshed: dict,
    inside_of,
    eps: float,
    mode: str = "geometric",
    on_of=None,
    shared_pairs=None,
    on_shared=None,
    face_filter=None,
    cad_boxes=None,
    inside_batch=None,
    skin_fn=None,
) -> tuple[dict, dict]:
    """The strict node check after meshing; returns ({(a, b): element faces without partner}, stats).
    ``meshed``: {cell id: (bbox lo, bbox hi)}.

    ``geometric``: an element face used by one element only whose outside (``eps`` off the face) lies
    in ANOTHER meshed cell has no partner there (a crack); ``inside_of(cell id)``: points -> bool.
    ``shared_face``: only the faces two meshed cells share in the topology (``shared_pairs``) are
    checked: an element face of either cell lying on both cells' boundary (``on_of(cell id)``:
    points -> bool) has no partner; ``shared_pairs``: {(a, b): shared faces}; ``on_shared((a, b))``
    (optional): points -> bool, on one of the faces the two share. Cells whose touching faces are not
    shared in the topology (not glued) are not checked."""
    skin_res = None
    if skin_fn is not None and all(k.startswith(("hex", "wedge")) for k in blocks):
        h_blk = blocks.get("hex8") or blocks.get("hex20")
        w_blk = blocks.get("wedge6") or blocks.get("wedge15")
        h_conn = h_blk[1][:, :8] if h_blk is not None else np.zeros((0, 8), dtype=np.int64)
        h_cid = h_blk[2] if h_blk is not None else np.zeros(0, dtype=np.int64)
        w_conn = w_blk[1][:, :6] if w_blk is not None else np.zeros((0, 6), dtype=np.int64)
        w_cid = w_blk[2] if w_blk is not None else np.zeros(0, dtype=np.int64)
        skin_res = skin_fn(pos, h_conn, h_cid, w_conn, w_cid)
    if skin_res is not None:
        C = np.asarray(skin_res["centres"], dtype=np.float64).reshape(-1, 3)
        N = np.asarray(skin_res["normals"], dtype=np.float64).reshape(-1, 3)
        own = np.asarray(skin_res["owners"], dtype=np.int64).reshape(-1)
        skin_area_val = float(skin_res["skin_area"])
    else:
        C, N, own, sg = _skin(blocks, pos)
        skin_area_val = sum(_fan_area(F, pos) for F, _, _ in sg.values())
    shared_pairs = shared_pairs or {}
    bad: dict = {}
    # (the faces two MESHED cells share in the topology, in both modes: the prototype's count)
    pairs = sorted(p for p in shared_pairs if p[0] in meshed and p[1] in meshed)
    stats = {
        "boundary_faces": int(len(C)),
        "shared_faces": int(sum(shared_pairs[p] for p in pairs)),
        "cell_pairs": len(pairs),
        "_skin_area": skin_area_val,
    }
    if mode == "shared_face":
        for a, b in pairs:
            lo = np.maximum(meshed[a][0], meshed[b][0]) - eps
            hi = np.minimum(meshed[a][1], meshed[b][1]) + eps
            cand = np.nonzero(np.all(C >= lo, axis=1) & np.all(C <= hi, axis=1) & np.isin(own, (a, b)))[0]
            if on_shared is not None and len(cand):
                cand = cand[np.asarray(on_shared((a, b))(C[cand]), bool)]
            if not len(cand):
                continue
            on = np.asarray(on_of(a)(C[cand]), bool)
            if on.any():
                on[on] = np.asarray(on_of(b)(C[cand[on]]), bool)
            if on.any():
                bad[(a, b)] = int(on.sum())
    elif len(C) and len(meshed) >= 2:
        P = C + eps * N
        # Pre-group boundary face probes by owner cell and filter by pairwise cell-bbox overlap
        # (O(K^2) vectorized in NumPy) so each cell only probes faces from spatially overlapping cells.
        order = np.argsort(own, kind="mergesort")
        s_own = own[order]
        s_P = P[order]
        u_own, starts = np.unique(s_own, return_index=True)
        ends = np.append(starts[1:], len(s_own))
        by_owner = {int(c): (int(st), int(en)) for c, st, en in zip(u_own.tolist(), starts.tolist(), ends.tolist())}
        cids = sorted(meshed)
        los = np.array([meshed[c][0] for c in cids], float)
        his = np.array([meshed[c][1] for c in cids], float)
        pad = 2.0 * eps
        batch_jobs = []
        for idx_b, b in enumerate(cids):
            lo, hi = los[idx_b], his[idx_b]
            ov = np.all(los <= hi + pad, axis=1) & np.all(his >= lo - pad, axis=1)
            ov[idx_b] = False
            nb_slices = [by_owner[cids[j]] for j in np.nonzero(ov)[0] if cids[j] in by_owner]
            if not nb_slices:
                continue
            c_lo, c_hi = (
                (cad_boxes[b][0] - 1e-9, cad_boxes[b][1] + 1e-9)
                if (cad_boxes and b in cad_boxes)
                else (lo - eps, hi + eps)
            )
            cand_parts = []
            for st, en in nb_slices:
                sl_P = s_P[st:en]
                m = np.all(sl_P >= c_lo, axis=1) & np.all(sl_P <= c_hi, axis=1)
                if m.any():
                    cand_parts.append(np.nonzero(m)[0] + st)
            if not cand_parts:
                continue
            cand = np.concatenate(cand_parts)
            if face_filter is not None and len(cand):
                near_b = face_filter(b, s_P[cand])
                if not near_b.any():
                    continue
                cand = cand[near_b]
            batch_jobs.append((b, cand))
        if inside_batch is not None and len(batch_jobs) > 1:
            results = inside_batch([b for b, _ in batch_jobs], [s_P[cand] for _, cand in batch_jobs])
        else:
            results = [np.asarray(inside_of(b)(s_P[cand]), bool) for b, cand in batch_jobs]
        for (b, cand), ins in zip(batch_jobs, results):
            for i in cand[ins]:
                a = int(s_own[i])
                key = (min(a, b), max(a, b))
                bad[key] = bad.get(key, 0) + 1
    stats.update({"pairs_mismatched": len(bad), "faces_without_partner": int(sum(bad.values()))})
    return bad, stats


def mesh_cells(
    bodies: dict,
    kernel: "Kernel | str | None" = None,
    cfg=None,
    *,
    dirs: dict | None = None,
    thickness: dict | None = None,
    vetoed=(),
    rule: SweepRule | None = None,
    inp_path=None,
    final_fallback: bool = False,
) -> HexMesh:
    """Mesh the cells of ``bodies`` ({body: its cells as one BREP text, or shapes}). ``dirs``: the
    sweep direction per body (None: not swept); ``thickness``: the plate thickness per body (sets the
    through-thickness element size); ``vetoed``: locators of the virtual-topology merges the journal
    vetoed (skip_crevice); ``rule``: the sweep reading (default the mesher's, from ``cfg.mesh``).
    """
    from ..config import HexPipeConfig

    cfg = cfg or HexPipeConfig()
    o = cfg.mesh
    kernel = kernel if isinstance(kernel, Kernel) else Kernel(kernel)
    dirs, thickness = dict(dirs or {}), dict(thickness or {})
    t0 = time.perf_counter()
    shapes, cells = _load(kernel, bodies)
    handles: dict = {}
    topo = CellTopology.from_dict(kernel.cell_topology(shapes, list(range(len(shapes))), edge_handles=handles))
    t_topo = time.perf_counter() - t0
    by_id = {c.id: c for c in cells}
    cache: dict = {}

    planar_of: dict = {}
    for f, face in topo.faces.items():
        if face.planar and face.normal is not None:
            for c_ in face.edges:
                planar_of.setdefault(c_, face.normal)

    def sampler(c, n):
        k = (c, n)
        if k not in cache:
            X = kernel.edge_points(handles[c], n, axis=planar_of.get(c))
            e = topo.edges[c]
            if e.start is not None and e.end is not None:
                s, t = np.asarray(e.start, float), np.asarray(e.end, float)
                if np.linalg.norm(X[0] - s) + np.linalg.norm(X[-1] - t) > np.linalg.norm(X[-1] - s) + np.linalg.norm(
                    X[0] - t
                ):
                    X = X[::-1]
            cache[k] = X
        return cache[k]

    lsize = o.layer_size or o.element_size
    thick = [float(t) for t in thickness.values() if t]
    ht = min(
        (t / max(o.min_layers, math.ceil(t / lsize - 1e-9)) for t in thick),
        default=o.element_size,
    )
    tol = float(o.vt) if o.vt else o.vt_rel * ht
    tol = min(tol, MAX_MOVE_REL * ht)
    rule = rule or SweepRule.from_mesh_config(o)
    dir_of = {}
    auto_dirs = max(int(cfg.classify.dirs), 6)
    for c in cells:
        if c.body in dirs:
            d = dirs[c.body]
        else:
            d = None
            pr = best_prism(
                topo,
                c.id,
                face_dirs=auto_dirs,
                fallback_vt=tol,
                max_source_faces=max(o.max_source_faces, int(getattr(cfg.partition, "many_to_one_cap", 0))),
                rule=rule,
            )
            if np.linalg.norm(pr.d) > 0.5:
                d = tuple(float(x) for x in pr.d)
        c.sweep_dir = None if d is None else tuple(float(x) for x in d)
        dir_of[c.id] = (
            None if d is None else np.asarray(d, float),
            c.id,
            None if d is not None else "no sweep direction",
        )
    vt, tps, why_not, forced, forced_info = classify_rounds(
        topo,
        dir_of,
        None,
        tol,
        lsize,
        o.element_size,
        o.min_layers,
        o.ar_inplane,
        o.short_edge_rel,
        vetoed,
        rule=rule,
        on_segment_batch_fn=kernel.vt_on_segment_batch,
    )
    # Fallback direction search for cells refused because caps meet in a kink edge, lack end faces
    # along d, have a degenerate bevel-wedge TR/BR corner, or belong to a solid body without an
    # explicit plate normal.
    fallback_cids: set[int] = set()
    fallback_orig: dict[int, tuple] = {}
    alt_pairs: dict[int, list] = {}
    do_fallback = bool(final_fallback or (o.tet_fallback and not o.refine_cuts))
    bevel_cap_lim = 12 if do_fallback else 4
    # (a cell whose target cap is creased passes the topological test, but the sweep cannot morph onto that cap:
    # another direction is looked for before it is left to the refine cuts)
    creased = {cid: _CREASED for cid, tp_ in tps.items() if _target_creased(vt, tp_)}
    for cid, why in list(why_not.items()) + sorted(creased.items()):
        is_creased = cid in creased
        is_bevel_tri = ": TR at " in why or ": BR at " in why or ": loop RRR at " in why
        allow_alt = (
            by_id[cid].body not in dirs
            or "kink: the caps meet in an edge" in why
            or "no end faces along d" in why
            or "neither end nor side along d" in why
            or is_bevel_tri
            or is_creased
        )
        if not allow_alt:
            continue
        old_d = dir_of[cid][0]
        cands = []
        # 1. Shared straight edge directions between non-parallel planar faces (kink / bevel / plate axis)
        edge_f = defaultdict(list)
        for f in topo.faces_of(cid):
            if topo.faces[f].planar and topo.faces[f].normal is not None:
                for e in topo.faces[f].edges:
                    edge_f[e].append(f)
        for e, fs in edge_f.items():
            if len(fs) == 2:
                n1, n2 = topo.faces[fs[0]].normal, topo.faces[fs[1]].normal
                if abs(float(np.dot(n1, n2))) < 0.999:
                    eo = topo.edges[e]
                    if eo.start is not None and eo.end is not None and eo.kind != "circle":
                        v_e = np.asarray(eo.end, float) - np.asarray(eo.start, float)
                        ln = float(np.linalg.norm(v_e))
                        if ln > 1e-6 and (
                            eo.kind == "line"
                            or (
                                eo.mid is not None
                                and float(
                                    np.linalg.norm(
                                        np.asarray(eo.mid, float)
                                        - 0.5 * (np.asarray(eo.start, float) + np.asarray(eo.end, float))
                                    )
                                )
                                <= 1e-4 * ln
                                and abs(float(eo.length) - ln) <= 1e-4 * ln
                            )
                        ):
                            cands.append((ln, v_e / ln))
        cands.sort(key=lambda x: -x[0])
        try_dirs = list(candidate_dirs(topo, cid, face_dirs=auto_dirs)) + [u for _, u in cands[:4]]
        uniq_dirs = []
        for u in try_dirs:
            u = np.asarray(u, float)
            ln = float(np.linalg.norm(u))
            if ln < 0.5:
                continue
            u = u / ln
            if old_d is not None and abs(float(np.dot(u, old_d / np.linalg.norm(old_d)))) > 0.999:
                continue
            if not any(abs(float(np.dot(u, w))) > 0.999 for w in uniq_dirs):
                uniq_dirs.append(u)
        best_alt = None
        best_key = None
        for u in uniq_dirs:
            tp_alt = topo_prism(vt, cid, u, vetoed=vetoed)
            if tp_alt.ok:
                # (rails of several edges are fine: a rail takes the imprint vertices along it)
                if (is_bevel_tri or is_creased) and max(len(tp_alt.bottom), len(tp_alt.top)) > bevel_cap_lim:
                    continue
                if _target_creased(vt, tp_alt):
                    continue
                tilt = _max_side_tilt(topo, tp_alt.prism) if tp_alt.prism is not None else 0.0
                cap_tilt = max(
                    (
                        1.0 - abs(float(np.asarray(topo.faces[vt.vf_face[f_]].normal, float) @ u))
                        for f_ in tp_alt.bottom + tp_alt.top
                        if topo.faces[vt.vf_face[f_]].normal is not None
                    ),
                    default=0.0,
                )
                key = (
                    int(tp_alt.source_top is not None),
                    round(cap_tilt, 3),
                    round(tilt, 4),
                    len(tp_alt.bottom) + len(tp_alt.top),
                )
                if best_key is None or key < best_key:
                    best_alt = (u, tp_alt)
                    best_key = key
        if best_alt is not None:
            u, tp_alt = best_alt
            if by_id[cid].body in dirs:
                tp_body = tps[cid] if is_creased else getattr(vt, "failed", {}).get(cid)
                fallback_orig[cid] = (
                    by_id[cid].sweep_dir,
                    dir_of[cid],
                    why if is_creased else why_not.get(cid),
                    tp_body,
                    {"kind": "planes"} if is_creased else None,
                )
                alt_pairs[cid] = _body_chain_pairs(vt, tp_body, tp_alt)
            by_id[cid].sweep_dir = tuple(float(x) for x in u)
            dir_of[cid] = (u, cid, None)
            tps[cid] = tp_alt
            why_not.pop(cid, None)
            if hasattr(vt, "failed"):
                vt.failed.pop(cid, None)
            if by_id[cid].body in dirs:
                fallback_cids.add(cid)
    # Same-body target-cap sweep-axis alignment: when a directional (many-to-one) cell u (e.g. a
    # fallback-aligned transition slice) has a target cap face f that is currently a SIDE face of a
    # bidirectional sibling cell v on the SAME body, pre-structuring f as v's side grid would block
    # u from morphing onto f (`capnodes`). Align v to u's sweep direction so u sweeps first and v
    # adopts u's morphed cap without altering neighbouring bodies' seed chains.
    aligned_tgt: dict[int, list[int]] = {}
    for _align_pass in range(4):
        side_owners: dict[int, list[int]] = defaultdict(list)
        for cid_, tp_ in tps.items():
            for f_ in tp_.sides:
                side_owners[f_].append(cid_)
        aligned_any = False
        for u in sorted(tps):
            tp_u = tps[u]
            if tp_u.source_top is None and u not in aligned_tgt:
                continue
            tgt_u = aligned_tgt[u] if u in aligned_tgt else (tp_u.bottom if tp_u.source_top else tp_u.top)
            d_u = np.asarray(tp_u.d, float)
            d_u = d_u / max(1e-12, float(np.linalg.norm(d_u)))
            for f_ in tgt_u:
                for v in list(side_owners.get(f_, ())):
                    if v == u or v not in tps or by_id[v].body != by_id[u].body:
                        continue
                    tp_v = tps[v]
                    if tp_v.source_top is not None or v in aligned_tgt:
                        continue
                    tp_alt = topo_prism(vt, v, d_u, vetoed=vetoed)
                    if not tp_alt.ok or tp_alt.source_top is not None:
                        continue
                    if f_ not in tp_alt.bottom and f_ not in tp_alt.top:
                        continue
                    opp_v = tp_alt.top if f_ in tp_alt.bottom else tp_alt.bottom
                    if any(any(w != v for w in side_owners.get(fo, ())) for fo in opp_v):
                        continue
                    by_id[v].sweep_dir = tuple(float(x) for x in d_u)
                    dir_of[v] = (d_u, v, None)
                    tps[v] = tp_alt
                    aligned_tgt[v] = list(opp_v)
                    aligned_any = True
        if not aligned_any:
            break
    # Blocked-target perpendicular re-alignment: when a many-to-one directional cell u with a single
    # target face has that target cap pre-structured as a SIDE face of another cell (e.g. a
    # 30mm-to-20mm thickness transition bar whose 3-strip bottom cannot morph onto a 1-face
    # structured top), switch u to a perpendicular sweep axis d_alt (the junction axis) and
    # propagate d_alt through collinear simple 1-to-1 bar cells whose side faces block the chain.
    realigned_bars: set[int] = set()
    for _bt_pass in range(3):
        side_owners = defaultdict(list)
        cap_owners: dict[int, list[int]] = defaultdict(list)
        for cid_, tp_ in tps.items():
            for f_ in tp_.sides:
                side_owners[f_].append(cid_)
            for f_ in tp_.bottom + tp_.top:
                cap_owners[f_].append(cid_)
        did_bt = False
        for u in sorted(tps):
            if u in realigned_bars:
                continue
            tp_u = tps[u]
            if tp_u.source_top is None:
                continue
            tgt_u = tp_u.bottom if tp_u.source_top else tp_u.top
            # Only trigger for a single blocked target face (not multi-face plate caps).
            if len(tgt_u) != 1:
                continue
            if not any(w != u for w in side_owners.get(tgt_u[0], ())):
                continue
            du = np.asarray(tp_u.d, float)
            du = du / max(1e-12, float(np.linalg.norm(du)))
            # Collect distinct planar face normals of u perpendicular to du
            cand_dirs: list[np.ndarray] = []
            for fid_ in topo.cells[u].faces:
                fc_ = topo.faces[fid_]
                if not fc_.planar or fc_.normal is None:
                    continue
                fn = np.asarray(fc_.normal, float)
                ln = float(np.linalg.norm(fn))
                if ln < 1e-12:
                    continue
                fn = fn / ln
                if abs(float(fn @ du)) > 0.25:
                    continue
                if fn[int(np.argmax(np.abs(fn)))] < 0:
                    fn = -fn
                if not any(abs(float(fn @ c_)) > 0.99 for c_ in cand_dirs):
                    cand_dirs.append(fn)
            best_bt = None
            for d_alt in cand_dirs:
                tp_alt = topo_prism(vt, u, d_alt, vetoed=vetoed)
                if not tp_alt.ok:
                    continue
                # Keep re-alignment local to simple junction bars (not huge multi-face webs).
                if len(tp_alt.sides) > 8:
                    continue
                b_side = any(any(w != u for w in side_owners.get(f_, ())) for f_ in tp_alt.bottom)
                t_side = any(any(w != u for w in side_owners.get(f_, ())) for f_ in tp_alt.top)
                if tp_alt.source_top is None:
                    if b_side and t_side:
                        continue
                    score = (
                        0,
                        int(b_side) + int(t_side),
                        -sum(vt.topo.face_area(vt.vf_face[f_]) for f_ in tp_alt.bottom),
                    )
                else:
                    # Many-to-one along d_alt is valid if its source cap is unblocked and any
                    # side-owners on its 1-face target cap are simple 1-to-1 bars that can join d_alt.
                    src_alt = tp_alt.top if tp_alt.source_top else tp_alt.bottom
                    tgt_alt = tp_alt.bottom if tp_alt.source_top else tp_alt.top
                    if len(tgt_alt) != 1:
                        continue
                    src_blocked = any(any(w != u for w in side_owners.get(f_, ())) for f_ in src_alt)
                    if src_blocked:
                        continue
                    tgt_blockers = [w for w in side_owners.get(tgt_alt[0], ()) if w != u]
                    can_unblock = True
                    for w in tgt_blockers:
                        if w not in tps or w in realigned_bars or tps[w].source_top is not None:
                            can_unblock = False
                            break
                        tp_w_chk = topo_prism(vt, w, d_alt, vetoed=vetoed)
                        if (
                            not tp_w_chk.ok
                            or tp_w_chk.source_top is not None
                            or len(tp_w_chk.bottom) != 1
                            or len(tp_w_chk.top) != 1
                            or len(tp_w_chk.sides) > 8
                            or (tgt_alt[0] not in tp_w_chk.bottom and tgt_alt[0] not in tp_w_chk.top)
                        ):
                            can_unblock = False
                            break
                    if not can_unblock:
                        continue
                    score = (1, len(tgt_blockers), -sum(vt.topo.face_area(vt.vf_face[f_]) for f_ in tgt_alt))
                if best_bt is None or score < best_bt[0]:
                    best_bt = (score, d_alt, tp_alt)
            if best_bt is None:
                continue
            _, d_alt, tp_alt = best_bt
            by_id[u].sweep_dir = tuple(float(x) for x in d_alt)
            dir_of[u] = (d_alt, u, None)
            tps[u] = tp_alt
            realigned_bars.add(u)
            did_bt = True
            # Propagate d_alt along the collinear simple bar channel (across cap-aligned bridges
            # like a wall strip into an adjacent coplanar bar whose side face blocks the chain).
            visited_ch = {u}
            frontier = list(tp_alt.bottom) + list(tp_alt.top)
            while frontier:
                f_cur = frontier.pop(0)
                # Walk through already-collinear simple 1-to-1 cap neighbours
                for m in list(cap_owners.get(f_cur, ())):
                    if m in visited_ch or m not in tps:
                        continue
                    tp_m = tps[m]
                    dm = np.asarray(tp_m.d, float)
                    dm = dm / max(1e-12, float(np.linalg.norm(dm)))
                    if (
                        tp_m.source_top is None
                        and len(tp_m.bottom) <= 2
                        and len(tp_m.top) <= 2
                        and abs(float(dm @ d_alt)) > 0.99
                    ):
                        visited_ch.add(m)
                        opp_m = tp_m.top if f_cur in tp_m.bottom else tp_m.bottom
                        frontier.extend(opp_m)
                # Re-align a simple 1-to-1 bar cell whose SIDE face sits on f_cur
                for w in list(side_owners.get(f_cur, ())):
                    if w in visited_ch or w not in tps or w in realigned_bars:
                        continue
                    tp_w = tps[w]
                    if tp_w.source_top is not None:
                        continue
                    tp_w_alt = topo_prism(vt, w, d_alt, vetoed=vetoed)
                    if (
                        not tp_w_alt.ok
                        or tp_w_alt.source_top is not None
                        or len(tp_w_alt.bottom) != 1
                        or len(tp_w_alt.top) != 1
                        or len(tp_w_alt.sides) > 8
                    ):
                        continue
                    if f_cur not in tp_w_alt.bottom and f_cur not in tp_w_alt.top:
                        continue
                    by_id[w].sweep_dir = tuple(float(x) for x in d_alt)
                    dir_of[w] = (d_alt, w, None)
                    tps[w] = tp_w_alt
                    realigned_bars.add(w)
                    visited_ch.add(w)
                    opp_w = tp_w_alt.top if f_cur in tp_w_alt.bottom else tp_w_alt.bottom
                    frontier.extend(opp_w)
        if not did_bt:
            break
    vt.sampler = sampler
    t_vt = time.perf_counter() - t0
    tps_all = {**getattr(vt, "failed", {}), **tps}
    fail_info: dict = {}
    records: list = []
    blocks_l: dict = {}
    next_eid = [1]
    per_cell: dict = {}
    cap_retries = []

    def rec(alg, cell=None, **kw):
        records.append(
            {
                ALGORITHM_FIELD: alg,
                "cell": cell,
                "body": by_id[cell].body if cell is not None else None,
                **kw,
            }
        )

    def add_block(name, conn, cid):
        if not len(conn):
            return
        conn = np.asarray(conn, dtype=np.int64)
        ids = np.arange(next_eid[0], next_eid[0] + len(conn))
        next_eid[0] += len(conn)
        b = blocks_l.setdefault(name, ([], [], []))
        b[0].append(ids), b[1].append(conn), b[2].append(np.full(len(conn), cid))

    # Build many-to-one sweep DAG BEFORE seeding so converging bidirectional bridges (u1 -> v <- u2)
    # can synchronize matching inner imprint edge seed counts across opposite caps (extra_pairs)
    # and serialize into one directional chain u1 -> v -> u2 instead of colliding on v.
    src_of_vf: dict[int, list[int]] = defaultdict(list)
    cap_of_vf: dict[int, list[int]] = defaultdict(list)
    for v, tp in tps.items():
        if tp.source_top is not None:
            for f in tp.top if tp.source_top else tp.bottom:
                src_of_vf[f].append(v)
        else:
            for f in tp.bottom + tp.top:
                cap_of_vf[f].append(v)
    prereq: dict[int, set[int]] = {v: set() for v in tps}

    def _reaches(start: int, target: int) -> bool:
        seen, stack = set(), [start]
        while stack:
            cur = stack.pop()
            if cur == target:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(prereq.get(cur, ()))
        return False

    for u, tp in tps.items():
        if tp.source_top is not None:
            for f in tp.bottom if tp.source_top else tp.top:
                for v in src_of_vf.get(f, ()):
                    if v != u:
                        prereq[v].add(u)
                for v in cap_of_vf.get(f, ()):
                    if v != u and (by_id[v].body == by_id[u].body or (v in realigned_bars and not _reaches(u, v))):
                        prereq[v].add(u)
        elif u in aligned_tgt:
            # Propagate sweep order from an aligned cell to any neighbour whose cap sits on
            # its downstream target face so that neighbour adopts the morphed cap mesh.
            for f in aligned_tgt[u]:
                for v in (*src_of_vf.get(f, ()), *cap_of_vf.get(f, ())):
                    if v != u and u not in prereq[v]:
                        prereq[v].add(u)

    def _chain_src_count(roots: list[int]) -> int:
        seen, stack, tot = set(), list(roots), 0
        while stack:
            u = stack.pop()
            if u in seen:
                continue
            seen.add(u)
            tp_u = tps[u]
            if tp_u.source_top is not None:
                tot += len(tp_u.top if tp_u.source_top else tp_u.bottom)
            stack.extend(prereq.get(u, ()))
        return tot

    def _cap_inner_edges(faces: list[int]) -> list[int]:
        cnt: dict[int, int] = defaultdict(int)
        for f_ in faces:
            for lp_ in vt.loops[vt.vf_face[f_]]:
                for e_, _ in lp_:
                    cnt[e_] += 1
        return [e_ for e_, c_ in cnt.items() if c_ >= 2]

    extra_pairs: dict[int, list[tuple[tuple[int, ...], tuple[int, ...]]]] = defaultdict(list)
    for v, prs in alt_pairs.items():
        if v in tps and prs:
            extra_pairs[v] += prs
    ptol_bridge = max(4.0 * vt.tol, 2e-3)
    for v in sorted(tps):
        tp_v = tps[v]
        if tp_v.source_top is not None or len(prereq[v]) < 2:
            continue
        b_set, t_set = set(tp_v.bottom), set(tp_v.top)
        b_feed = [
            u
            for u in sorted(prereq[v])
            if tps[u].source_top is not None and (set(tps[u].bottom if tps[u].source_top else tps[u].top) & b_set)
        ]
        t_feed = [
            u
            for u in sorted(prereq[v])
            if tps[u].source_top is not None and (set(tps[u].bottom if tps[u].source_top else tps[u].top) & t_set)
        ]
        if not (b_feed and t_feed):
            continue
        # Synchronize seed counts on geometrically matching inner imprint edges across opposing
        # source caps so target->source projection reproduces the exact inner seam topology.
        dv = np.asarray(tp_v.d, float)
        dv = dv / max(1e-12, float(np.linalg.norm(dv)))
        b_inner = [e_ for u in b_feed for e_ in _cap_inner_edges(tps[u].top if tps[u].source_top else tps[u].bottom)]
        t_inner = [e_ for u in t_feed for e_ in _cap_inner_edges(tps[u].top if tps[u].source_top else tps[u].bottom)]
        if b_inner and t_inner:

            def _proj(p):
                return p - float(p @ dv) * dv

            used_t = set()
            for e1 in b_inner:
                a1, b1 = _proj(vt.rep[vt.ve_a[e1]]), _proj(vt.rep[vt.ve_b[e1]])
                for e2 in t_inner:
                    if e2 in used_t or e2 == e1:
                        continue
                    a2, b2 = _proj(vt.rep[vt.ve_a[e2]]), _proj(vt.rep[vt.ve_b[e2]])
                    if (np.linalg.norm(a1 - a2) <= ptol_bridge and np.linalg.norm(b1 - b2) <= ptol_bridge) or (
                        np.linalg.norm(a1 - b2) <= ptol_bridge and np.linalg.norm(b1 - a2) <= ptol_bridge
                    ):
                        extra_pairs[v].append(((e1,), (e2,)))
                        used_t.add(e2)
                        break
        # Keep the more-constrained side upstream; reverse the opposing side downstream of v
        if _chain_src_count(t_feed) > _chain_src_count(b_feed):
            rev_roots = b_feed
        else:
            rev_roots = t_feed
        # Recursively reverse upstream directional prereqs feeding rev_roots
        rev_edges: list[tuple[int, int]] = [(v, u2) for u2 in rev_roots]
        visited_rev = {v}
        q_rev = list(rev_roots)
        while q_rev:
            u2 = q_rev.pop(0)
            if u2 in visited_rev:
                continue
            visited_rev.add(u2)
            for p_u in sorted(prereq[u2]):
                if p_u not in visited_rev and by_id[p_u].body == by_id[u2].body:
                    rev_edges.append((u2, p_u))
                    q_rev.append(p_u)
        for nxt, prv in rev_edges:
            prereq[nxt].discard(prv)
        for nxt, prv in rev_edges:
            if not _reaches(nxt, prv):
                prereq[prv].add(nxt)
        for u2 in visited_rev - {v}:
            tp_u2 = tps[u2]
            if tp_u2.source_top is None:
                continue
            u2_src = tp_u2.top if tp_u2.source_top else tp_u2.bottom
            for fs in u2_src:
                for w in (*src_of_vf.get(fs, ()), *cap_of_vf.get(fs, ())):
                    if w not in visited_rev and not _reaches(u2, w):
                        prereq[w].add(u2)

    # A cell that either cap may drive, once it waits for a neighbour on one cap, delivers its other
    # cap: the cells with a cap there wait for it. Otherwise one of them meshes that face first and
    # the cell between is left with two prescribed caps.
    for _pass in range(len(tps)):
        added = False
        for u in sorted(tps):
            tp_u = tps[u]
            if tp_u.source_top is not None or not prereq[u]:
                continue
            fed = set()
            for p in prereq[u]:
                tp_p = tps.get(p)
                if tp_p is not None:
                    fed.update(tp_p.bottom + tp_p.top)
            in_b = any(f in fed for f in tp_u.bottom)
            in_t = any(f in fed for f in tp_u.top)
            if in_b == in_t:
                continue
            for f in tp_u.top if in_b else tp_u.bottom:
                for v in (*src_of_vf.get(f, ()), *cap_of_vf.get(f, ())):
                    if v != u and u not in prereq[v] and not _reaches(u, v):
                        prereq[v].add(u)
                        added = True
        if not added:
            break
    # Synchronize seed counts on geometrically matching edges across opposite multi-face caps of
    # any single swept cell (e.g. a wall plate whose front and back caps carry identical opposing
    # rib imprints that belong to different seed chains on the two sides of the wall).
    for v in sorted(tps):
        tp_v = tps[v]
        if len(tp_v.bottom) <= 1 or len(tp_v.top) <= 1:
            continue
        dv = np.asarray(tp_v.d, float)
        dv = dv / max(1e-12, float(np.linalg.norm(dv)))
        b_edges = list(dict.fromkeys(e_ for f_ in tp_v.bottom for lp_ in vt.loops[vt.vf_face[f_]] for e_, _ in lp_))
        t_edges = list(dict.fromkeys(e_ for f_ in tp_v.top for lp_ in vt.loops[vt.vf_face[f_]] for e_, _ in lp_))
        # Never pair edges that already participate in a multi-edge side-face chain of v:
        # pairing a subset of a sum constraint (e.g. A+B == C+D together with A == C) causes
        # iterative seed lifting to pump A -> C -> A without converging.
        multi_side_e = {e_ for ch_ in tp_v.sides.values() for c_ in (ch_[0], ch_[2]) if len(c_) > 1 for e_, _ in c_}
        b_edges = [e_ for e_ in b_edges if e_ not in multi_side_e]
        t_edges = [e_ for e_ in t_edges if e_ not in multi_side_e]
        if not (b_edges and t_edges):
            continue
        existing_pairs = {frozenset((p[0], p[1])) for p in extra_pairs.get(v, ())}
        used_t = set()
        for e1 in b_edges:
            a1 = vt.rep[vt.ve_a[e1]]
            b1 = vt.rep[vt.ve_b[e1]]
            a1p = a1 - float(a1 @ dv) * dv
            b1p = b1 - float(b1 @ dv) * dv
            for e2 in t_edges:
                if e2 in used_t or e2 == e1:
                    continue
                if frozenset(((e1,), (e2,))) in existing_pairs:
                    used_t.add(e2)
                    break
                a2 = vt.rep[vt.ve_a[e2]]
                b2 = vt.rep[vt.ve_b[e2]]
                a2p = a2 - float(a2 @ dv) * dv
                b2p = b2 - float(b2 @ dv) * dv
                if (np.linalg.norm(a1p - a2p) <= ptol_bridge and np.linalg.norm(b1p - b2p) <= ptol_bridge) or (
                    np.linalg.norm(a1p - b2p) <= ptol_bridge and np.linalg.norm(b1p - a2p) <= ptol_bridge
                ):
                    extra_pairs[v].append(((e1,), (e2,)))
                    existing_pairs.add(frozenset(((e1,), (e2,))))
                    used_t.add(e2)
                    break

    with gmsh_session(threads=o.threads):
        M = Mesher(
            vt,
            by_id,
            tps,
            o,
            quality_fn=kernel.mesh_quality,
            seed_balance_fn=kernel.balance_sweep_seeds,
            laplace_fn=kernel.solve_laplace,
            cap_repair_fn=kernel.cap_repair,
            fallback_cids=fallback_cids,
            extra_pairs=extra_pairs,
        )
        M.seed()
        why_not.update(M.seed_dropped)
        fail_info.update(M.seed_info)
        t_seed = time.perf_counter() - t0
        # every side face is structured BEFORE any cap is meshed: a neighbour's cap on such a face is then
        # prescribed (its source), never free-meshed first
        for v in sorted(
            tps,
            key=lambda v: (-(len(tps[v].bottom) + len(tps[v].top)), -by_id[v].volume),
        ):
            for f, ch in tps[v].sides.items():
                try:
                    M.grid(f, ch)
                except Exception:  # noqa: BLE001 - reported when the cell is swept
                    pass
        prereq = {v: prereq.get(v, set()) & set(tps) for v in tps}
        sa_, ra_ = o.surface_algorithm, o.recombine_algorithm
        ladder = [None]
        if o.cell_retry:
            # a refused cell whose source cap was meshed for it is meshed again: the same settings with the
            # cap's bad elements repaired in the plane, then another algorithm + repair, last a triangle cap
            ladder += [(sa_, ra_, 1.0, "repair"), (5, 2, 1.0, "repair")]
            if o.cell_retry_tri:
                ladder.append((sa_, ra_, 1.0, "tri"))
        retry_alg = {
            1: ALGORITHMS["retry_repair"],
            2: ALGORITHMS["retry_algorithm"],
            3: ALGORITHMS["retry_tri"],
        }
        do_fallback = bool(final_fallback or (o.tet_fallback and not o.refine_cuts))
        remaining = set(tps)
        while remaining:

            def _pick_key(cid: int):
                tp_ = tps[cid]
                blk = 1 if (prereq[cid] & remaining) else 0
                hb = any(f in M.fmesh for f in tp_.bottom)
                ht = any(f in M.fmesh for f in tp_.top)
                both = 1 if (hb and ht) else 0
                if hb != ht:
                    full_b = hb and all(f in M.fmesh for f in tp_.bottom)
                    full_t = ht and all(f in M.fmesh for f in tp_.top)
                    fwd_ok = tp_.source_top is None or (tp_.source_top and ht) or (not tp_.source_top and hb)
                    if fwd_ok and (full_b or full_t):
                        ready = 0
                    elif not fwd_ok and ((full_b and len(tp_.bottom) == 1) or (full_t and len(tp_.top) == 1)):
                        ready = 1
                    elif fwd_ok:
                        ready = 2
                    else:
                        ready = 3
                else:
                    ready = 3
                return (blk, both, ready, -(len(tp_.bottom) + len(tp_.top)), -by_id[cid].volume, cid)

            v = min(remaining, key=_pick_key)
            remaining.remove(v)
            c = by_id[v]
            fb0 = M.recombine_fallbacks
            used_sharp = False
            try:
                last_exc, flipped, used = None, False, None
                for k_, var_ in enumerate(ladder):
                    if var_ is not None and len(var_) > 3 and not M.last_fresh:
                        break  # (the source cap is a neighbour's: nothing of this cell's to mesh again)
                    if (
                        last_exc is not None
                        and ("free cap mesh" in str(last_exc) or getattr(M, "last_sharp", False))
                        and var_ is not None
                        and not (len(var_) > 3 and var_[3] == "tri")
                    ):
                        continue
                    M.cap_variant = var_
                    try:
                        try:
                            h, w, info = M.sweep(v)
                        except RuntimeError as exc:
                            tp_v = tps[v]
                            has_b = any(f in M.fmesh for f in tp_v.bottom)
                            has_t = any(f in M.fmesh for f in tp_v.top)
                            # Do not flip onto an already-meshed opposite cap (would fail capnodes)
                            if tp_v.source_top is not None or "swept elements" not in str(exc) or (has_b != has_t):
                                raise
                            h, w, info = M.sweep(v, flip=True)  # either cap may be the source: the other one
                            flipped = True
                        last_exc = None
                        if var_ is not None:
                            info = dict(info, cap_variant=list(var_))
                            cap_retries.append([c.id, list(var_)])
                            used = k_
                        break
                    except RuntimeError as exc:
                        if last_exc is None or (var_ is not None and len(var_) > 3 and "swept elements" in str(exc)):
                            last_exc = exc  # (the reason reported: the first, or the retry's last = after the repair)
                        if "swept elements" not in str(exc):
                            if "free cap mesh" in str(exc) and var_ is None and o.cell_retry and o.cell_retry_tri:
                                # On a free-cap meshing failure, skip quad Blossom retries and try only
                                # the fast triangle fallback cap.
                                pass
                            else:
                                break
                    finally:
                        M.cap_variant = None
                if (
                    last_exc is not None
                    and do_fallback
                    and 0.0 < o.sharp_corner_min_sj < o.min_scaled_jacobian
                    and "swept elements distorted" in str(last_exc)
                ):
                    sharp_vars = (
                        [(sa_, ra_, 1.0, "repair"), (5, 2, 1.0, "repair"), (sa_, ra_, 1.0, "tri"), None]
                        if M.last_fresh
                        else [None]
                    )
                    for svar in sharp_vars:
                        M.cap_variant = svar
                        try:
                            try:
                                h, w, info = M.sweep(v, sj_gate=o.sharp_corner_min_sj)
                            except RuntimeError as exc:
                                tp_v = tps[v]
                                has_b = any(f in M.fmesh for f in tp_v.bottom)
                                has_t = any(f in M.fmesh for f in tp_v.top)
                                if tp_v.source_top is not None or "swept elements" not in str(exc) or (has_b != has_t):
                                    raise
                                h, w, info = M.sweep(v, flip=True, sj_gate=o.sharp_corner_min_sj)
                                flipped = True
                            last_exc = None
                            used_sharp = True
                            break
                        except RuntimeError:
                            pass
                        finally:
                            M.cap_variant = None
                if last_exc is not None:
                    raise last_exc
            except Exception as exc:  # noqa: BLE001 - a refused cell, recorded
                why_not[v] = str(exc)[:140]
                fail_info[v] = getattr(exc, "info", None)
                continue
            finally:
                for _ in range(M.recombine_fallbacks - fb0):
                    rec(
                        ALGORITHMS["recombine_fallback"],
                        v,
                        why="free cap: quad recombination failed",
                    )
            add_block("hex8", h, c.id)
            add_block("wedge6", w, c.id)
            per_cell[c.id] = info
            rec(
                ALGORITHMS["sweep"],
                v,
                source=info["source"],
                layers=info["layers"],
                elements=len(h) + len(w),
            )
            if flipped:
                rec(
                    ALGORITHMS["sweep_flip"],
                    v,
                    why="the classified source gave distorted elements",
                )
            if used is not None:
                rec(retry_alg[used], v, cap_variant=list(ladder[used]))
            if used_sharp:
                rec(ALGORITHMS["retry_sharp"], v, min_sj=round(float(info["min_sj"]), 4))
        if do_fallback and o.tet_fallback:
            rem_unm = sorted(
                [c.id for c in cells if c.id not in per_cell],
                key=lambda cid: -by_id[cid].volume,
            )
            for v in rem_unm:
                try:
                    pyrs, tets, info = M.fill_unstructured(v)
                except Exception:  # noqa: BLE001 - keep the original sweep refusal reason
                    continue
                add_block("pyramid5", pyrs, v)
                add_block("tet4", tets, v)
                why_not.pop(v, None)
                fail_info.pop(v, None)
                per_cell[v] = info
                rec(
                    ALGORITHMS["unstructured"],
                    v,
                    pyramids=int(len(pyrs)),
                    tets=int(len(tets)),
                    elements=int(len(pyrs) + len(tets)),
                )
        t_sweep = time.perf_counter() - t0

    blocks = {k: (np.concatenate(a), np.concatenate(b), np.concatenate(cc)) for k, (a, b, cc) in blocks_l.items()}
    pos_all = np.array(M.N.x)
    meshed_ids = {int(x) for b in blocks.values() for x in np.unique(b[2])}
    removed_nc = []
    inside_cache: dict = {}

    def inside_of(v):
        if v not in inside_cache:
            inside_cache[v] = lambda P, _s=shapes[v]: kernel.inside(_s, np.asarray(P, float).reshape(-1, 3))
        return inside_cache[v]

    def on_of(v):
        return lambda P, _s=shapes[v]: kernel.classify(_s, np.asarray(P, float).reshape(-1, 3), 1e-6) == POINT_ON

    face_cells = defaultdict(set)
    for c in cells:
        for f in topo.faces_of(c.id):
            face_cells[f].add(c.id)
    shared_pairs: dict = defaultdict(int)  # {(a, b): faces the two cells share in the topology}
    shared_fids: dict = defaultdict(list)
    for f, cs in sorted(face_cells.items()):
        if len(cs) == 2:
            shared_pairs[tuple(sorted(cs))] += 1
            shared_fids[tuple(sorted(cs))].append(f)
    eps = INTERFACE_PROBE_REL * o.element_size

    def on_shared(pair):
        return _on_faces(topo, shared_fids[pair], eps)

    # Fast face-proximity pre-filter for geometric interface_check: a probe point stepped eps off
    # another cell's face can only enter cell b if it lies within 4*eps of at least one face of b.
    face_filter_cache: dict = {}

    def face_filter(b_id, P):
        fn = face_filter_cache.get(b_id)
        if fn is None:
            fn = _on_faces(topo, topo.faces_of(b_id), 4.0 * eps, plane_tol=4.0 * eps)
            face_filter_cache[b_id] = fn
        return fn(P)

    chk: dict = {}
    # the strict node check is ENFORCED: of two cells whose shared face does not match node for node, the
    # smaller one is taken out of the mesh (recorded), and the check is made again
    for _ in range(4):
        # Group cell node coordinates in O(N) instead of scanning every element per cell
        cell_lo: dict[int, np.ndarray] = {}
        cell_hi: dict[int, np.ndarray] = {}
        for _ids, conn, cid in blocks.values():
            if not len(cid):
                continue
            order = np.argsort(cid, kind="mergesort")
            s_cid = cid[order]
            s_conn = conn[order]
            uniq_c, starts = np.unique(s_cid, return_index=True)
            ends = np.append(starts[1:], len(s_cid))
            for ci, st_i, en_i in zip(uniq_c.tolist(), starts.tolist(), ends.tolist()):
                if ci not in meshed_ids:
                    continue
                X = pos_all[s_conn[st_i:en_i].ravel()]
                lo, hi = X.min(0), X.max(0)
                if ci in cell_lo:
                    cell_lo[ci] = np.minimum(cell_lo[ci], lo)
                    cell_hi[ci] = np.maximum(cell_hi[ci], hi)
                else:
                    cell_lo[ci], cell_hi[ci] = lo, hi
        meshed = {i: (cell_lo[i], cell_hi[i]) for i in meshed_ids if i in cell_lo}
        cad_boxes = {i: (by_id[i].bbox[:3], by_id[i].bbox[3:]) for i in meshed if by_id[i].bbox is not None}

        def _inside_batch(b_ids, pts_list):
            return kernel.inside_batch([shapes[b] for b in b_ids], pts_list)

        bad, chk = interface_check(
            blocks,
            pos_all,
            meshed,
            inside_of,
            eps,
            o.interface_check,
            on_of=on_of,
            shared_pairs=shared_pairs,
            on_shared=on_shared,
            face_filter=face_filter,
            cad_boxes=cad_boxes,
            inside_batch=_inside_batch,
            skin_fn=kernel.extract_mesh_skin,
        )
        if not bad:
            break
        drop = set()
        for (a_, b_), n_ in sorted(bad.items()):
            if a_ not in drop and b_ not in drop:
                small, big = sorted((a_, b_), key=lambda i: by_id[i].volume)
                drop.add(small)
                removed_nc.append({"cell": small, "neighbour": big, "faces_without_partner": n_})
        for i_ in drop:
            why_not[i_] = "removed: its mesh did not match a neighbour node for node on their shared face"
            per_cell.pop(i_, None)
            records[:] = [
                r
                for r in records
                if not (r["cell"] == i_ and r[ALGORITHM_FIELD] in (ALGORITHMS["sweep"], ALGORITHMS["unstructured"]))
            ]
        blocks = {
            k: (
                ids[~np.isin(cid, list(drop))],
                conn[~np.isin(cid, list(drop))],
                cid[~np.isin(cid, list(drop))],
            )
            for k, (ids, conn, cid) in blocks.items()
        }
        blocks = {k: b for k, b in blocks.items() if len(b[0])}
        meshed_ids -= drop
    t_iface = time.perf_counter() - t0
    used = np.unique(np.concatenate([b[1].ravel() for b in blocks.values()])) if blocks else np.zeros(0, np.int64)
    node_ids = used.astype(np.int64)
    nodes = pos_all[node_ids].reshape(-1, 3)
    stats: dict = {}
    # Single pass for quality_report + overall distributions + per-cell element volumes
    el_counts = {k: int(len(v[0])) for k, v in blocks.items()}
    el_total = sum(el_counts.values()) or 1
    stats["elements"] = el_counts
    stats["hex_fraction"] = sum(n for k, n in el_counts.items() if k.startswith("hex")) / el_total
    by_type = {}
    sj, ar, mvol = [], [], defaultdict(float)
    for name, (_ids, conn, cid) in blocks.items():
        tp_ = next((t for t in _EDGES if name.startswith(t)), "wedge")
        mq = kernel.mesh_quality(pos_all, conn, name) if len(conn) else None
        if mq is not None:
            sj_b = np.asarray(mq["sj"], dtype=np.float64)
            ar_b = np.asarray(mq["ar"], dtype=np.float64)
            P = pos_all[conn]
        else:
            P = pos_all[conn]
            sj_b = scaled_jacobian(tp_, P)
            e = np.asarray(_EDGES[tp_])
            L = np.linalg.norm(P[:, e[:, 0]] - P[:, e[:, 1]], axis=2)
            ar_b = L.max(1) / np.maximum(L.min(1), 1e-30)
        by_type[name] = {
            "scaled_jacobian": (
                {
                    "min": float(sj_b.min()),
                    "p1": float(np.percentile(sj_b, 1)),
                    "p5": float(np.percentile(sj_b, 5)),
                    "median": float(np.median(sj_b)),
                    "max": float(sj_b.max()),
                }
                if len(sj_b)
                else {}
            ),
            "scaled_jacobian_below_0.2": int((sj_b < 0.2).sum()),
            "inverted": int((sj_b <= 0).sum()),
            "aspect_ratio": (
                {
                    "min": float(ar_b.min()),
                    "p1": float(np.percentile(ar_b, 1)),
                    "p5": float(np.percentile(ar_b, 5)),
                    "median": float(np.median(ar_b)),
                    "max": float(ar_b.max()),
                }
                if len(ar_b)
                else {}
            ),
            "aspect_ratio_above_10": int((ar_b > 10).sum()),
        }
        sj.append(sj_b)
        ar.append(ar_b)
        if tp_ == "hex":  # volume by the triple product at the centre (exact for parallelepipeds)
            a = P[:, [1, 2, 5, 6]].mean(1) - P[:, [0, 3, 4, 7]].mean(1)
            b_ = P[:, [2, 3, 6, 7]].mean(1) - P[:, [0, 1, 4, 5]].mean(1)
            c_ = P[:, 4:8].mean(1) - P[:, 0:4].mean(1)
            ev = np.abs(np.einsum("ij,ij->i", a, np.cross(b_, c_)))
        elif tp_ == "wedge":
            ev = 0.5 * np.abs(
                np.einsum(
                    "ij,ij->i",
                    np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]),
                    P[:, 3:6].mean(1) - P[:, 0:3].mean(1),
                )
            )
        elif tp_ == "pyramid":
            v1 = np.einsum(
                "ij,ij->i",
                P[:, 1] - P[:, 0],
                np.cross(P[:, 2] - P[:, 0], P[:, 4] - P[:, 0]),
            )
            v2 = np.einsum(
                "ij,ij->i",
                P[:, 2] - P[:, 0],
                np.cross(P[:, 3] - P[:, 0], P[:, 4] - P[:, 0]),
            )
            ev = (np.abs(v1) + np.abs(v2)) / 6.0
        else:
            ev = (
                np.abs(
                    np.einsum(
                        "ij,ij->i",
                        P[:, 1] - P[:, 0],
                        np.cross(P[:, 2] - P[:, 0], P[:, 3] - P[:, 0]),
                    )
                )
                / 6.0
            )
        if len(cid):
            u_c, inv_c = np.unique(cid, return_inverse=True)
            sums = np.bincount(inv_c, weights=ev)
            for ci, x in zip(u_c.tolist(), sums.tolist()):
                mvol[ci] += x
    stats["by_type"] = by_type
    # the outer surface: virtual faces bounding one cell
    nface = defaultdict(int)
    for c in cells:
        for vf in {vt.vface[f] for f in topo.faces_of(c.id) if vt.vface.get(f) is not None}:
            nface[vf] += 1
    outer_area = sum(topo.face_area(vt.vf_face[k]) for k, n in nface.items() if n == 1)
    cached_skin = chk.pop("_skin_area", None)
    if cached_skin is not None:
        stats["conformity"] = {
            "skin_area": float(cached_skin),
            "outer_surface_area": outer_area,
            "crack_area": float(cached_skin) - outer_area,
        }
    else:
        stats["conformity"] = conformity(blocks, node_ids, nodes, outer_area)
    stats["interface_mesh_check"] = chk
    stats["removed_nonconformal"] = removed_nc
    sj = np.concatenate(sj) if sj else np.zeros(0)
    ar = np.concatenate(ar) if ar else np.zeros(0)
    stats["distributions"] = {
        "scaled_jacobian": _dist(sj),
        "aspect_ratio": _dist(ar),
        "aspect_ratio_le_3": float((ar <= 3.0 + 1e-9).mean()) if len(ar) else None,
        "aspect_ratio_le_5": float((ar <= 5.0).mean()) if len(ar) else None,
        "scaled_jacobian_ge_0.5": float((sj >= 0.5).mean()) if len(sj) else None,
    }
    stats["density"] = {
        "element_size": o.element_size,
        "through_thickness_size": ht,
        "min_layers": o.min_layers,
        "in_plane_aspect": o.ar_inplane,
        "layers": _dist([i["layers"] for i in per_cell.values()]),
        "seed_iterations": M.seed_iterations,
    }
    stats["virtual_topology"] = {
        **vt.summary(),
        "seconds": round(t_vt - t_topo, 2),
        "mesh_minus_cell_volume": float(sum(mvol[i] - by_id[i].volume for i in meshed_ids)),
        "face_meshes": {k: sum(1 for x in M.fkind.values() if x == k) for k in ("structured", "free", "morphed")},
        "forced_collapses": {
            k: sum(1 for a in forced_info if a["kind"] == k and a["status"].startswith("applied"))
            for k in ("short_edge_collapse", "short_chain_collapse")
        },
    }
    stats["adjustments"] = _adjustments(vt, topo, cells) + [
        {
            **{k_: v_ for k_, v_ in a.items() if not k_.startswith("_")},
            "bodies": [by_id[a["cell"]].body],
        }
        for a in forced_info
    ]
    stats["cap_repairs"] = dict(zip(("nodes_moved", "quads_split"), M.cap_repairs))
    stats["cap_parity"] = dict(getattr(M, "parity_info", None) or {})
    stats["odd_cap_ears"] = M.odd_cap_ears
    stats["cap_retries"] = cap_retries
    stats["sweep_info"] = per_cell
    stats["mesher"] = "toposweep"
    t_qual = time.perf_counter() - t0
    stats["timings"] = {
        "topology": round(t_topo, 2),
        "virtual_topology": round(t_vt - t_topo, 2),
        "classify_seed": round(t_seed - t_vt, 2),
        "sweep": round(t_sweep - t_seed, 2),
        "interface_check": round(t_iface - t_sweep, 2),
        "quality": round(t_qual - t_iface, 2),
    }
    unmeshed = [c.id for c in cells if c.id not in meshed_ids]
    for v in unmeshed:
        info = fail_info.get(v) or {}
        tp = tps_all.get(v)
        defect = tp.defect if tp is not None and not tp.ok else None
        why = why_not.get(v)
        cls = "no_direction" if dir_of[v][0] is None else _refusal_class(info.get("kind"), defect, why)
        rec(f"{ALGORITHMS['refused']}.{cls}", v, why=str(why or "")[:200])
    if o.refine_cuts:
        t_rc = time.perf_counter()
        try:
            # If an alternate fallback sweep direction hit a target-cap node conflict (capnodes),
            # restore the cell's original plate-normal refusal so the refiner proposes cuts along
            # its true plate normal instead of masking the underlying geometric defect.
            rc_dir = dict(dir_of)
            rc_tps = dict(tps_all)
            rc_fail = dict(fail_info)
            why_all = {v: why_not.get(v) for v in unmeshed}
            for v in unmeshed:
                if v in fallback_orig and (fail_info.get(v) or {}).get("kind") == "capnodes":
                    _orig_sd, orig_d, orig_why, orig_tp, orig_info = fallback_orig[v]
                    rc_dir[v] = orig_d
                    if orig_tp is not None:
                        rc_tps[v] = orig_tp
                    if orig_why is not None:
                        why_all[v] = orig_why
                    rc_fail.pop(v, None)
                    if orig_info is not None:
                        rc_fail[v] = orig_info
            stats.update(refine_cuts(vt, by_id, rc_tps, rc_dir, why_all, rc_fail, M, o, inside_of))
            for p in stats["refine_cuts"]:
                p[ALGORITHM_FIELD] = f"{ALGORITHMS['refine']}.{p['source']}"
                rec(
                    p[ALGORITHM_FIELD],
                    p["cell"],
                    id=p["id"],
                    priority=p["priority"],
                    why=str(p.get("why", ""))[:200],
                )
        except Exception as exc:  # noqa: BLE001 - never at the cost of the mesh
            stats["refine_error"] = f"{type(exc).__name__}: {exc}"[:1500]
        stats["timings"]["refine_cuts"] = round(time.perf_counter() - t_rc, 2)
    vol_all = sum(c.volume for c in cells) or 1.0
    stats.update(
        cells=len(cells),
        sweep_cells=len(tps),
        meshed_cells=len(meshed_ids),
        meshed_cell_ids=sorted(meshed_ids),
        topo_sweep_cell_ids=sorted(tps),
        meshed_volume_fraction=sum(c.volume for c in cells if c.id in meshed_ids) / vol_all,
        mesh_seconds=round(time.perf_counter() - t0, 2),
    )
    if o.order == 2 and blocks:
        node_ids, nodes, blocks = raise_order(node_ids, nodes, blocks, None)
        stats["elements"] = {k: int(len(v[0])) for k, v in blocks.items()}
        stats["by_type"] = {SECOND.get(k, k): v for k, v in stats["by_type"].items()}
    records.sort(key=lambda r: (-1 if r["cell"] is None else r["cell"], r[ALGORITHM_FIELD]))
    mesh = HexMesh(nodes, node_ids, blocks, cells, stats, records)
    if inp_path:
        write_inp(mesh, inp_path)
    return mesh


def _adjustments(vt, topo, cells) -> list[dict]:
    """Every virtual-topology vertex merge in the crevices shape (bodies, locator, kind, max move, volume
    delta, status), so it can be vetoed with skip_crevice."""
    owner = defaultdict(set)
    for c in cells:
        for f in topo.faces_of(c.id):
            for cu in topo.curves_of_face(f):
                for t in topo.edges[cu].verts:
                    owner[vt.vcl.get(t)].add(c.body)
    return [
        {
            "kind": "virtual_vertex_merge",
            "bodies": sorted(owner.get(k, ())),
            "locator": [round(float(x), 6) for x in vt.rep[k]],
            "max_move": round(float(vt.move[k]), 7),
            "volume_delta": 0.0,
            "status": "applied (mesh only; geometry and oracle unchanged)",
        }
        for k in vt.merged
    ]
