"""What acts on a stiffened plate, added up from a Code_Aster run: masses and loads as adapy wrote them, reactions as
the solver found them. The two come from different sides, so their balance shows a wrong sign, mass or lever arm.

A 2 x 2 m, 10 mm plate held along one edge, a HP200x10 stiffener under it (its axis 0.1 m below, on rigid links) and
10 kg on a corner. Measured, Code_Aster 18.1.7: at most 4e-4 N m of 100 N m left over in any case.
"""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.fem import Bc, FemSet, Mass
from ada.fem.concept.loads import (
    LoadConceptAccelerationField,
    LoadConceptCase,
    LoadConceptLine,
    LoadConceptPoint,
    LoadConceptSurface,
)
from ada.fem.elements import Eccentricity, EccPoint
from ada.fem.results.artefacts import bake_fea_artefacts_from_source
from ada.fem.results.artefacts.statics import read_statics
from ada.materials.metals import CarbonSteel


def test_every_case_of_a_stiffened_plate_balances(tmp_path, require_solver):
    require_solver("code_aster")
    mat = ada.Material("S355", CarbonSteel("S355"))
    plate = ada.Plate.from_3d_points("pl", [(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0)], 0.01, mat=mat)
    beam = ada.Beam("bm", (0, 1, 0), (2, 1, 0), "HP200x10", mat, up=(0, 0, 1))
    p = ada.Part("P") / [plate, beam]
    a = ada.Assembly("A") / p
    for name, load in (
        ("pressure", LoadConceptSurface("s", plate, pressure=50e3)),
        ("point", LoadConceptPoint("p", (1, 1, 0), (100.0, 0, -1000.0), (0, 0, 0))),
        ("held", LoadConceptPoint("h", (0, 0, 0), (0, 0, -700.0), (0, 0, 0))),
        ("weight", LoadConceptAccelerationField("g", (0, 0.5, -9.81))),
        ("line", LoadConceptLine("l", (0, 1, 0), (2, 1, 0), (0, 0, -100.0), (0, 0, -300.0))),
    ):
        p.concept_fem.loads.add_load_case(LoadConceptCase(name, [load]))
    p.fem = p.to_fem_obj(0.5, use_quads=True)
    offset = np.array([0, 0, -0.1])
    for el in p.fem.elements.lines:
        el.eccentricity = Eccentricity(EccPoint(el.nodes[0], offset), EccPoint(el.nodes[-1], offset))
    held = [n for n in p.fem.nodes if abs(n.x) < 1e-6]
    p.fem.add_bc(Bc("fix", p.fem.add_set(FemSet("held", held, FemSet.TYPES.NSET)), [1, 2, 3, 4, 5, 6]))
    corner = max(p.fem.nodes, key=lambda n: n.x + n.y)
    p.fem.add_mass(Mass("m", FemSet("corner", [corner], "nset", parent=p.fem), 10.0))
    a.to_fem("bal", "code_aster", scratch_dir=tmp_path, overwrite=True, execute=True)

    bake_fea_artefacts_from_source(tmp_path / "bal" / "bal.rmed", tmp_path / "bake")
    statics = read_statics(tmp_path / "bake" / "fea.statics.bin")
    assert float(np.sum(statics.element_mass)) == pytest.approx(7850 * (4 * 0.01 + 2 * beam.section.properties.Ax))
    cases = {c.name: c.check for c in statics.cases}
    assert list(cases) == ["pressure", "point", "held", "weight", "line"]
    assert all(c["complete"] for c in cases.values()), {n: c["reasons"] for n, c in cases.items()}
    assert abs(cases["pressure"]["loads"][2]) == pytest.approx(200e3)
    assert cases["point"]["loads"][:3] == pytest.approx([100, 0, -1000])
    # a load on a supported node: the support takes all of it, and it is in both sums once
    assert cases["held"]["loads"][2] == pytest.approx(-700) and cases["held"]["reactions"][2] == pytest.approx(700)
    assert cases["line"]["reactions"][2] == pytest.approx(400)
