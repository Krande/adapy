"""classify_cell: the permitted mesh technique of one cell from its topology alone (spec v3).

The shared authority: the viewer runs a TypeScript port of it (``cellClassify.ts``) on the same golden
cases (``ada.hexpipe/cell-classify-cases@3``). The sweep test is the one of :mod:`.topo_sweep`, read
with the :data:`~.topo_sweep.SPEC_V3` rule. Input: the ``ada.hexpipe/topology@1`` / ``ada.topo@1``
shape of ONE cell::

    {"vertices": [[x, y, z], ...],
     "edges": [{"id", "verts": [i, j], "mid": [x, y, z]}, ...],
     "faces": [{"id", "edges": [edge ids], "normal": [nx, ny, nz], "point": [x, y, z]}, ...],
     "sweep_dir": [dx, dy, dz] | null}        # optional hint (the plate's thickness direction)

Optional (spec v3): faces[].surface ("plane" | ...), faces[].normal_at_point; merge_tol; element_size,
layer_size, min_layers (the mesher's sizes: enable the repair rounds of sweep_check); forced (vertex pairs).

Pure numpy, no CAD kernel.
"""

from __future__ import annotations

import numpy as np

from .topo_sweep import AR_INPLANE, SHORT_EDGE_REL, SPEC_V3, classify_rounds
from .topology import CellTopology, TopoCell, TopoEdge, TopoFace

TECHNIQUES = ("structured", "sweep", "free_hex", "hex_dominated", "free_tet")
REL_TOL = 1e-6  # point match: this times the cell's diagonal (at least 1e-7)
MERGE_TOL = 1e-3  # virtual topology: vertices closer than this (model units) are one (cell["merge_tol"] overrides)
MIN_LAYERS = 2  # cell["min_layers"] overrides


def _unit(v):
    v = np.asarray(v, float)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def _prep(cell):
    V = np.asarray(cell["vertices"], float).reshape(-1, 3)
    E = {e["id"]: e for e in cell["edges"]}
    diag = float(np.linalg.norm(V.max(0) - V.min(0))) if len(V) else 1.0
    tol = max(REL_TOL * diag, 1e-7, 0.005 * float(cell.get("merge_tol") or 1e-3))  # (published coordinates are rounded)
    faces = []
    for f in cell["faces"]:
        nv = f.get("normal")
        if nv is None or len(nv) != 3:
            nv = f.get("normal_at_point")  # (a curved face of topology@1: the normal at its point)
        n = _unit(nv) if nv is not None and len(nv) == 3 else np.zeros(3)  # (no normal: treated as curved)
        p = np.asarray(f["point"], float) if f.get("point") is not None and len(f["point"]) == 3 else np.zeros(3)
        es = [E[i] for i in f["edges"]]
        vids = sorted({v for e in es for v in e["verts"]})
        pts = np.vstack([V[vids]] + [np.asarray(e["mid"], float)[None] for e in es])
        if f.get("surface") is not None:  # (spec v3: the kernel's surface kind decides; the published vertices of
            # a planar face can sit millimetres off its plane: tolerant vertices)
            planar = bool(f["surface"] == "plane" and np.linalg.norm(n) > 0.5)
        else:
            planar = bool(np.linalg.norm(n) > 0.5 and np.abs((pts - p) @ n).max() <= 10 * tol) if len(pts) else True
        faces.append(dict(id=f["id"], n=n, p=p, edges=es, vids=vids, planar=planar, loops=_loops(es)))
    return V, E, faces, tol, diag


def _loops(es):
    """Number of closed boundary loops of a face (edges as vertex pairs; a closed edge is a loop)."""
    par = {}

    def find(a):
        while par.setdefault(a, a) != a:
            par[a] = par[par[a]]
            a = par[a]
        return a

    for e in es:
        a, b = e["verts"][0], e["verts"][-1]
        par[find(a)] = find(b)
    return len({find(v) for e in es for v in (e["verts"][0], e["verts"][-1])})


def cell_topology(cell: dict, prep=None) -> CellTopology:
    """The cell as a one-cell :class:`CellTopology` (cell id 0), faces carrying the spec's planar verdict."""
    V, E, faces, tol, diag = prep or _prep(cell)
    verts = {i: V[i] for i in range(len(V))}
    edges = {eid: TopoEdge(eid, [int(v) for v in e["verts"]], np.asarray(e["mid"], float)) for eid, e in E.items()}
    tf = {
        f["id"]: TopoFace(
            f["id"],
            [e["id"] for e in f["edges"]],
            "plane" if f["planar"] else "curved",
            f["n"] if np.linalg.norm(f["n"]) > 0 else None,
            None,
            f["p"],
        )
        for f in faces
    }
    cells = {0: TopoCell(0, [f["id"] for f in faces], V.mean(0) if len(V) else np.zeros(3))}
    return CellTopology(verts, edges, tf, cells)


def sweep_check(cell, d, prep=None):
    """(ok, reasons, info) of the cell as a TOPOLOGICAL sweep along d (spec v3): the sweep rule on the
    virtual topology, repeated after the mesher's repairs (short cap edges and the short cap chain of a
    triangular side face are collapsed) when the cell carries ``element_size``."""
    prep = prep or _prep(cell)
    tol = prep[3]
    topo = cell_topology(cell, prep)
    h = cell.get("element_size")
    h = float(h) if h else None
    lsize = float(cell.get("layer_size") or h) if h else 1.0
    # cell["forced"]: vertex index pairs already merged (collapses the mesher applied for neighbouring cells)
    forced = [(int(a), int(b)) for a, b in cell.get("forced") or []]
    vt, tps, why_not, _f, _info = classify_rounds(
        topo,
        {0: (_unit(d), 0, None)},
        None,
        float(cell.get("merge_tol") or MERGE_TOL),
        lsize,
        h,
        int(cell.get("min_layers") or MIN_LAYERS),
        AR_INPLANE,
        SHORT_EDGE_REL,
        rule=SPEC_V3,
        pt_tol=tol,
        forced=forced,
    )
    tp = tps.get(0) or vt.failed.get(0)
    if tp is None:
        return False, [why_not.get(0, "analysis failed")], {}
    if not tp.ok:
        return False, sorted(set(tp.codes)), {}
    source = None if tp.source_top is None else ("top" if tp.source_top else "bottom")
    info = dict(
        bottom=list(tp.bottom),
        top=list(tp.top),
        sides=list(tp.sides),
        source=source,
        collapsed=list(vt.collapsed_faces),
        repairs=list(vt.evaluated),
    )
    return True, [], info


def _box(faces, V, E):
    if len(faces) != 6 or any(len(f["edges"]) != 4 or f["loops"] != 1 for f in faces):
        return False
    if len(E) != 12 or len(V) != 8:
        return False
    deg = np.zeros(len(V), int)
    for e in E.values():
        for v in set(e["verts"]):
            deg[v] += 1
    return bool(np.all(deg == 3))


def classify_cell(cell: dict) -> dict:
    """{technique: the best permitted, permitted: [...], reasons: [...], sweep_dir}."""
    prep = _prep(cell)
    V, E, faces, tol, diag = prep
    reasons = []
    box = _box(faces, V, E)
    if not box:
        reasons.append("not a topological box")
    # sweep: the hint first, then the planar faces' normals
    cands = []
    if cell.get("sweep_dir") is not None:
        cands.append(_unit(cell["sweep_dir"]))
    for f in sorted((f for f in faces if f["planar"]), key=lambda f: -len(f["edges"])):
        cands.append(f["n"])
    uniq = []
    for d in cands:
        if not any(abs(float(d @ u)) > 0.9999 for u in uniq):
            uniq.append(d)
    sweep_ok, sweep_dir, first = False, None, None
    for d in uniq:
        ok, rs, info = sweep_check(cell, d, prep)
        if first is None:
            first = (d, rs, info)
        if ok:
            sweep_ok, sweep_dir, first = True, d, (d, rs, info)
            break
    if not sweep_ok and first is not None:
        reasons += first[1]
    permitted = []
    if box:
        permitted.append("structured")
    if sweep_ok:
        permitted.append("sweep")
    holes = any(f["loops"] > 1 for f in faces)
    curved = any(not f["planar"] for f in faces)
    if holes:
        reasons.append("face with a hole")
    if curved:
        reasons.append("non-planar face")
    convex = all(np.all((V - f["p"]) @ _outward(f, V) <= 10 * tol) for f in faces if f["planar"])
    if not convex:
        reasons.append("not convex")
    if not holes and not curved and convex:
        permitted.append("free_hex")
    permitted += ["hex_dominated", "free_tet"]
    if sweep_ok:  # (a sweepable cell: only the box and the reasons against it matter)
        reasons = [r for r in reasons if r in ("not a topological box",)]
    return dict(
        technique=permitted[0],
        permitted=permitted,
        reasons=sorted(set(reasons)),
        sweep_dir=None if sweep_dir is None else np.round(sweep_dir, 6).tolist(),
    )


def _outward(f, V):
    """The face normal pointing away from the cell's vertex centroid."""
    n = f["n"]
    return n if (f["p"] - V.mean(0)) @ n >= 0 else -n


_IDX: dict = {}


def topology_cell(topology: dict, cell_id: int, sweep_dir=None, mesh=None) -> dict:
    """One cell's input for classify_cell from a partition.json ``topology`` (ada.hexpipe/topology@1).
    ``mesh``: {element_size, layer_size, min_layers, merge_tol} of the mesher (spec v3: enables the repair rounds)."""
    key = id(topology)
    if key not in _IDX:
        _IDX.clear()
        _IDX[key] = (
            {c["id"]: c for c in topology["cells"]},
            {f["id"]: f for f in topology["faces"]},
            {e["id"]: e for e in topology["edges"]},
            {v["id"]: v["p"] for v in topology["vertices"]},
        )
    C, F, E, P = _IDX[key]
    faces = [F[f[0] if isinstance(f, (list, tuple)) else f] for f in C[cell_id]["faces"]]
    eids = sorted({e for f in faces for e in f["edges"]})
    vids = sorted({v for e in eids for v in E[e]["verts"]})
    loc = {v: i for i, v in enumerate(vids)}
    edges = [{"id": e, "verts": [loc[E[e]["verts"][0]], loc[E[e]["verts"][-1]]], "mid": E[e]["mid"]} for e in eids]
    out = {
        "vertices": [P[v] for v in vids],
        "edges": edges,
        "faces": [
            {
                "id": f["id"],
                "edges": f["edges"],
                "normal": f.get("normal"),
                "point": f.get("point"),
                **{k: f[k] for k in ("surface", "normal_at_point") if f.get(k) is not None},
            }
            for f in faces
        ],
        "sweep_dir": None if sweep_dir is None else list(sweep_dir),
    }
    for k in ("element_size", "layer_size", "min_layers", "merge_tol"):
        if mesh and mesh.get(k) is not None:
            out[k] = mesh[k]
    return out


def merge_topology(t1, t2):
    """The viewer's remove_partition_face on topology: the shared face goes; faces left with an edge no
    other face uses are joined (coplanar caps); edges and vertices nobody uses go."""
    f1 = {f["id"]: f for f in t1["faces"]}
    f2 = {f["id"]: f for f in t2["faces"]}
    shared = set(f1) & set(f2)
    faces = [f for f in t1["faces"] if f["id"] not in shared] + [f for f in t2["faces"] if f["id"] not in shared]
    pts, key = [], {}  # vertices: re-keyed by coordinates (two cells index them separately)

    def vid(p):
        k = tuple(np.round(p, 8))
        if k not in key:
            key[k] = len(pts)
            pts.append(list(p))
        return key[k]

    edges = {}
    for t in (t1, t2):
        for e in t["edges"]:
            edges[e["id"]] = {"id": e["id"], "verts": [vid(t["vertices"][v]) for v in e["verts"]], "mid": e["mid"]}
    while True:
        use = {}
        for f in faces:
            for e in f["edges"]:
                use.setdefault(e, []).append(f["id"])
        join = next(
            (
                (e, fs)
                for e, fs in use.items()
                if len(fs) == 2
                and abs(
                    float(
                        np.dot(
                            next(x for x in faces if x["id"] == fs[0])["normal"],
                            next(x for x in faces if x["id"] == fs[1])["normal"],
                        )
                    )
                )
                > 1 - 1e-9
            ),
            None,
        )
        if join is None:  # (an edge left between two coplanar faces of the merged cell: they become one face)
            break
        e, (a, b) = join
        fa = next(x for x in faces if x["id"] == a)
        fb = next(x for x in faces if x["id"] == b)
        if (
            not any(e in f["edges"] for f in faces if f["id"] not in (a, b))
            and set(fa["edges"]) & set(fb["edges"])
            and _was_shared_cap(e, shared, t1, t2)
        ):
            ne = sorted(set(fa["edges"]) ^ set(fb["edges"]))
            faces = [x for x in faces if x["id"] not in (a, b)] + [dict(fa, edges=ne)]
        else:
            break
    used = {e for f in faces for e in f["edges"]}
    E = [edges[e] for e in sorted(used)]
    vs = sorted({v for e in E for v in e["verts"]})
    ren = {v: i for i, v in enumerate(vs)}
    for e in E:
        e["verts"] = [ren[v] for v in e["verts"]]
    return {"vertices": [pts[v] for v in vs], "edges": E, "faces": faces, "sweep_dir": t1.get("sweep_dir")}


def _was_shared_cap(e, shared, t1, t2):
    """The edge belonged to the removed face (only such edges are dropped by the merge)."""
    for t in (t1, t2):
        for f in t["faces"]:
            if f["id"] in shared and e in f["edges"]:
                return True
    return False
