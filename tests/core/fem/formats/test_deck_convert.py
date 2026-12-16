"""A deck conversion returns the model in another format. To MED that is the mesh and its groups, so what the deck says of the
analysis must not stop it."""

import h5py
import pytest

import ada
from ada.fem.exceptions.model_definition import NoLoadsApplied
from ada.fem.formats.deck_convert import fem_deck_to_bytes

DECK = """*HEADING
 one shell element
*NODE, NSET=ALLN
 1, 0., 0., 0.
 2, 1., 0., 0.
 3, 1., 1., 0.
 4, 0., 1., 0.
*ELEMENT, TYPE=S4, ELSET=PLATE
 1, 1, 2, 3, 4
*MATERIAL, NAME=STEEL
*ELASTIC
 2.1E11, 0.3
*DENSITY
 7850.,
*SHELL SECTION, ELSET=PLATE, MATERIAL=STEEL
 0.01
*BOUNDARY
 1, 1, 6
*STEP
{step}
*END STEP
"""
STEPS = {
    # a load that the Abaqus reader leaves out, so that the step has none
    "static": ("*STATIC\n 1., 1.\n*DLOAD\n PLATE, P1, -10.", NoLoadsApplied),
    "explicit": ("*DYNAMIC, EXPLICIT\n , 1.", NotImplementedError),
}


@pytest.mark.parametrize("step", STEPS)
def test_a_step_code_aster_cannot_run_does_not_stop_the_mesh(tmp_path, step):
    text, refused = STEPS[step]
    deck = tmp_path / "deck.inp"
    deck.write_text(DECK.format(step=text))

    # the analysis itself is still refused
    with pytest.raises(refused):
        ada.from_fem(deck).to_fem(
            "analysis", "code_aster", scratch_dir=tmp_path, overwrite=True, write_input_files_only=True
        )

    med = tmp_path / "out.med"
    med.write_bytes(fem_deck_to_bytes(deck, ".med"))
    with h5py.File(med) as f:
        names = []
        f.visit(names.append)
    assert any(n.endswith("QU4/NOD") for n in names), names
    back = ada.from_fem(med)
    (part,) = [p for p in back.get_all_parts_in_assembly() if len(p.fem.nodes)]
    assert len(part.fem.nodes) == 4
    assert len(part.fem.elements) == 1
    assert "PLATE" in part.fem.elsets


def _two_part_deck_with_a_field_and_a_contact(tmp_path):
    """Two plate parts in one Abaqus deck, an initial velocity on one part's tip and a contact between their
    surfaces: what merging into the one part MED and Sesam hold does not carry."""
    from ada.fem import (
        FemSet,
        Interaction,
        InteractionProperty,
        PredefinedField,
        Surface,
    )
    from ada.fem.interactions import ContactTypes

    a = ada.Assembly("A")
    for name, x0 in (("PartA", 0.0), ("PartB", 10.0)):
        pl = ada.Plate("pl", [(x0, 0), (x0 + 1, 0), (x0 + 1, 1), (x0, 1)], 0.01)
        p = a.add_part(ada.Part(name) / pl)
        p.fem = pl.to_fem_obj(0.5, "shell")
        tip = [n for n in p.fem.nodes if abs(n.x - (x0 + 1)) < 1e-9]
        p.fem.sets.add(FemSet("tip", tip, FemSet.TYPES.NSET, parent=p.fem))
        plate = p.fem.sets.add(FemSet("plate", list(p.fem.elements), FemSet.TYPES.ELSET, parent=p.fem))
        p.fem.add_surface(Surface("top", Surface.TYPES.ELEMENT, plate, parent=p.fem))
    pa, pb = a.get_part("PartA"), a.get_part("PartB")
    a.fem.add_predefined_field(
        PredefinedField("vel", PredefinedField.TYPES.VELOCITY, pb.fem.nsets["tip"], dofs=[3], magnitude=[1.0])
    )
    a.fem.add_interaction(
        Interaction(
            "contact", ContactTypes.SURFACE, pa.fem.surfaces["top"], pb.fem.surfaces["top"], InteractionProperty("ip")
        )
    )
    a.to_fem("two", "abaqus", scratch_dir=tmp_path, overwrite=True, write_input_files_only=True)
    return tmp_path / "two" / "two.inp"


@pytest.mark.parametrize("target", [".med", ".fem"])
def test_a_two_part_deck_with_a_field_and_a_contact_converts_and_reports_them(tmp_path, target):
    from ada.fem.formats import conversion_report

    deck = _two_part_deck_with_a_field_and_a_contact(tmp_path)
    with conversion_report.collect() as report:
        out = fem_deck_to_bytes(deck, target)
    assert len(out) > 0

    out_path = tmp_path / f"out{target}"
    out_path.write_bytes(out)
    back = ada.from_fem(out_path)
    assert sum(len(p.fem.nodes) for p in back.get_all_parts_in_assembly(include_self=True)) == 18

    left_out = {(f.keyword, f.subject) for f in report.of_kind(conversion_report.OMITTED) if f.stage == "fem merge"}
    assert ("predefined field", "Ada/vel") in left_out, report.summary()
    assert ("interaction", "Ada/contact") in left_out, report.summary()


@pytest.mark.parametrize("fem_format", ["code_aster", "sesam"])
def test_writing_the_two_part_deck_as_an_analysis_still_refuses_the_field_and_contact(tmp_path, fem_format):
    from ada.fem.exceptions.model_definition import DoesNotSupportMultiPart

    deck = _two_part_deck_with_a_field_and_a_contact(tmp_path)
    with pytest.raises(DoesNotSupportMultiPart, match=r"predefined field 'vel'.*interaction 'contact'"):
        ada.from_fem(deck).to_fem("analysis", fem_format, scratch_dir=tmp_path / "out", write_input_files_only=True)
