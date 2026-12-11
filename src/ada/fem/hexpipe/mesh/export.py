"""Second order and the Abaqus input file of a hexpipe mesh."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np

SECOND = {"hex8": "hex20", "wedge6": "wedge15", "pyramid5": "pyramid13", "tet4": "tet10"}
EDGES = {
    "hex8": [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
    "wedge6": [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
    "pyramid5": [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)],
    "tet4": [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)],
}
ABAQUS = {
    "hex20": "C3D20R",
    "wedge15": "C3D15",
    "tet10": "C3D10",
    "hex8": "C3D8R",
    "wedge6": "C3D6",
    "pyramid5": "C3D5",
    "tet4": "C3D4",
}


def raise_order(node_ids: np.ndarray, nodes: np.ndarray, blocks: dict, snap=None):
    """Linear blocks -> serendipity second order: one shared node in the middle of every element
    edge, appended after the corners in Abaqus order (C3D20/C3D15). ``snap(a, b, x)`` may move a
    mid-side node onto the geometry."""
    node_ids = np.asarray(node_ids, dtype=np.int64)
    nodes = np.asarray(nodes, dtype=np.float64)
    if not len(node_ids) or not blocks:
        return node_ids, nodes, dict(blocks)
    next_id = int(node_ids.max()) + 1
    if snap is None:
        # Vectorized fast path (orders of magnitude faster on >100k elements)
        max_tag = int(node_ids.max())
        # Dense lookup table from node tag -> row index in `nodes`
        lut = np.full(max_tag + 1, -1, dtype=np.int64)
        lut[node_ids] = np.arange(len(node_ids), dtype=np.int64)
        pair_chunks = []
        counts = []
        names = list(blocks)
        for name in names:
            _ids, conn, _cid = blocks[name]
            edges = np.asarray(EDGES[name], dtype=np.int64)
            c_arr = np.asarray(conn, dtype=np.int64)
            ep = c_arr[:, edges].reshape(-1, 2)
            pair_chunks.append(np.sort(ep, axis=1))
            counts.append((len(c_arr), len(edges)))
        all_pairs = np.vstack(pair_chunks) if pair_chunks else np.zeros((0, 2), dtype=np.int64)
        # Pack (a, b) into single uint64 keys for O(N log N) 1D np.unique
        stride = max_tag + 1
        if stride < (1 << 31):
            keys = all_pairs[:, 0] * stride + all_pairs[:, 1]
            u_keys, inv = np.unique(keys, return_inverse=True)
            ua = u_keys // stride
            ub = u_keys % stride
        else:
            u_pairs, inv = np.unique(all_pairs, axis=0, return_inverse=True)
            ua, ub = u_pairs[:, 0], u_pairs[:, 1]
        n_mid = len(ua)
        mid_ids = np.arange(next_id, next_id + n_mid, dtype=np.int64)
        mid_xyz = 0.5 * (nodes[lut[ua]] + nodes[lut[ub]])
        inv = np.asarray(inv, dtype=np.int64).ravel()
        out = {}
        off = 0
        for name, (nel, ned) in zip(names, counts):
            ids, conn, cid = blocks[name]
            extra = mid_ids[inv[off : off + nel * ned]].reshape(nel, ned)
            off += nel * ned
            out[SECOND[name]] = (ids, np.hstack([np.asarray(conn, dtype=np.int64), extra]), cid)
        if n_mid:
            node_ids = np.concatenate([node_ids, mid_ids])
            nodes = np.vstack([nodes, mid_xyz])
        return node_ids, nodes, out

    index = {int(t): i for i, t in enumerate(node_ids)}
    mids: dict[tuple[int, int], int] = {}
    new_xyz = []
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
                    x = snap(na, nb, x)
                    mid = next_id
                    next_id += 1
                    mids[key] = mid
                    new_xyz.append(x)
                extra[k, j] = mid
        out[SECOND[name]] = (ids, np.hstack([conn.astype(np.int64), extra]), cid)
    if new_xyz:
        node_ids = np.concatenate([node_ids, np.arange(int(node_ids.max()) + 1, next_id, dtype=np.int64)])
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
