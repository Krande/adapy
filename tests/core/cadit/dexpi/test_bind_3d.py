"""The two-storey demo with a process loop over both floors (``two_storey_module_3d_proteus.xml``).

A cartridge Filter stands upstairs in the Office; the Pump pushes up to it through the deck and the
filtrate drops back down into the Tank. The runs between floors must cross the deck between them
(z = 3.5) and bend on the way.
"""

from __future__ import annotations

import pytest
from tests.core.cadit.dexpi.test_bind import demo_doc

import ada
from ada.cadit.dexpi.bind import bind_dexpi
from ada.topo_model.compile import build_procedural_assembly

DECK_Z = 3.5


def demo_doc_3d() -> dict:
    doc = demo_doc()
    row = dict(doc["equipments"][0])
    row.update(NAME="Filter", SPACE_NAME="Office", X=3.0, Y=2.0, Z=0.0, LX=1.2, LY=1.2, LZ=1.8, COGz=0.9, massDry=900.0)
    doc["equipments"].append(row)
    return doc


@pytest.fixture
def pid(example_files):
    return example_files / "dexpi_files" / "two_storey_module_3d_proteus.xml"


def _deck_crossings(path) -> int:
    pts = [[float(v) for v in p] for p in path]
    return sum(1 for a, b in zip(pts, pts[1:]) if (a[2] - DECK_Z) * (b[2] - DECK_Z) < 0)


def test_binds_three_equipment_and_wires_three_lines(pid):
    b = bind_dexpi(pid, demo_doc_3d())
    assert b.summary() == "3 of 3 P&ID equipment bound, 3 of 3 line(s) wired"
    systems = {s["NAME"]: s["CONNECTIONS"] for s in b.doc["systems"]}
    assert systems["101/1"] == [{"EQUIPMENT": "Pump", "PORT": "d"}, {"EQUIPMENT": "Filter", "PORT": "n1"}]
    assert systems["102/1"] == [{"EQUIPMENT": "Filter", "PORT": "n2"}, {"EQUIPMENT": "Tank", "PORT": "n2"}]
    assert b.unmatched_model_equipment == ["Switchboard"]


def test_the_lines_between_floors_cross_the_deck_and_bend(pid):
    a = build_procedural_assembly(bind_dexpi(pid, demo_doc_3d()).doc)
    paths = {s.name: s.routed_path for s in a.systems}
    assert set(paths) == {"100/1", "101/1", "102/1"}
    assert _deck_crossings(paths["100/1"]) == 0  # ground floor only
    for name in ("101/1", "102/1"):
        assert _deck_crossings(paths[name]) == 1, name
        assert len(paths[name]) - 2 >= 3, name  # bends
    assert {p.name for p in a.get_all_physical_objects(by_type=ada.Pipe)} == {
        "100/1_route",
        "101/1_route",
        "102/1_route",
    }
