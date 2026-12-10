"""CellTopology: the shared topology of a set of cells as plain numpy data (no CAD kernel).

The classifiers read this instead of a live kernel model. It is the ``ada.hexpipe/cell-topology@1``
document: the ``ada.topo@1`` tables (``vertices``, ``edges``, ``faces``, ``cells``) plus what the
sweep tests sample from the kernel. A face between two cells is one face, with one id, in both.

- ``vertices``: ``{"id", "p"}``
- ``edges``: ``{"id", "verts", "mid"}`` and optionally ``start``/``end`` (the curve's ends, in
  parameter order), ``kind`` (``"line"``, ``"circle"``, ...) and ``length``
- ``faces``: ``{"id", "edges"}`` and optionally ``surface`` (``"plane"``, ...), ``normal`` (one
  normal, any sign), ``normals`` (samples over the face), ``point``, ``centroid``, ``area`` and
  ``vverts`` (the face's vertex ids as the kernel lists them)
- ``cells``: ``{"id", "faces"}`` and optionally ``centroid``, ``bbox`` (xmin, ymin, zmin, xmax,
  ymax, zmax), ``volume`` and ``probes`` ({face id: [inside at centroid + eps n, inside at
  centroid - eps n]}, n the face's first normal sample, eps 1e-4 x the cell's diagonal)

:func:`from_shapes` extracts it through the kernel facade; :meth:`CellTopology.from_cell` reads one
cell in the ``classify_cell`` input shape.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

SCHEMA = "ada.hexpipe/cell-topology@1"


def _arr(x):
    return None if x is None else np.asarray(x, float)


@dataclass
class TopoEdge:
    id: int
    verts: list
    mid: np.ndarray
    start: np.ndarray | None = None
    end: np.ndarray | None = None
    kind: str | None = None
    length: float | None = None


@dataclass
class TopoFace:
    id: int
    edges: list
    surface: str | None = None
    normal: np.ndarray | None = None
    normals: np.ndarray | None = None
    point: np.ndarray | None = None
    centroid: np.ndarray | None = None
    area: float | None = None
    vverts: list | None = None

    @property
    def planar(self) -> bool:
        return self.surface == "plane"

    def samples(self) -> np.ndarray:
        """Unit normal samples (k, 3): ``normals`` when given, else ``normal``; empty when neither."""
        cached = getattr(self, "_samples_cache", None)
        if cached is not None:
            return cached
        nn = self.normals if self.normals is not None and len(self.normals) else self.normal
        if nn is None:
            out = np.zeros((0, 3))
        else:
            nn = np.asarray(nn, float).reshape(-1, 3)
            out = nn / np.maximum(np.linalg.norm(nn, axis=1, keepdims=True), 1e-30)
        self._samples_cache = out
        return out


@dataclass
class TopoCell:
    id: int
    faces: list
    centroid: np.ndarray | None = None
    bbox: np.ndarray | None = None
    volume: float | None = None
    probes: dict = field(default_factory=dict)


@dataclass
class CellTopology:
    vertices: dict  # id -> (3,) point
    edges: dict  # id -> TopoEdge
    faces: dict  # id -> TopoFace
    cells: dict  # id -> TopoCell

    def __post_init__(self):
        self._fv_cache: dict[int, np.ndarray] = {}
        self._ep_cache: dict[int, np.ndarray] = {}
        self._bb_cache: dict[int, np.ndarray] = {}
        self._ctr_cache: dict[int, np.ndarray] = {}
        self._fctr_cache: dict[int, np.ndarray] = {}

    # ---- queries (the kernel model's, on data)
    def faces_of(self, cell: int) -> list:
        return list(self.cells[cell].faces)

    def curves_of_face(self, face: int) -> list:
        return list(self.faces[face].edges)

    def face_vertices(self, face: int) -> np.ndarray:
        """The face's vertex points in the kernel's order (``vverts``), else its edges' vertices."""
        out = self._fv_cache.get(face)
        if out is None:
            f = self.faces[face]
            ids = f.vverts if f.vverts is not None else sorted({v for e in f.edges for v in self.edges[e].verts})
            out = np.array([self.vertices[v] for v in ids], float).reshape(-1, 3)
            self._fv_cache[face] = out
        return out

    def bbox(self, cell: int) -> np.ndarray:
        out = self._bb_cache.get(cell)
        if out is None:
            c = self.cells[cell]
            if c.bbox is not None:
                out = np.asarray(c.bbox, float)
            else:
                P = np.vstack([self.face_vertices(f) for f in c.faces])
                out = np.concatenate([P.min(0), P.max(0)])
            self._bb_cache[cell] = out
        return out

    def centre(self, cell: int) -> np.ndarray:
        out = self._ctr_cache.get(cell)
        if out is None:
            c = self.cells[cell]
            if c.centroid is not None:
                out = np.asarray(c.centroid, float)
            else:
                out = np.vstack([self.face_vertices(f) for f in c.faces]).mean(0)
            self._ctr_cache[cell] = out
        return out

    def face_centroid(self, face: int) -> np.ndarray:
        out = self._fctr_cache.get(face)
        if out is None:
            f = self.faces[face]
            for p in (f.centroid, f.point):
                if p is not None:
                    out = np.asarray(p, float)
                    break
            if out is None:
                out = self.face_vertices(face).mean(0)
            self._fctr_cache[face] = out
        return out

    def face_area(self, face: int) -> float:
        f = self.faces[face]
        return float(f.area) if f.area is not None else 0.0

    def edge_points(self, e: int) -> np.ndarray:
        """3x3 [start, mid, end] of edge ``e`` (the vertices when the curve's ends are not given)."""
        out = self._ep_cache.get(e)
        if out is None:
            x = self.edges[e]
            a = x.start if x.start is not None else self.vertices[x.verts[0]] if x.verts else x.mid
            b = x.end if x.end is not None else self.vertices[x.verts[-1]] if x.verts else x.mid
            out = np.vstack([a, x.mid, b]).astype(float)
            self._ep_cache[e] = out
        return out

    # ---- JSON
    @classmethod
    def from_dict(cls, doc: dict) -> "CellTopology":
        V = {int(v["id"]): np.asarray(v["p"], float) for v in doc["vertices"]}
        E = {}
        for e in doc["edges"]:
            E[int(e["id"])] = TopoEdge(
                int(e["id"]),
                [int(v) for v in e.get("verts") or []],
                np.asarray(e["mid"], float),
                _arr(e.get("start")),
                _arr(e.get("end")),
                e.get("kind") or e.get("curve"),
                None if e.get("length") is None else float(e["length"]),
            )
        F = {}
        for f in doc["faces"]:
            nv = f.get("normal")
            if nv is None:
                nv = f.get("normal_at_point")
            F[int(f["id"])] = TopoFace(
                int(f["id"]),
                [int(x) for x in f["edges"]],
                f.get("surface"),
                None if nv is None or len(nv) != 3 else np.asarray(nv, float),
                None if f.get("normals") is None else np.asarray(f["normals"], float).reshape(-1, 3),
                _arr(f.get("point")),
                _arr(f.get("centroid")),
                None if f.get("area") is None else float(f["area"]),
                None if f.get("vverts") is None else [int(v) for v in f["vverts"]],
            )
        C = {}
        for c in doc.get("cells") or []:
            fl = [int(x[0]) if isinstance(x, (list, tuple)) else int(x) for x in c["faces"]]
            pr = {int(k): (bool(a), bool(b)) for k, (a, b) in (c.get("probes") or {}).items()}
            C[int(c["id"])] = TopoCell(
                int(c["id"]),
                fl,
                _arr(c.get("centroid")),
                _arr(c.get("bbox")),
                None if c.get("volume") is None else float(c["volume"]),
                pr,
            )
        return cls(V, E, F, C)

    def to_dict(self) -> dict:
        def L(a):
            return None if a is None else [float(x) for x in np.asarray(a, float).ravel()]

        def drop(d):
            return {k: v for k, v in d.items() if v is not None}

        return {
            "schema": SCHEMA,
            "vertices": [{"id": k, "p": L(p)} for k, p in self.vertices.items()],
            "edges": [
                drop(
                    {
                        "id": e.id,
                        "verts": list(e.verts),
                        "mid": L(e.mid),
                        "start": L(e.start),
                        "end": L(e.end),
                        "kind": e.kind,
                        "length": e.length,
                    }
                )
                for e in self.edges.values()
            ],
            "faces": [
                drop(
                    {
                        "id": f.id,
                        "edges": list(f.edges),
                        "surface": f.surface,
                        "normal": L(f.normal),
                        "normals": None if f.normals is None else [L(n) for n in f.normals],
                        "point": L(f.point),
                        "centroid": L(f.centroid),
                        "area": f.area,
                        "vverts": f.vverts,
                    }
                )
                for f in self.faces.values()
            ],
            "cells": [
                drop(
                    {
                        "id": c.id,
                        "faces": list(c.faces),
                        "centroid": L(c.centroid),
                        "bbox": L(c.bbox),
                        "volume": c.volume,
                        "probes": {str(k): list(v) for k, v in c.probes.items()} or None,
                    }
                )
                for c in self.cells.values()
            ],
        }

    @classmethod
    def from_cell(cls, cell: dict, cell_id: int = 0) -> "CellTopology":
        """One cell in the ``classify_cell`` input shape (vertices by index)."""
        doc = {
            "vertices": [{"id": i, "p": p} for i, p in enumerate(cell["vertices"])],
            "edges": cell["edges"],
            "faces": cell["faces"],
            "cells": [{"id": cell_id, "faces": [f["id"] for f in cell["faces"]]}],
        }
        return cls.from_dict(doc)


def from_shapes(kernel, cells: list, ids: list | None = None) -> CellTopology:
    """The CellTopology of ``cells`` (solids) through the kernel facade (:class:`..geom.facade.Kernel`)."""
    return CellTopology.from_dict(kernel.cell_topology(cells, ids))
