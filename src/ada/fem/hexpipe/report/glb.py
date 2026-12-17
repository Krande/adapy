"""GLB, topology, and volume-mesh binary encoders for hexpipe feed artifacts.

All geometry tessellation and topology extraction go through :class:`~ada.fem.hexpipe.geom.facade.Kernel`
(no gmsh or direct CAD kernel imports), and every encoder returns ``bytes`` so callers can write
directly through :class:`~ada.fem.hexpipe.store.FeedStore`.
"""

from __future__ import annotations

import io
import json
import struct
import uuid
from typing import Any, Mapping, Sequence

import numpy as np

from ..geom.facade import Kernel
from ..mesh.mesher import HexMesh

MESH_VOL_SCHEMA = "ada.hexpipe/mesh-vol@1"
_NPE: dict[str, int] = {
    "hex8": 8,
    "hex20": 20,
    "wedge6": 6,
    "wedge15": 15,
    "pyramid5": 5,
    "pyramid13": 13,
    "tet4": 4,
    "tet10": 10,
}
# Abaqus/VTK mid-side order -> gmsh order expected by mesh-vol@1
_ABAQUS_TO_GMSH: dict[str, list[int]] = {
    "hex20": list(range(8)) + [8, 11, 16, 9, 17, 10, 18, 19, 12, 15, 13, 14],
    "wedge15": list(range(6)) + [6, 8, 12, 7, 13, 14, 9, 11, 10],
    "pyramid13": [0, 1, 2, 3, 4, 5, 8, 9, 6, 10, 7, 11, 12],
    "tet10": [0, 1, 2, 3, 4, 5, 6, 7, 9, 8],
}
_EL_FACES: dict[str, list[tuple[int, ...]]] = {
    "hex": [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
    "wedge": [(0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)],
    "pyramid": [(0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)],
    "tet": [(0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3)],
}


def _r(x: Sequence[float], d: int = 6) -> tuple[float, ...]:
    return tuple(round(float(v), d) + 0.0 for v in x)


def _align8(n: int) -> int:
    return (n + 7) & ~7


def _face_triangles(kernel: Kernel, face, linear_deflection: float = -1.0) -> np.ndarray:
    """Return ``(n, 3, 3)`` triangle coordinates for one CAD face via ``kernel.backend.tessellate``."""
    try:
        m = kernel.backend.tessellate(face, linear_deflection)
    except Exception:
        return np.zeros((0, 3, 3), dtype=float)
    pos = np.asarray(m.positions, dtype=float).reshape(-1, 3)
    idx = getattr(m, "indices", None)
    if idx is None:
        idx = getattr(m, "faces", None)
    if idx is None or not len(pos):
        return np.zeros((0, 3, 3), dtype=float)
    tri = np.asarray(idx, dtype=np.int64).reshape(-1, 3)
    if not len(tri):
        return np.zeros((0, 3, 3), dtype=float)
    return pos[tri]


def _shape_triangles(kernel: Kernel, shape, linear_deflection: float = -1.0) -> np.ndarray:
    """Return ``(n, 3, 3)`` triangle coordinates for a solid/compound via ``kernel.backend.tessellate``."""
    try:
        m = kernel.backend.tessellate(shape, linear_deflection)
        pos = np.asarray(m.positions, dtype=float).reshape(-1, 3)
        idx = getattr(m, "indices", None)
        if idx is None:
            idx = getattr(m, "faces", None)
        if idx is not None and len(pos):
            tri = np.asarray(idx, dtype=np.int64).reshape(-1, 3)
            if len(tri):
                return pos[tri]
    except Exception:
        pass
    chunks = [_face_triangles(kernel, f, linear_deflection) for f in kernel.backend.faces(shape)]
    chunks = [c for c in chunks if len(c)]
    return np.concatenate(chunks, axis=0) if chunks else np.zeros((0, 3, 3), dtype=float)


def cells_topology_from_kernel(
    kernel: Kernel,
    cells: Sequence,
    partition_ids: Sequence[int] | None = None,
    *,
    linear_deflection: float = -1.0,
) -> dict[str, Any]:
    """Build the ``ada.topo@1`` input structure (``cells``, ``faces``, ``edges``, ``vertices``)
    for cell shapes using ``kernel`` only (portable across CAD backends).

    Entities are given dense 0-based IDs sorted deterministically by rounded locator coordinates,
    matching :func:`ada.cadit.topo_glb.write_topo_glb`.
    """
    bk = kernel.backend
    cell_list = list(cells)
    pids = list(range(len(cell_list))) if partition_ids is None else list(partition_ids)
    if not cell_list:
        return {"cells": [], "faces": [], "edges": [], "vertices": []}

    mp = kernel.mass_props(cell_list)
    ipt = [kernel.inside_point(s, mp.centroids[i], mp.bboxes[i]) for i, s in enumerate(cell_list)]

    def _ent_key(shape, pt, size) -> tuple:
        return bk.face_id(shape), tuple(np.round(np.asarray(pt, float), 9)), round(float(size), 9)

    raw_faces: dict[tuple, dict[str, Any]] = {}
    raw_edges: dict[tuple, dict[str, Any]] = {}
    raw_verts: dict[tuple[float, float, float], dict[str, Any]] = {}
    cell_face_keys: list[list[tuple]] = []

    def _add_vert(p) -> tuple[float, float, float]:
        vk = _r(p, 6)
        if vk not in raw_verts:
            raw_verts[vk] = {"p": [float(x) for x in p]}
        return vk

    for ci, cell in enumerate(cell_list):
        einfo_map = {
            _ent_key(e, info.mid, info.length): (e, info) for e, info in zip(bk.edges(cell), bk.edge_infos(cell))
        }
        c_fkeys: list[tuple] = []
        for f, fi in zip(bk.faces(cell), bk.face_infos(cell)):
            fk = _ent_key(f, fi.centroid, fi.area)
            if fk not in raw_faces:
                f_ekeys: list[tuple] = []
                for e, einfo in zip(bk.edges(f), bk.edge_infos(f)):
                    ek = _ent_key(e, einfo.mid, einfo.length)
                    e_handle, info = einfo_map.get(ek, (e, einfo))
                    if ek not in raw_edges:
                        vks = sorted({_add_vert(p) for p in bk.vertex_points(e_handle)})
                        try:
                            poly = np.asarray(bk.edge_samples(e_handle, 9)[0], float).reshape(-1, 3)
                        except Exception:
                            poly = np.asarray([info.start, info.mid, info.end], float).reshape(-1, 3)
                        raw_edges[ek] = {
                            "faces": set(),
                            "length": float(info.length),
                            "mid": [float(x) for x in info.mid],
                            "curve": str(info.kind).lower(),
                            "vkeys": vks,
                            "polyline": poly.tolist(),
                        }
                    raw_edges[ek]["faces"].add(fk)
                    f_ekeys.append(ek)
                tris = _face_triangles(kernel, f, linear_deflection)
                planar = fi.kind == "plane" and fi.normal is not None
                n_vec = np.asarray(fi.normal, float) if planar else None
                if n_vec is None and len(tris):
                    cr = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
                    n0 = cr[int(np.argmax(np.linalg.norm(cr, axis=1)))]
                    n_len = float(np.linalg.norm(n0))
                    n_vec = n0 / n_len if n_len > 0 else np.array([0.0, 0.0, 1.0])
                elif n_vec is None:
                    n_vec = np.array([0.0, 0.0, 1.0])
                p_vec = np.asarray(fi.centroid, float)
                raw_faces[fk] = {
                    "cells": set(),
                    "surface": str(fi.kind).lower(),
                    "area": float(fi.area),
                    "centroid": [float(x) for x in fi.centroid],
                    "point": [float(x) for x in p_vec],
                    "normal": list(_r(n_vec, 6)) if planar else None,
                    "plane": ([float(x) for x in n_vec] + [float(np.dot(n_vec, p_vec))]) if planar else None,
                    "normal_at_point": [float(x) for x in n_vec],
                    "point_exact": [float(x) for x in p_vec],
                    "ekeys": sorted(set(f_ekeys), key=lambda k: _r(raw_edges[k]["mid"])),
                    "tris": tris,
                }
            raw_faces[fk]["cells"].add(ci)
            c_fkeys.append(fk)
        cell_face_keys.append(c_fkeys)

    # Deterministic 0-based dense ordering by rounded locator
    cell_order = sorted(range(len(cell_list)), key=lambda i: _r(ipt[i]))
    cid_of = {orig_i: new_i for new_i, orig_i in enumerate(cell_order)}

    face_order = sorted(raw_faces, key=lambda fk: _r(raw_faces[fk]["point"]))
    fid_of = {fk: i for i, fk in enumerate(face_order)}

    edge_order = sorted(raw_edges, key=lambda ek: _r(raw_edges[ek]["mid"]))
    eid_of = {ek: i for i, ek in enumerate(edge_order)}

    vert_order = sorted(raw_verts)
    vid_of = {vk: i for i, vk in enumerate(vert_order)}

    out_cells: list[dict[str, Any]] = []
    for new_i, orig_i in enumerate(cell_order):
        ip = ipt[orig_i]
        c_faces: list[tuple[int, list[float]]] = []
        for fk in sorted(cell_face_keys[orig_i], key=lambda k: fid_of[k]):
            tris = raw_faces[fk]["tris"]
            if not len(tris):
                c_faces.append((fid_of[fk], []))
                continue
            arr = tris.copy()
            nrm = np.cross(arr[:, 1] - arr[:, 0], arr[:, 2] - arr[:, 0])
            outward = np.einsum("ij,ij->i", nrm, arr.mean(axis=1) - ip) >= 0.0
            arr[~outward] = arr[~outward][:, ::-1]
            c_faces.append((fid_of[fk], arr.reshape(-1).tolist()))
        out_cells.append(
            {
                "point": list(_r(ip)),
                "partition_id": pids[orig_i],
                "centroid": list(_r(mp.centroids[orig_i])),
                "volume": float(mp.volumes[orig_i]),
                "faces": c_faces,
            }
        )

    out_faces = [
        {
            "id": fid_of[fk],
            "cells": sorted(cid_of[ci] for ci in raw_faces[fk]["cells"]),
            "surface": raw_faces[fk]["surface"],
            "area": raw_faces[fk]["area"],
            "centroid": list(_r(raw_faces[fk]["centroid"])),
            "point": list(_r(raw_faces[fk]["point"])),
            "normal": raw_faces[fk]["normal"],
            "plane": raw_faces[fk]["plane"],
            "normal_at_point": raw_faces[fk]["normal_at_point"],
            "point_exact": raw_faces[fk]["point_exact"],
            "edges": sorted(eid_of[ek] for ek in raw_faces[fk]["ekeys"]),
        }
        for fk in face_order
    ]

    out_edges = [
        {
            "id": eid_of[ek],
            "faces": sorted(fid_of[fk] for fk in raw_edges[ek]["faces"]),
            "length": raw_edges[ek]["length"],
            "mid": list(_r(raw_edges[ek]["mid"])),
            "curve": raw_edges[ek]["curve"],
            "verts": sorted(vid_of[vk] for vk in raw_edges[ek]["vkeys"]),
            "polyline": raw_edges[ek]["polyline"],
        }
        for ek in edge_order
    ]

    out_verts = [{"id": vid_of[vk], "p": list(_r(raw_verts[vk]["p"]))} for vk in vert_order]
    return {"cells": out_cells, "faces": out_faces, "edges": out_edges, "vertices": out_verts}


def studio_glb_bytes(
    items: Sequence[tuple[str, np.ndarray, tuple[float, float, float]]],
    title: str,
    ada_ext: Mapping[str, Any] | None = None,
) -> bytes:
    """Build a Studio-compatible GLB with one vertex-coloured mesh, ``id_hierarchy``,
    ``draw_ranges_node0``, and ``ADA_EXT_data``."""
    hier: dict[int, list[Any]] = {0: ["root", "*"], 1: ["AdaProject", 0], 2: [title, 1]}
    ranges: dict[str, list[int]] = {}
    pos_chunks: list[np.ndarray] = []
    col_chunks: list[np.ndarray] = []
    idx_chunks: list[np.ndarray] = []
    nv = ni = 0
    for k, (name, tris, rgb) in enumerate(items, start=3):
        hier[k] = [name, 2]
        t = np.asarray(tris, dtype=np.float32).reshape(-1, 3)
        if not len(t):
            continue
        pos_chunks.append(t)
        col_chunks.append(np.tile(np.array([*rgb, 1.0], dtype=np.float32), (len(t), 1)))
        idx_chunks.append(np.arange(nv, nv + len(t), dtype=np.uint32))
        ranges[str(k)] = [ni, len(t)]
        nv += len(t)
        ni += len(t)
    P = np.concatenate(pos_chunks) if pos_chunks else np.zeros((3, 3), dtype=np.float32)
    C = np.concatenate(col_chunks) if col_chunks else np.ones((3, 4), dtype=np.float32)
    I = np.concatenate(idx_chunks) if idx_chunks else np.arange(3, dtype=np.uint32)

    blobs = [I.tobytes(), P.tobytes(), C.tobytes()]
    views: list[dict[str, Any]] = []
    off = 0
    for bb, tgt in zip(blobs, (34963, 34962, 34962)):
        views.append({"buffer": 0, "byteOffset": off, "byteLength": len(bb), "target": tgt})
        off += len(bb) + ((4 - len(bb) % 4) % 4)
    binout = b"".join(bb + b"\0" * ((4 - len(bb) % 4) % 4) for bb in blobs)

    ext: dict[str, Any] = {
        "simulation_objects": [],
        "design_objects": [],
        "version": "1.2.0",
        "assembly_guid": None,
    }
    if ada_ext:
        ext.update(ada_ext)
    doc = {
        "asset": {"version": "2.0", "generator": "ada.fem.hexpipe"},
        "scene": 0,
        "scenes": [
            {
                "nodes": [0],
                "extras": {
                    "id_hierarchy": {str(k): v for k, v in hier.items()},
                    "draw_ranges_node0": ranges,
                },
            }
        ],
        "nodes": [{"name": "root", "children": [1]}, {"name": "node0", "mesh": 0}],
        "meshes": [
            {"primitives": [{"attributes": {"POSITION": 1, "COLOR_0": 2}, "indices": 0, "material": 0, "mode": 4}]}
        ],
        "materials": [
            {
                "name": "default",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [1, 1, 1, 1],
                    "metallicFactor": 0.1,
                    "roughnessFactor": 0.8,
                },
                "doubleSided": True,
            }
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5125, "count": int(len(I)), "type": "SCALAR"},
            {
                "bufferView": 1,
                "componentType": 5126,
                "count": int(len(P)),
                "type": "VEC3",
                "min": P.min(0).tolist(),
                "max": P.max(0).tolist(),
            },
            {"bufferView": 2, "componentType": 5126, "count": int(len(C)), "type": "VEC4"},
        ],
        "bufferViews": views,
        "buffers": [{"byteLength": len(binout)}],
        "extensionsUsed": ["ADA_EXT_data"],
        "extensions": {"ADA_EXT_data": ext},
    }
    js = json.dumps(doc, separators=(",", ":"), default=float).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    return (
        b"glTF"
        + struct.pack("<II", 2, 12 + 8 + len(js) + 8 + len(binout))
        + struct.pack("<I", len(js))
        + b"JSON"
        + js
        + struct.pack("<I", len(binout))
        + b"BIN\0"
        + binout
    )


def mesh_npz_bytes(mesh: HexMesh, cell_id_map: Mapping[int, int] | None = None) -> bytes:
    """Serialize ``mesh`` into compressed ``.npz`` bytes, optionally remapping cell IDs."""
    arrays: dict[str, np.ndarray] = {
        "nodes": np.asarray(mesh.nodes, dtype=np.float64),
        "node_ids": np.asarray(mesh.node_ids, dtype=np.int64),
    }
    for etype, (eids, conn, cids) in mesh.blocks.items():
        c_arr = np.asarray(cids, dtype=np.int64)
        if cell_id_map is not None:
            c_arr = np.array([cell_id_map.get(int(c), int(c)) for c in c_arr], dtype=np.int64)
        arrays[f"{etype}__ids"] = np.asarray(eids, dtype=np.int64)
        arrays[f"{etype}__conn"] = np.asarray(conn, dtype=np.int64)
        arrays[f"{etype}__cell"] = c_arr
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return buf.getvalue()


def mesh_glb_bytes(
    mesh: HexMesh,
    title: str,
    cell_id_map: Mapping[int, int] | None = None,
) -> bytes:
    """Build the Studio GLB of ``mesh``'s element surfaces (one node ``mesh:<cell_id>`` per cell)."""
    nodes = np.asarray(mesh.nodes, dtype=float)
    pos = {int(t): i for i, t in enumerate(mesh.node_ids)}
    per_cell: dict[int, list[tuple[str, np.ndarray]]] = {}
    for etype, (_eids, conn, cids) in sorted(mesh.blocks.items()):
        kind = next((k for k in _EL_FACES if etype.startswith(k)), None)
        if kind is None:
            continue
        for row, c in zip(conn, cids):
            cid = cell_id_map.get(int(c), int(c)) if cell_id_map is not None else int(c)
            per_cell.setdefault(cid, []).append((kind, row))
    items: list[tuple[str, np.ndarray, tuple[float, float, float]]] = []
    for cid, els in sorted(per_cell.items()):
        count: dict[tuple[int, ...], int] = {}
        faces: dict[tuple[int, ...], list[int]] = {}
        for kind, row in els:
            for fc in _EL_FACES[kind]:
                key = tuple(sorted(int(row[i]) for i in fc))
                count[key] = count.get(key, 0) + 1
                faces[key] = [int(row[i]) for i in fc]
        tris: list[list[np.ndarray]] = []
        for key, n in count.items():
            if n != 1:
                continue
            pts = [nodes[pos[x]] for x in faces[key]]
            tris.append([pts[0], pts[1], pts[2]])
            if len(pts) == 4:
                tris.append([pts[0], pts[2], pts[3]])
        if tris:
            items.append((f"mesh:{cid}", np.asarray(tris, dtype=np.float32), (0.55, 0.7, 0.85)))
    return studio_glb_bytes(items, title)


def encode_mesh_vol(
    nodes: np.ndarray,
    blocks: Sequence[Mapping[str, Any]],
    build: str | None = None,
    units: str = "m",
) -> bytes:
    """Encode ``mesh.vol.bin`` (``ada.hexpipe/mesh-vol@1``, magic ``ADAMVOL1``)."""
    parts: list[bytes] = []
    at = 0

    def put(a: np.ndarray) -> int:
        nonlocal at
        b = np.ascontiguousarray(a).astype(a.dtype.newbyteorder("<"), copy=False).tobytes()
        b += b"\0" * (_align8(len(b)) - len(b))
        parts.append(b)
        off = at
        at += len(b)
        return off

    nodes_arr = np.asarray(nodes, dtype=np.float64).reshape(-1, 3)
    header: dict[str, Any] = {"schema": MESH_VOL_SCHEMA, "units": units, "node_order": "gmsh"}
    if build:
        header["build"] = build
    header["nodes"] = {"offset": put(nodes_arr.reshape(-1)), "count": int(len(nodes_arr))}
    out_blocks: list[dict[str, Any]] = []
    for b in blocks:
        conn = np.asarray(b["conn"], dtype=np.int32).reshape(-1)
        rec: dict[str, Any] = {
            "type": b["type"],
            "cell": int(b["cell"]),
            "count": int(len(conn) // _NPE[b["type"]]),
            "offset": put(conn),
        }
        if b.get("ids") is not None:
            rec["ids"] = put(np.asarray(b["ids"], dtype=np.int32))
        out_blocks.append(rec)
    header["blocks"] = out_blocks
    js = json.dumps(header, separators=(",", ":")).encode("utf-8")
    data_start = _align8(12 + len(js))
    head = b"ADAMVOL1" + struct.pack("<I", len(js)) + js
    return head + b"\0" * (data_start - len(head)) + b"".join(parts)


def decode_mesh_vol(data: bytes) -> dict[str, Any]:
    """Read ``mesh.vol.bin`` (:func:`encode_mesh_vol`): ``{"header", "nodes" (n, 3) float64,
    "blocks": [{"type", "cell", "count", "conn" (count, npe) int32, "ids" int32 or None}]}``, the
    blocks in file order (the element order the browser's quality inspector numbers them in)."""
    raw = bytes(data)
    if raw[:8] != b"ADAMVOL1" or len(raw) < 12:
        raise ValueError("not a mesh-vol file (no ADAMVOL1 magic)")
    (jlen,) = struct.unpack_from("<I", raw, 8)
    header = json.loads(raw[12 : 12 + jlen].decode("utf-8"))
    if header.get("schema") != MESH_VOL_SCHEMA:
        raise ValueError(f"unsupported mesh-vol schema {header.get('schema')!r}")
    base = _align8(12 + jlen)

    def view(offset: int, dtype: str, count: int) -> np.ndarray:
        start = base + int(offset)
        end = start + count * np.dtype(dtype).itemsize
        if end > len(raw):
            raise ValueError("mesh-vol file is truncated")
        return np.frombuffer(raw, dtype=dtype, count=count, offset=start)

    n_nodes = int(header["nodes"]["count"])
    nodes = view(header["nodes"]["offset"], "<f8", n_nodes * 3).reshape(n_nodes, 3)
    blocks: list[dict[str, Any]] = []
    for b in header.get("blocks") or ():
        etype = str(b["type"])
        if etype not in _NPE:
            raise ValueError(f"mesh-vol block of unknown element type {etype!r}")
        count, npe = int(b["count"]), _NPE[etype]
        conn = view(b["offset"], "<i4", count * npe).reshape(count, npe)
        ids = view(b["ids"], "<i4", count) if b.get("ids") is not None else None
        blocks.append({"type": etype, "cell": int(b["cell"]), "count": count, "conn": conn, "ids": ids})
    return {"header": header, "nodes": nodes, "blocks": blocks}


def mesh_vol_bytes(
    mesh: HexMesh,
    build: str | None = None,
    cell_id_map: Mapping[int, int] | None = None,
) -> bytes:
    """Encode ``mesh`` as ``mesh.vol.bin`` (converting Abaqus mid-side node order to gmsh order)."""
    tags = np.asarray(mesh.node_ids, dtype=np.int64)
    order = np.argsort(tags)
    blocks: list[dict[str, Any]] = []
    for etype, (eids, conn, cids) in sorted(mesh.blocks.items()):
        if etype not in _NPE:
            continue
        conn_arr = np.asarray(conn, dtype=np.int64)
        idx = order[np.searchsorted(tags, conn_arr, sorter=order)]
        if not np.array_equal(tags[idx], conn_arr):
            raise ValueError(f"{etype} references node IDs missing from node_ids")
        idx = idx[:, : _NPE[etype]]
        if etype in _ABAQUS_TO_GMSH:
            idx = idx[:, _ABAQUS_TO_GMSH[etype]]
        c_arr = np.asarray(cids, dtype=np.int64)
        ids_arr = np.asarray(eids, dtype=np.int32)
        for c in np.unique(c_arr):
            sel = c_arr == c
            cid = cell_id_map.get(int(c), int(c)) if cell_id_map is not None else int(c)
            blocks.append({"type": etype, "cell": cid, "conn": idx[sel], "ids": ids_arr[sel]})
    blocks.sort(key=lambda b: (b["cell"], b["type"]))
    return encode_mesh_vol(mesh.nodes, blocks, build=build)


def input_glb_bytes(
    kernel: Kernel,
    raw_bodies: Mapping[str, str | None],
    body_records: Sequence[Mapping[str, Any]],
    tag: str,
    *,
    linear_deflection: float = -1.0,
) -> bytes:
    """Tessellate input bodies via ``kernel`` into a Studio ``input.glb`` with ``ADA_EXT_data``."""
    colours = {"ok": (0.6, 0.65, 0.7), "excluded": (0.35, 0.35, 0.35), "dropped": (0.9, 0.1, 0.1)}
    by_name = {str(r["name"]): r for r in body_records}
    items: list[tuple[str, np.ndarray, tuple[float, float, float]]] = []
    meta: dict[str, dict[str, Any]] = {}
    guids: dict[str, str] = {}

    for name in sorted(by_name or raw_bodies):
        rec = by_name.get(name, {"status": "ok", "why": "", "kind": "solid", "thickness": None})
        status = str(rec.get("status") or "ok")
        brep = raw_bodies.get(name)
        if brep:
            try:
                sh = kernel.from_brep([brep])[0]
                tris = _shape_triangles(kernel, sh, linear_deflection)
                if len(tris):
                    items.append((name, tris, colours.get(status, (0.6, 0.65, 0.7))))
            except Exception:
                pass
        meta[name] = {
            "type": rec.get("kind"),
            "thickness": rec.get("thickness"),
            "material": None,
            "section": None,
            "source": "hexpipe",
            "status": "included" if status == "ok" else status,
            "reason": "" if status == "ok" else str(rec.get("why") or ""),
        }
        guids[name] = str(uuid.uuid5(uuid.NAMESPACE_URL, "hexpipe:" + name))

    return studio_glb_bytes(
        items,
        "input",
        {
            "assembly_guid": str(uuid.uuid5(uuid.NAMESPACE_URL, "hexpipe:input:" + tag)),
            "design_objects": [{"name": "input", "object_guids": guids, "object_metadata": meta}],
        },
    )


__all__ = [
    "MESH_VOL_SCHEMA",
    "cells_topology_from_kernel",
    "encode_mesh_vol",
    "input_glb_bytes",
    "mesh_glb_bytes",
    "mesh_npz_bytes",
    "mesh_vol_bytes",
    "studio_glb_bytes",
]
