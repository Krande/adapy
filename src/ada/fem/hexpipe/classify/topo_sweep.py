"""The topological sweep test: the one sweep classifier of the mesher, the partitioner and the UI.

A cell sweeps along d when, after VIRTUAL TOPOLOGY (vertices closer than ``vt`` are one vertex;
edges and faces that collapse are ignored; a vertex within ``vt`` of a straight edge splits it):

- every face is a side (normal within the side tilt of perpendicular to d) or a planar end;
- every side face is mappable: one loop that reads bottom chain, rail, top chain, rail (4 logical
  corners; a chain may be several edges, so a near-180 degree vertex on one cap is fine);
- the boundary of each cap lies on the side faces;
- one cap (the target) is a single face, or the inner edges of the two caps correspond. The other
  cap (the source) may be several faces / carry imprints.

Caps need not be congruent: a tapered prism or a slightly different cap is a sweep. The test is
repeated (:func:`classify_rounds`) with the short cap edges and short cap chains collapsed at the
mesher's element size.

There is ONE engine. :class:`SweepRule` holds the few points where the mesher's reading and the
``classify_cell`` spec v3 reading (the UI's, with golden cases) historically differ; the two
settings are :data:`MESHER` and :data:`SPEC_V3`. Works on a :class:`.topology.CellTopology`.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from .topology import CellTopology

VT_REL = 0.1  # virtual-topology merge distance: vertices closer than this x the layer size are one
MAX_MOVE_REL = 0.25  # no adjustment may move geometry further than this x the element size
AR_INPLANE = 3.0  # in-plane seed size <= this x the through-thickness element size
SIDE_TILT_DEG = 25.0  # a linking (side) face may lean this far from the sweep direction (tapered prism)
VT_DEFAULT = 1e-3  # merge distance (model units) for the local test when no size is known
MAX_SOURCE_FACES = 8  # partitioner only: a cell with more faces on one cap is cut further (see local_check)
SHORT_EDGE_REL = 0.1  # a straight cap edge shorter than this x the in-plane element size is collapsed (virtual)
SEAM_DEG = 45.0  # stacked sides: an edge between two side faces within this angle of the cap planes is a seam
REPAIR_ROUNDS = 4  # evaluations of the sweep rule; the merges found in the last one are not re-evaluated
ANGLE_TOL_DEG = 1.0  # spec roles: a straight edge is along d within this angle
MAX_SHEAR_DEG = 60.0  # end faces: normal within this of d


@dataclass(frozen=True)
class SweepRule:
    """The points where the two historic readings differ (everything else is shared)."""

    name: str = "mesher"
    roles: str = (
        "prism"  # "prism": prism.analyse (normal samples, inside probes); "spec": one normal per face, curved faces by their edges
    )
    # line_rel ... key_plane: the spec's reading, which the mesher adopted in hexpipe stage 6 (the gate and
    # the subset mesh identically with either value; the mesher's old value is given as "was").
    # a line: the edge's mid within line_rel x vt (+ the point tolerance) of its chord's middle (was 0.25) ...
    line_rel: float = 0.5
    line_inclusive: bool = True  # (the distance test is <= rather than <; was <)
    kernel_lines: bool = False  # ... or the kernel calls it a line (was True)
    angled_planar_lines: bool = True  # ... or two planar faces of the cell meet on it at an angle (was False)
    # a closed virtual edge collapses when a line or: "length" < 4 vt | "mid" within 2 vt of its vertex (was length)
    closed_collapse: str = "mid"
    sorted_loops: bool = True  # face loops walked from the sorted edge list, else in curve order (was False)
    caps: str = "virtual"  # cap faces counted once per virtual face ("virtual") or per real face ("real")
    # "extent": the prism's extent <= 2 vt; "caps": the span of the caps' merged vertices (was extent)
    thin: str = "caps"
    # inner-edge keys slid onto the top face with the largest area | "most_edges" (was largest)
    key_plane: str = "most_edges"
    chord_lengths: bool = False  # a curved virtual edge's length: two chords through its mid, else the curve's length
    side_tilt_deg: float = SIDE_TILT_DEG
    seam_deg: float = SEAM_DEG
    side_stack: bool = True  # stacked sides (a side imprinted across the sweep) read storey by storey
    close_gap: bool = True  # an open side boundary (two odd vertices) proposes a virtual merge

    @classmethod
    def from_mesh_config(cls, mesh) -> "SweepRule":
        """The mesher's rule from a ``MeshConfig``-like object."""
        return cls(
            side_tilt_deg=mesh.side_tilt_deg,
            seam_deg=mesh.seam_deg,
            side_stack=mesh.side_stack,
            close_gap=mesh.close_gap,
        )


MESHER = SweepRule()
SPEC_V3 = SweepRule(
    "spec_v3",
    roles="spec",
    line_rel=0.5,
    line_inclusive=True,
    kernel_lines=False,
    angled_planar_lines=True,
    closed_collapse="mid",
    sorted_loops=True,
    caps="real",
    thin="caps",
    key_plane="most_edges",
    chord_lengths=True,
    side_stack=False,
    close_gap=False,
)


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def _near_pairs(P: np.ndarray, r: float):
    """Index pairs of points closer than r (grid hash)."""
    grid = defaultdict(list)
    keys = np.floor(P / r).astype(np.int64)
    for i, k in enumerate(map(tuple, keys)):
        grid[k].append(i)
    out = []
    for i, k in enumerate(map(tuple, keys)):
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for j in grid.get((k[0] + dx, k[1] + dy, k[2] + dz), ()):
                        if j > i and np.linalg.norm(P[i] - P[j]) < r:
                            out.append((i, j))
    return out


class VT:
    """Virtual topology of the cells ``vols`` of ``topo`` (None: every face of it)."""

    def __init__(
        self,
        topo: CellTopology,
        tol: float,
        vols=None,
        forced=(),
        rule: SweepRule = MESHER,
        pt_tol: float = 0.0,
        on_segment_batch_fn=None,
        forced_splits=(),
    ):
        """``forced``: pairs of vertex ids merged whatever their distance (short-edge collapses).
        ``pt_tol``: the point tolerance added to the line test (spec v3).
        ``forced_splits``: ``(a_tag, b_tag, c_tags)`` tuples forcing straight edges between clusters
        of ``a_tag`` and ``b_tag`` to split through the clusters of ``c_tags`` (rail-sliver collapse)."""
        self.topo, self.tol, self.rule, self.pt_tol = topo, tol, rule, pt_tol
        self.forced = list(forced)
        self.forced_splits = list(forced_splits)
        if vols is None:
            faces = sorted(topo.faces)
        else:
            faces = sorted({f for v in vols for f in topo.faces_of(v)})
        fcurves = {f: sorted(set(topo.curves_of_face(f))) for f in faces}
        curves = sorted({c for cs in fcurves.values() for c in cs})
        vtags = sorted({v for c in curves for v in topo.edges[c].verts})
        vi = {t: i for i, t in enumerate(vtags)}
        P = np.array([topo.vertices[t] for t in vtags], float).reshape(-1, 3)
        uf = _UF(len(vtags))
        for i, j in _near_pairs(P, tol) if len(P) else ():
            uf.union(i, j)
        for ta, tb in self.forced:
            if ta in vi and tb in vi:
                uf.union(vi[ta], vi[tb])
        roots = sorted({uf.find(i) for i in range(len(vtags))})
        ci = {r: k for k, r in enumerate(roots)}
        self.vcl = {t: ci[uf.find(i)] for t, i in vi.items()}  # vertex id -> cluster
        members = defaultdict(list)
        for t, i in vi.items():
            members[self.vcl[t]].append(i)
        self.members = [[vtags[i] for i in members[k]] for k in range(len(roots))]
        self.ctag = {k: vtags[m[0]] for k, m in members.items()}  # cluster -> its lowest vertex id
        self.cpts = {k: P[m] for k, m in members.items()}  # cluster -> its vertices' positions
        self.rep = np.array([P[members[k]].mean(0) for k in range(len(roots))]).reshape(-1, 3)
        self.move = np.array([np.linalg.norm(P[members[k]] - self.rep[k], axis=1).max() for k in range(len(roots))])
        self.merged = [k for k in range(len(roots)) if len(members[k]) > 1]
        if len(self.rep):
            spans = self.rep.max(0) - self.rep.min(0)
            self._seg_ax = int(np.argmax(spans))
            self._seg_ord = np.argsort(self.rep[:, self._seg_ax])
            self._seg_val = self.rep[self._seg_ord, self._seg_ax]
            self._seg_pts = self.rep[self._seg_ord]
        else:
            self._seg_ax = 0
            self._seg_ord = np.zeros(0, dtype=np.int64)
            self._seg_val = np.zeros(0, dtype=float)
            self._seg_pts = np.zeros((0, 3), dtype=float)
        # planar faces' normals per edge (the spec's "two planar faces meet at an angle": a line)
        self._pl = defaultdict(list)
        self._forced_split_map: dict[frozenset[int], set[int]] = defaultdict(set)
        for ta, tb, tcs in self.forced_splits:
            if ta in self.vcl and tb in self.vcl:
                ca, cb_ = self.vcl[ta], self.vcl[tb]
                if ca != cb_:
                    bucket = self._forced_split_map[frozenset((ca, cb_))]
                    for tc in tcs:
                        if tc in self.vcl:
                            cc = self.vcl[tc]
                            if cc != ca and cc != cb_:
                                bucket.add(cc)
        if rule.angled_planar_lines:
            for f in faces:
                face = topo.faces[f]
                if face.planar:
                    n = face.samples()[0] if len(face.samples()) else np.zeros(3)
                    for c in face.edges:
                        self._pl[c].append(n)
        # virtual edges
        self.ve_a, self.ve_b, self.ve_curve = [], [], []  # curve: None (straight) or (edge id, mid)
        self._skey = {}
        self._ckey = defaultdict(list)
        self.chain = {}  # real edge -> [(ve, dir)] from its start to its end; [] when collapsed
        self.collapsed_curves = []
        self._pre_on_seg: dict[int, list[int]] = {}
        if on_segment_batch_fn is not None and len(curves) > 32 and len(self.rep):
            batch_cs, batch_se = [], []
            cos_par = np.cos(np.radians(ANGLE_TOL_DEG))
            thr = rule.line_rel * self.tol + self.pt_tol
            for c in curves:
                edge = self.topo.edges[c]
                bt = edge.verts
                if not bt:
                    continue
                pts = self.topo.edge_points(c)
                s = self.vcl[min(bt, key=lambda t: np.linalg.norm(P[vi[t]] - pts[0]))]
                e = self.vcl[min(bt, key=lambda t: np.linalg.norm(P[vi[t]] - pts[2]))]
                if s == e:
                    continue
                dev = float(np.linalg.norm(pts[1] - 0.5 * (pts[0] + pts[2])))
                line = bool(rule.kernel_lines and edge.kind == "line") or (
                    dev <= thr if rule.line_inclusive else dev < thr
                )
                if rule.angled_planar_lines and not line:
                    ns = self._pl.get(c, [])
                    line = any(abs(float(a @ b)) < cos_par for i, a in enumerate(ns) for b in ns[i + 1 :])
                if line:
                    batch_cs.append(c)
                    batch_se.append((s, e))
            if batch_se:
                hits = on_segment_batch_fn(self.rep, np.asarray(batch_se, dtype=np.int32), float(self.tol))
                if hits is not None:
                    self._pre_on_seg = {c: [int(k) for k in ks] for c, ks in zip(batch_cs, hits)}
        for c in curves:
            self.chain[c] = self._curve_chain(c, P, vi)
            if not self.chain[c]:
                self.collapsed_curves.append(c)
        self.ve_len = np.array([self._ve_length(e) for e in range(len(self.ve_a))])
        # faces
        self.loops = {}  # real face -> list of loops [(ve, dir)]
        self.vface = {}  # real face -> canonical virtual face id (None when collapsed)
        self._fkey = {}
        self.vf_face = {}  # virtual face -> a real face
        self.collapsed_faces = []
        for f in faces:
            planar = topo.faces[f].planar
            cnt = defaultdict(int)
            for c in fcurves[f]:
                for e, _ in self.chain[c]:
                    cnt[e] += 1
            if planar:
                es = [e for e, n in cnt.items() if n % 2]
            elif cnt and all(n % 2 == 0 and self.ve_a[e] != self.ve_b[e] for e, n in cnt.items()):
                es = []  # a curved strip whose opposing rims merged onto the same virtual edge(s)
            else:
                es = list(cnt)
                if rule.sorted_loops:
                    es = sorted(es)
                deg = defaultdict(int)
                for e in es:
                    deg[self.ve_a[e]] += 1
                    deg[self.ve_b[e]] += 1
                es += [
                    e for e in es if self.ve_a[e] != self.ve_b[e] and deg[self.ve_a[e]] % 2 and deg[self.ve_b[e]] % 2
                ]
            if rule.sorted_loops and planar:
                es = sorted(es)
            if not es:
                self.vface[f] = None
                self.collapsed_faces.append(f)
                continue
            self.loops[f] = self._walk(es)
            key = tuple(sorted(set(es)))
            if key not in self._fkey:
                self._fkey[key] = len(self._fkey)
                self.vf_face[self._fkey[key]] = f
            self.vface[f] = self._fkey[key]

    # -- edges
    def _new_ve(self, a, b, curve):
        self.ve_a.append(a)
        self.ve_b.append(b)
        self.ve_curve.append(curve)
        return len(self.ve_a) - 1

    def _straight(self, p, q):
        a, b = (p, q) if p < q else (q, p)
        e = self._skey.get((a, b))
        if e is None:
            e = self._skey[(a, b)] = self._new_ve(a, b, None)
        return (e, 1 if p < q else -1)

    def _on_segment(self, s, e):
        ps, pe = self.rep[s], self.rep[e]
        L = float(np.linalg.norm(pe - ps))
        if L <= 0 or not len(self._seg_val):
            return []
        ax = self._seg_ax
        tol = self.tol
        lo_ax = min(float(ps[ax]), float(pe[ax])) - tol
        hi_ax = max(float(ps[ax]), float(pe[ax])) + tol
        i0 = int(np.searchsorted(self._seg_val, lo_ax, side="left"))
        i1 = int(np.searchsorted(self._seg_val, hi_ax, side="right"))
        if i1 <= i0:
            return []
        cand_pts = self._seg_pts[i0:i1]
        lo = np.minimum(ps, pe) - tol
        hi = np.maximum(ps, pe) + tol
        in_box = (
            (cand_pts[:, 0] >= lo[0])
            & (cand_pts[:, 0] <= hi[0])
            & (cand_pts[:, 1] >= lo[1])
            & (cand_pts[:, 1] <= hi[1])
            & (cand_pts[:, 2] >= lo[2])
            & (cand_pts[:, 2] <= hi[2])
        )
        if not in_box.any():
            return []
        sub_idx = np.nonzero(in_box)[0]
        sub_pts = cand_pts[sub_idx]
        u = (pe - ps) / L
        W = sub_pts - ps
        t = W @ u
        dist = np.linalg.norm(W - t[:, None] * u, axis=1)
        hit = np.nonzero((t > 0) & (t < L) & (dist < tol))[0]
        if not len(hit):
            return []
        orig = self._seg_ord[i0 + sub_idx[hit]]
        out = [(float(t[j]), int(k)) for j, k in zip(hit.tolist(), orig.tolist()) if k != s and k != e]
        return [k for _, k in sorted(out)]

    def _curve_chain(self, c, P, vi):
        edge = self.topo.edges[c]
        bt = edge.verts
        if not bt:
            return []
        pts = self.topo.edge_points(c)
        s = self.vcl[min(bt, key=lambda t: np.linalg.norm(P[vi[t]] - pts[0]))]
        e = self.vcl[min(bt, key=lambda t: np.linalg.norm(P[vi[t]] - pts[2]))]
        rule = self.rule
        dev = float(np.linalg.norm(pts[1] - 0.5 * (pts[0] + pts[2])))
        thr = rule.line_rel * self.tol + self.pt_tol
        line = bool(rule.kernel_lines and edge.kind == "line") or (dev <= thr if rule.line_inclusive else dev < thr)
        if rule.angled_planar_lines and not line and s != e:
            ns = self._pl.get(c, [])
            cos_par = np.cos(np.radians(ANGLE_TOL_DEG))
            line = any(abs(float(a @ b)) < cos_par for i, a in enumerate(ns) for b in ns[i + 1 :])
        if s == e:
            if rule.closed_collapse == "mid":
                if line or float(np.linalg.norm(pts[1] - self.rep[s])) < 2 * self.tol:
                    return []
            elif (edge.length if edge.length is not None else self._chords(s, e, pts[1])) < 4 * self.tol or line:
                return []
        if line:
            mid_ks = self._pre_on_seg.get(c)
            if mid_ks is None:
                mid_ks = self._on_segment(s, e)
            extra = self._forced_split_map.get(frozenset((s, e)))
            if extra:
                added = [k for k in extra if k != s and k != e and k not in mid_ks]
                if added:
                    mid_ks = list(mid_ks) + added
                    u_dir = self.rep[e] - self.rep[s]
                    mid_ks.sort(key=lambda k: float((self.rep[k] - self.rep[s]) @ u_dir))
            seq = [s] + list(mid_ks) + [e]
            return [self._straight(p, q) for p, q in zip(seq[:-1], seq[1:])]
        key = (min(s, e), max(s, e))
        for mid, ve in self._ckey[key]:
            if np.linalg.norm(mid - pts[1]) < 2 * self.tol:
                return [(ve, 1 if (self.ve_a[ve] == s or s == e) else -1)]
        ve = self._new_ve(s, e, (c, pts[1]))
        self._ckey[key].append((pts[1], ve))
        return [(ve, 1)]

    def _chords(self, a, b, mid):
        return float(np.linalg.norm(self.rep[a] - mid) + np.linalg.norm(mid - self.rep[b]))

    def _ve_length(self, e):
        if self.ve_curve[e] is None:
            return float(np.linalg.norm(self.rep[self.ve_a[e]] - self.rep[self.ve_b[e]]))
        c, mid = self.ve_curve[e]
        L = self.topo.edges[c].length
        if self.rule.chord_lengths or L is None:
            return self._chords(self.ve_a[e], self.ve_b[e], mid)
        return float(L)

    #: (c, n) -> (n, 3) points at equal parameter steps along real edge c, from its start to its end.
    #: Set by the mesher (through the CAD backend); classification never samples curves.
    sampler = None

    def points(self, e, n):
        """n+1 points along virtual edge e from a to b; a curved one through :attr:`sampler`, its ends
        moved onto the virtual vertices."""
        pa, pb = self.rep[self.ve_a[e]], self.rep[self.ve_b[e]]
        t = np.linspace(0, 1, n + 1)[:, None]
        if self.ve_curve[e] is None:
            return pa + t * (pb - pa)
        if self.sampler is None:
            raise RuntimeError("a curved virtual edge needs a curve sampler (VT.sampler)")
        X = np.asarray(self.sampler(self.ve_curve[e][0], n + 1), float).reshape(-1, 3)
        return X + (1 - t) * (pa - X[0]) + t * (pb - X[-1])

    def _walk(self, es):
        """Order edge instances into closed loops [(ve, dir)]; closed edges are taken first at a vertex."""
        inst = list(es)
        used = [False] * len(inst)
        at = defaultdict(list)
        for i, e in enumerate(inst):
            at[self.ve_a[e]].append(i)
            if self.ve_b[e] != self.ve_a[e]:
                at[self.ve_b[e]].append(i)
        loops = []
        for i0 in range(len(inst)):
            if used[i0]:
                continue
            e = inst[i0]
            used[i0] = True
            cur = self.ve_b[e]
            loop = [(e, 1)]
            while True:
                nxt = [i for i in at[cur] if not used[i]]
                if not nxt:  # (no stop at the start while edges remain there: a band's seam, a pinch)
                    break
                nxt.sort(key=lambda i: self.ve_a[inst[i]] != self.ve_b[inst[i]])  # closed edges first
                i = nxt[0]
                used[i] = True
                e = inst[i]
                d = 1 if self.ve_a[e] == cur else -1
                loop.append((e, d))
                cur = self.ve_b[e] if d > 0 else self.ve_a[e]
            loops.append(loop)
        return loops

    def start(self, step):
        e, d = step
        return self.ve_a[e] if d > 0 else self.ve_b[e]

    def end(self, step):
        e, d = step
        return self.ve_b[e] if d > 0 else self.ve_a[e]

    def summary(self):
        return {
            "tol": self.tol,
            "clusters_merged": len(self.merged),
            "max_move": float(self.move.max()) if len(self.move) else 0.0,
            "collapsed_edges": len(self.collapsed_curves),
            "collapsed_faces": len(self.collapsed_faces),
            "virtual_edges": len(self.ve_a),
            "virtual_faces": len(self._fkey),
        }


@dataclass
class TopoPrism:
    vol: int
    d: np.ndarray
    ok: bool = False
    reason: str = ""
    codes: list = field(default_factory=list)  # the spec v3 reason codes ("kink", "non-quad side face", ...)
    prism: object = None  # prism.Prism (roles, planes, extent) of the mesher's reading
    extent: float = 0.0
    bottom: list = field(default_factory=list)  # virtual faces (real faces with caps="real")
    top: list = field(default_factory=list)
    cap_faces: list = field(default_factory=list)  # the real faces counted for the caps, bottom then top
    sides: dict = field(default_factory=dict)  # side face -> (B chain, rail, T chain, rail), loop order
    rails: list = field(default_factory=list)  # unique rail chains as tuples of ve
    source_top: bool | None = None  # None: either cap may be the source
    repair: tuple | None = None  # (vertex id, vertex id, length): a short cap chain to collapse
    split_repair: tuple | None = None  # (a_id, b_id, (c_ids...), dist): a rail sliver to collapse by splitting a-b
    defect: tuple | None = None  # ("side", face) | ("caps", [(point, point)]): what makes the cell fail
    rail_pairs: list = field(default_factory=list)  # stacked sides: (rail, rail) of each storey
    inner_pairs: list = field(default_factory=list)  # corresponding inner cap edges: ((e_bot,), (e_top,))
    partial: list = field(default_factory=list)  # side faces that are one storey of a stacked side
    stack: list = field(default_factory=list)  # records of the stacked-side readings (locator, status)

    def fail(self, reason: str, code: str) -> "TopoPrism":
        self.ok, self.reason, self.codes = False, reason, [code]
        return self


def _runs(labels):
    n = len(labels)
    i0 = next((i for i in range(n) if labels[i] == "B" and labels[i - 1] != "B"), None)
    if i0 is None:  # (no bottom edge: read from the top chain, so a triangular face can be repaired)
        i0 = next((i for i in range(n) if labels[i] == "T" and labels[i - 1] != "T"), None)
    if i0 is None:
        return None, None
    order = [(i0 + k) % n for k in range(n)]
    runs = []
    for i in order:
        if runs and runs[-1][0] == labels[i]:
            runs[-1][1].append(i)
        else:
            runs.append([labels[i], [i]])
    return runs, order


def _storey(vt, loop, labels, scnt, d, seam_cos):
    """The chains (lower, rail, upper, rail) in loop order of a side face that is one storey of a stacked side, or
    None. A seam ("H") is a non-cap edge across d that another side face of the cell shares; the lower chain is a
    bottom-cap or a seam chain, the upper a top-cap or a seam chain."""
    if len({e for e, _ in loop}) != len(loop):
        return None  # a slit/seam loop that visits an edge twice is not a mappable 4-sided storey
    lab = []
    for (e, _), l in zip(loop, labels):
        if l == "R" and scnt.get(e, 0) >= 2 and vt.ve_a[e] != vt.ve_b[e]:
            u = vt.rep[vt.ve_b[e]] - vt.rep[vt.ve_a[e]]
            if abs(float(u @ d)) < seam_cos * float(np.linalg.norm(u)):
                l = "H"
        lab.append(l)
    if "H" not in lab:
        return None
    n = len(lab)
    i0 = next((i for i in range(n) if lab[i] != "R" and lab[i - 1] == "R"), None)
    if i0 is None:
        return None
    runs = []
    for i in [(i0 + k) % n for k in range(n)]:
        if runs and runs[-1][0] == lab[i]:
            runs[-1][1].append(i)
        else:
            runs.append([lab[i], [i]])
    if len(runs) != 4 or runs[1][0] != "R" or runs[3][0] != "R" or runs[2][0] == "R":
        return None
    ch = [[loop[i] for i in r[1]] for r in runs]

    def height(c):
        return float(np.mean([vt.rep[x] @ d for e, _ in c for x in (vt.ve_a[e], vt.ve_b[e])]))

    kinds = [runs[0][0], runs[2][0]]
    if height(ch[0]) > height(ch[2]):
        ch = ch[2:] + ch[:2]
        kinds = kinds[::-1]
    if kinds[0] == "T" or kinds[1] == "B":
        return None
    for r in (ch[1], ch[3]):  # the rails must rise: each from the lower chain's end to the upper chain's
        lo_, hi_ = sorted((float(vt.rep[vt.start(r[0])] @ d), float(vt.rep[vt.end(r[-1])] @ d)))
        if hi_ - lo_ <= 2.5 * vt.tol:
            return None
    return tuple(ch)


# ---- face roles
def _unit(v):
    v = np.asarray(v, float)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def _spec_roles(vt, vol, d, max_shear_deg):
    """Spec v3 roles: (bottom, top, sides) real faces and the reason codes. A planar face by its one normal;
    a curved face is a side when every edge keeps one level or is a rail, one at least is a rail, and its
    normal (when given) is within the side tilt of normal to d."""
    topo, rule, tol = vt.topo, vt.rule, vt.pt_tol
    sin_tol = np.sin(np.radians(rule.side_tilt_deg))
    cos_shear = np.cos(np.radians(max_shear_deg))
    cos_par = np.cos(np.radians(ANGLE_TOL_DEG))
    centre = topo.centre(vol)
    V = topo.vertices
    bottom, top, sides, codes = [], [], [], []

    def straight(a, b, m):
        if np.linalg.norm(b - a) <= tol:
            return False
        return float(np.linalg.norm(np.cross(m - a, _unit(b - a)))) <= 10 * tol

    for f in topo.faces_of(vol):
        if vt.vface.get(f) is None:
            continue  # collapsed by the virtual topology
        face = topo.faces[f]
        n = _unit(face.normal) if face.normal is not None else np.zeros(3)
        if face.planar:
            c = abs(float(n @ d))
            if c <= sin_tol:
                sides.append(f)
            elif c >= cos_shear:
                (bottom if (topo.face_centroid(f) - centre) @ d < 0 else top).append(f)
            else:
                codes.append("kink")
            continue
        ok_all, any_rail = True, False
        for c in face.edges:
            if not vt.chain[c]:
                continue
            ed = topo.edges[c]
            a, b, m = V[ed.verts[0]], V[ed.verts[-1]], np.asarray(ed.mid, float)
            pts = np.vstack([a, b, m])
            lev = float(np.ptp(pts @ d)) <= 10 * max(tol, 0.1 * vt.tol)
            along = straight(a, b, m) and abs(float(_unit(b - a) @ d)) >= cos_par
            ch = b - a
            L = float(np.linalg.norm(ch))
            rail = along or (L > tol and abs(float(ch @ d)) / L >= np.cos(np.radians(rule.side_tilt_deg)))
            ok_all &= lev or rail
            any_rail |= rail
        known = float(np.linalg.norm(n)) > 0.5
        if ok_all and any_rail and (not known or abs(float(n @ d)) <= sin_tol):
            sides.append(f)
        else:
            codes.append("curved end face")
    if not bottom or not top:
        codes.append("no end faces")
    return bottom, top, sides, sorted(set(codes))


def topo_prism(vt: VT, vol: int, d, angle_tol_deg=1.0, max_shear_deg=60.0, vetoed=()) -> TopoPrism:
    """The sweep reading of cell ``vol`` along ``d`` on the virtual topology ``vt``."""
    from .prism import analyse

    rule, topo = vt.rule, vt.topo
    d = np.asarray(d, float)
    d = d / np.linalg.norm(d)
    tp = TopoPrism(vol, d)
    if rule.roles == "spec":
        rb, rt, rs, codes = _spec_roles(vt, vol, d, max_shear_deg)
        if codes:
            tp.reason, tp.codes = "; ".join(codes), codes
            return tp
    else:
        collapsed = frozenset(f for f in topo.faces_of(vol) if vt.vface.get(f) is None)
        pr = analyse(
            topo,
            vol,
            d,
            angle_tol_deg,
            max_shear_deg,
            collapsed=collapsed,
            match=False,
            side_tilt_deg=rule.side_tilt_deg,
        )
        tp.prism = pr
        if not pr.ok:
            return tp.fail(pr.reason, "kink" if pr.bad else "no end faces")
        rb, rt, rs = pr.bottom, pr.top, pr.sides
    tp.extent = max(float((topo.face_vertices(f) @ d).max()) for f in rt) - min(
        float((topo.face_vertices(f) @ d).min()) for f in rb
    )
    if rule.thin == "extent" and (tp.prism.extent if tp.prism is not None else tp.extent) <= 2 * vt.tol:
        return tp.fail("cell thinner than the merge distance (absorbed by its neighbours)", "too thin")
    if rule.caps == "real":
        tp.bottom, tp.top = list(rb), list(rt)
        bf, tf = list(rb), list(rt)
    else:
        tp.bottom = sorted({vt.vface[f] for f in rb})
        tp.top = sorted({vt.vface[f] for f in rt})
        bf, tf = [vt.vf_face[f] for f in tp.bottom], [vt.vf_face[f] for f in tp.top]
    tp.cap_faces = bf + tf
    cb, ct = defaultdict(int), defaultdict(int)
    for fs, cnt in ((bf, cb), (tf, ct)):
        for f in fs:
            for loop in vt.loops[f]:
                for e, _ in loop:
                    cnt[e] += 1
    if rule.thin == "caps":
        lo = min(float(vt.rep[c] @ d) for x in cb for c in (vt.ve_a[x], vt.ve_b[x]))
        hi = max(float(vt.rep[c] @ d) for x in ct for c in (vt.ve_a[x], vt.ve_b[x]))
        if hi - lo <= 2 * vt.tol:
            return tp.fail("cell thinner than the merge distance (absorbed by its neighbours)", "too thin")
    if set(cb) & set(ct):
        return tp.fail("kink: the caps meet in an edge", "kink")
    covered = set()
    rails = set()
    side_fs = list(rs) if rule.caps == "real" else [vt.vf_face[x] for x in sorted({vt.vface[f] for f in rs})]
    side_key = (lambda f: f) if rule.caps == "real" else (lambda f: vt.vface[f])
    seam_cos = math.cos(math.radians(rule.seam_deg))
    scnt = defaultdict(int)  # virtual edge -> side faces of this cell on it
    for f in side_fs:
        for loop in vt.loops[f]:
            for e in {e for e, _ in loop}:
                scnt[e] += 1
    partial = []  # side faces that are one storey of a stacked side
    for f in side_fs:
        loops = vt.loops[f]
        if len(loops) != 1:
            tp.fail("side face with a hole", "non-quad side face")
            tp.defect = ("side", side_key(f))
            # an OPEN boundary reads as several loops too: exactly two vertices of odd degree = one gap (a tiny edge
            # lost between two vertices further apart than the merge distance). Closing it is a virtual merge of the
            # two (recorded and limited like a short chain collapse, see classify_rounds)
            if rule.close_gap:
                deg = defaultdict(int)
                for lp in loops:
                    for e, _ in lp:
                        deg[vt.ve_a[e]] += 1
                        deg[vt.ve_b[e]] += 1
                odd = [k for k, n_ in deg.items() if n_ % 2]
                if len(odd) == 2:
                    gap = float(np.linalg.norm(vt.rep[odd[0]] - vt.rep[odd[1]]))
                    tp.repair = (vt.ctag[odd[0]], vt.ctag[odd[1]], gap)
                    tp.reason += f" (open boundary: a gap of {gap * 1e3:.2f} mm)"
            return tp
        loop = loops[0]
        labels = ["B" if e in cb else "T" if e in ct else "R" for e, _ in loop]
        runs, order = _runs(labels)
        if rule.side_stack and (runs is None or [r[0] for r in runs] != ["B", "R", "T", "R"]):
            # a STACKED side (bevel root face + bevel face, a side imprinted across the sweep): this face is one
            # storey of it; its seams with the other side faces are its lower / upper chain
            ch = _storey(vt, loop, labels, scnt, d, seam_cos)
            if ch is not None:
                mids = [
                    0.5 * (vt.rep[vt.ve_a[e]] + vt.rep[vt.ve_b[e]])
                    for c_ in (ch[0], ch[2])
                    for e, _ in c_
                    if e not in cb and e not in ct
                ]
                if any(np.linalg.norm(m - x) < 2e-3 for m in mids for x in vetoed):
                    tp.stack.append(
                        {
                            "locator": [round(float(x), 6) for x in mids[0]],
                            "status": "skipped",
                            "reason": "vetoed (skip_crevice)",
                        }
                    )
                else:
                    tp.sides[side_key(f)] = ch
                    partial.append(side_key(f))
                    covered.update(e for e, _ in ch[0] + ch[2])
                    for r in (ch[1], ch[3]):
                        rails.add(tuple(sorted(e for e, _ in r)))
                    tp.stack.append(
                        {
                            "locator": [round(float(x), 6) for x in np.mean(mids, axis=0)],
                            "seam_edges": len(mids),
                            "status": "applied (mesh only; geometry and oracle unchanged)",
                        }
                    )
                    continue
        if runs is None or [r[0] for r in runs] != ["B", "R", "T", "R"]:
            at = vt.rep[[vt.ve_a[e] for e, _ in loop]].mean(0)
            tp.fail(
                "side face not mappable (no 4 logical corners): "
                + ("".join(r[0] for r in runs) if runs else "loop " + "".join(labels)[:12])
                + " at "
                + ",".join(f"{x:.3f}" for x in at)
                + f" ({len(loops)} loop(s))",
                "non-quad side face",
            )
            tp.defect = ("side", side_key(f))
            caps = [r for r in runs or [] if r[0] in "BT"]
            if len(caps) == 1 and len(runs) <= 3:  # a triangular side face: collapsing its short cap chain repairs it
                ch = [loop[i] for i in caps[0][1]]
                tp.repair = (vt.ctag[vt.start(ch[0])], vt.ctag[vt.end(ch[-1])], float(sum(vt.ve_len[e] for e, _ in ch)))
            elif len(caps) == 0 and len(loop) >= 3 and all(vt.ve_curve[e] is None for e, _ in loop):
                # A zero-cap-edge rail sliver (e.g. a narrow crescent/triangle between a straight rail and a
                # neighbouring split rail): splitting the longest chord edge at the opposite rail vertices
                # collapses the sliver face conformally across all cells sharing that rail.
                e_long = max((e for e, _ in loop), key=lambda e: float(vt.ve_len[e]))
                a, b = vt.ve_a[e_long], vt.ve_b[e_long]
                pa, pb = vt.rep[a], vt.rep[b]
                L_long = float(np.linalg.norm(pb - pa))
                if L_long > 1e-12 and a != b:
                    u_long = (pb - pa) / L_long
                    others = sorted({k for e, _ in loop for k in (vt.ve_a[e], vt.ve_b[e]) if k != a and k != b})
                    if others:
                        dists = []
                        ok_proj = True
                        for k in others:
                            w = vt.rep[k] - pa
                            t_proj = float(w @ u_long)
                            if not (1e-6 * L_long < t_proj < (1.0 - 1e-6) * L_long):
                                ok_proj = False
                                break
                            dists.append(float(np.linalg.norm(w - t_proj * u_long)))
                        if ok_proj and max(dists) <= 0.25 * L_long:
                            tp.split_repair = (
                                vt.ctag[a],
                                vt.ctag[b],
                                tuple(vt.ctag[k] for k in others),
                                max(dists),
                            )
            return tp
        ch = [[loop[i] for i in r[1]] for r in runs]
        # Reject a multi-edge rail chain that detours horizontally (perpendicular to d) into a
        # deep notch/step on the side face: it is not a monotonic rail and would unbalance seeds.
        step_tol = 0.25 * max(float(tp.extent), 1e-6)
        has_step_rail = False
        for r_ch in (ch[1], ch[3]):
            if len(r_ch) < 2:
                continue
            for e_r, _ in r_ch:
                pa_r, pb_r = vt.rep[vt.ve_a[e_r]], vt.rep[vt.ve_b[e_r]]
                l_r = float(vt.ve_len[e_r])
                if l_r > step_tol and abs(float((pb_r - pa_r) @ d)) < 0.25 * l_r:
                    has_step_rail = True
                    break
            if has_step_rail:
                break
        if has_step_rail:
            at = vt.rep[[vt.ve_a[e] for e, _ in loop]].mean(0)
            tp.fail(
                "side face not mappable (stepped rail) at " + ",".join(f"{x:.3f}" for x in at),
                "non-quad side face",
            )
            tp.defect = ("side", side_key(f))
            return tp
        tp.sides[side_key(f)] = tuple(ch)
        covered.update(e for e, _ in ch[0] + ch[2])
        for r in (ch[1], ch[3]):
            rails.add(tuple(sorted(e for e, _ in r)))
    tp.rails = sorted(rails)
    if not tp.sides:
        return tp.fail("no side faces", "caps differ")
    if partial:
        # stacked sides: the rails that count the layers are the full-height ones (walked up from the bottom cap
        # over the storeys' rail edges); each storey's two rails must carry the same count
        up = defaultdict(set)
        for r in rails:
            for e in r:
                a, b = vt.ve_a[e], vt.ve_b[e]
                if vt.rep[a] @ d > vt.rep[b] @ d:
                    a, b = b, a
                up[a].add((e, b))
        bv = {x for e in cb for x in (vt.ve_a[e], vt.ve_b[e])}
        tv = {x for e in ct for x in (vt.ve_a[e], vt.ve_b[e])}
        full = set()
        for v0 in sorted(bv):
            path, cur = [], v0
            while cur not in tv and len(up.get(cur, ())) == 1 and len(path) < 64:
                e, cur = next(iter(up[cur]))
                path.append(e)
            if len(up.get(cur, ())) > 1 and cur not in tv:
                tp.fail(
                    "side face not mappable (no 4 logical corners): stacked side whose rail branches at "
                    + ",".join(f"{x:.3f}" for x in vt.rep[cur]),
                    "non-quad side face",
                )
                tp.defect = ("side", partial[0])
                return tp
            if path and cur in tv:
                full.add(tuple(sorted(path)))
        if not full:
            tp.fail(
                "side face not mappable (no 4 logical corners): stacked side without a full-height rail",
                "non-quad side face",
            )
            tp.defect = ("side", partial[0])
            return tp
        tp.rails = sorted(full)
        tp.rail_pairs = [(tuple(e for e, _ in tp.sides[f][1]), tuple(e for e, _ in tp.sides[f][3])) for f in partial]
        tp.partial = list(partial)
    for cnt, name in ((cb, "bottom"), (ct, "top")):
        if any(n == 1 and e not in covered for e, n in cnt.items()):
            return tp.fail(f"{name} cap boundary not on a side face", "caps differ")
    nb = len(tp.bottom) if rule.caps == "virtual" else len({vt.vface[f] for f in bf})
    nt = len(tp.top) if rule.caps == "virtual" else len({vt.vface[f] for f in tf})
    if nt == 1 and nb == 1:
        tp.source_top = None
    elif nt == 1:
        tp.source_top = False
    elif nb == 1:
        tp.source_top = True
    else:
        # both caps carry inner edges: they must correspond (the target's must exist on the source)
        plane = _key_plane(vt, tp, tf, d)
        sb = _inner_segments(vt, cb, plane, d)
        st = _inner_segments(vt, ct, plane, d)
        q_tol = 3.0 * vt.tol

        def _seg_hit(s1, s2) -> bool:
            p1, q1 = s1[0], s1[1]
            p2, q2 = s2[0], s2[1]
            d_dir = max(float(np.linalg.norm(p1 - p2)), float(np.linalg.norm(q1 - q2)))
            d_rev = max(float(np.linalg.norm(p1 - q2)), float(np.linalg.norm(q1 - p2)))
            return min(d_dir, d_rev) <= q_tol

        b_hit = [next((j for j, s2 in enumerate(st) if _seg_hit(s1, s2)), -1) for s1 in sb]
        t_hit = [next((i for i, s1 in enumerate(sb) if _seg_hit(s1, s2)), -1) for s2 in st]
        t_in_b = all(i >= 0 for i in t_hit)
        b_in_t = all(j >= 0 for j in b_hit)
        if t_in_b:
            tp.source_top = False
        elif b_in_t:
            tp.source_top = True
        else:
            tp.fail("caps differ: both ends carry imprints that do not correspond", "caps differ")
            unmatched = [(s[2], s[3]) for s, j in zip(sb, b_hit) if j < 0] + [
                (s[2], s[3]) for s, i in zip(st, t_hit) if i < 0
            ]
            tp.defect = ("caps", unmatched)
            return tp
        tp.inner_pairs = [
            (sb[i][4], st[j][4])
            for i, j in enumerate(b_hit)
            if j >= 0 and len(sb[i][4]) == 1 and len(st[j][4]) == 1 and sb[i][4] != st[j][4]
        ]
    # Also pair aligned sub-chains on multi-edge side faces whose cap chains share projected
    # intermediate imprint vertices (sliding along d). Keeping opposite imprint segments locked to
    # equal seed counts prevents M.seed() from shifting imprint junctions sideways across a cap.
    q_sub = max(3.0 * vt.tol, 2e-3)
    for f_s, ch_s in tp.sides.items():
        if f_s in tp.partial:
            continue
        b_ch, t_ch = ch_s[0], ch_s[2]
        if len(b_ch) + len(t_ch) <= 2:
            continue
        t_rev = [(e, -sgn) for e, sgn in reversed(t_ch)]
        bv = [vt.start(b_ch[0])] + [vt.end(s) for s in b_ch]
        tv = [vt.start(t_rev[0])] + [vt.end(s) for s in t_rev]
        Pb = vt.rep[bv]
        Pt = vt.rep[tv]
        Pb_p = Pb - np.outer(Pb @ d, d)
        Pt_p = Pt - np.outer(Pt @ d, d)
        if float(np.linalg.norm(Pb_p[0] - Pt_p[0])) > q_sub or float(np.linalg.norm(Pb_p[-1] - Pt_p[-1])) > q_sub:
            continue
        cuts = [(0, 0)]
        last_j = 0
        for i in range(1, len(bv) - 1):
            dists = np.linalg.norm(Pt_p[last_j + 1 : len(tv) - 1] - Pb_p[i], axis=1)
            if len(dists):
                j_rel = int(np.argmin(dists))
                if float(dists[j_rel]) <= q_sub:
                    last_j = last_j + 1 + j_rel
                    cuts.append((i, last_j))
        cuts.append((len(bv) - 1, len(tv) - 1))
        if len(cuts) >= 3:
            for (i0, j0), (i1, j1) in zip(cuts[:-1], cuts[1:]):
                eb_sub = tuple(e for e, _ in b_ch[i0:i1])
                et_sub = tuple(e for e, _ in t_rev[j0:j1])
                if len(eb_sub) == 1 and len(et_sub) == 1 and eb_sub != et_sub:
                    tp.inner_pairs.append((eb_sub, et_sub))
    tp.ok, tp.reason, tp.codes = True, "", []
    return tp


def _key_plane(vt, tp, top_faces, d):
    """The plane the inner cap edges are slid onto: (n, c) of n.x = c, or (n, a point of it)."""
    topo = vt.topo
    if vt.rule.key_plane == "largest" and tp.prism is not None:
        n, c = tp.prism.planes[max(tp.prism.top, key=lambda f: topo.face_area(f))]
        return n, c, None
    g = max(top_faces, key=lambda f: len(topo.faces[f].edges))
    n = _unit(topo.faces[g].normal) if topo.faces[g].normal is not None else np.zeros(3)
    return n, None, topo.face_centroid(g)


def _inner_segments(vt, cnt, plane, d) -> list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, tuple[int, ...]]]:
    """Logical inner cap segments slid along ``d`` onto the key plane:
    ``(slid_a, slid_b, orig_a, orig_b, edge_tuple)``.

    Collinear connected inner straight edges meeting at a degree-2 inner vertex are merged into one
    logical segment so an extra imprint vertex on one cap does not cause a false ``caps differ``.
    Matched by direct Euclidean distance rather than quantized grid buckets so coordinates near a
    half-integer multiple of ``3 * vt.tol`` never split across rounding boundaries."""
    n, c, g = plane
    out = []

    def _slide(cl: int) -> np.ndarray:
        p = vt.rep[cl]
        return p + d * ((c - n @ p) / (n @ d)) if g is None else p + d * (float((g - p) @ n) / float(n @ d))

    straight = []
    curved = []
    for e, k in cnt.items():
        if k < 2:
            continue
        if vt.ve_curve[e] is None and vt.ve_a[e] != vt.ve_b[e]:
            straight.append(e)
        else:
            curved.append(e)
    for e in curved:
        a, b = vt.ve_a[e], vt.ve_b[e]
        out.append((_slide(a), _slide(b), vt.rep[a].copy(), vt.rep[b].copy(), (e,)))
    adj: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for e in straight:
        a, b = vt.ve_a[e], vt.ve_b[e]
        adj[a].append((e, b))
        adj[b].append((e, a))
    merge_v: set[int] = set()
    for v, inc in adj.items():
        if len(inc) != 2:
            continue
        (_e1, n1), (_e2, n2) = inc
        u1 = _slide(n1) - _slide(v)
        u2 = _slide(n2) - _slide(v)
        l1, l2 = float(np.linalg.norm(u1)), float(np.linalg.norm(u2))
        if l1 > 1e-12 and l2 > 1e-12 and float(u1 @ u2) / (l1 * l2) < -0.9998:
            merge_v.add(v)
    used_e: set[int] = set()
    for e in straight:
        if e in used_e:
            continue
        chain_e = [e]
        used_e.add(e)
        a, b = vt.ve_a[e], vt.ve_b[e]
        cur = a
        while cur in merge_v:
            nxt = [x for x in adj[cur] if x[0] not in used_e]
            if not nxt:
                break
            e2, nb = nxt[0]
            used_e.add(e2)
            chain_e.insert(0, e2)
            cur = nb
        end_a = cur
        cur = b
        while cur in merge_v:
            nxt = [x for x in adj[cur] if x[0] not in used_e]
            if not nxt:
                break
            e2, nb = nxt[0]
            used_e.add(e2)
            chain_e.append(e2)
            cur = nb
        end_b = cur
        out.append((_slide(end_a), _slide(end_b), vt.rep[end_a].copy(), vt.rep[end_b].copy(), tuple(chain_e)))
    return out


def local_check(
    topo: CellTopology,
    vol: int,
    d,
    angle_tol_deg=1.0,
    max_shear_deg=60.0,
    vt_tol: float = VT_DEFAULT,
    max_source_faces: int = MAX_SOURCE_FACES,
    rule: SweepRule | None = None,
    many_to_one_cap: int = 0,
) -> TopoPrism:
    """The topological sweep test of one cell on its own (its own vertices only)."""
    vt = VT(topo, vt_tol, [vol], rule=rule or MESHER)
    tp = topo_prism(vt, vol, d, angle_tol_deg, max_shear_deg)
    # the partitioner keeps cutting a cell whose source cap is a patchwork: such cells pass the topological
    # test but their morphed mesh tends to fail the quality gate somewhere (one bad spot loses the whole cell).
    # Clean many-to-one prisms (single clean target face) tolerate a higher source-face limit when configured.
    cap_lim = max(max_source_faces, many_to_one_cap) if min(len(tp.bottom), len(tp.top)) == 1 else max_source_faces
    if tp.ok and max(len(tp.bottom), len(tp.top)) > cap_lim:
        tp.ok, tp.reason = (
            False,
            f"source cap has {max(len(tp.bottom), len(tp.top))} faces (more than {cap_lim}): cut further",
        )
    return tp


def classify_rounds(
    topo: CellTopology,
    dir_of: dict,
    vols,
    tol: float,
    lsize: float,
    element_size: float | None,
    min_layers: int,
    ar_in: float = AR_INPLANE,
    short_rel: float = SHORT_EDGE_REL,
    vetoed=(),
    rule: SweepRule = MESHER,
    angle_tol_deg: float = 1.0,
    max_shear_deg: float = 60.0,
    pt_tol: float = 0.0,
    forced=(),
    on_segment_batch_fn=None,
):
    """The cell classification: `topo_prism` on one virtual topology of ``vols`` (None: the whole topology),
    repeated (max 4 rounds) with the short cap edges / short cap chains collapsed at mesh-size scale.
    ``dir_of``: {cell: (sweep direction or None, cell id, reason when no direction)}. Without an
    ``element_size`` there is one round and no repair. ``forced``: merges already applied.
    Returns (vt, {cell: TopoPrism of the sweepable cells}, {cell: why not}, forced pairs, adjustment records);
    ``vt.failed`` holds the failing cells' TopoPrism and ``vt.evaluated`` the records applied before the
    last evaluation."""
    forced, forced_info = list(forced), []
    forced_splits: list[tuple[int, int, tuple[int, ...]]] = []
    done_splits: set[tuple[frozenset[int], int]] = set()
    vetoed = [np.asarray(x, float) for x in vetoed]
    for _rnd in range(REPAIR_ROUNDS):  # classify; collapse short edges / short cap chains at mesh-size scale; again
        vt = VT(
            topo,
            tol,
            vols,
            forced=forced,
            rule=rule,
            pt_tol=pt_tol,
            on_segment_batch_fn=on_segment_batch_fn,
            forced_splits=forced_splits,
        )
        n_info = len(forced_info)
        tps, why_not, new, new_splits, fails = {}, {}, [], [], {}
        for v, (d_, cid, reason_) in dir_of.items():
            if d_ is None:
                why_not[v] = reason_ or "no sweep direction"
                continue
            try:
                tp = topo_prism(vt, v, d_, angle_tol_deg, max_shear_deg, vetoed=vetoed)
            except Exception as exc:
                why_not[v] = f"analysis failed: {str(exc)[:80]}"
                continue
            if not element_size:
                (tps if tp.ok else fails)[v] = tp
                if not tp.ok:
                    why_not[v] = tp.reason
                continue
            ext = tp.prism.extent if tp.prism is not None else tp.extent
            nl_ = max(min_layers, math.ceil(ext / lsize - 1e-9))
            size = min(element_size, ar_in * ext / nl_) if ext > 0 else element_size
            if tp.ok:
                tps[v] = tp
                rail_pairs = (
                    {(min(vt.ve_a[e], vt.ve_b[e]), max(vt.ve_a[e], vt.ve_b[e])) for r in tp.rails for e in r}
                    if rule.caps == "real"
                    else set()
                )
                # edges far below the element size on the caps: collapsed (virtual), recorded
                for f in tp.cap_faces:
                    for loop in vt.loops[f]:
                        for e, _ in loop:
                            if (
                                vt.ve_a[e] == vt.ve_b[e]
                                or vt.ve_len[e] >= short_rel * size - 1e-6
                                or (min(vt.ve_a[e], vt.ve_b[e]), max(vt.ve_a[e], vt.ve_b[e])) in rail_pairs
                            ):
                                continue
                            if vt.ve_curve[e] is not None:
                                # Allow collapsing a tiny, nearly-straight curved stub (e.g. a
                                # 1-5 mm fillet fragment with negligible sagitta).
                                pa, pb = vt.rep[vt.ve_a[e]], vt.rep[vt.ve_b[e]]
                                mid = np.asarray(vt.ve_curve[e][1], float)
                                sag = float(np.linalg.norm(mid - 0.5 * (pa + pb)))
                                if sag >= 0.05 * max(float(vt.ve_len[e]), 1e-12):
                                    continue
                            new.append(
                                (
                                    vt.ctag[vt.ve_a[e]],
                                    vt.ctag[vt.ve_b[e]],
                                    float(vt.ve_len[e]),
                                    "short_edge_collapse",
                                    cid,
                                )
                            )
            else:
                why_not[v] = tp.reason
                fails[v] = tp
                if tp.repair is not None and tp.repair[2] <= 2 * MAX_MOVE_REL * size:
                    new.append((tp.repair[0], tp.repair[1], tp.repair[2], "short_chain_collapse", cid))
                elif tp.split_repair is not None and tp.split_repair[3] <= short_rel * size:
                    new_splits.append(
                        (tp.split_repair[0], tp.split_repair[1], tp.split_repair[2], tp.split_repair[3], cid)
                    )
        vt.evaluated = [
            dict(kind=fi["kind"], verts=[int(x) for x in fi["_ab"]], length=round(float(fi["length"]), 9))
            for fi in forced_info[:n_info]
            if "_ab" in fi and fi["status"].startswith("applied")
        ]
        if not element_size:
            break
        done = {(a, b) for a, b in forced} | {(b, a) for a, b in forced}
        rails = {
            frozenset((vt.ctag[vt.ve_a[e]], vt.ctag[vt.ve_b[e]])) for tp in tps.values() for r in tp.rails for e in r
        }
        # Guard against short_edge_collapse pinching ONE end of a rectangular/parallelogram strip
        # face into a degenerate acute triangle (e.g. a 5 mm x 250 mm flange overhang or a chain of
        # collinear rectangular strips along a wall where one end is protected as a rail or by a
        # thinner neighbour's threshold). Iterate to a fixed point on the actually admitted pairs so
        # protecting one end propagates cleanly along the entire rectangular strip chain.
        ve_by_pair: dict[frozenset[int], int] = {}
        for e_i in range(len(vt.ve_a)):
            ve_by_pair[frozenset((vt.ve_a[e_i], vt.ve_b[e_i]))] = e_i
        # Group consecutive collinear edges of each single-loop planar/straight face into logical
        # sides so a 4-sided rectangular strip whose long side is split by an imprint vertex (5+
        # edges) is still recognized as a 4-sided strip.
        rect_sides: dict[int, list[tuple[list[int], np.ndarray, float]]] = {}
        ve_faces: dict[int, list[int]] = defaultdict(list)
        for rf_, lps_ in vt.loops.items():
            if len(lps_) != 1 or len(lps_[0]) < 4:
                continue
            lp_ = lps_[0]
            sides_: list[tuple[list[int], np.ndarray, float]] = []
            valid_lp = True
            for e_i, sgn_ in lp_:
                pa = vt.rep[vt.ve_a[e_i]]
                pb = vt.rep[vt.ve_b[e_i]]
                dv_ = (pb - pa) if sgn_ > 0 else (pa - pb)
                ln_ = float(np.linalg.norm(dv_))
                if ln_ <= 1e-9:
                    valid_lp = False
                    break
                u_ = dv_ / ln_
                if sides_ and float(sides_[-1][1] @ u_) > 0.98:
                    prev_es, prev_u, prev_l = sides_[-1]
                    prev_es.append(e_i)
                    sides_[-1] = (prev_es, prev_u, prev_l + float(vt.ve_len[e_i]))
                else:
                    sides_.append(([e_i], u_, float(vt.ve_len[e_i])))
            if not valid_lp or len(sides_) < 4:
                continue
            if len(sides_) > 4 and float(sides_[-1][1] @ sides_[0][1]) > 0.98:
                sides_[0] = (sides_[-1][0] + sides_[0][0], sides_[0][1], sides_[-1][2] + sides_[0][2])
                sides_.pop()
            if len(sides_) == 4:
                rect_sides[rf_] = sides_
                for es_, _u, _l in sides_:
                    if len(es_) == 1:
                        ve_faces[es_[0]].append(rf_)

        V = topo.vertices
        admitted = []
        seen_new: set[tuple[int, int]] = set()
        for a, b, L, kind, cid in new:
            if (a, b) in done or (a, b) in seen_new or a == b:
                continue
            if kind == "short_edge_collapse" and frozenset((a, b)) in rails:
                continue  # (never a through-thickness edge of any cell)
            mid = 0.5 * (np.asarray(V[a]) + np.asarray(V[b]))
            if any(np.linalg.norm(mid - x) < 2e-3 for x in vetoed):
                forced_info.append(
                    {
                        "kind": kind,
                        "locator": [round(float(x), 6) for x in mid],
                        "max_move": 0.0,
                        "length": L,
                        "status": "skipped",
                        "reason": "vetoed (skip_crevice)",
                        "cell": cid,
                        "volume_delta": 0.0,
                    }
                )
                done.add((a, b))
                continue
            seen_new.add((a, b))
            admitted.append((a, b, L, kind, cid, mid))

        active_short_pairs: set[frozenset[int]] = {
            frozenset((vt.vcl[a], vt.vcl[b]))
            for a, b, _L, kind, _cid, _mid in admitted
            if kind in ("short_edge_collapse", "short_chain_collapse") and a in vt.vcl and b in vt.vcl
        }

        def _pinches_rect_strip(a_tag: int, b_tag: int) -> bool:
            ca, cb = vt.vcl.get(a_tag), vt.vcl.get(b_tag)
            if ca is None or cb is None or ca == cb:
                return False
            ei = ve_by_pair.get(frozenset((ca, cb)))
            if ei is None:
                return False
            le = float(vt.ve_len[ei])
            if le <= 1e-9:
                return False
            ve_dir = vt.rep[vt.ve_b[ei]] - vt.rep[vt.ve_a[ei]]
            ne_ = float(np.linalg.norm(ve_dir))
            if ne_ <= 1e-9:
                return False
            ve_u = ve_dir / ne_
            for rf_ in ve_faces.get(ei, ()):
                sides_ = rect_sides[rf_]
                idx_s = next((k_ for k_, (es_, _, _) in enumerate(sides_) if len(es_) == 1 and es_[0] == ei), -1)
                if idx_s < 0:
                    continue
                _ep, u_prev, l_p = sides_[(idx_s - 1) % 4]
                opp_es, u_opp, _lo = sides_[(idx_s + 2) % 4]
                _en, u_next, l_n = sides_[(idx_s + 1) % 4]
                if all(frozenset((vt.ve_a[eo], vt.ve_b[eo])) in active_short_pairs for eo in opp_es):
                    continue
                if abs(float(u_prev @ u_next)) <= 0.92:
                    continue
                # Adjacent sides are parallel: collapsing only ei turns a rectangular/parallelogram
                # face (opposite side parallel to ei) or any long strip (min side >= 2.5 * le) into a triangle.
                if min(l_p, l_n) >= 2.5 * le:
                    return True
                if abs(float(ve_u @ u_opp)) > 0.92:
                    return True
            return False

        while True:
            kept = []
            removed_any = False
            for item in admitted:
                a, b, L, kind, cid, mid = item
                if kind in ("short_edge_collapse", "short_chain_collapse") and _pinches_rect_strip(a, b):
                    ca, cb = vt.vcl.get(a), vt.vcl.get(b)
                    if ca is not None and cb is not None:
                        active_short_pairs.discard(frozenset((ca, cb)))
                    removed_any = True
                    continue
                kept.append(item)
            admitted = kept
            if not removed_any:
                break

        add = []
        for a, b, L, kind, cid, mid in admitted:
            done.add((a, b))
            add.append((a, b))
            forced_info.append(
                {
                    "kind": kind,
                    "locator": [round(float(x), 6) for x in mid],
                    "max_move": round(0.5 * L, 7),
                    "length": L,
                    "status": "applied (mesh only; geometry and oracle unchanged)",
                    "cell": cid,
                    "volume_delta": 0.0,
                    "_ab": (a, b),
                    "_pair": frozenset((a, b)),
                }
            )
        # no adjustment may move a vertex further than MAX_MOVE_REL x the element size: merge groups that
        # would (chains of collapses) are withdrawn
        if add:
            limit = MAX_MOVE_REL * element_size
            guf = _UF(len(vt.rep))
            for a, b in add:
                guf.union(vt.vcl[a], vt.vcl[b])
            grp = defaultdict(list)
            for k in range(len(vt.rep)):
                grp[guf.find(k)].append(k)
            over = set()
            for r_, ks in grp.items():
                if len(ks) > 1:
                    Pg = np.vstack([vt.cpts[k] for k in ks])
                    if np.linalg.norm(Pg - Pg.mean(0), axis=1).max() > limit:
                        over.add(r_)
            if over:
                keep = [(a, b) for a, b in add if guf.find(vt.vcl[a]) not in over]
                gone = {frozenset(x) for x in add} - {frozenset(x) for x in keep}
                for fi in forced_info:
                    if fi.get("_pair") in gone and fi["status"].startswith("applied"):
                        fi.update(
                            status="skipped",
                            reason="the merged group would move a vertex more than 0.25 x element size",
                            max_move=0.0,
                        )
                add = keep
        add_splits = []
        for a, b, cs, dist, cid in new_splits:
            edge_key = frozenset((a, b))
            cs_new = tuple(c_ for c_ in cs if (edge_key, c_) not in done_splits)
            if not cs_new or a == b:
                continue
            mid = 0.5 * (np.asarray(V[a]) + np.asarray(V[b]))
            if any(np.linalg.norm(mid - x) < 2e-3 for x in vetoed):
                forced_info.append(
                    {
                        "kind": "rail_sliver_split",
                        "locator": [round(float(x), 6) for x in mid],
                        "max_move": 0.0,
                        "length": dist,
                        "status": "skipped",
                        "reason": "vetoed (skip_crevice)",
                        "cell": cid,
                        "volume_delta": 0.0,
                    }
                )
                for c_ in cs_new:
                    done_splits.add((edge_key, c_))
                continue
            for c_ in cs_new:
                done_splits.add((edge_key, c_))
            add_splits.append((a, b, cs_new))
            forced_info.append(
                {
                    "kind": "rail_sliver_split",
                    "locator": [round(float(x), 6) for x in mid],
                    "max_move": 0.0,
                    "length": dist,
                    "status": "applied (mesh only; geometry and oracle unchanged)",
                    "cell": cid,
                    "volume_delta": 0.0,
                }
            )
        if not add and not add_splits:
            break
        forced += add
        forced_splits += add_splits
    for fi in forced_info:
        fi.pop("_pair", None)
        fi.pop("_ab", None)
    # stacked-side readings (a side made of several storeys meshed as one logical side): recorded like the merges
    for v, tp in list(tps.items()) + list(fails.items()):
        for s in tp.stack:
            if v in tps or s["status"] == "skipped":
                forced_info.append(
                    {"kind": "side_stack", "max_move": 0.0, "volume_delta": 0.0, "cell": dir_of[v][1], **s}
                )
    vt.failed = fails  # (the failing cells' TopoPrism: `defect` locates what to cut)
    return vt, tps, why_not, forced, forced_info
