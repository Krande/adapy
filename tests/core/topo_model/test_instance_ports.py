"""An equipment row's own ports (``PORTS``), a run's line size (``NOMINAL_DIAMETER``) and the
model's routing clearance (``route_clearance``): the three document keys a P&ID binding writes,
compiled on the simplest model there is -- one room, two boxes."""

from __future__ import annotations

import json

import numpy as np
import pytest

import ada
from ada.api.systems.pipe_sizes import outside_diameter
from ada.topo_model import wasm_io
from ada.topo_model.compile import _route_clearance, build_procedural_assembly
from ada.topo_model.equipment import add_instance_ports, create_pump

SUCTION = {"name": "s", "position": [-0.5, 0, 0.5], "direction_vector": [-1, 0, 0], "direction": "IN"}
DISCHARGE = {"name": "d", "position": [0.5, 0, 0.5], "direction_vector": [1, 0, 0], "direction": "OUT"}


def _box(name: str, x: float, ports=None, description=None) -> dict:
    row = {
        "NAME": name,
        "SPACE_NAME": "Room",
        "SPACE_LOC": "FLOOR",
        "X": x,
        "Y": 2.0,
        "Z": 0.0,
        "LX": 1.0,
        "LY": 1.0,
        "LZ": 1.0,
        "COGx": 0.0,
        "COGy": 0.0,
        "COGz": 0.5,
        "massDry": 100.0,
        "massCont": 0.0,
        "INCLUDE": True,
    }
    if ports is not None:
        row["PORTS"] = ports
    if description:
        row["DESCRIPTION"] = description
    return row


def _doc(systems=None, **extra) -> dict:
    return {
        "spaces": [{"NAME": "Room", "X": 0, "Y": 0, "Z": 0, "DX": 10, "DY": 5, "DZ": 3, "INCLUDE": True}],
        # A third box between the two, so the run has to go round something.
        "equipments": [
            _box("A", 1.0, [DISCHARGE]),
            _box("B", 8.0, [SUCTION]),
            _box("Block", 4.5),
        ],
        "systems": (
            systems
            if systems is not None
            else [
                {
                    "NAME": "L1",
                    "TYPE": "piping",
                    "NOMINAL_DIAMETER": 0.1,
                    "CONNECTIONS": [{"EQUIPMENT": "A", "PORT": "d"}, {"EQUIPMENT": "B", "PORT": "s"}],
                }
            ]
        ),
        "blueprint_name": "none",
        **extra,
    }


def test_outside_diameter_table():
    assert outside_diameter(0.1) == pytest.approx(0.1143)
    assert outside_diameter(0.08) == pytest.approx(0.0889)
    assert outside_diameter(0.075) == pytest.approx(0.0889)  # between rows: the next one up
    assert outside_diameter(1.6) == pytest.approx(1.6 * 1219.0 / 1200.0)
    with pytest.raises(ValueError):
        outside_diameter(0)


def test_instance_port_adds_to_and_replaces_type_ports():
    pump = create_pump("P", (0, 0, 0), lx=2, ly=1, lz=1)
    add_instance_ports(
        pump,
        [
            {"name": "suction", "position": [-1, 0, 0.2], "direction_vector": [-1, 0, 0], "direction": "IN"},
            {"name": "drain", "position": [0, -0.5, 0.1], "direction_vector": [0, -1, 0], "nominal_diameter": 0.025},
            {"position": [0, 0, 0]},  # no name: skipped
        ],
    )
    ports = {p.name: p for p in pump.ports}
    assert list(ports) == ["discharge", "power", "signal", "suction", "drain"]
    assert [float(v) for v in ports["suction"].position] == [-1.0, 0.0, 0.2]
    assert ports["drain"].nominal_diameter == pytest.approx(0.025)
    assert all(p.parent is pump for p in pump.ports)


def test_untyped_box_with_ports_compiles_to_equipment_with_those_ports():
    a = build_procedural_assembly(_doc(systems=[]))
    eq = {e.name: e for e in a.get_all_parts_in_assembly() if isinstance(e, ada.Equipment)}
    assert {p.name for p in eq["A"].ports} == {"d"}
    assert {p.name for p in eq["B"].ports} == {"s"}
    # A box with no ports and no type stays a plain box, as before.
    assert "Block" not in eq
    assert "Block" in {o.name for o in a.get_all_physical_objects()}


def test_typed_equipment_keeps_its_type_ports_and_gains_the_rows():
    doc = _doc(systems=[])
    doc["equipments"][0] = _box("A", 1.0, [DISCHARGE], description="pump")
    a = build_procedural_assembly(doc)
    eq = next(e for e in a.get_all_parts_in_assembly() if isinstance(e, ada.Equipment) and e.name == "A")
    assert {p.name for p in eq.ports} == {"suction", "discharge", "power", "signal", "d"}


def test_run_between_instance_ports_is_sized_by_its_line_and_avoids_the_block():
    a = build_procedural_assembly(_doc())
    (system,) = a.systems
    assert system.pipe_radius == pytest.approx(0.1143 / 2)
    path = [np.array([float(v) for v in p]) for p in system.routed_path]
    assert path[0] == pytest.approx([2.0, 2.5, 0.5])  # A's discharge
    assert path[-1] == pytest.approx([8.0, 2.5, 0.5])  # B's suction
    lo, hi = np.array([4.5, 2.0, 0.0]), np.array([5.5, 3.0, 1.0])
    for a_, b_ in zip(path, path[1:]):
        for t in np.linspace(0, 1, 30):
            q = a_ + (b_ - a_) * t
            assert not (np.all(q > lo - system.pipe_radius) and np.all(q < hi + system.pipe_radius)), q
    assert len(list(a.get_all_physical_objects(by_type=ada.Pipe))) == 1


def test_route_clearance_keeps_a_wider_gap():
    def min_gap(doc):
        (system,) = build_procedural_assembly(doc).systems
        path = [np.array([float(v) for v in p]) for p in system.routed_path]
        lo, hi = np.array([4.5, 2.0, 0.0]), np.array([5.5, 3.0, 1.0])
        gaps = []
        for a_, b_ in zip(path, path[1:]):
            for t in np.linspace(0, 1, 40):
                q = a_ + (b_ - a_) * t
                gaps.append(float(np.linalg.norm(np.maximum(0, np.maximum(lo - q, q - hi)))))
        return min(gaps) - system.pipe_radius

    assert min_gap(_doc(route_clearance=0.6)) >= 0.6 - 1e-6
    assert min_gap(_doc(route_clearance=0.6)) > min_gap(_doc())


@pytest.mark.parametrize("value, expected", [(None, None), (0.3, 0.3), ("0.2", 0.2), (-1, None), ("x", None)])
def test_route_clearance_parsing(value, expected):
    assert _route_clearance({"route_clearance": value}) == expected


def test_wasm_io_bind_dexpi_round_trip(example_files):
    from tests.core.cadit.dexpi.test_bind import (  # noqa: PLC0415 - the shared demo model
        demo_doc,
    )

    data = (example_files / "dexpi_files" / "two_storey_module_proteus.xml").read_bytes()
    out = json.loads(wasm_io.run("bind_dexpi", json.dumps({"doc": demo_doc(), "source_name": "pid.xml"}), data))
    assert [s["NAME"] for s in out["doc"]["systems"]] == ["100/1", "101/1"]
    assert out["binding"]["source"] == "pid.xml"
    assert out["binding"]["binding"]["summary"] == "2 of 2 P&ID equipment bound, 2 of 2 line(s) wired"
    with pytest.raises(ValueError, match="needs the DEXPI file bytes"):
        wasm_io.run("bind_dexpi", "{}")
