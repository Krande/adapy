"""The ``ada.topo@1`` topology GLB: cells with face ids shared across internal faces.

Synthetic joints only: a box split by a plane (two cells, one internal face) and a plate with a
stiffener fused by ``BOPAlgo_MakerVolume`` (an L of cells).
"""

import json
import struct

import numpy as np
import pytest

pytest.importorskip("OCC.Core.BOPAlgo")

from ada.cadit.topo_glb import (  # noqa: E402
    TOPO_EXTRAS_KEY,
    TOPO_SCHEMA,
    build_topo_table,
    locate,
    read_topo_table,
    write_topo_glb,
)


def _box(x0, y0, z0, dx, dy, dz):
    from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCC.Core.gp import gp_Pnt

    return BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), dx, dy, dz).Shape()


def _solids(shape):
    from OCC.Core.TopAbs import TopAbs_SOLID
    from OCC.Core.TopExp import TopExp_Explorer

    out = []
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        out.append(exp.Current())
        exp.Next()
    return out


def _split_box():
    """A 2 x 1 x 1 box split at x = 1 into two cells sharing one face."""
    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCC.Core.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCC.Core.TopTools import TopTools_ListOfShape

    box = _box(0, 0, 0, 2, 1, 1)
    tool = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(1, 0, 0), gp_Dir(1, 0, 0)), -5, 5, -5, 5).Face()
    sp = BRepAlgoAPI_Splitter()
    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(box)
    tools.Append(tool)
    sp.SetArguments(args)
    sp.SetTools(tools)
    sp.Build()
    cells = _solids(sp.Shape())
    cells.sort(key=lambda s: _centroid(s)[0])
    return cells


def _plate_and_stiffener():
    """A plate with a stiffener standing on it, made into volumes: the cells share faces."""
    from OCC.Core.BOPAlgo import BOPAlgo_MakerVolume
    from OCC.Core.TopTools import TopTools_ListOfShape

    plate = _box(0, 0, 0, 1.0, 0.5, 0.02)
    stiff = _box(0.45, 0, 0.02, 0.01, 0.5, 0.2)
    mv = BOPAlgo_MakerVolume()
    lst = TopTools_ListOfShape()
    lst.Append(plate)
    lst.Append(stiff)
    mv.SetArguments(lst)
    mv.Perform()
    return _solids(mv.Shape())


def _centroid(shape):
    from OCC.Core.BRepGProp import brepgprop
    from OCC.Core.GProp import GProp_GProps

    p = GProp_GProps()
    brepgprop.VolumeProperties(shape, p)
    c = p.CentreOfMass()
    return c.X(), c.Y(), c.Z()


@pytest.fixture(scope="module")
def split_topo():
    from ada.cad import select_backend

    return select_backend("occ").cells_topology(_split_box())


def test_internal_face_is_one_id_in_both_cells(split_topo):
    table = build_topo_table(split_topo)
    assert table["schema"] == TOPO_SCHEMA
    assert len(table["cells"]) == 2
    internal = [f for f in table["faces"] if f["kind"] == "internal"]
    assert len(internal) == 1
    face = internal[0]
    assert sorted(face["cells"]) == [0, 1]
    assert face["surface"] == "plane"
    assert face["area"] == pytest.approx(1.0)
    # The interface's id is in both cells' face lists.
    ids0 = {fid for fid, _ in split_topo["cells"][0]["faces"]}
    ids1 = {fid for fid, _ in split_topo["cells"][1]["faces"]}
    assert ids0 & ids1 == {face["id"]}
    # 6 + 6 faces, one shared.
    assert len(table["faces"]) == 11
    assert sum(1 for f in table["faces"] if f["kind"] == "boundary") == 10


def test_internal_face_is_wound_outwards_for_each_cell(split_topo):
    table = build_topo_table(split_topo)
    fid = next(f["id"] for f in table["faces"] if f["kind"] == "internal")
    normals = []
    for cell in split_topo["cells"]:
        soup = dict(cell["faces"])[fid].reshape(-1, 3, 3).astype(float)
        n = np.cross(soup[:, 1] - soup[:, 0], soup[:, 2] - soup[:, 0]).sum(axis=0)
        normals.append(n / np.linalg.norm(n))
    # Cell 0 sits at x < 1: its outward normal on the interface is +x; cell 1's is -x.
    assert normals[0] == pytest.approx([1, 0, 0], abs=1e-6)
    assert normals[1] == pytest.approx([-1, 0, 0], abs=1e-6)


def test_locators_resolve_and_ambiguity_is_reported(split_topo):
    tol = 1e-6
    hit = locate(split_topo, "cell", [0.5, 0.5, 0.5], tol)
    assert hit["status"] == "ok" and hit["id"] == 0
    assert locate(split_topo, "cell", [1.5, 0.5, 0.5], tol)["id"] == 1
    assert locate(split_topo, "cell", [5, 5, 5], tol)["status"] == "none"
    face = locate(split_topo, "face", [1.0, 0.5, 0.5], tol)
    assert face["status"] == "ok"
    # A point on the edge where the interface meets the top face touches three faces.
    amb = locate(split_topo, "face", [1.0, 0.5, 1.0], tol)
    assert amb["status"] == "ambiguous" and len(amb["candidates"]) == 3
    edge = locate(split_topo, "edge", [1.0, 0.5, 1.0], tol)
    assert edge["status"] == "ok"
    assert split_topo["edges"][edge["id"]]["length"] == pytest.approx(1.0)


def test_partition_attributes_and_seeds_follow_their_locators(split_topo):
    partition = {
        "schema": "ada.hexpipe/partition@1",
        "cells": [
            {"id": 7, "point": [1.5, 0.5, 0.5], "technique": "sweep", "sources": ["plate_b"], "sweep_dir": [0, 0, 1]},
            {
                "id": 3,
                "point": [0.5, 0.5, 0.5],
                "technique": "free",
                "reason": "no sweep direction",
                "sources": ["plate_a"],
            },
        ],
        "seeds": [{"point": [1.0, 0.5, 1.0], "n": 4, "role": "sweep"}],
    }
    table = build_topo_table(split_topo, partition=partition)
    assert table["cells"][1]["technique"] == "sweep" and table["cells"][1]["partition_id"] == 7
    assert table["cells"][0]["reason"] == "no sweep direction"
    seeded = [e for e in table["edges"] if "seed" in e]
    assert len(seeded) == 1 and seeded[0]["seed"]["n"] == 4
    internal = next(f for f in table["faces"] if f["kind"] == "internal")
    assert sorted(internal["plates"]) == ["plate_a", "plate_b"]
    # Cell 1 sweeps along z: its top face is an end, the interface (normal x) a side.
    top = next(f for f in table["faces"] if f["cells"] == [1] and f["normal"] and f["normal"][2] > 0.99)
    assert top["sweep_role"] == "end"
    assert "unresolved" not in table


def test_glb_carries_the_contract(tmp_path, split_topo):
    path = tmp_path / "split.topo.glb"
    table = write_topo_glb(split_topo, path)
    extras = read_topo_table(path)
    gltf = extras.pop("_gltf")
    assert extras[TOPO_EXTRAS_KEY]["build"] == table["build"]
    names = {nid: v[0] for nid, v in extras["id_hierarchy"].items()}
    assert sorted(n for n in names.values() if n.startswith("cell:")) == ["cell:0", "cell:1"]
    draw = extras["draw_ranges_node0"]
    faces = extras["face_ranges_node0"]
    internal = next(f["id"] for f in table["faces"] if f["kind"] == "internal")
    for nid in draw:
        start, length = draw[nid]
        ranges = faces[nid]
        # Face ranges tile the node's draw range, relative to its start.
        assert ranges[0][0] == 0 and sum(r[1] for r in ranges) == length
        assert internal in {r[2] for r in ranges}
    # Every edge is written once.
    edge_ids = [r[2] for rs in extras["edge_ranges"].values() for r in rs]
    assert sorted(edge_ids) == sorted(e["id"] for e in table["edges"])
    modes = [p.get("mode", 4) for m in gltf["meshes"] for p in m["primitives"]]
    assert sorted(modes) == [1, 4]
    # A valid GLB: the declared length is the file's.
    raw = path.read_bytes()
    assert struct.unpack_from("<I", raw, 8)[0] == len(raw)
    json.dumps(extras)  # plain JSON throughout


def test_plate_and_stiffener_share_their_interface():
    from ada.cad import select_backend

    cells = _plate_and_stiffener()
    topo = select_backend("occ").cells_topology(cells)
    table = build_topo_table(topo)
    internal = [f for f in table["faces"] if f["kind"] == "internal"]
    assert internal, "the stiffener's foot is an internal face"
    for f in internal:
        assert len(f["cells"]) == 2
    vol = sum(c["volume"] for c in table["cells"])
    assert vol == pytest.approx(1.0 * 0.5 * 0.02 + 0.01 * 0.5 * 0.2, rel=1e-6)
