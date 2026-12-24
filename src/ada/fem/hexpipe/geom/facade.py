"""Kernel: the hex pipeline's one door to the CAD kernel.

Every geometric question of the pipeline goes through a :class:`Kernel`, which wraps an
:mod:`ada.cad` CadBackend (adacpp, OCC, ...). It batches what the stages ask most (mass properties,
sections, inside points, point classification), moves shapes between processes as BREP text, and
extracts the shared topology of a set of cells as plain data (``ada.hexpipe/cell-topology@1``, read
by :class:`ada.fem.hexpipe.classify.topology.CellTopology`).

Workers rebuild it from the backend name: ``Kernel(kernel.name)``.
"""

from __future__ import annotations

import numpy as np

from ada.cad import POINT_IN, POINT_ON, CadBackend, select_backend

TOPOLOGY_SCHEMA = "ada.hexpipe/cell-topology@1"
PROBE_REL = 1e-4  # the inside probes of a face sit this x the cell's diagonal off its centroid
NORMAL_SAMPLES = 16  # triangle normals kept per curved face

#: A body whose split faces were merged may have this tolerance (m), or twice the one it had before.
UNIFIED_TOL = 5e-6


class Kernel:
    """A CadBackend with the pipeline's batched queries. ``backend``: a backend, a backend name, or
    None (the preferred available backend)."""

    def __init__(self, backend: "CadBackend | str | None" = None):
        self.backend = backend if backend is not None and not isinstance(backend, str) else select_backend(backend)

    @property
    def name(self) -> str:
        return str(getattr(self.backend, "name", type(self.backend).__name__))

    def __getstate__(self):  # (a worker gets the name and selects its own backend)
        return {"name": self.name}

    def __setstate__(self, state):
        self.backend = select_backend(state["name"])

    # ---- batched properties
    def mass_props(self, shapes: list):
        """``MassProps`` (volumes, centroids, bboxes arrays) of ``shapes`` in one call."""
        return self.backend.mass_props(list(shapes))

    def section(self, solid, origin, normal):
        """``SectionResult`` of ``solid`` with the plane (origin, normal); slivers kept."""
        return self.backend.plane_section(solid, origin, normal)

    def sections(self, solid, origins, normal) -> list:
        """Sections of ``solid`` with parallel planes through ``origins``."""
        return [self.backend.plane_section(solid, o, normal) for o in origins]

    def face_point(self, face, n: int = 200) -> np.ndarray:
        """A point on a planar ``face``: its centroid when that lies on the face, else the sample of its
        bounding box (projected on its plane) nearest the centroid that does (even-odd test over the
        face's edge samples)."""
        mp = self.mass_props([face])
        c, bb = np.asarray(mp.centroids[0], float), np.asarray(mp.bboxes[0], float)
        segs = [np.asarray(s, float).reshape(-1, 3) for s in self.backend.edge_samples(face, 9)]
        P = np.vstack(segs) if segs else np.zeros((0, 3))
        if len(P) < 3:
            return c
        nrm = np.linalg.svd(P - P.mean(0), full_matrices=False)[2][2]
        u = np.cross(nrm, np.eye(3)[int(np.argmin(np.abs(nrm)))])
        u /= np.linalg.norm(u)
        w = np.cross(nrm, u)
        A = np.vstack([s[:-1] for s in segs])
        B = np.vstack([s[1:] for s in segs])

        def inside(p):
            a = np.c_[(A - p) @ u, (A - p) @ w]
            b = np.c_[(B - p) @ u, (B - p) @ w]
            cr = (a[:, 1] > 0) != (b[:, 1] > 0)
            x = a[cr, 0] - a[cr, 1] * (b[cr, 0] - a[cr, 0]) / (b[cr, 1] - a[cr, 1])
            return bool(np.sum(x > 0) % 2)

        c = c - ((c - P[0]) @ nrm) * nrm
        if inside(c):
            return c
        pts = np.random.default_rng(0).uniform(bb[:3], bb[3:], size=(n, 3))
        pts = pts - ((pts - P[0]) @ nrm)[:, None] * nrm
        for p in pts[np.argsort(np.linalg.norm(pts - c, axis=1))]:
            if inside(p):
                return p
        return c

    def classify(self, solid, points, tol: float = 1e-7) -> np.ndarray:
        """int8 states (``POINT_OUT/IN/ON/UNKNOWN``) of ``points`` against ``solid``."""
        return np.asarray(self.backend.classify_points(solid, np.asarray(points, float).reshape(-1, 3), tol))

    def inside(self, solid, points, tol: float = 1e-7) -> np.ndarray:
        """True where a point is in or on ``solid``."""
        s = self.classify(solid, points, tol)
        return (s == POINT_IN) | (s == POINT_ON)

    def inside_batch(self, solids: list, point_lists: list, tol: float = 1e-7) -> list[np.ndarray]:
        """Parallel batch ``inside`` over ``(solids[i], point_lists[i])`` pairs."""
        fn = getattr(self.backend, "classify_points_batch", None)
        if fn is not None and len(solids) > 1:
            res = fn(list(solids), list(point_lists), float(tol))
            if res is not None:
                return [(s == POINT_IN) | (s == POINT_ON) for s in res]
        return [self.inside(s, p, tol) for s, p in zip(solids, point_lists)]

    def mesh_quality(self, nodes: np.ndarray, conn: np.ndarray, etype: str):
        """Optional backend-accelerated per-element quality (``{sj, ar, inverted}``), or None."""
        fn = getattr(self.backend, "mesh_quality", None)
        if fn is None:
            return None
        return fn(nodes, conn, etype)

    def balance_sweep_seeds(self, *args, **kwargs):
        """Optional backend-accelerated sweep seed balancer, or None."""
        fn = getattr(self.backend, "balance_sweep_seeds", None)
        if fn is None:
            return None
        return fn(*args, **kwargs)

    def vt_on_segment_batch(self, rep: np.ndarray, segs: np.ndarray, tol: float):
        """Optional backend-accelerated batch segment-vertex lookup, or None."""
        fn = getattr(self.backend, "vt_on_segment_batch", None)
        if fn is None:
            return None
        return fn(rep, segs, tol)

    def extract_mesh_skin(self, nodes: np.ndarray, hex_conn, hex_cids, wedge_conn, wedge_cids):
        """Optional backend-accelerated mesh skin extractor, or None."""
        fn = getattr(self.backend, "extract_mesh_skin", None)
        if fn is None:
            return None
        return fn(nodes, hex_conn, hex_cids, wedge_conn, wedge_cids)

    def solve_laplace(self, n_int: int, edges_ii, edges_ib, deg, rhs_b, tol: float = 1e-10, max_iter: int = 0):
        """Optional backend-accelerated graph-Laplacian solver, or None."""
        fn = getattr(self.backend, "solve_laplace", None)
        if fn is None:
            return None
        return fn(n_int, edges_ii, edges_ib, deg, rhs_b, tol, max_iter)

    def cap_repair(self, quads, tris, xy, fixed_mask, qmin: float):
        """Optional backend-accelerated 2D cap quality repair, or None."""
        fn = getattr(self.backend, "cap_repair", None)
        if fn is None:
            return None
        return fn(quads, tris, xy, fixed_mask, qmin)

    def inside_point(self, solid, centroid=None, bbox=None, n: int = 400) -> np.ndarray:
        """A point inside ``solid``: its centre of mass if inside, else the inside sample of its bounding
        box nearest the centre of mass (cells are convex-ish prisms: the first try nearly always works)."""
        if centroid is None or bbox is None:
            mp = self.mass_props([solid])
            centroid, bbox = mp.centroids[0], mp.bboxes[0]
        c = np.asarray(centroid, float)
        if self.inside(solid, c[None])[0]:
            return c
        bb = np.asarray(bbox, float)
        pts = np.random.default_rng(0).uniform(bb[:3], bb[3:], size=(n, 3))
        pts = pts[np.argsort(np.linalg.norm(pts - c, axis=1))]
        ins = self.inside(solid, pts)
        return pts[int(np.argmax(ins))] if ins.any() else c

    def cell_samples(self, cells: list) -> np.ndarray:
        """One inside point per cell, (n, 3)."""
        mp = self.mass_props(cells)
        return np.array([self.inside_point(s, mp.centroids[i], mp.bboxes[i]) for i, s in enumerate(cells)]).reshape(
            -1, 3
        )

    # ---- BREP in / out (workers)
    def to_brep(self, shapes: list) -> list[str]:
        return [self.backend.serialize(s) for s in shapes]

    def from_brep(self, texts: list[str]) -> list:
        return [self.backend.deserialize_brep(t) for t in texts]

    def unified_faces(self, shape):
        """``shape`` with its split coplanar faces merged, made from a copy: the kernel's own
        ``unify_coplanar_faces`` can change the shape it is given, so a caller that refuses the result and
        keeps the shape (or measures the result against it) would go on with a damaged body. ValueError when
        the merged shape's tolerance has grown: the kernel can close a face it merged wrongly with a
        tolerance of the body's own size, which passes as valid and spoils every body it is fused with."""
        bk = self.backend
        merged = bk.unify_coplanar_faces(bk.deserialize_brep(bk.serialize(shape)))
        before, after = float(bk.max_tolerance(shape)), float(bk.max_tolerance(merged))
        if after > max(UNIFIED_TOL, 2.0 * before):
            raise ValueError(f"merging the coplanar faces raised the tolerance from {before:.1e} to {after:.1e} m")
        return merged

    def cells_to_brep(self, shapes: list) -> str:
        """A body's cells as one BREP text: a face two cells share stays one face."""
        return self.backend.serialize_cells(list(shapes))

    def cells_from_brep(self, text: str) -> list:
        """The cells of a :meth:`cells_to_brep` text, in order, their shared faces shared."""
        return self.backend.deserialize_cells(text)

    # ---- shared topology
    def cell_topology(self, cells: list, ids: list | None = None, edge_handles: dict | None = None) -> dict:
        """The shared topology of ``cells`` as an ``ada.hexpipe/cell-topology@1`` dict. A face (edge,
        vertex) shared by two cells has one id; ids are dense and follow the cells' order. Faces carry
        their surface kind, centroid, area and normal (planar) or triangle-normal samples (curved);
        cells their mass properties and the inside probes of each face. ``ids``: the cells' ids
        (default 0..n-1). ``edge_handles``: a dict filled with {edge id: its shape} (for
        :meth:`edge_points`)."""
        bk = self.backend
        ids = list(range(len(cells))) if ids is None else list(ids)
        native = getattr(bk, "extract_cell_topology", None)
        if native is not None and cells:
            res = native(list(cells), ids, PROBE_REL, NORMAL_SAMPLES)
            if res is not None:
                topo_dict, e_handles = res
                if edge_handles is not None:
                    if isinstance(e_handles, dict):
                        edge_handles.update(e_handles)
                    else:
                        for eid, eh in enumerate(e_handles):
                            edge_handles[eid] = eh
                return topo_dict
        mp = self.mass_props(cells)
        vkey, vertices = {}, []
        fkey, faces = {}, []
        ekey, edges = {}, []

        def vid(p):
            k = tuple(float(x) for x in p)
            if k not in vkey:
                vkey[k] = len(vertices)
                vertices.append({"id": vkey[k], "p": list(k)})
            return vkey[k]

        def key(shape, point, size):
            # the kernel's identity (a TShape: placement-blind) plus where it is: a located copy of a shape
            # (an extruded prism's top rail) is another entity; the same entity gives bit-identical values
            return bk.face_id(shape), tuple(np.round(np.asarray(point, float), 9)), round(float(size), 9)

        out_cells = []
        for ci, cell in enumerate(cells):
            einfo = {}
            for e, info in zip(bk.edges(cell), bk.edge_infos(cell)):
                einfo[key(e, info.mid, info.length)] = (e, info)

            finfos = bk.face_infos(cell)
            cell_faces = []
            bb = np.asarray(mp.bboxes[ci], float)
            eps = PROBE_REL * float(np.linalg.norm(bb[3:] - bb[:3]))
            probe_pts = []
            for f, fi in zip(bk.faces(cell), finfos):
                k = key(f, fi.centroid, fi.area)
                if k not in fkey:
                    fkey[k] = len(faces)
                    fe = []
                    for e, info in zip(bk.edges(f), bk.edge_infos(f)):
                        ek = key(e, info.mid, info.length)
                        hit = einfo.get(ek, (e, info))
                        if ek not in ekey:
                            e_, info = hit
                            vp = [vid(p) for p in bk.vertex_points(e_)]
                            if len(vp) == 2 and np.linalg.norm(
                                np.subtract(vertices[vp[1]]["p"], info.start)
                            ) < np.linalg.norm(np.subtract(vertices[vp[0]]["p"], info.start)):
                                vp = vp[::-1]
                            ekey[ek] = len(edges)
                            if edge_handles is not None:
                                edge_handles[ekey[ek]] = e_
                            edges.append(
                                {
                                    "id": ekey[ek],
                                    "verts": [vp[0], vp[-1]] if vp else [],
                                    "mid": list(info.mid),
                                    "start": list(info.start),
                                    "end": list(info.end),
                                    "kind": info.kind,
                                    "length": float(info.length),
                                }
                            )
                        fe.append(ekey[ek])
                    rec = {
                        "id": fkey[k],
                        "edges": fe,
                        "surface": fi.kind,
                        "centroid": list(fi.centroid),
                        "point": list(fi.centroid),
                        "area": float(fi.area),
                    }
                    if fi.kind == "plane" and fi.normal is not None:
                        rec["normal"] = list(fi.normal)
                    else:
                        nn = self._normal_samples(f)
                        if len(nn):
                            rec["normals"] = nn.tolist()
                            rec["normal"] = nn[0].tolist()
                    faces.append(rec)
                rec = faces[fkey[k]]
                cell_faces.append(rec["id"])
                n0 = np.asarray(rec.get("normal") or (0.0, 0.0, 0.0), float)
                n0 = n0 / (np.linalg.norm(n0) or 1.0)
                c0 = np.asarray(rec["centroid"], float)
                probe_pts += [c0 + eps * n0, c0 - eps * n0]
            ins = self.inside(cell, np.asarray(probe_pts)) if probe_pts else np.zeros(0, bool)
            out_cells.append(
                {
                    "id": ids[ci],
                    "faces": cell_faces,
                    "centroid": list(map(float, mp.centroids[ci])),
                    "bbox": list(map(float, bb)),
                    "volume": float(mp.volumes[ci]),
                    "probes": {str(f): [bool(ins[2 * j]), bool(ins[2 * j + 1])] for j, f in enumerate(cell_faces)},
                }
            )
        return {"schema": TOPOLOGY_SCHEMA, "vertices": vertices, "edges": edges, "faces": faces, "cells": out_cells}

    def edge_points(self, edge, n: int, axis=None) -> np.ndarray:
        """``n`` points (n, 3) at equal parameter steps along ``edge``, from its start to its end
        (``CadBackend.edge_samples``). A closed circle on its own carries no plane: where the backend
        cannot sample it, ``axis`` (its plane's normal; the sign is made canonical, so coaxial circles
        run the same way) gives the points from its ``edge_infos``."""
        try:
            return np.asarray(self.backend.edge_samples(edge, int(n))[0], float).reshape(-1, 3)
        except NotImplementedError:
            if axis is None:
                raise
        from ada.cad.partition import samples_from_info

        ax = np.asarray(axis, float)
        if ax[int(np.argmax(np.abs(ax)))] < 0:
            ax = -ax
        return np.asarray(samples_from_info(self.backend.edge_infos(edge)[0], int(n), ax), float).reshape(-1, 3)

    def _normal_samples(self, face) -> np.ndarray:
        """Unit triangle normals of the face's tessellation (signs as wound), at most NORMAL_SAMPLES."""
        try:
            m = self.backend.tessellate(face)
        except Exception:
            return np.zeros((0, 3))
        P = np.asarray(m.positions, float).reshape(-1, 3)
        idx = getattr(m, "indices", None)  # (the OCC tessellator calls them faces)
        T = np.asarray(idx if idx is not None else m.faces, np.int64).reshape(-1, 3)
        if not len(T):
            return np.zeros((0, 3))
        n = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
        L = np.linalg.norm(n, axis=1)
        n, L = n[L > 0], L[L > 0]
        n = n / L[:, None]
        if len(n) > NORMAL_SAMPLES:
            n = n[np.linspace(0, len(n) - 1, NORMAL_SAMPLES).round().astype(int)]
        return n
