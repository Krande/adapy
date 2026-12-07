"""The topology GLB (``ada.topo@1``): cells of a partitioned solid with picking ids that are
shared across internal faces.

A partition splits a joint into cells. Most faces worth picking are the interfaces between two
cells, hidden inside the fused body. This GLB lets a viewer pick them from either side: every
cell is its own node, an internal face is tessellated into BOTH cells' nodes (wound outwards for
each) under ONE face id, and a topology table says which cells and edges each face has.

It extends the face-picking contract of :mod:`ada.cadit.step.occ_faces_to_glb` (same
``id_hierarchy`` / ``draw_ranges_node<m>`` / ``face_ranges_node<m>`` extras, read by the viewer's
existing loaders). What it adds:

``scenes[0].extras``

* ``id_hierarchy`` = ``{nid: [name, parent_nid]}``. Node ``0`` is the root ``partition``; each
  cell is a node named ``cell:<cellId>`` under it.
* ``draw_ranges_node0`` = ``{nid: [start, len]}``: the cell's triangles in material 0's index
  buffer (index units). One material: the viewer colours cells itself.
* ``face_ranges_node0`` = ``{nid: [[start, len, faceId, seq], ...]}``: ``start``/``len`` relative
  to the node's draw range, ``faceId`` the TOPOLOGY face id (``faces[].id``), NOT a STEP id. An
  internal face appears under both of its cells with the same ``faceId``; ``seq`` runs over every
  range written.
* ``edge_ranges`` = ``{nid: [[start, len, edgeId], ...]}``: the edge's segments in the ``LINES``
  primitive's index buffer (absolute, index units, ``len`` even). Each edge is written ONCE,
  under the lowest cell id among its faces' cells.
* ``ADA_topology``: the topology table, ``schema`` = ``"ada.topo@1"`` (:data:`TOPO_SCHEMA`)::

      {"schema": "ada.topo@1", "build": "<hash>", "units": "m",
       "cells":    [{"id", "point", "centroid", "volume", + partition attributes}],
       "faces":    [{"id", "cells": [c] | [c0, c1], "kind": "boundary" | "internal",
                     "surface", "area", "centroid", "point", "normal" | null,
                     "sweep_role": "end" | "side" | "other", "plates", "edges"}],
       "edges":    [{"id", "faces", "length", "mid", "curve", "verts", "seed"?}],
       "vertices": [{"id", "p"}]}

Mesh nodes: the root ``partition`` holds ``node0`` (material 0, TRIANGLES) and ``edges`` (one
``LINES`` primitive, no material).

IDS ARE SESSION HANDLES. They are dense and 0-based per table and valid within one ``build``
only. Anything persisted (a journal feature, a saved set, a seed) names its target by a
LOCATOR instead -- cell: ``point`` (inside); face: ``point`` (on the face) and optionally
``normal``; edge: ``mid``; vertex: ``p`` -- resolved on the next build by :func:`locate`. A
locator matching more than one entity is ``ambiguous`` and must fail loudly, never take the
nearest.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

TOPO_SCHEMA = "ada.topo@1"
#: The scene-extras key holding the table.
TOPO_EXTRAS_KEY = "ADA_topology"
#: The partition result schema whose cell attributes and seeds the table can carry.
PARTITION_SCHEMA = "ada.hexpipe/partition@1"

#: Cell attributes copied from a ``partition@1`` cell when one is matched.
PARTITION_CELL_FIELDS = (
    "sources",
    "technique",
    "reason",
    "sliver",
    "sweep_dir",
    "thickness",
    "n_layers",
)


def cells_to_topo_glb(
    cells: list,
    glb_path: str | pathlib.Path,
    *,
    partition: Mapping | None = None,
    linear_deflection: float = 0.0,
    units: str = "m",
) -> dict:
    """Write the topology GLB of ``cells`` (solids from one boolean, so shared faces are shared
    sub-shapes) to ``glb_path``. With ``partition`` (a ``partition@1`` document), its cell
    attributes and edge seeds are carried into the table by locator. Returns the table."""
    from ada.cad import select_backend

    be = select_backend("occ")
    topo = be.cells_topology(cells, linear_deflection=linear_deflection)
    return write_topo_glb(topo, glb_path, partition=partition, units=units)


def build_topo_table(topo: Mapping, *, partition: Mapping | None = None, units: str = "m") -> dict:
    """The ``ada.topo@1`` table from a backend's ``cells_topology`` output."""
    cells = [
        {
            "id": i,
            "point": c["point"],
            "centroid": c["centroid"],
            "volume": c["volume"],
            **{k: c[k] for k in _CELL_PASS_THROUGH if k in c},
        }
        for i, c in enumerate(topo["cells"])
    ]
    faces = [
        {
            "id": f["id"],
            "cells": list(f["cells"]),
            "kind": "internal" if len(f["cells"]) > 1 else "boundary",
            "surface": f["surface"],
            "area": f["area"],
            "centroid": f["centroid"],
            "point": f["point"],
            "normal": f["normal"],
            "sweep_role": "other",
            "plates": [],
            "edges": list(f["edges"]),
            **_attrs_of(f),
        }
        for f in topo["faces"]
    ]
    edges = [
        {
            "id": e["id"],
            "faces": list(e["faces"]),
            "length": e["length"],
            "mid": e["mid"],
            "curve": e["curve"],
            "verts": list(e["verts"]),
            **_attrs_of(e),
        }
        for e in topo["edges"]
    ]
    vertices = [{"id": v["id"], "p": v["p"], **_attrs_of(v)} for v in topo["vertices"]]
    table = {
        "schema": TOPO_SCHEMA,
        "build": "",
        "units": units,
        "cells": cells,
        "faces": faces,
        "edges": edges,
        "vertices": vertices,
    }
    if partition is not None:
        apply_partition(table, topo, partition)
    table["build"] = build_hash(table)
    return table


def build_hash(table: Mapping) -> str:
    """A short content hash of the table (without its ``build``): ids are valid within it."""
    body = {k: v for k, v in table.items() if k != "build"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=float).encode()).hexdigest()[:12]


#: Cell fields of a ``cells_topology`` structure copied into the table when present.
_CELL_PASS_THROUGH = ("sources", "body")


def _attrs_of(row: Mapping) -> dict:
    """``{"attrs": ...}`` when a face / edge / vertex of the topology carries attributes."""
    return {"attrs": dict(row["attrs"])} if row.get("attrs") else {}


#: Stable input ids are sorted by keys rounded to this fraction of the body's extent.
INPUT_ID_REL_TOL = 1e-6


def assign_input_ids(topo: dict, bodies: Sequence[str], rel_tol: float = INPUT_ID_REL_TOL) -> dict:
    """Give the faces, edges and vertices of an input topology (one cell per input body, from
    ``cells_topology`` of the unfused bodies) STABLE ids, ``<body>:F<k>`` / ``:E<k>`` / ``:V<k>``.

    ``bodies[i]`` names cell ``i``. ``k`` is the entity's index after sorting that body's entities
    by a geometric key rounded to ``rel_tol`` of the body's extent: faces by (centroid, normal or
    point, area), edges by (mid, length), vertices by position. So the same body geometry gives
    the same ids in every run, whatever order a backend lists its entities in. Each entity gets
    ``attrs = {"sid", "key"}`` (the rounded key, to tell a changed body); each cell
    ``sources = [body]`` and ``body``. Returns ``topo`` (changed in place)."""
    if len(bodies) != len(topo["cells"]):
        raise ValueError(f"{len(bodies)} body names for {len(topo['cells'])} cells")
    faces, edges, verts = topo["faces"], topo["edges"], topo["vertices"]
    body_of_face = {f["id"]: bodies[f["cells"][0]] for f in faces if f["cells"]}
    body_of_edge = {e["id"]: body_of_face[e["faces"][0]] for e in edges if e["faces"] and e["faces"][0] in body_of_face}
    body_of_vert: dict[int, str] = {}
    for e in edges:
        for v in e["verts"]:
            if e["id"] in body_of_edge:
                body_of_vert.setdefault(v, body_of_edge[e["id"]])
    # Each body's extent from every point it has.
    pts: dict[str, list] = {b: [] for b in bodies}
    for f in faces:
        if f["id"] in body_of_face:
            pts[body_of_face[f["id"]]].append(f["centroid"])
    for e in edges:
        if e["id"] in body_of_edge:
            pts[body_of_edge[e["id"]]].append(e["mid"])
    for v in verts:
        if v["id"] in body_of_vert:
            pts[body_of_vert[v["id"]]].append(v["p"])
    quantum = {}
    for b, p in pts.items():
        a = np.asarray(p, dtype=float).reshape(-1, 3)
        ext = float((a.max(0) - a.min(0)).max()) if len(a) else 0.0
        quantum[b] = max(ext * rel_tol, 1e-12)

    def rnd(values, q: float) -> list[float]:
        # Rounded to the quantum, then back to coordinates (+ 0.0 drops a negative zero).
        return [round(round(float(x) / q) * q, 12) + 0.0 for x in values]

    def number(rows, owner: Mapping[int, str], key, tag: str) -> None:
        by_body: dict[str, list] = {}
        for r in rows:
            b = owner.get(r["id"])
            if b is not None:
                by_body.setdefault(b, []).append((key(r, quantum[b]), r["id"], r))
        for b, items in by_body.items():
            items.sort(key=lambda t: (t[0], t[1]))
            for k, (kk, _, r) in enumerate(items):
                r["attrs"] = {**(r.get("attrs") or {}), "sid": f"{b}:{tag}{k}", "key": kk}

    def face_key(f, q):
        # A planar face's unit normal (rounded to rel_tol), else its point on the face.
        side = rnd(f["normal"], rel_tol) if f.get("normal") else rnd(f.get("point") or (0.0, 0.0, 0.0), q)
        return rnd(f["centroid"], q) + side + rnd([f["area"]], q * q / rel_tol)  # area: rel_tol of extent^2

    number(faces, body_of_face, face_key, "F")
    number(edges, body_of_edge, lambda e, q: rnd(e["mid"], q) + rnd([e["length"]], q), "E")
    number(verts, body_of_vert, lambda v, q: rnd(v["p"], q), "V")
    for c, b in zip(topo["cells"], bodies):
        c["sources"] = [b]
        c["body"] = b
    return topo


def apply_partition(table: dict, topo: Mapping, partition: Mapping) -> None:
    """Carry a ``partition@1`` document's cell attributes and edge seeds into ``table``, each
    found by its locator (a cell's inside ``point``, a seed's edge ``point``). An entity no
    locator names keeps its defaults; a locator that is ambiguous or names nothing is skipped and
    reported in ``table["unresolved"]``."""
    if partition.get("schema") not in (None, PARTITION_SCHEMA):
        raise ValueError(f"not a {PARTITION_SCHEMA} document: {partition.get('schema')!r}")
    unresolved: list[dict] = []
    tol = _model_tolerance(table)
    # One index for every locator of the document: built once, each query vectorised over it.
    index = TopoLocator(topo)
    for pc in partition.get("cells", []):
        hit = index.locate("cell", pc.get("point") or pc.get("centroid"), tol)
        if hit["status"] != "ok":
            unresolved.append(
                {"kind": "cell", "id": pc.get("id"), "status": hit["status"], "candidates": hit["candidates"]}
            )
            continue
        cell = table["cells"][hit["id"]]
        cell["partition_id"] = pc.get("id")
        for k in PARTITION_CELL_FIELDS:
            if k in pc:
                cell[k] = pc[k]
        if pc.get("sweep_edge") is not None:
            edge_hit = index.locate("edge", pc["sweep_edge"], tol)
            cell["sweep_edge"] = edge_hit["id"] if edge_hit["status"] == "ok" else None
    for seed in partition.get("seeds", []):
        hit = index.locate("edge", seed.get("point"), tol)
        if hit["status"] != "ok":
            unresolved.append(
                {"kind": "seed", "point": seed.get("point"), "status": hit["status"], "candidates": hit["candidates"]}
            )
            continue
        table["edges"][hit["id"]]["seed"] = {
            "n": seed.get("n"),
            "role": seed.get("role", "other"),
            "source": "auto",
            "constraint": seed.get("constraint", "free"),
        }
    _derive_face_attributes(table)
    if unresolved:
        table["unresolved"] = unresolved


def _derive_face_attributes(table: dict) -> None:
    """``plates`` (the union of a face's cells' sources) and ``sweep_role`` (a planar face of a
    swept cell is an ``end`` when its normal is along the sweep, a ``side`` when across it)."""
    cells = table["cells"]
    for f in table["faces"]:
        plates: list[str] = []
        for c in f["cells"]:
            for s in cells[c].get("sources") or []:
                if s not in plates:
                    plates.append(s)
        f["plates"] = plates
        role = "other"
        first = cells[f["cells"][0]] if f["cells"] else {}
        sweep = first.get("sweep_dir")
        if f.get("normal") is not None and sweep:
            d = abs(float(np.dot(_unit(f["normal"]), _unit(sweep))))
            role = "end" if d > 0.99 else "side" if d < 0.01 else "other"
        f["sweep_role"] = role


def write_topo_glb(
    topo: Mapping,
    glb_path: str | pathlib.Path,
    *,
    partition: Mapping | None = None,
    units: str = "m",
) -> dict:
    """Write the topology GLB from a backend's ``cells_topology`` output. Returns the table."""
    from ada.cadit.step.glb_spill import GlbSpillStore, write_glb_from_spill
    from ada.core.guid import create_guid
    from ada.extension.design_and_analysis_extension_schema import (
        AdaDesignAndAnalysisExtension,
    )
    from ada.visit.colors import Color
    from ada.visit.gltf.graph import GraphNode, GraphStore
    from ada.visit.gltf.meshes import MergedMesh, MeshType

    table = build_topo_table(topo, partition=partition, units=units)

    root = GraphNode("partition", 0, hash=create_guid())
    graph = GraphStore(root, {0: root})
    spill = GlbSpillStore()
    face_ranges: dict[int, list] = {}
    cell_nid: dict[int, int] = {}
    seq = 0
    try:
        for ci, cell in enumerate(topo["cells"]):
            node = graph.add_node(GraphNode(f"cell:{ci}", graph.next_node_id(), hash=create_guid(), parent=root))
            cell_nid[ci] = node.node_id
            soups = [(fid, np.asarray(pos, dtype="float32").reshape(-1)) for fid, pos in cell["faces"]]
            soups = [(fid, pos) for fid, pos in soups if pos.size]
            if not soups:
                continue
            merged = np.concatenate([p for _, p in soups])
            sub = []
            offset = 0
            for fid, pos in soups:
                n = pos.size // 3
                sub.append([offset, n, int(fid), seq])
                offset += n
                seq += 1
            spill.add(0, node.hash, merged, np.arange(merged.size // 3, dtype="uint32"))
            face_ranges[node.node_id] = sub

        empty_pos = np.empty(0, dtype=np.float32)
        empty_idx = np.empty(0, dtype=np.uint32)
        grey = Color(0.62, 0.64, 0.66)
        for m in spill.materials():
            if m.index_count > 0:
                graph.add_merged_mesh(
                    m.mat_id, MergedMesh(empty_idx, empty_pos, None, grey, MeshType.TRIANGLES, m.groups)
                )

        line_pos, line_idx, edge_ranges = _edge_lines(topo, table, cell_nid)

        extras = dict(graph.to_json_hierarchy())
        extras["face_ranges_node0"] = face_ranges
        extras["edge_ranges"] = edge_ranges
        extras[TOPO_EXTRAS_KEY] = table
        write_glb_from_spill(
            glb_path,
            spill,
            {0: grey},
            AdaDesignAndAnalysisExtension().model_dump(mode="json"),
            extras,
            base_frame=root.name,
            lines=(line_pos, line_idx) if line_idx.size else None,
        )
    finally:
        spill.cleanup()
    return table


def _edge_lines(topo: Mapping, table: Mapping, cell_nid: Mapping[int, int]):
    """The LINES buffers and ``edge_ranges``: each edge's polyline as segments, under the lowest
    cell id among its faces' cells."""
    faces = table["faces"]
    pos: list[np.ndarray] = []
    idx: list[np.ndarray] = []
    ranges: dict[int, list] = {}
    nverts = 0
    nidx = 0
    for e in topo["edges"]:
        poly = np.asarray(e["polyline"], dtype="float32").reshape(-1, 3)
        if poly.shape[0] < 2:
            continue
        owners = sorted({c for f in e["faces"] for c in faces[f]["cells"]})
        if not owners:
            continue
        nid = cell_nid[owners[0]]
        k = poly.shape[0]
        seg = np.stack([np.arange(k - 1), np.arange(1, k)], axis=1).reshape(-1).astype("uint32") + np.uint32(nverts)
        pos.append(poly)
        idx.append(seg)
        ranges.setdefault(nid, []).append([nidx, int(seg.size), int(e["id"])])
        nverts += k
        nidx += int(seg.size)
    if not pos:
        return np.empty((0, 3), dtype="float32"), np.empty(0, dtype="uint32"), {}
    return np.concatenate(pos), np.concatenate(idx), ranges


# --- locators ---------------------------------------------------------------------------------


def _unit(v: Sequence[float]) -> np.ndarray:
    a = np.asarray(v, dtype="float64")
    n = float(np.linalg.norm(a))
    return a / n if n > 0 else a


def _model_tolerance(table: Mapping) -> float:
    """A locator tolerance relative to the model: 1e-4 of its extent (at least 1e-7)."""
    pts = [c["centroid"] for c in table.get("cells", [])] + [v["p"] for v in table.get("vertices", [])]
    if not pts:
        return 1e-6
    a = np.asarray(pts, dtype="float64")
    return max(float(np.linalg.norm(a.max(axis=0) - a.min(axis=0))) * 1e-4, 1e-7)


def locate(
    topo: Mapping,
    kind: str,
    point: Iterable[float] | None,
    tol: float,
    normal: Iterable[float] | None = None,
    *,
    index: "TopoLocator | None" = None,
) -> dict:
    """Resolve a locator against a ``cells_topology`` output. The reference algorithm the
    viewer's ``topo/ref.ts`` and adacpp's ``locate()`` must match:

    * ``cell``: the cells whose closed triangle mesh contains ``point`` (ray parity);
    * ``face``: the faces with a triangle within ``tol`` of ``point`` (and, when ``normal`` is
      given, a planar normal within ~2 degrees of it, either sign: an internal face has two);
    * ``edge``: the edges whose polyline passes within ``tol`` of ``point``;
    * ``vertex``: the vertices within ``tol``.

    Returns ``{"status": "ok" | "ambiguous" | "none", "id": int | None, "candidates": [ids]}``.

    Many queries against one topology: build a :class:`TopoLocator` once and pass it as ``index``
    (or call its ``locate``); each query is then one vectorised pass over the arrays it holds.
    """
    return (index if index is not None else TopoLocator(topo)).locate(kind, point, tol, normal)


def _hits(hits: list[int]) -> dict:
    if len(hits) == 1:
        return {"status": "ok", "id": hits[0], "candidates": hits}
    return {"status": "ambiguous" if hits else "none", "id": None, "candidates": hits}


def _dot(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.einsum("ij,ij->i", a, b)


class TopoLocator:
    """The arrays :func:`locate` resolves against, built once per topology: every cell's triangles
    (tagged with the cell), every face's triangles (its first cell's, as the table keeps them),
    every edge segment (tagged with the edge) and every vertex. A query evaluates the same
    per-triangle / per-segment formulas as the loop it replaces, for all of them at once, so the
    answers -- ids, candidate order, ambiguity -- are the same (``_locate_reference``)."""

    def __init__(self, topo: Mapping):
        # Cells: ray parity over all triangles, counted per cell.
        tris, owner = [], []
        for i, c in enumerate(topo["cells"]):
            soup = np.concatenate([np.asarray(s, dtype="float64").reshape(-1) for _, s in c["faces"]] or [np.empty(0)])
            if soup.size:
                t = soup.reshape(-1, 3, 3)
                tris.append(t)
                owner.append(np.full(len(t), i))
        self.n_cells = len(topo["cells"])
        t = np.concatenate(tris) if tris else np.empty((0, 3, 3))
        self.cell_of = np.concatenate(owner) if owner else np.empty(0, dtype=int)
        self.v0, self.e1, self.e2 = t[:, 0], t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
        self.h = np.cross(np.broadcast_to(_RAY, self.e2.shape), self.e2)
        a = _dot(self.e1, self.h)
        self.ok = np.abs(a) > 1e-14
        self.f = np.where(self.ok, 1.0 / np.where(self.ok, a, 1.0), 0.0)

        # Faces: each face's triangles (the first cell's soup naming it), in the faces' order.
        first: dict[int, np.ndarray] = {}
        for c in topo["cells"]:
            for fid, s in c["faces"]:
                first.setdefault(fid, np.asarray(s, dtype="float64").reshape(-1, 3, 3))
        ftris, self.face_ids, self.face_normals = [], [], []
        for f in topo["faces"]:
            ft = first.get(f["id"])
            if ft is None or ft.size == 0:
                continue
            ftris.append(ft)
            self.face_ids.append(f["id"])
            self.face_normals.append(_unit(f["normal"]) if f.get("normal") is not None else None)
        self.face_starts = np.cumsum([0] + [len(x) for x in ftris[:-1]]).astype(int) if ftris else np.empty(0, int)
        ft = np.concatenate(ftris) if ftris else np.empty((0, 3, 3))
        self.fa, self.fb, self.fc = ft[:, 0], ft[:, 1], ft[:, 2]
        n = np.cross(self.fb - self.fa, self.fc - self.fa)
        nn = np.linalg.norm(n, axis=1)
        self.f_degenerate = nn == 0
        self.fn = n / np.where(self.f_degenerate, 1.0, nn)[:, None]
        self.fv0, self.fv1 = self.fb - self.fa, self.fc - self.fa
        self.d00, self.d01, self.d11 = _dot(self.fv0, self.fv0), _dot(self.fv0, self.fv1), _dot(self.fv1, self.fv1)
        self.fden = self.d00 * self.d11 - self.d01 * self.d01

        # Edges: every segment of every polyline of two points or more, tagged with its edge.
        sa, sb, seg_edge = [], [], []
        self.edge_ids: list[int] = []
        for e in topo["edges"]:
            poly = np.asarray(e["polyline"], dtype="float64").reshape(-1, 3)
            if poly.shape[0] < 2:
                continue
            sa.append(poly[:-1])
            sb.append(poly[1:])
            seg_edge.append(np.full(len(poly) - 1, len(self.edge_ids)))
            self.edge_ids.append(e["id"])
        self.sa = np.concatenate(sa) if sa else np.empty((0, 3))
        self.ab = (np.concatenate(sb) if sb else np.empty((0, 3))) - self.sa
        self.sden = _dot(self.ab, self.ab)
        seg_edge_a = np.concatenate(seg_edge) if seg_edge else np.empty(0, int)
        self.edge_starts = np.searchsorted(seg_edge_a, np.arange(len(self.edge_ids)))

        # Vertices.
        verts = topo.get("vertices", [])
        self.vertex_ids = [v["id"] for v in verts]
        self.vertex_p = np.asarray([v["p"] for v in verts], dtype="float64").reshape(-1, 3)

    def locate(
        self, kind: str, point: Iterable[float] | None, tol: float, normal: Iterable[float] | None = None
    ) -> dict:
        """:func:`locate` against this topology."""
        if point is None:
            return {"status": "none", "id": None, "candidates": []}
        p = np.asarray(list(point), dtype="float64")
        if kind == "cell":
            return _hits(self._cells(p))
        if kind == "face":
            return _hits(self._faces(p, tol, normal))
        if kind == "edge":
            return _hits(self._edges(p, tol))
        if kind == "vertex":
            if not self.vertex_ids:
                return _hits([])
            d = np.linalg.norm(self.vertex_p - p, axis=1)
            return _hits([self.vertex_ids[i] for i in np.nonzero(d <= tol)[0]])
        raise ValueError(f"unknown locator kind {kind!r}")

    def _cells(self, p: np.ndarray) -> list[int]:
        if not len(self.cell_of):
            return []
        s = p - self.v0
        u = self.f * _dot(s, self.h)
        q = np.cross(s, self.e1)
        v = self.f * (q @ _RAY)
        t = self.f * _dot(self.e2, q)
        hit = self.ok & (u >= 0) & (u <= 1) & (v >= 0) & (u + v <= 1) & (t > 1e-12)
        count = np.bincount(self.cell_of[hit], minlength=self.n_cells)
        return [int(i) for i in np.nonzero(count % 2 == 1)[0]]

    def _faces(self, p: np.ndarray, tol: float, normal: Iterable[float] | None) -> list[int]:
        if not self.face_ids:
            return []
        dist = _dot(p - self.fa, self.fn)
        proj = p - dist[:, None] * self.fn
        v2 = proj - self.fa
        d20, d21 = _dot(v2, self.fv0), _dot(v2, self.fv1)
        den_ok = self.fden != 0
        den = np.where(den_ok, self.fden, 1.0)
        v = (self.d11 * d20 - self.d01 * d21) / den
        w = (self.d00 * d21 - self.d01 * d20) / den
        over = den_ok & (v >= -1e-9) & (w >= -1e-9) & (v + w <= 1 + 1e-9)
        # Not over the triangle: the nearest of its three sides.
        sides = np.minimum(
            np.minimum(_seg_dist(self.fa, self.fb, p), _seg_dist(self.fb, self.fc, p)), _seg_dist(self.fc, self.fa, p)
        )
        d = np.where(self.f_degenerate, np.inf, np.where(over, np.abs(dist), sides))
        best = np.minimum.reduceat(d, self.face_starts)
        nrm = _unit(list(normal)) if normal is not None else None
        out = []
        for i in np.nonzero(best <= tol)[0]:
            fn = self.face_normals[i]
            if nrm is not None and fn is not None and abs(float(np.dot(fn, nrm))) < 0.999:
                continue
            out.append(self.face_ids[i])
        return out

    def _edges(self, p: np.ndarray, tol: float) -> list[int]:
        if not self.edge_ids:
            return []
        t = np.clip(_dot(p - self.sa, self.ab) / np.where(self.sden > 0, self.sden, 1.0), 0.0, 1.0)
        d = np.linalg.norm(self.sa + self.ab * t[:, None] - p, axis=1)
        best = np.minimum.reduceat(d, self.edge_starts)
        return [self.edge_ids[i] for i in np.nonzero(best <= tol)[0]]


def _seg_dist(a: np.ndarray, b: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Distance from ``p`` to each segment ``a[i]``-``b[i]`` (as ``_dist_to_polyline`` measures)."""
    ab = b - a
    den = _dot(ab, ab)
    t = np.clip(_dot(p - a, ab) / np.where(den > 0, den, 1.0), 0.0, 1.0)
    return np.linalg.norm(a + ab * t[:, None] - p, axis=1)


def _locate_reference(
    topo: Mapping, kind: str, point: Iterable[float] | None, tol: float, normal: Iterable[float] | None = None
) -> dict:
    """The loop :class:`TopoLocator` replaces, one entity at a time: kept as the oracle its parity
    tests compare against."""
    if point is None:
        return {"status": "none", "id": None, "candidates": []}
    p = np.asarray(list(point), dtype="float64")
    hits: list[int] = []
    if kind == "cell":
        for i, c in enumerate(topo["cells"]):
            soup = np.concatenate([np.asarray(s, dtype="float64").reshape(-1) for _, s in c["faces"]] or [np.empty(0)])
            if soup.size and _inside(soup.reshape(-1, 3, 3), p):
                hits.append(i)
    elif kind == "face":
        nrm = _unit(list(normal)) if normal is not None else None
        tris_by_face: dict[int, list[np.ndarray]] = {}
        for c in topo["cells"]:
            for fid, s in c["faces"]:
                tris_by_face.setdefault(fid, [np.asarray(s, dtype="float64").reshape(-1, 3, 3)])
        for f in topo["faces"]:
            tris = tris_by_face.get(f["id"])
            if not tris or tris[0].size == 0:
                continue
            if _dist_to_tris(tris[0], p) > tol:
                continue
            if nrm is not None and f.get("normal") is not None and abs(float(np.dot(_unit(f["normal"]), nrm))) < 0.999:
                continue
            hits.append(f["id"])
    elif kind == "edge":
        for e in topo["edges"]:
            poly = np.asarray(e["polyline"], dtype="float64").reshape(-1, 3)
            if poly.shape[0] >= 2 and _dist_to_polyline(poly, p) <= tol:
                hits.append(e["id"])
    elif kind == "vertex":
        for v in topo["vertices"]:
            if float(np.linalg.norm(np.asarray(v["p"]) - p)) <= tol:
                hits.append(v["id"])
    else:
        raise ValueError(f"unknown locator kind {kind!r}")
    if len(hits) == 1:
        return {"status": "ok", "id": hits[0], "candidates": hits}
    return {"status": "ambiguous" if hits else "none", "id": None, "candidates": hits}


# The ray cell parity casts: skewed, so it misses the edges of axis-aligned meshes.
_RAY = _unit([0.5773, 0.5774, 0.5775 + 1e-3])


def _inside(tris: np.ndarray, p: np.ndarray) -> bool:
    """Ray parity along a skewed direction (so the ray misses edges of axis-aligned meshes)."""
    d = _RAY
    v0, v1, v2 = tris[:, 0], tris[:, 1], tris[:, 2]
    e1, e2 = v1 - v0, v2 - v0
    h = np.cross(np.broadcast_to(d, e2.shape), e2)
    a = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(a) > 1e-14
    f = np.where(ok, 1.0 / np.where(ok, a, 1.0), 0.0)
    s = p - v0
    u = f * np.einsum("ij,ij->i", s, h)
    q = np.cross(s, e1)
    v = f * (q @ d)
    t = f * np.einsum("ij,ij->i", e2, q)
    hit = ok & (u >= 0) & (u <= 1) & (v >= 0) & (u + v <= 1) & (t > 1e-12)
    return bool(int(hit.sum()) % 2 == 1)


def _dist_to_tris(tris: np.ndarray, p: np.ndarray) -> float:
    """Distance from ``p`` to the nearest triangle (exact for points over a triangle, else the
    nearest edge)."""
    best = np.inf
    for a, b, c in tris:
        n = np.cross(b - a, c - a)
        nn = float(np.linalg.norm(n))
        if nn == 0:
            continue
        n = n / nn
        dist = float(np.dot(p - a, n))
        proj = p - dist * n
        # barycentric inside test
        v0, v1, v2 = b - a, c - a, proj - a
        d00, d01, d11 = np.dot(v0, v0), np.dot(v0, v1), np.dot(v1, v1)
        d20, d21 = np.dot(v2, v0), np.dot(v2, v1)
        den = d00 * d11 - d01 * d01
        if den != 0:
            v = (d11 * d20 - d01 * d21) / den
            w = (d00 * d21 - d01 * d20) / den
            if v >= -1e-9 and w >= -1e-9 and v + w <= 1 + 1e-9:
                best = min(best, abs(dist))
                continue
        best = min(best, _dist_to_polyline(np.array([a, b, c, a]), p))
    return best


def _dist_to_polyline(poly: np.ndarray, p: np.ndarray) -> float:
    a, b = poly[:-1], poly[1:]
    ab = b - a
    den = np.einsum("ij,ij->i", ab, ab)
    t = np.clip(np.einsum("ij,ij->i", p - a, ab) / np.where(den > 0, den, 1.0), 0.0, 1.0)
    closest = a + ab * t[:, None]
    return float(np.min(np.linalg.norm(closest - p, axis=1)))


def read_topo_table(glb_path: str | pathlib.Path) -> dict[str, Any]:
    """The ``scenes[0].extras`` of a topology GLB (``ADA_topology`` and the range maps)."""
    import struct

    data = pathlib.Path(glb_path).read_bytes()
    json_len = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20 : 20 + json_len].decode("utf-8"))
    return doc["scenes"][0].get("extras", {}) | {"_gltf": doc}
