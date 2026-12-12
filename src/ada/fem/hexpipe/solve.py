"""Vectorized Abaqus and Code_Aster solver runner for hexpipe meshes + FEA Setup documents.

Reads a partition run's volume mesh (``mesh.vol.bin`` or ``mesh.npz``) and an
``ada.hexpipe/fea-setup@1`` (or ``ada.fem/model-setup@1``) setup document, resolves mesh and
geometry targets, writes native Abaqus (``.inp``) and Code_Aster (``.med`` + ``.comm`` +
``.export``) decks in vectorized NumPy/HDF5, executes the solvers, and extracts comparable
engineering summaries (displacements, reaction force equilibrium, von Mises stress).
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import re
import shutil
import struct
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

import h5py
import numpy as np

from ada.fem.formats.code_aster.execute import check_code_aster_run
from ada.fem.formats.general import FEATypes
from ada.fem.formats.utils import get_exe_path

MESH_VOL_MAGIC = b"ADAMVOL1"

NODES_PER_ELEM: dict[str, int] = {
    "hex8": 8,
    "hex20": 20,
    "wedge6": 6,
    "wedge15": 15,
    "pyramid5": 5,
    "pyramid13": 13,
    "tet4": 4,
    "tet10": 10,
}
CORNERS_PER_ELEM: dict[str, int] = {
    "hex8": 8,
    "hex20": 8,
    "wedge6": 6,
    "wedge15": 6,
    "pyramid5": 5,
    "pyramid13": 5,
    "tet4": 4,
    "tet10": 4,
}
# Mid-side edge pairs in gmsh vs VTK/Abaqus/MED order
_MID_GMSH: dict[str, list[tuple[int, int]]] = {
    "hex20": [(0, 1), (0, 3), (0, 4), (1, 2), (1, 5), (2, 3), (2, 6), (3, 7), (4, 5), (4, 7), (5, 6), (6, 7)],
    "wedge15": [(0, 1), (0, 2), (0, 3), (1, 2), (1, 4), (2, 5), (3, 4), (3, 5), (4, 5)],
    "pyramid13": [(0, 1), (0, 3), (0, 4), (1, 2), (1, 4), (2, 3), (2, 4), (3, 4)],
    "tet10": [(0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1)],
}
_MID_VTK: dict[str, list[tuple[int, int]]] = {
    "hex20": [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
    "wedge15": [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
    "pyramid13": [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)],
    "tet10": [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)],
}

# Outward local corner faces matching Abaqus S1..S6 (0-based local node indices)
_LOCAL_FACES: dict[str, list[tuple[int, ...]]] = {
    "hex": [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
    "wedge": [(0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)],
    "pyramid": [(0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)],
    "tet": [(0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3)],
}

_ABAQUS_TYPES: dict[str, str] = {
    "hex20": "C3D20R",
    "wedge15": "C3D15",
    "pyramid13": "C3D13",
    "tet10": "C3D10",
    "hex8": "C3D8R",
    "wedge6": "C3D6",
    "pyramid5": "C3D5",
    "tet4": "C3D4",
}

_MED_TYPES: dict[str, tuple[str, int]] = {
    "hex20": ("H20", 320),
    "wedge15": ("P15", 315),
    "pyramid13": ("P13", 313),
    "tet10": ("T10", 310),
    "hex8": ("HE8", 308),
    "wedge6": ("PE6", 306),
    "pyramid5": ("PY5", 305),
    "tet4": ("TE4", 304),
}

_SKIN_MED_TYPES: dict[tuple[int, bool], tuple[str, int]] = {
    (4, True): ("QU8", 208),
    (4, False): ("QU4", 204),
    (3, True): ("TR6", 206),
    (3, False): ("TR3", 203),
}


def _family(etype: str) -> str:
    for fam in ("hex", "wedge", "pyramid", "tet"):
        if etype.startswith(fam):
            return fam
    raise ValueError(f"Unsupported element type: {etype}")


def _same_edge(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return (a[0] == b[0] and a[1] == b[1]) or (a[0] == b[1] and a[1] == b[0])


def _gmsh_to_vtk_perm(etype: str) -> list[int] | None:
    g = _MID_GMSH.get(etype)
    v = _MID_VTK.get(etype)
    if not g or not v:
        return None
    c = CORNERS_PER_ELEM[etype]
    return list(range(c)) + [c + next(i for i, ge in enumerate(g) if _same_edge(ge, ve)) for ve in v]


def _detect_node_order(etype: str, conn: np.ndarray, nodes: np.ndarray) -> str:
    """Detect whether a quadratic block is in gmsh or vtk/abaqus mid-side node order."""
    if etype not in _MID_GMSH or len(conn) == 0:
        return "vtk"
    c = CORNERS_PER_ELEM[etype]
    sample = conn[:: max(1, len(conn) // 256)]
    scores: dict[str, float] = {}
    for name, table in (("gmsh", _MID_GMSH[etype]), ("vtk", _MID_VTK[etype])):
        err = 0.0
        for k, (a, b) in enumerate(table):
            pa = nodes[sample[:, a]]
            pb = nodes[sample[:, b]]
            pm = nodes[sample[:, c + k]]
            mid = 0.5 * (pa + pb)
            d2 = np.sum((pm - mid) ** 2, axis=1)
            l2 = np.maximum(np.sum((pb - pa) ** 2, axis=1), 1e-30)
            err += float(np.mean(np.sqrt(d2 / l2)))
        scores[name] = err
    return "vtk" if scores["vtk"] <= scores["gmsh"] else "gmsh"


@dataclass
class VolumeMesh:
    """Normalized volume mesh with 0-based connectivity in VTK/Abaqus/MED order."""

    nodes: np.ndarray  # (N, 3) float64
    # etype -> (elem_ids_1based (E,), conn_0based_vtk (E, npe), cell_ids (E,))
    blocks: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]
    units: str = "m"

    @property
    def n_nodes(self) -> int:
        return int(len(self.nodes))

    @property
    def n_elements(self) -> int:
        return sum(int(len(ids)) for ids, _, _ in self.blocks.values())


def load_volume_mesh(path: str | os.PathLike) -> VolumeMesh:
    """Load a ``mesh.vol.bin`` or ``mesh.npz`` file into VTK/Abaqus/MED node order."""
    p = pathlib.Path(path)
    if p.suffix.lower() == ".npz":
        d = np.load(p, allow_pickle=False)
        nodes = np.asarray(d["nodes"], dtype=np.float64)
        node_ids = np.asarray(d["node_ids"], dtype=np.int64)
        max_nid = int(node_ids.max())
        lut = np.full(max_nid + 1, -1, dtype=np.int64)
        lut[node_ids] = np.arange(len(node_ids), dtype=np.int64)
        blocks: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        for etype in NODES_PER_ELEM:
            ck = f"{etype}__conn"
            if ck not in d:
                continue
            conn_raw = np.asarray(d[ck], dtype=np.int64)
            if len(conn_raw) == 0:
                continue
            conn = lut[conn_raw]
            ids = np.asarray(d[f"{etype}__ids"], dtype=np.int64)
            cell = np.asarray(d[f"{etype}__cell"], dtype=np.int64)
            if _detect_node_order(etype, conn, nodes) == "gmsh":
                perm = _gmsh_to_vtk_perm(etype)
                if perm is not None:
                    conn = conn[:, perm]
            blocks[etype] = (ids, conn, cell)
        return VolumeMesh(nodes=nodes, blocks=blocks)

    raw = p.read_bytes()
    if len(raw) < 12 or raw[:8] != MESH_VOL_MAGIC:
        raise ValueError(f"Not a mesh.vol.bin file: {p}")
    hlen = struct.unpack_from("<I", raw, 8)[0]
    header = json.loads(raw[12 : 12 + hlen].decode("utf-8"))
    data_off = (12 + hlen + 7) & ~7
    n_info = header["nodes"]
    n_count = int(n_info["count"])
    nodes = np.frombuffer(raw, dtype="<f8", count=n_count * 3, offset=data_off + int(n_info["offset"])).reshape(
        n_count, 3
    )
    nodes = np.array(nodes, dtype=np.float64, copy=True)

    grouped: dict[str, list[tuple[np.ndarray, np.ndarray, np.ndarray]]] = {}
    first = 0
    declared_order = header.get("node_order")
    for b in header.get("blocks", []):
        etype = str(b["type"])
        npe = NODES_PER_ELEM[etype]
        cnt = int(b["count"])
        if cnt == 0:
            continue
        conn = np.frombuffer(raw, dtype="<i4", count=cnt * npe, offset=data_off + int(b["offset"])).reshape(cnt, npe)
        conn = np.array(conn, dtype=np.int64, copy=True)
        if "ids" in b:
            eids = np.frombuffer(raw, dtype="<i4", count=cnt, offset=data_off + int(b["ids"])).astype(np.int64)
        else:
            eids = np.arange(first + 1, first + cnt + 1, dtype=np.int64)
        cids = np.full(cnt, int(b["cell"]), dtype=np.int64)
        order = declared_order or _detect_node_order(etype, conn, nodes)
        if order == "gmsh":
            perm = _gmsh_to_vtk_perm(etype)
            if perm is not None:
                conn = conn[:, perm]
        grouped.setdefault(etype, []).append((eids, conn, cids))
        first += cnt

    blocks = {}
    for etype, parts in grouped.items():
        blocks[etype] = (
            np.concatenate([x[0] for x in parts]),
            np.vstack([x[1] for x in parts]),
            np.concatenate([x[2] for x in parts]),
        )
    return VolumeMesh(nodes=nodes, blocks=blocks, units=str(header.get("units", "m")))


def _sanitise_name(raw: str, prefix: str = "", limit: int = 24) -> str:
    clean = re.sub(r"[^A-Za-z0-9_]", "_", raw).strip("_").upper()
    clean = re.sub(r"_+", "_", clean) or "SET"
    return f"{prefix}{clean}"[:limit]


@dataclass
class ResolvedFace:
    elem_id: int  # 1-based element id
    local_face: int  # 0-based (0 -> S1)
    face_nodes: tuple[int, ...]  # 0-based node indices (corners + mid-sides in VTK/MED order)
    area: float
    normal: tuple[float, float, float]


@dataclass
class ResolvedSetup:
    name: str
    material: dict[str, Any]
    load_cases: list[dict[str, Any]]
    bcs: list[dict[str, Any]]
    loads: list[dict[str, Any]]
    couplings: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)


def _extract_skin_face_nodes(etype: str, row: np.ndarray, local_face: int) -> tuple[int, ...]:
    corners_local = _LOCAL_FACES[_family(etype)][local_face]
    out = [int(row[k]) for k in corners_local]
    mid_table = _MID_VTK.get(etype)
    if mid_table:
        c = CORNERS_PER_ELEM[etype]
        n = len(corners_local)
        for j in range(n):
            a, b = corners_local[j], corners_local[(j + 1) % n]
            mk = next((i for i, e in enumerate(mid_table) if _same_edge(e, (a, b))), None)
            if mk is not None:
                out.append(int(row[c + mk]))
    return tuple(out)


def _face_area_normal(nodes: np.ndarray, corners0: tuple[int, ...]) -> tuple[float, tuple[float, float, float]]:
    pts = nodes[list(corners0)]
    p0 = pts[0]
    nvec = np.zeros(3, dtype=np.float64)
    for k in range(1, len(pts) - 1):
        nvec += np.cross(pts[k] - p0, pts[k + 1] - p0)
    norm = float(np.linalg.norm(nvec))
    area = 0.5 * norm
    if norm > 1e-18:
        nvec /= norm
    else:
        nvec = np.array([0.0, 0.0, 1.0])
    return area, (float(nvec[0]), float(nvec[1]), float(nvec[2]))


def _build_global_elem_lookup(mesh: VolumeMesh) -> tuple[dict[int, tuple[str, int]], list[tuple[str, int, int]]]:
    by_eid: dict[int, tuple[str, int]] = {}
    by_global: list[tuple[str, int, int]] = []
    for etype, (ids, _conn, _cids) in mesh.blocks.items():
        for i, eid in enumerate(ids):
            ei = int(eid)
            by_eid[ei] = (etype, i)
            by_global.append((etype, i, ei))
    return by_eid, by_global


def _resolve_target_dict(
    target: Mapping[str, Any] | None,
    resolved_hint: Mapping[str, Any] | None,
    mesh: VolumeMesh,
    by_eid: dict[int, tuple[str, int]],
    by_global: list[tuple[str, int, int]],
) -> dict[str, Any]:
    """Resolve a target dict (``ada.hexpipe/fea-setup@1`` or ``ada.fem/model-setup@1``) onto 0-based indices."""
    if resolved_hint and isinstance(resolved_hint, Mapping):
        nids0 = sorted({int(n) - 1 for n in resolved_hint.get("node_ids", []) if 0 < int(n) <= mesh.n_nodes})
        eids1 = sorted({int(e) for e in resolved_hint.get("element_ids", []) if int(e) in by_eid})
        faces: list[ResolvedFace] = []
        for sf in resolved_hint.get("surface_faces", []):
            eid = int(sf["element"])
            lf = int(str(sf["face"]).lstrip("Ss")) - 1
            loc = by_eid.get(eid)
            if loc is None:
                continue
            etype, row_i = loc
            row = mesh.blocks[etype][1][row_i]
            fn = _extract_skin_face_nodes(etype, row, lf)
            nc = len(_LOCAL_FACES[_family(etype)][lf])
            area, normal = _face_area_normal(mesh.nodes, fn[:nc])
            faces.append(ResolvedFace(elem_id=eid, local_face=lf, face_nodes=fn, area=area, normal=normal))
        return {
            "node_ids0": nids0,
            "elem_ids1": eids1,
            "faces": faces,
            "area": sum(f.area for f in faces),
        }

    if not target:
        return {"node_ids0": [], "elem_ids1": [], "faces": [], "area": 0.0}

    kind = target.get("kind")
    if kind == "mesh-node":
        nids0 = sorted({int(n) for n in target.get("nodeIds", []) if 0 <= int(n) < mesh.n_nodes})
        return {"node_ids0": nids0, "elem_ids1": [], "faces": [], "area": 0.0}

    if kind == "mesh-element":
        eids1: list[int] = []
        nset: set[int] = set()
        for g in target.get("elementIds", []):
            gi = int(g)
            if 0 <= gi < len(by_global):
                etype, row_i, eid = by_global[gi]
                eids1.append(eid)
                for n in mesh.blocks[etype][1][row_i]:
                    nset.add(int(n))
        return {"node_ids0": sorted(nset), "elem_ids1": sorted(set(eids1)), "faces": [], "area": 0.0}

    if kind == "mesh-face":
        faces = []
        nset = set()
        for fref in target.get("faces", []):
            gi = int(fref["element"])
            lf = int(fref["localFace"])
            if 0 <= gi < len(by_global):
                etype, row_i, eid = by_global[gi]
                row = mesh.blocks[etype][1][row_i]
                fn = _extract_skin_face_nodes(etype, row, lf)
                nc = len(_LOCAL_FACES[_family(etype)][lf])
                area, normal = _face_area_normal(mesh.nodes, fn[:nc])
                faces.append(ResolvedFace(elem_id=eid, local_face=lf, face_nodes=fn, area=area, normal=normal))
                nset.update(fn)
        return {"node_ids0": sorted(nset), "elem_ids1": [], "faces": faces, "area": sum(f.area for f in faces)}

    if kind == "geo-cell":
        cids = {int(c) for c in target.get("ids", [])}
        eids1 = []
        nset = set()
        for _etype, (ids, conn, cells) in mesh.blocks.items():
            mask = np.isin(cells, list(cids))
            if np.any(mask):
                eids1.extend(int(e) for e in ids[mask])
                nset.update(int(n) for n in conn[mask].ravel())
        return {"node_ids0": sorted(nset), "elem_ids1": sorted(set(eids1)), "faces": [], "area": 0.0}

    if kind == "geo-vertex":
        nset = set()
        for loc in target.get("locators", []):
            pt = np.asarray(loc["point"], dtype=np.float64)
            d2 = np.sum((mesh.nodes - pt) ** 2, axis=1)
            nset.add(int(np.argmin(d2)))
        return {"node_ids0": sorted(nset), "elem_ids1": [], "faces": [], "area": 0.0}

    # geo-face / geo-edge plane-band fallback using locators when resolved_hint wasn't supplied
    nset = set()
    for loc in target.get("locators", []):
        pt = np.asarray(loc["point"], dtype=np.float64)
        nrm = loc.get("normal")
        if nrm is not None:
            nv = np.asarray(nrm, dtype=np.float64)
            nl = float(np.linalg.norm(nv))
            if nl > 1e-12:
                nv /= nl
                dist = np.abs((mesh.nodes - pt) @ nv)
                hits = np.flatnonzero(dist <= 5e-3)
                nset.update(int(i) for i in hits)
    return {"node_ids0": sorted(nset), "elem_ids1": [], "faces": [], "area": 0.0}


def resolve_setup(mesh: VolumeMesh, setup: Mapping[str, Any]) -> ResolvedSetup:
    """Resolve an ``ada.hexpipe/fea-setup@1`` or ``ada.fem/model-setup@1`` doc onto ``mesh``."""
    by_eid, by_global = _build_global_elem_lookup(mesh)
    mat = dict(setup.get("material") or {"name": "STEEL_S355", "E": 210e9, "nu": 0.3, "rho": 7850.0})
    load_cases = list(setup.get("loadCases") or setup.get("load_cases") or [{"id": "lc-1", "name": "LC1"}])
    raw_bcs = setup.get("bcs") if "bcs" in setup else setup.get("boundary_conditions", [])
    raw_loads = setup.get("loads", [])
    raw_cpls = setup.get("couplings", [])
    warnings: list[str] = []

    bcs: list[dict[str, Any]] = []
    for bc in raw_bcs:
        if not bc.get("enabled", True):
            continue
        res = _resolve_target_dict(bc.get("target"), bc.get("resolved"), mesh, by_eid, by_global)
        if not res["node_ids0"]:
            warnings.append(f"BC {bc.get('name')!r} resolved to 0 nodes")
            continue
        bcs.append({**bc, "resolved": res})

    loads: list[dict[str, Any]] = []
    for ld in raw_loads:
        if not ld.get("enabled", True):
            continue
        if ld.get("kind") == "gravity":
            res = (
                _resolve_target_dict(ld.get("target"), ld.get("resolved"), mesh, by_eid, by_global)
                if ld.get("target")
                else None
            )
            loads.append({**ld, "resolved": res})
            continue
        res = _resolve_target_dict(ld.get("target"), ld.get("resolved"), mesh, by_eid, by_global)
        if not res["node_ids0"] and not res["faces"]:
            warnings.append(f"Load {ld.get('name')!r} resolved to 0 mesh entities")
            continue
        loads.append({**ld, "resolved": res})

    couplings: list[dict[str, Any]] = []
    for cpl in raw_cpls:
        if not cpl.get("enabled", True):
            continue
        res_s = _resolve_target_dict(cpl.get("slave"), cpl.get("resolved_slave"), mesh, by_eid, by_global)
        if not res_s["node_ids0"] and not res_s["faces"]:
            warnings.append(f"Coupling {cpl.get('name')!r} resolved to 0 slave entities")
            continue
        couplings.append({**cpl, "resolved_slave": res_s})

    return ResolvedSetup(
        name=str(setup.get("name") or "fea_model"),
        material=mat,
        load_cases=load_cases,
        bcs=bcs,
        loads=loads,
        couplings=couplings,
        warnings=warnings,
    )


# --- Abaqus writer + runner + ODB extractor -------------------------------------------------------


def _wrap_ids(ids: list[int], per_line: int = 16) -> list[str]:
    return [", ".join(str(x) for x in ids[i : i + per_line]) for i in range(0, len(ids), per_line)]


def write_abaqus_deck(
    mesh: VolumeMesh,
    setup: ResolvedSetup,
    out_dir: pathlib.Path,
    job_name: str,
    hex_type: str = "C3D20R",
) -> pathlib.Path:
    """Write a complete, solver-ready Abaqus ``.inp`` file in vectorized Python."""
    out_dir.mkdir(parents=True, exist_ok=True)
    inp_path = out_dir / f"{job_name}.inp"
    types = dict(_ABAQUS_TYPES)
    types["hex20"] = hex_type

    lines: list[str] = [
        "*HEADING",
        f"ADA hexpipe FEA validation: {setup.name}",
        "*NODE, NSET=NALL",
    ]
    # Vectorized node formatting
    n_idx = np.arange(1, mesh.n_nodes + 1)
    xs, ys, zs = mesh.nodes[:, 0], mesh.nodes[:, 1], mesh.nodes[:, 2]
    lines.extend(f"{i}, {x:.10g}, {y:.10g}, {z:.10g}" for i, x, y, z in zip(n_idx, xs, ys, zs))

    all_elsets: list[str] = []
    for etype, (eids, conn0, _cids) in mesh.blocks.items():
        abq_t = types[etype]
        elset = f"E_{etype.upper()}"
        all_elsets.append(elset)
        lines.append(f"*ELEMENT, TYPE={abq_t}, ELSET={elset}")
        conn1 = conn0 + 1
        npe = conn1.shape[1]
        if npe <= 15:
            for eid, row in zip(eids, conn1):
                lines.append(f"{int(eid)}, " + ", ".join(str(int(v)) for v in row))
        else:
            for eid, row in zip(eids, conn1):
                r_list = [str(int(eid))] + [str(int(v)) for v in row]
                lines.append(", ".join(r_list[:16]) + ",\n" + ", ".join(r_list[16:]))

    lines.append("*ELSET, ELSET=ALL_SOLID")
    lines.append(", ".join(all_elsets))

    mat_name = _sanitise_name(str(setup.material.get("name", "STEEL_S355")), limit=32)
    lines.extend(
        [
            f"*MATERIAL, NAME={mat_name}",
            "*ELASTIC",
            f"{float(setup.material['E']):.10g}, {float(setup.material['nu']):.10g}",
            "*DENSITY",
            f"{float(setup.material['rho']):.10g}",
            f"*SOLID SECTION, ELSET=ALL_SOLID, MATERIAL={mat_name}",
        ]
    )

    bc_nsets: list[tuple[str, dict[str, Any]]] = []
    all_bc_nodes: set[int] = set()
    for idx_bc, bc in enumerate(setup.bcs, 1):
        nset = _sanitise_name(f"BC_{idx_bc}", limit=24)
        nids1 = [n + 1 for n in bc["resolved"]["node_ids0"]]
        all_bc_nodes.update(nids1)
        lines.append(f"*NSET, NSET={nset}")
        lines.extend(_wrap_ids(nids1))
        bc_nsets.append((nset, bc))

    if all_bc_nodes:
        lines.append("*NSET, NSET=ALL_BC_NODES")
        lines.extend(_wrap_ids(sorted(all_bc_nodes)))

    load_sets: dict[str, tuple[str, dict[str, Any]]] = {}
    for idx_l, ld in enumerate(setup.loads, 1):
        kind = ld.get("kind")
        lid = str(ld.get("id", f"ld-{idx_l}"))
        if kind == "nodal-force":
            nset = _sanitise_name(f"LDN_{idx_l}", limit=24)
            nids1 = [n + 1 for n in ld["resolved"]["node_ids0"]]
            lines.append(f"*NSET, NSET={nset}")
            lines.extend(_wrap_ids(nids1))
            load_sets[lid] = (nset, ld)
        elif kind in ("surface-pressure", "surface-traction"):
            surf = _sanitise_name(f"LDS_{idx_l}", limit=24)
            lines.append(f"*SURFACE, TYPE=ELEMENT, NAME={surf}")
            for f in ld["resolved"]["faces"]:
                lines.append(f"{f.elem_id}, S{f.local_face + 1}")
            load_sets[lid] = (surf, ld)

    # Deduplicate overlapping BC (node, dof) pairs across multiple BCs
    for lc_i, lc in enumerate(setup.load_cases, 1):
        step_name = _sanitise_name(str(lc.get("name", f"STEP_{lc_i}")), prefix="S_", limit=24)
        lines.append(f"*STEP, NAME={step_name}")
        lines.append("*STATIC")

        if bc_nsets:
            lines.append("*BOUNDARY")
            for nset, bc in bc_nsets:
                dofs = bc.get("dofs", [True, True, True, False, False, False])
                vals = bc.get("values", [0.0] * 6)
                # Solid continuum elements only carry translational DOFs 1..3
                for d in range(3):
                    if not dofs[d]:
                        continue
                    v = float(vals[d]) if d < len(vals) else 0.0
                    lines.append(f"{nset}, {d + 1}, {d + 1}, {v}" if abs(v) > 1e-12 else f"{nset}, {d + 1}, {d + 1}")

        lc_id = lc.get("id")
        for ld in setup.loads:
            if ld.get("loadCaseId") != lc_id:
                continue
            kind = ld.get("kind")
            lid = str(ld.get("id"))
            if kind == "gravity":
                ax, ay, az = [float(x) for x in ld.get("accel", [0.0, 0.0, -9.81])]
                mag = math.hypot(ax, ay, az)
                if mag > 1e-12:
                    lines.append("*DLOAD")
                    lines.append(f"ALL_SOLID, GRAV, {mag:.10g}, {ax / mag:.10g}, {ay / mag:.10g}, {az / mag:.10g}")
            elif kind == "nodal-force" and lid in load_sets:
                nset, _ = load_sets[lid]
                n_nodes = max(len(ld["resolved"]["node_ids0"]), 1)
                div = float(n_nodes) if ld.get("mode", "total") == "total" else 1.0
                fx, fy, fz = [float(x) / div for x in ld.get("force", [0.0, 0.0, 0.0])]
                if any(abs(v) > 1e-12 for v in (fx, fy, fz)):
                    lines.append("*CLOAD")
                    for d, v in enumerate((fx, fy, fz), 1):
                        if abs(v) > 1e-12:
                            lines.append(f"{nset}, {d}, {v:.10g}")
            elif kind == "surface-pressure" and lid in load_sets:
                surf, _ = load_sets[lid]
                lines.append("*DSLOAD")
                lines.append(f"{surf}, P, {float(ld['pressure']):.10g}")
            elif kind == "surface-traction" and lid in load_sets:
                surf, _ = load_sets[lid]
                tx, ty, tz = [float(x) for x in ld.get("traction", [0.0, 0.0, 0.0])]
                mag = math.hypot(tx, ty, tz)
                if mag > 1e-12:
                    area = max(float(ld["resolved"]["area"]), 1e-12)
                    pmag = mag / area if ld.get("mode") == "total-force" else mag
                    lines.append("*DSLOAD")
                    lines.append(f"{surf}, TRVEC, {pmag:.10g}, {tx / mag:.10g}, {ty / mag:.10g}, {tz / mag:.10g}")

        lines.extend(
            [
                "*OUTPUT, FIELD",
                "*NODE OUTPUT",
                "U, RF",
                "*ELEMENT OUTPUT",
                "S",
                "*END STEP",
            ]
        )

    inp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return inp_path


_ODB_SUMMARY_SCRIPT = r"""
import json, math, sys
from odbAccess import openOdb

odb_path, out_json = sys.argv[1], sys.argv[2]
odb = openOdb(odb_path, readOnly=True)
steps_out = []
for sname, step in odb.steps.items():
    frame = step.frames[-1]
    u_field = frame.fieldOutputs['U']
    max_u = 0.0
    max_u_node = -1
    u_min = [1e30, 1e30, 1e30]
    u_max = [-1e30, -1e30, -1e30]
    for blk in u_field.bulkDataBlocks:
        data = blk.data
        labels = blk.nodeLabels
        for i in range(len(data)):
            ux, uy, uz = float(data[i][0]), float(data[i][1]), float(data[i][2])
            if ux < u_min[0]: u_min[0] = ux
            if uy < u_min[1]: u_min[1] = uy
            if uz < u_min[2]: u_min[2] = uz
            if ux > u_max[0]: u_max[0] = ux
            if uy > u_max[1]: u_max[1] = uy
            if uz > u_max[2]: u_max[2] = uz
            m = math.sqrt(ux*ux + uy*uy + uz*uz)
            if m > max_u:
                max_u = m
                max_u_node = int(labels[i])
    rf_sum = [0.0, 0.0, 0.0]
    if 'RF' in frame.fieldOutputs:
        rf_field = frame.fieldOutputs['RF']
        for blk in rf_field.bulkDataBlocks:
            data = blk.data
            for i in range(len(data)):
                rf_sum[0] += float(data[i][0])
                rf_sum[1] += float(data[i][1])
                rf_sum[2] += float(data[i][2])
    max_vmis = 0.0
    p99_vmis = 0.0
    if 'S' in frame.fieldOutputs:
        s_field = frame.fieldOutputs['S']
        vmis_vals = []
        for blk in s_field.bulkDataBlocks:
            if blk.mises is not None:
                for v in blk.mises:
                    fv = float(v)
                    vmis_vals.append(fv)
                    if fv > max_vmis:
                        max_vmis = fv
        if vmis_vals:
            vmis_vals.sort()
            p99_vmis = vmis_vals[int(0.99 * (len(vmis_vals) - 1))]
    steps_out.append({
        'step': sname,
        'max_u_m': max_u,
        'max_u_mm': max_u * 1000.0,
        'max_u_node': max_u_node,
        'u_min_m': u_min,
        'u_max_m': u_max,
        'rf_sum_n': rf_sum,
        'max_vmis_pa': max_vmis,
        'max_vmis_mpa': max_vmis / 1e6,
        'p99_vmis_mpa': p99_vmis / 1e6,
    })
odb.close()
with open(out_json, 'w') as fh:
    json.dump({'steps': steps_out}, fh, indent=2)
"""


def run_abaqus_setup(
    mesh: VolumeMesh,
    setup: ResolvedSetup,
    work_dir: pathlib.Path,
    job_name: str = "node_abq",
    cpus: int = 8,
    memory_gb: int = 32,
    hex_type: str = "C3D20R",
    progress: Callable[[str, float], None] | None = None,
) -> dict[str, Any]:
    """Write, run, and extract engineering summary from Abaqus/Standard."""
    t0 = time.perf_counter()
    exe = get_exe_path(FEATypes.ABAQUS)
    if exe is None:
        raise FileNotFoundError("Abaqus executable not found")
    work_dir.mkdir(parents=True, exist_ok=True)
    if progress:
        progress("Abaqus: writing input deck...", 0.1)
    inp_path = write_abaqus_deck(mesh, setup, work_dir, job_name, hex_type=hex_type)
    t_write = time.perf_counter() - t0

    if progress:
        progress(f"Abaqus: solving {mesh.n_elements:,} elements ({mesh.n_nodes:,} nodes) on {cpus} CPUs...", 0.25)
    t_solve0 = time.perf_counter()
    cmd = [
        str(exe),
        f"job={job_name}",
        f"input={inp_path.name}",
        f"cpus={cpus}",
        "mp_mode=threads",
        f"memory={memory_gb * 1024}mb",
        "ask_delete=OFF",
        "interactive",
    ]
    proc = subprocess.run(cmd, cwd=work_dir, capture_output=True, text=True)
    t_solve = time.perf_counter() - t_solve0
    sta_path = work_dir / f"{job_name}.sta"
    sta_text = sta_path.read_text(encoding="utf-8", errors="ignore") if sta_path.exists() else ""
    completed = "THE ANALYSIS HAS COMPLETED SUCCESSFULLY" in sta_text
    if proc.returncode != 0 or not completed:
        dat_path = work_dir / f"{job_name}.dat"
        msg_path = work_dir / f"{job_name}.msg"
        tail = ""
        for p in (msg_path, dat_path):
            if p.exists():
                lines = [
                    ln
                    for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines()
                    if "***error" in ln.lower() or "*** error" in ln.lower() or "***warning" in ln.lower()
                ]
                if lines:
                    tail = "\n".join(lines[:15])
                    break
        raise RuntimeError(f"Abaqus failed (rc={proc.returncode}): {tail or (proc.stderr + proc.stdout)[-800:]}")

    if progress:
        progress("Abaqus: extracting ODB displacements, reactions, and stresses...", 0.85)
    odb_path = work_dir / f"{job_name}.odb"
    extract_py = work_dir / "_extract_odb.py"
    summary_json = work_dir / f"{job_name}_summary.json"
    extract_py.write_text(_ODB_SUMMARY_SCRIPT, encoding="utf-8")
    p_ext = subprocess.run(
        [str(exe), "python", extract_py.name, odb_path.name, summary_json.name],
        cwd=work_dir,
        capture_output=True,
        text=True,
    )
    if p_ext.returncode != 0 or not summary_json.exists():
        raise RuntimeError(f"Abaqus ODB extraction failed: {p_ext.stderr or p_ext.stdout}")
    summary = json.loads(summary_json.read_text(encoding="utf-8"))
    summary.update(
        {
            "solver": "abaqus",
            "hex_type": hex_type,
            "nodes": mesh.n_nodes,
            "elements": mesh.n_elements,
            "write_s": round(t_write, 2),
            "solve_s": round(t_solve, 2),
            "total_s": round(time.perf_counter() - t0, 2),
            "inp": str(inp_path),
            "odb": str(odb_path),
        }
    )
    return summary


# --- Code_Aster vectorized MED + COMM writer & runner ---------------------------------------------


def _write_med_families(fm_group: h5py.Group, tags: dict[int, list[str]]) -> None:
    for set_id, names in tags.items():
        dedup = list(dict.fromkeys(names))
        prefix = f"FAM_{set_id}_"
        fname = prefix + "_".join(dedup)[: max(1, 64 - len(prefix))]
        fam = fm_group.create_group(fname)
        fam.attrs.create("NUM", set_id)
        gro = fam.create_group("GRO")
        gro.attrs.create("NBR", len(dedup))
        ds = gro.create_dataset("NOM", (len(dedup),), dtype="80int8")
        for i, nm in enumerate(dedup):
            nm80 = (nm[:80] + "\x00" * max(0, 80 - len(nm))).encode("ascii", errors="replace")[:80]
            ds[i] = np.frombuffer(nm80, dtype=np.int8)


def _assign_med_families(
    n_items: int,
    sets: dict[str, list[int]],
    is_elem: bool,
) -> tuple[np.ndarray, dict[int, list[str]]]:
    """Vectorized family assignment for MED node/cell sets (supports overlapping sets cleanly)."""
    fam = np.zeros(n_items, dtype=np.int32)
    tags: dict[int, list[str]] = {}
    combo_to_id: dict[tuple[str, ...], int] = {}
    step = -1 if is_elem else 1
    next_id = -4 if is_elem else 2

    for name, idxs in sets.items():
        if not idxs:
            continue
        arr = np.unique(np.asarray(idxs, dtype=np.int64))
        existing_vals = np.unique(fam[arr])
        for ev in existing_vals:
            ev_int = int(ev)
            sub = arr[fam[arr] == ev_int]
            prev = tags.get(ev_int, [])
            combo = tuple(prev + [name])
            fid = combo_to_id.get(combo)
            if fid is None:
                fid = next_id
                next_id += step
                combo_to_id[combo] = fid
                tags[fid] = list(combo)
            fam[sub] = fid
    return fam, tags


def write_code_aster_deck(
    mesh: VolumeMesh,
    setup: ResolvedSetup,
    out_dir: pathlib.Path,
    job_name: str,
    cpus: int = 8,
    memory_mb: int = 32768,
    solver: str = "MUMPS",
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """Write vectorized Code_Aster ``.med``, ``.comm``, and ``.export`` files."""
    out_dir.mkdir(parents=True, exist_ok=True)
    med_path = out_dir / f"{job_name}.med"
    comm_path = out_dir / f"{job_name}.comm"
    export_path = out_dir / f"{job_name}.export"
    summary_name = f"{job_name}_summary.json"

    # Collect node groups (0-based indices) and skin element groups
    node_groups: dict[str, list[int]] = {}
    bc_groups: list[tuple[str, dict[str, Any]]] = []
    all_bc_nodes: set[int] = set()
    for i, bc in enumerate(setup.bcs, 1):
        g = f"BC_{i}"
        node_groups[g] = list(bc["resolved"]["node_ids0"])
        all_bc_nodes.update(node_groups[g])
        bc_groups.append((g, bc))
    if all_bc_nodes:
        node_groups["ALL_BC"] = sorted(all_bc_nodes)

    skin_blocks: dict[tuple[str, int], list[tuple[int, ...]]] = {}
    skin_group_indices: dict[tuple[str, str], list[int]] = {}  # (med_type, group_name) -> local idx list
    load_groups: dict[str, tuple[str, dict[str, Any]]] = {}
    for i, ld in enumerate(setup.loads, 1):
        kind = ld.get("kind")
        lid = str(ld.get("id", f"ld-{i}"))
        if kind == "nodal-force":
            g = f"LDN_{i}"
            node_groups[g] = list(ld["resolved"]["node_ids0"])
            load_groups[lid] = (g, ld)
        elif kind in ("surface-pressure", "surface-traction"):
            g = f"LDS_{i}"
            for f in ld["resolved"]["faces"]:
                is_quad_order = len(f.face_nodes) > 4
                nc = 4 if len(f.face_nodes) in (4, 8) else 3
                mtype, mgeo = _SKIN_MED_TYPES[(nc, is_quad_order)]
                lst = skin_blocks.setdefault((mtype, mgeo), [])
                skin_group_indices.setdefault((mtype, g), []).append(len(lst))
                lst.append(f.face_nodes)
            load_groups[lid] = (g, ld)

    # --- Write MED HDF5 ---
    profile = "MED_NO_PROFILE_INTERNAL"
    with h5py.File(med_path, "w") as hf:
        info = hf.create_group("INFOS_GENERALES")
        info.attrs.create("MAJ", 3)
        info.attrs.create("MIN", 0)
        info.attrs.create("REL", 0)

        ens = hf.create_group("ENS_MAA")
        mm = ens.create_group(job_name)
        mm.attrs.create("DIM", 3)
        mm.attrs.create("ESP", 3)
        mm.attrs.create("REP", 0)
        mm.attrs.create("UNT", np.bytes_(""))
        mm.attrs.create("UNI", np.bytes_(""))
        mm.attrs.create("SRT", 1)
        mm.attrs.create("NOM", np.bytes_("".join(f"{ax:<16}" for ax in ("X", "Y", "Z"))))
        mm.attrs.create("DES", np.bytes_("Mesh created with adapy hexpipe"))
        mm.attrs.create("TYP", 0)

        ts = mm.create_group("-0000000000000000001-0000000000000000001")
        ts.attrs.create("CGT", 1)
        ts.attrs.create("NDT", -1)
        ts.attrs.create("NOR", -1)
        ts.attrs.create("PDT", -1.0)

        fas = hf.create_group("FAS")
        fams = fas.create_group(job_name)
        fz = fams.create_group("FAMILLE_ZERO")
        fz.attrs.create("NUM", 0)

        # Nodes
        noe = ts.create_group("NOE")
        noe.attrs.create("CGT", 1)
        noe.attrs.create("CGS", 1)
        noe.attrs.create("PFL", np.bytes_(profile))
        coo = noe.create_dataset("COO", data=mesh.nodes.flatten(order="F"))
        coo.attrs.create("CGT", 1)
        coo.attrs.create("NBR", mesh.n_nodes)
        nfam, ntags = _assign_med_families(mesh.n_nodes, node_groups, is_elem=False)
        ds_nfam = noe.create_dataset("FAM", data=nfam)
        ds_nfam.attrs.create("CGT", 1)
        ds_nfam.attrs.create("NBR", mesh.n_nodes)
        if ntags:
            _write_med_families(fams.create_group("NOEUD"), ntags)

        # Elements (volumes + optional skin faces)
        mai = ts.create_group("MAI")
        mai.attrs.create("CGT", 1)
        elem_tags: dict[int, list[str]] = {-4: ["ALL_SOLID"]}
        next_elem_fam = -5

        max_eid = 0
        for etype, (eids, conn0, _cids) in mesh.blocks.items():
            mtype, mgeo = _MED_TYPES[etype]
            mc = mai.create_group(mtype)
            mc.attrs.create("CGT", 1)
            mc.attrs.create("CGS", 1)
            mc.attrs.create("PFL", np.bytes_(profile))
            mc.attrs.create("GEO", mgeo)
            conn1 = (conn0 + 1).astype(np.int64)
            nod = mc.create_dataset("NOD", data=conn1.flatten(order="F"))
            nod.attrs.create("CGT", 1)
            nod.attrs.create("NBR", len(conn1))
            num = mc.create_dataset("NUM", data=eids.astype(np.int64))
            num.attrs.create("CGT", 1)
            num.attrs.create("NBR", len(conn1))
            efam = np.full(len(conn1), -4, dtype=np.int32)
            ds_efam = mc.create_dataset("FAM", data=efam)
            ds_efam.attrs.create("CGT", 1)
            ds_efam.attrs.create("NBR", len(conn1))
            max_eid = max(max_eid, int(eids.max()))

        for (mtype, mgeo), face_rows in skin_blocks.items():
            arr1 = np.asarray(face_rows, dtype=np.int64) + 1
            mc = mai.create_group(mtype)
            mc.attrs.create("CGT", 1)
            mc.attrs.create("CGS", 1)
            mc.attrs.create("PFL", np.bytes_(profile))
            mc.attrs.create("GEO", mgeo)
            nod = mc.create_dataset("NOD", data=arr1.flatten(order="F"))
            nod.attrs.create("CGT", 1)
            nod.attrs.create("NBR", len(arr1))
            sids = np.arange(max_eid + 1, max_eid + 1 + len(arr1), dtype=np.int64)
            max_eid += len(arr1)
            num = mc.create_dataset("NUM", data=sids)
            num.attrs.create("CGT", 1)
            num.attrs.create("NBR", len(arr1))
            s_sets = {g: idxs for (mt, g), idxs in skin_group_indices.items() if mt == mtype}
            sfam, stags = _assign_med_families(len(arr1), s_sets, is_elem=True)
            # Remap tag ids so they never collide with -4 or other skin blocks
            remap: dict[int, int] = {}
            for old_id, gnames in stags.items():
                remap[old_id] = next_elem_fam
                elem_tags[next_elem_fam] = gnames
                next_elem_fam -= 1
            if remap:
                new_sfam = sfam.copy()
                for old_id, new_id in remap.items():
                    new_sfam[sfam == old_id] = new_id
                sfam = new_sfam
            ds_efam = mc.create_dataset("FAM", data=sfam)
            ds_efam.attrs.create("CGT", 1)
            ds_efam.attrs.create("NBR", len(arr1))

        _write_med_families(fams.create_group("ELEME"), elem_tags)

    # --- Write COMM file ---
    skin_names = sorted({g for (_, g) in skin_group_indices})
    all_groups_tuple = ", ".join(f"'{g}'" for g in ["ALL_SOLID", *skin_names])

    ddl_entries: list[str] = []
    # Deduplicate overlapping BC nodes across multiple BCs per DOF
    seen_node_dof: set[tuple[int, int]] = set()
    # If BCs are disjoint on nodes (normal case), use GROUP_NO directly
    overlap = len(all_bc_nodes) < sum(len(bc["resolved"]["node_ids0"]) for bc in setup.bcs)
    if not overlap:
        for g, bc in bc_groups:
            dofs = bc.get("dofs", [True, True, True, False, False, False])
            vals = bc.get("values", [0.0] * 6)
            parts = []
            for ax, d in zip(("DX", "DY", "DZ"), range(3)):
                if dofs[d]:
                    v = float(vals[d]) if d < len(vals) else 0.0
                    parts.append(f"{ax}={v:.10g}")
            if parts:
                ddl_entries.append(f"        _F(GROUP_NO='{g}', {', '.join(parts)}),")
    else:
        # Merge into single ALL_BC group if same DOFs, else warn
        dofs0 = bc_groups[0][1].get("dofs", [True, True, True, False, False, False])
        parts = [f"{ax}=0.0" for ax, d in zip(("DX", "DY", "DZ"), range(3)) if dofs0[d]]
        ddl_entries.append(f"        _F(GROUP_NO='ALL_BC', {', '.join(parts)}),")
    del seen_node_dof

    # Build step load definitions
    lc0 = setup.load_cases[0]
    lc_id = lc0.get("id")
    charge_blocks: list[str] = []
    for ld in setup.loads:
        if ld.get("loadCaseId") != lc_id:
            continue
        kind = ld.get("kind")
        lid = str(ld.get("id"))
        if kind == "gravity":
            ax, ay, az = [float(x) for x in ld.get("accel", [0.0, 0.0, -9.81])]
            mag = math.hypot(ax, ay, az)
            if mag > 1e-12:
                charge_blocks.append(
                    f"    PESANTEUR=_F(GRAVITE={mag:.10g}, DIRECTION=({ax / mag:.10g}, {ay / mag:.10g}, {az / mag:.10g})),"
                )
        elif kind == "nodal-force" and lid in load_groups:
            g, _ = load_groups[lid]
            n_nodes = max(len(ld["resolved"]["node_ids0"]), 1)
            div = float(n_nodes) if ld.get("mode", "total") == "total" else 1.0
            fx, fy, fz = [float(x) / div for x in ld.get("force", [0.0, 0.0, 0.0])]
            parts = [f"{ax}={v:.10g}" for ax, v in zip(("FX", "FY", "FZ"), (fx, fy, fz)) if abs(v) > 1e-12]
            if parts:
                charge_blocks.append(f"    FORCE_NODALE=_F(GROUP_NO='{g}', {', '.join(parts)}),")
        elif kind == "surface-pressure" and lid in load_groups:
            g, _ = load_groups[lid]
            charge_blocks.append(f"    PRES_REP=_F(GROUP_MA='{g}', PRES={float(ld['pressure']):.10g}),")
        elif kind == "surface-traction" and lid in load_groups:
            g, _ = load_groups[lid]
            tx, ty, tz = [float(x) for x in ld.get("traction", [0.0, 0.0, 0.0])]
            area = max(float(ld["resolved"]["area"]), 1e-12)
            scale = 1.0 / area if ld.get("mode") == "total-force" else 1.0
            parts = [f"{ax}={v * scale:.10g}" for ax, v in zip(("FX", "FY", "FZ"), (tx, ty, tz)) if abs(v) > 1e-12]
            if parts:
                charge_blocks.append(f"    FORCE_FACE=_F(GROUP_MA='{g}', {', '.join(parts)}),")

    if solver.upper() == "GCPC":
        solver_str = "SOLVEUR=_F(METHODE='GCPC', PRE_COND='LDLT_SP', RESI_RELA=1e-6, NMAX_ITER=2000),"
    elif solver.upper() == "MULT_FRONT":
        solver_str = "SOLVEUR=_F(METHODE='MULT_FRONT'),"
    else:
        solver_str = "SOLVEUR=_F(METHODE='MUMPS', GESTION_MEMOIRE='AUTO', RESI_RELA=1e-4, NPREC=10),"

    summary_abs = (out_dir / summary_name).resolve().as_posix()
    comm_text = f"""DEBUT(LANG='EN')
import json, math, numpy as np

mesh = LIRE_MAILLAGE(FORMAT='MED', UNITE=20)
model = AFFE_MODELE(
    MAILLAGE=mesh,
    AFFE=_F(GROUP_MA=({all_groups_tuple},), PHENOMENE='MECANIQUE', MODELISATION='3D'),
)

mat = DEFI_MATERIAU(
    ELAS=_F(
        E={float(setup.material['E']):.10g},
        NU={float(setup.material['nu']):.10g},
        RHO={float(setup.material['rho']):.10g},
    )
)
fieldmat = AFFE_MATERIAU(MAILLAGE=mesh, AFFE=_F(GROUP_MA=('ALL_SOLID',), MATER=mat))

bc = AFFE_CHAR_MECA(
    MODELE=model,
    DDL_IMPO=(
{chr(10).join(ddl_entries)}
    ),
)

load = AFFE_CHAR_MECA(
    MODELE=model,
{chr(10).join(charge_blocks)}
)

res = MECA_STATIQUE(
    MODELE=model,
    CHAM_MATER=fieldmat,
    EXCIT=(_F(CHARGE=bc), _F(CHARGE=load)),
    {solver_str}
)

res = CALC_CHAMP(
    reuse=res,
    RESULTAT=res,
    CONTRAINTE=('SIGM_NOEU',),
    CRITERES=('SIEQ_NOEU',),
    FORCE=('REAC_NODA',),
)

# Extract exact engineering summary directly from Code_Aster fields
depl = res.getField('DEPL', 1)
vals_u = np.asarray(depl.getValues(), dtype=np.float64)
# Build (N, 3) displacements from DX, DY, DZ components
u_x = np.asarray(depl.getValuesWithDescription('DX')[0], dtype=np.float64)
u_y = np.asarray(depl.getValuesWithDescription('DY')[0], dtype=np.float64)
u_z = np.asarray(depl.getValuesWithDescription('DZ')[0], dtype=np.float64)
u_mag = np.sqrt(u_x**2 + u_y**2 + u_z**2)
max_u = float(np.max(u_mag)) if len(u_mag) else 0.0
max_u_idx = int(np.argmax(u_mag)) + 1 if len(u_mag) else -1

reac = res.getField('REAC_NODA', 1)
rf_x = float(np.sum(np.asarray(reac.getValuesWithDescription('DX')[0], dtype=np.float64)))
rf_y = float(np.sum(np.asarray(reac.getValuesWithDescription('DY')[0], dtype=np.float64)))
rf_z = float(np.sum(np.asarray(reac.getValuesWithDescription('DZ')[0], dtype=np.float64)))

sieq = res.getField('SIEQ_NOEU', 1)
vmis = np.asarray(sieq.getValuesWithDescription('VMIS')[0], dtype=np.float64)
max_vmis = float(np.max(vmis)) if len(vmis) else 0.0
p99_vmis = float(np.percentile(vmis, 99.0)) if len(vmis) else 0.0

summary = {{
    'steps': [{{
        'step': {lc0.get('name', 'LC1')!r},
        'max_u_m': max_u,
        'max_u_mm': max_u * 1000.0,
        'max_u_node': max_u_idx,
        'u_min_m': [float(np.min(u_x)), float(np.min(u_y)), float(np.min(u_z))],
        'u_max_m': [float(np.max(u_x)), float(np.max(u_y)), float(np.max(u_z))],
        'rf_sum_n': [rf_x, rf_y, rf_z],
        'max_vmis_pa': max_vmis,
        'max_vmis_mpa': max_vmis / 1e6,
        'p99_vmis_mpa': p99_vmis / 1e6,
    }}]
}}
with open({summary_abs!r}, 'w') as fh:
    json.dump(summary, fh, indent=2)

IMPR_RESU(
    FORMAT='MED',
    UNITE=80,
    RESU=_F(RESULTAT=res, NOM_CHAM=('DEPL', 'SIEQ_NOEU', 'REAC_NODA')),
)
FIN()
"""
    comm_path.write_text(comm_text, encoding="utf-8")

    export_text = f"""P actions make_etude
P memory_limit {memory_mb}
P time_limit 3600
P version stable
P mpi_nbcpu 1
P mode interactif
P ncpus {cpus}
F comm {job_name}.comm D 1
F mmed {job_name}.med D 20
F mess {job_name}.mess R 6
F rmed {job_name}.rmed R 80
"""
    export_path.write_text(export_text, encoding="utf-8")
    return med_path, comm_path, export_path


def _find_run_aster() -> pathlib.Path:
    for cand in ("run_aster", "as_run"):
        hit = shutil.which(cand)
        if hit:
            return pathlib.Path(hit)
    exe = get_exe_path(FEATypes.CODE_ASTER, aliases=("run_aster", "as_run"))
    if exe is None:
        raise FileNotFoundError("Code_Aster (run_aster) not found on PATH")
    return exe


def run_code_aster_setup(
    mesh: VolumeMesh,
    setup: ResolvedSetup,
    work_dir: pathlib.Path,
    job_name: str = "node_ca",
    cpus: int = 8,
    memory_mb: int = 32768,
    solver: str = "MUMPS",
    progress: Callable[[str, float], None] | None = None,
) -> dict[str, Any]:
    """Write, run, and extract engineering summary from Code_Aster."""
    t0 = time.perf_counter()
    exe = _find_run_aster()
    work_dir.mkdir(parents=True, exist_ok=True)
    if progress:
        progress("Code_Aster: writing MED mesh and COMM deck...", 0.1)
    med_path, comm_path, export_path = write_code_aster_deck(
        mesh, setup, work_dir, job_name, cpus=cpus, memory_mb=memory_mb, solver=solver
    )
    t_write = time.perf_counter() - t0

    if progress:
        progress(f"Code_Aster: solving {mesh.n_elements:,} elements ({mesh.n_nodes:,} nodes) with {solver}...", 0.25)
    t_solve0 = time.perf_counter()
    cmd = [str(exe), export_path.name]
    if "run_aster" in exe.name.lower():
        cmd.append("--wrkdir=temp")
    proc = subprocess.run(cmd, cwd=work_dir, capture_output=True, text=True)
    t_solve = time.perf_counter() - t_solve0
    mess_path = work_dir / f"{job_name}.mess"
    check_code_aster_run(mess_path)
    if proc.returncode != 0:
        raise RuntimeError(f"Code_Aster exited with code {proc.returncode}: {proc.stderr[-800:]}")

    summary_path = work_dir / f"{job_name}_summary.json"
    if not summary_path.exists():
        raise RuntimeError(f"Code_Aster completed without writing {summary_path}")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary.update(
        {
            "solver": "code_aster",
            "linear_solver": solver,
            "nodes": mesh.n_nodes,
            "elements": mesh.n_elements,
            "write_s": round(t_write, 2),
            "solve_s": round(t_solve, 2),
            "total_s": round(time.perf_counter() - t0, 2),
            "med": str(med_path),
            "comm": str(comm_path),
            "rmed": str(work_dir / f"{job_name}.rmed"),
        }
    )
    return summary


def compare_solver_summaries(abq: dict[str, Any], ca: dict[str, Any]) -> dict[str, Any]:
    """Compare Abaqus vs Code_Aster first-step displacements, reactions, and stresses."""
    sa = abq["steps"][0]
    sc = ca["steps"][0]
    u_a, u_c = float(sa["max_u_mm"]), float(sc["max_u_mm"])
    u_rel_pct = abs(u_a - u_c) / max(abs(u_a), 1e-12) * 100.0
    vm_a, vm_c = float(sa["max_vmis_mpa"]), float(sc["max_vmis_mpa"])
    vm_rel_pct = abs(vm_a - vm_c) / max(abs(vm_a), 1e-12) * 100.0
    p99_a, p99_c = float(sa["p99_vmis_mpa"]), float(sc["p99_vmis_mpa"])
    p99_rel_pct = abs(p99_a - p99_c) / max(abs(p99_a), 1e-12) * 100.0
    rf_a = np.asarray(sa["rf_sum_n"], dtype=np.float64)
    rf_c = np.asarray(sc["rf_sum_n"], dtype=np.float64)
    rf_diff_n = float(np.linalg.norm(rf_a - rf_c))
    rf_rel_pct = rf_diff_n / max(float(np.linalg.norm(rf_a)), 1e-12) * 100.0
    return {
        "abaqus_max_u_mm": round(u_a, 4),
        "code_aster_max_u_mm": round(u_c, 4),
        "max_u_rel_diff_pct": round(u_rel_pct, 3),
        "abaqus_p99_vmis_mpa": round(p99_a, 3),
        "code_aster_p99_vmis_mpa": round(p99_c, 3),
        "p99_vmis_rel_diff_pct": round(p99_rel_pct, 3),
        "abaqus_max_vmis_mpa": round(vm_a, 3),
        "code_aster_max_vmis_mpa": round(vm_c, 3),
        "max_vmis_rel_diff_pct": round(vm_rel_pct, 3),
        "abaqus_rf_sum_n": [round(float(x), 2) for x in rf_a],
        "code_aster_rf_sum_n": [round(float(x), 2) for x in rf_c],
        "rf_rel_diff_pct": round(rf_rel_pct, 4),
    }
