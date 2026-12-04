"""Binding a P&ID to a procedural model that already exists (``ada.cadit.dexpi.bind``).

The model is the two-storey demo: four 6 x 5 x 3.5 m rooms, a door in the +X wall of each lower
room, a Pump in the Workshop, a Tank in the Store and a Switchboard upstairs. The P&ID
(``files/dexpi_files/two_storey_module_proteus.xml``) circulates the Tank through the Pump on two
lines. Nothing in the model may move; the P&ID only says what is connected to what.
"""

from __future__ import annotations

import copy
import json

import numpy as np
import pytest

import ada
from ada.cadit.dexpi.bind import (
    DEXPI_SOURCE,
    bind_dexpi,
    match_equipment,
    normalize_tag,
)
from ada.topo_model.compile import build_procedural_assembly

ROOM = (6.0, 5.0, 3.5)
ROOMS = [("Workshop", (0, 0, 0)), ("Store", (6, 0, 0)), ("Control_room", (0, 0, 3.5)), ("Office", (6, 0, 3.5))]
EQUIPMENT = [
    ("Pump", "Workshop", (1, 1.5, 0), (2, 1.2, 1.2), 2500),
    ("Tank", "Store", (2.5, 1.5, 0), (2, 2, 2.2), 6000),
    ("Switchboard", "Control_room", (1, 0.5, 0), (2.5, 0.8, 2), 1200),
]


def demo_doc(names: dict[str, str] | None = None, eq_type: str = "exhaust_fan") -> dict:
    """The demo model as the builder commits it (equipment X/Y/Z local to its room)."""
    names = names or {}
    spaces = [
        {"NAME": n, "X": x, "Y": y, "Z": z, "DX": ROOM[0], "DY": ROOM[1], "DZ": ROOM[2], "INCLUDE": True}
        for n, (x, y, z) in ROOMS
    ]
    equipments = [
        {
            "NAME": names.get(n, n),
            "SPACE_NAME": space,
            "SPACE_LOC": "FLOOR",
            "X": at[0],
            "Y": at[1],
            "Z": at[2],
            "LX": size[0],
            "LY": size[1],
            "LZ": size[2],
            "COGx": 0.0,
            "COGy": 0.0,
            "COGz": size[2] / 2,
            "massDry": mass,
            "massCont": 0.0,
            "DESCRIPTION": eq_type,
            "INCLUDE": True,
        }
        for n, space, at, size, mass in EQUIPMENT
    ]
    openings = [
        {
            "NAME": f"Door_{room}",
            "X": 5.9,
            "Y": 2.0,
            "Z": z,
            "DX": 0.2,
            "DY": 1.0,
            "DZ": 2.1,
            "SUBTYPE": "door",
            "USE_GLOBAL_COORDS": True,
        }
        for room, z in (("Workshop", 0.0), ("Control_room", 3.5))
    ]
    return {"spaces": spaces, "equipments": equipments, "openings": openings, "systems": []}


@pytest.fixture
def pid(example_files):
    return example_files / "dexpi_files" / "two_storey_module_proteus.xml"


def _row(doc: dict, name: str) -> dict:
    return next(r for r in doc["equipments"] if r["NAME"] == name)


# --- matching ---------------------------------------------------------------------------------


def test_normalize_tag_ignores_case_and_separators():
    assert normalize_tag("P-101") == normalize_tag("p_101") == normalize_tag("P 101") == "p101"


def test_match_exact_then_normalized():
    out = match_equipment(["Pump", "T-101", "V-1"], ["Pump", "T101", "Switchboard"])
    assert out == {"Pump": ("Pump", "exact"), "T-101": ("T101", "normalized"), "V-1": (None, None)}


def test_mapping_wins_and_can_keep_an_item_unbound():
    out = match_equipment(["Pump", "Tank"], ["Pump", "Tank", "Vessel"], {"Tank": "Vessel", "Pump": None})
    assert out == {"Pump": (None, None), "Tank": ("Vessel", "mapping")}


def test_a_model_equipment_is_bound_once():
    out = match_equipment(["Pump", "PUMP"], ["Pump"])
    assert out["Pump"] == ("Pump", "exact")
    assert out["PUMP"] == (None, None)


def test_an_ambiguous_forgiving_match_binds_nothing():
    out = match_equipment(["p-1"], ["P1", "P_1"])
    assert out == {"p-1": (None, None)}


def test_mapping_to_a_name_not_in_the_model_is_ignored():
    out = match_equipment(["Tank"], ["Tank"], {"Tank": "Nope"})
    assert out == {"Tank": (None, None)}


# --- binding ----------------------------------------------------------------------------------


def test_binds_matching_equipment_and_wires_both_lines(pid):
    b = bind_dexpi(pid, demo_doc())

    bound = {eq.name: eq.bound_to for eq in b.equipment}
    assert bound == {"Pump": "Pump", "Tank": "Tank"}
    assert b.unmatched_model_equipment == ["Switchboard"]
    assert [(line.name, line.status) for line in b.lines] == [("100/1", "wired"), ("101/1", "wired")]
    assert b.summary() == "2 of 2 P&ID equipment bound, 2 of 2 line(s) wired"

    systems = {s["NAME"]: s for s in b.doc["systems"]}
    assert systems["100/1"]["CONNECTIONS"] == [{"EQUIPMENT": "Tank", "PORT": "n1"}, {"EQUIPMENT": "Pump", "PORT": "s"}]
    assert systems["101/1"]["CONNECTIONS"] == [{"EQUIPMENT": "Pump", "PORT": "d"}, {"EQUIPMENT": "Tank", "PORT": "n2"}]
    # Line size from the line, medium from its fluid code, provenance kept.
    assert systems["100/1"]["NOMINAL_DIAMETER"] == pytest.approx(0.1)
    assert systems["101/1"]["NOMINAL_DIAMETER"] == pytest.approx(0.08)
    assert systems["100/1"]["MEDIUM"] == "PW"
    meta = systems["100/1"]["METADATA"][DEXPI_SOURCE]
    assert meta["line_number"] == "100"
    assert meta["piping_class"] == "A1"
    assert [c["tag"] for c in meta["components"]] == ["HV-100"]
    assert meta["source"] == "two_storey_module_proteus.xml"


def test_nozzles_sit_on_the_model_box_not_the_class_default(pid):
    b = bind_dexpi(pid, demo_doc())
    pump = {p["name"]: p for p in _row(b.doc, "Pump")["PORTS"]}
    tank = {p["name"]: p for p in _row(b.doc, "Tank")["PORTS"]}

    # Pump is 2 x 1.2 x 1.2: suction mid-height on -X, discharge on top.
    assert pump["s"]["position"] == pytest.approx([-1.0, 0.0, 0.6])
    assert pump["s"]["direction_vector"] == pytest.approx([-1.0, 0.0, 0.0])
    assert pump["s"]["direction"] == "IN"
    assert pump["d"]["position"] == pytest.approx([0.0, 0.0, 1.2])
    # Tank is 2 x 2 x 2.2: the inlet on its head, the outlet low on -X.
    assert tank["n2"]["position"] == pytest.approx([0.0, 0.0, 2.2])
    assert tank["n1"]["position"][0] == pytest.approx(-1.0)
    # Sizes come off the nozzles' connection nodes.
    assert pump["s"]["nominal_diameter"] == pytest.approx(0.1)
    assert tank["n2"]["nominal_diameter"] == pytest.approx(0.08)
    assert all(p["source"] == DEXPI_SOURCE for p in [*pump.values(), *tank.values()])
    assert _row(b.doc, "Pump")["METADATA"][DEXPI_SOURCE]["dexpi_class"] == "CentrifugalPump"
    # The model itself is untouched: same place, same size, same type.
    for key in ("X", "Y", "Z", "LX", "LY", "LZ", "DESCRIPTION"):
        assert _row(b.doc, "Pump")[key] == _row(demo_doc(), "Pump")[key]
    assert "PORTS" not in _row(b.doc, "Switchboard")


def test_base_doc_is_not_modified(pid):
    base = demo_doc()
    before = copy.deepcopy(base)
    bind_dexpi(pid, base)
    assert base == before


def test_bytes_and_text_sources(pid):
    raw = pid.read_bytes()
    a = bind_dexpi(raw, demo_doc(), source_name="pid.xml")
    b = bind_dexpi(raw.decode("utf-8"), demo_doc(), source_name="pid.xml")
    assert a.doc == b.doc
    assert a.doc[DEXPI_SOURCE]["source"] == "pid.xml"


def test_unmatched_equipment_leaves_its_lines_unbound_with_a_reason(pid):
    b = bind_dexpi(pid, demo_doc(names={"Tank": "T-900"}))
    assert {eq.name: eq.bound_to for eq in b.equipment} == {"Pump": "Pump", "Tank": None}
    assert [line.status for line in b.lines] == ["unbound", "unbound"]
    assert "'Tank' is not bound to equipment in the model" in b.lines[0].reason
    assert b.doc["systems"] == []
    assert sorted(b.unmatched_model_equipment) == ["Switchboard", "T-900"]
    # The Pump is still bound: its nozzles are on it, ready for a mapping.
    assert {p["name"] for p in _row(b.doc, "Pump")["PORTS"]} == {"s", "d"}


def test_explicit_mapping_binds_what_the_tags_do_not(pid):
    b = bind_dexpi(pid, demo_doc(names={"Tank": "T-900"}), mapping={"Tank": "T-900"})
    tank = next(eq for eq in b.equipment if eq.name == "Tank")
    assert (tank.bound_to, tank.match) == ("T-900", "mapping")
    assert [line.status for line in b.lines] == ["wired", "wired"]
    assert b.doc["systems"][0]["CONNECTIONS"][0] == {"EQUIPMENT": "T-900", "PORT": "n1"}
    assert b.doc[DEXPI_SOURCE]["mapping"] == {"Tank": "T-900"}


def test_rebinding_replaces_the_last_import_and_keeps_hand_made_work(pid):
    base = demo_doc()
    sb = _row(base, "Switchboard")
    sb["PORTS"] = [{"name": "aux", "position": [0, 0, 2], "direction_vector": [0, 0, 1], "category": "electrical"}]
    base["systems"] = [
        {"NAME": "POWER_01", "TYPE": "electrical", "CONNECTIONS": [{"EQUIPMENT": "Switchboard", "PORT": "feeder"}]}
    ]

    first = bind_dexpi(pid, base).doc
    again = bind_dexpi(pid, first).doc
    assert again == first  # idempotent

    # Unbinding the Tank on a re-import removes its ports and the lines that needed it.
    third = bind_dexpi(pid, first, mapping={"Tank": None}).doc
    assert "PORTS" not in _row(third, "Tank")
    assert DEXPI_SOURCE not in (_row(third, "Tank").get("METADATA") or {})
    assert [s["NAME"] for s in third["systems"]] == ["POWER_01"]
    assert _row(third, "Switchboard")["PORTS"] == sb["PORTS"]


def test_binding_report_is_json(pid):
    b = bind_dexpi(pid, demo_doc())
    block = json.loads(json.dumps(b.doc[DEXPI_SOURCE]))
    assert block["mode"] == "bind"
    assert block["flavour"] == "proteus"
    assert [eq["bound_to"] for eq in block["binding"]["equipment"]] == ["Pump", "Tank"]
    assert block["binding"]["summary"] == b.summary()


# --- compile ----------------------------------------------------------------------------------


def _world_box(name: str) -> tuple[np.ndarray, np.ndarray]:
    _, space_name, at, size, _ = next(row for row in EQUIPMENT if row[0] == name)
    origin = np.array(dict(ROOMS)[space_name], dtype=float) + np.array(at, dtype=float)
    return origin, origin + np.array(size, dtype=float)


def _inside(p, lo, hi, pad=0.0) -> bool:
    return bool(np.all(p > lo - pad + 1e-6) and np.all(p < hi + pad - 1e-6))


def test_compile_routes_pipes_between_the_bound_nozzles(pid):
    doc = bind_dexpi(pid, demo_doc()).doc
    a = build_procedural_assembly(doc)

    systems = {s.name: s for s in a.systems}
    assert set(systems) == {"100/1", "101/1"}
    # Pipe sized from the line: DN 100 -> OD 114.3 mm, DN 80 -> OD 88.9 mm.
    assert systems["100/1"].pipe_radius == pytest.approx(0.1143 / 2)
    assert systems["101/1"].pipe_radius == pytest.approx(0.0889 / 2)

    pipes = {p.name: p for p in a.get_all_physical_objects(by_type=ada.Pipe)}
    assert set(pipes) == {"100/1_route", "101/1_route"}
    assert all(p.parent.name == "Systems" for p in pipes.values())

    lo_all = np.array([0.0, 0.0, 0.0])
    hi_all = np.array([12.0, 5.0, 7.0])
    for name, system in systems.items():
        path = [np.array([float(v) for v in p]) for p in system.routed_path]
        assert len(path) >= 2
        # Orthogonal: every leg runs along one axis.
        for a_, b_ in zip(path, path[1:]):
            assert int(np.count_nonzero(np.abs(b_ - a_) > 1e-6)) == 1
        # Inside the module, and never through the equipment it does not connect.
        own = {port.parent.name for port in system.ports}
        for a_, b_ in zip(path, path[1:]):
            for t in np.linspace(0, 1, 25):
                q = a_ + (b_ - a_) * t
                assert np.all(q >= lo_all - 1e-6) and np.all(q <= hi_all + 1e-6), (name, q)
                for other in ("Pump", "Tank", "Switchboard"):
                    if other in own:
                        continue
                    lo, hi = _world_box(other)
                    assert not _inside(q, lo, hi, pad=system.pipe_radius), (name, other, q)


def test_compile_without_a_binding_is_unchanged(pid):
    """The same model with no P&ID compiles exactly as before: no systems, no ports."""
    a = build_procedural_assembly(demo_doc())
    assert list(a.systems) == []
    assert list(a.get_all_physical_objects(by_type=ada.Pipe)) == []
