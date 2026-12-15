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
