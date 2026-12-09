"""Second order and the Abaqus input file of a hexpipe mesh."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np

SECOND = {"hex8": "hex20", "wedge6": "wedge15"}
EDGES = {
    "hex8": [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
    "wedge6": [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
}
ABAQUS = {"hex20": "C3D20R", "wedge15": "C3D15", "tet10": "C3D10", "hex8": "C3D8R", "wedge6": "C3D6", "tet4": "C3D4"}


def raise_order(node_ids: np.ndarray, nodes: np.ndarray, blocks: dict, snap=None):
    """Linear blocks -> serendipity second order: one shared node in the middle of every element
    edge, appended after the corners in Abaqus order (C3D20/C3D15). ``snap(a, b, x)`` may move a
    mid-side node onto the geometry."""
    index = {int(t): i for i, t in enumerate(node_ids)}
    mids: dict[tuple[int, int], int] = {}
    new_xyz = []
    next_id = int(node_ids.max()) + 1
    out = {}
    for name, (ids, conn, cid) in blocks.items():
        e = EDGES[name]
        extra = np.empty((len(conn), len(e)), dtype=np.int64)
        for k, row in enumerate(conn):
            for j, (a, b) in enumerate(e):
                na, nb = int(row[a]), int(row[b])
                key = (na, nb) if na < nb else (nb, na)
                mid = mids.get(key)
                if mid is None:
                    x = 0.5 * (nodes[index[na]] + nodes[index[nb]])
                    if snap is not None:
                        x = snap(na, nb, x)
                    mid = next_id
                    next_id += 1
                    mids[key] = mid
                    new_xyz.append(x)
                extra[k, j] = mid
        out[SECOND[name]] = (ids, np.hstack([conn.astype(np.int64), extra]), cid)
    if new_xyz:
        node_ids = np.concatenate([node_ids.astype(np.int64), np.arange(int(node_ids.max()) + 1, next_id)])
        nodes = np.vstack([nodes, np.asarray(new_xyz)])
    return node_ids, nodes, out


def set_name(text: str, prefix: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]", "_", text).strip("_").upper()
    return (prefix + s)[:80]


def _lines(ids, n=16):
    ids = list(ids)
    for i in range(0, len(ids), n):
        yield ", ".join(str(int(x)) for x in ids[i : i + n])


def write_inp(mesh, path, part: str = "JOINT", hex_type: str | None = None) -> dict:
    """Write ``mesh`` (a :class:`~ada.fem.hexpipe.mesh.mesher.HexMesh`) as an Abaqus orphan mesh:
    one element set per cell (``CELL_<id>``) and per body (``SRC_<body>``). Returns {"skipped":
    {type: count}} for element types Abaqus/Standard lacks."""
    types = dict(ABAQUS)
    if hex_type:
        types["hex20"] = hex_type
    skipped = {}
    out = [f"*HEADING\nhexpipe orphan mesh\n*PART, NAME={part}", "*NODE"]
    for nid, (x, y, z) in zip(mesh.node_ids, mesh.nodes):
        out.append(f"{int(nid)}, {x:.9g}, {y:.9g}, {z:.9g}")
    by_cell: dict[int, list[int]] = {}
    for name, (ids, conn, cid) in mesh.blocks.items():
        if name not in types:
            skipped[name] = int(len(ids))
            continue
        out.append(f"*ELEMENT, TYPE={types[name]}, ELSET=E_{name.upper()}")
        for eid, row in zip(ids, conn):
            vals = [str(int(eid))] + [str(int(n)) for n in row]  # (at most 16 entries per line)
            out.append(",\n".join(", ".join(vals[i : i + 16]) for i in range(0, len(vals), 16)))
        for eid, c in zip(ids, cid):
            by_cell.setdefault(int(c), []).append(int(eid))
    body_of = {c.id: c.body for c in mesh.cells}
    by_body: dict[str, list[int]] = {}
    for c, eids in sorted(by_cell.items()):
        out.append(f"*ELSET, ELSET=CELL_{c}")
        out.extend(_lines(eids))
        if c in body_of:
            by_body.setdefault(body_of[c], []).extend(eids)
    for s, eids in sorted(by_body.items()):
        out.append(f"*ELSET, ELSET={set_name(s, 'SRC_')}")
        out.extend(_lines(sorted(set(eids))))
    out.append("*END PART")
    Path(path).write_text("\n".join(out) + "\n")
    return {"skipped": skipped}
