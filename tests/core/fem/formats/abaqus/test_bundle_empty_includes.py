"""A bundled deck gets no line from an include file with nothing in it.

Abaqus reads an empty line after a data line as one more, empty, data line. A model without boundary
conditions has an empty ``bc_data.inp`` right after the materials, so ``*Expansion`` got a second row and
the solver stopped: "THE INDEPENDENT VARIABLES MUST BE ARRANGED IN ASCENDING ORDER".
"""

import ada
from ada.fem import Elem, FemSection, FemSet
from ada.fem.formats.abaqus.write.bundle import inline_includes
from ada.fem.shapes import ElemType
from ada.fem.shapes.definitions import SolidShapes


def test_empty_include_adds_no_line(tmp_path):
    (tmp_path / "empty.inp").write_text("")
    (tmp_path / "blank.inp").write_text("\n")
    (tmp_path / "no_newline.inp").write_text("*Density\n7850.")
    top = tmp_path / "top.inp"
    top.write_text("*INCLUDE,INPUT=no_newline.inp\n*INCLUDE,INPUT=empty.inp\n*INCLUDE,INPUT=blank.inp\n** end\n")

    assert inline_includes(top).splitlines() == [
        "** --- inlined: no_newline.inp ---",
        "*Density",
        "7850.",
        "** --- inlined: empty.inp ---",
        "** --- inlined: blank.inp ---",
        "** end",
    ]


def test_an_empty_data_line_inside_an_include_is_kept(tmp_path):
    (tmp_path / "part.inp").write_text("*Connector Constitutive Reference\n\n*Connector Damping\n1.0\n")
    top = tmp_path / "top.inp"
    top.write_text("*INCLUDE,INPUT=part.inp\n")

    assert "Reference\n\n*Connector Damping" in inline_includes(top)


def test_deck_without_boundary_conditions_has_no_empty_line(tmp_path):
    corners = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]
    part = ada.Part("block")
    nodes = [part.fem.nodes.add(ada.Node(p, i)) for i, p in enumerate(corners, start=1)]
    elem = part.fem.add_elem(Elem(1, nodes, SolidShapes.HEX8))
    elset = part.fem.add_set(FemSet("solid", [elem], "elset"))
    material = part.add_material(ada.Material("S355"))
    part.fem.add_section(FemSection("sec", ElemType.SOLID, elset, material))

    (ada.Assembly("model") / part).to_fem("deck", "abaqus", scratch_dir=tmp_path, overwrite=True)

    lines = next(tmp_path.rglob("deck.inp")).read_text().splitlines()
    assert any(line.lower().startswith("*expansion") for line in lines)
    assert [i for i, line in enumerate(lines, start=1) if not line.strip()] == []
