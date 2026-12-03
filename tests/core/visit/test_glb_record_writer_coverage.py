"""The record writer's GLB draws everything the scene writer's does, and lists the same tree.

The record writer (``export_glb``'s first leg) walks the model's physical objects; the scene writer
also draws what is not one -- a connection's welds, a mass point's sphere -- and lists every part of
the model, drawn or not. Without those, a connection's welds vanished from the viewer and a part
with nothing drawn in it from the selection tree. The CAD writers (STEP / IFC) still leave welds and
mass points out.
"""

from __future__ import annotations

import io

import pytest

pytest.importorskip("adacpp")

import ada  # noqa: E402
from ada import Beam, Part, Plate, Weld  # noqa: E402
from ada.api.connections import Connection  # noqa: E402


def _fillet(name, p1, p2, members):
    return Weld(name, p1=p1, p2=p2, weld_type="FILLET", members=members, throat=0.005, xdir=(0, 1, 0))


def _model() -> ada.Assembly:
    a = Beam("bm_a", (0, 0, 0), (2, 0, 0), "IPE300")
    b = Beam("bm_b", (2, 0, 0), (2, 0, 1), "IPE300")
    pl = Plate("pl1", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, origin=(0, 2, 0), normal=(0, 0, 1), xdir=(1, 0, 0))
    conn = Connection("joint1")
    conn.add_weld(_fillet("w_own", (2, 0, 0.3), (2, 0, 0.5), [a, b]))
    welds = Part("joint1_welds")  # a builder may keep its welds in a part of their own
    conn.add_part(welds)
    welds.add_weld(_fillet("w_sub", (2, 0, 0), (2, 0, 0.3), [a, b]))
    masses = Part("masses")
    masses.add_object(ada.MassPoint("mp1", (0, 0, 3), 100.0))
    asm = ada.Assembly("m") / [Part("members") / [a, b, pl], Part("Joints") / [conn], masses, Part("empty")]
    return asm


def _glb(model, writer: str) -> tuple[dict, bytes]:
    from ada.geom_compare import glb as g
    from ada.visit.glb_export import last_report

    buf = io.BytesIO()
    model.to_gltf(buf, writer=writer, meshopt=False)
    assert last_report().writer == writer
    return g.parse_glb(buf.getvalue())


def _drawn(js, binary) -> set[str]:
    from ada.geom_compare import glb as g

    h = g.merged_hierarchy(js)
    names = sorted({el.name for el in g.elements(js, binary, h).values()})
    return {n for n, m in g.element_meshes(js, binary, h, names).items() if len(m.indices)}


def _paths(js) -> set[str]:
    h = js["scenes"][0]["extras"]["id_hierarchy"]

    def path(k):
        name, parent = h[k][0], str(h[k][1])
        return name if parent == "*" else f"{path(parent)}/{name}"

    return {path(k) for k in h}


@pytest.fixture(scope="module")
def glbs():
    return {w: _glb(_model(), w) for w in ("native", "python")}


def test_the_record_writer_draws_the_welds_and_the_mass_points(glbs):
    drawn = _drawn(*glbs["native"])
    assert {"w_own", "w_sub", "mp1"} <= drawn
    assert drawn == _drawn(*glbs["python"])


def test_the_record_writers_tree_lists_every_part(glbs):
    paths = _paths(glbs["native"][0])
    assert {"m/empty", "m/masses/mp1", "m/Joints/joint1/joint1_welds/w_sub", "m/Joints/joint1/w_own"} <= paths
    assert paths == _paths(glbs["python"][0])


def test_the_cad_writers_still_leave_welds_and_mass_points_out():
    from ada.cadit.ngeom.export import collect_ngeom_records

    names = {r[0] for r in collect_ngeom_records(_model())[0]}
    assert names == {"bm_a", "bm_b", "pl1"}
