"""The model's contact interactions in a deck whose first step is explicit: all of them, in that step, each once."""

import pytest

import ada
from ada.fem import (
    Interaction,
    InteractionProperty,
    StepExplicit,
    StepImplicitStatic,
    Surface,
)
from ada.fem.formats.abaqus.read.lexer import iter_keywords
from ada.fem.formats.abaqus.write.writer import to_fem as write_abaqus
from ada.fem.interactions import ContactTypes

from .zoo import _model, _unit_hex


def _blocks(n: int, *steps) -> ada.Assembly:
    """``n`` contact pairs c1, c2, ... over one unit block beside another, and the steps."""
    a, p, mat = _model()
    for k in (0, 1):
        _, els = _unit_hex(p.fem, mat, node_start=1 + 10 * k, el_start=1 + k, x0=1.1 * k, name=f"block{k}")
        for face in range(3):
            p.fem.add_surface(Surface(f"s{k}_{face}", Surface.TYPES.ELEMENT, els, el_face_index=face, parent=p.fem))
    prop = a.fem.add_interaction_property(InteractionProperty("ip", friction=0.2))
    for i in range(n):
        s1, s2 = (p.fem.surfaces[f"s{k}_{i}"] for k in (0, 1))
        a.fem.add_interaction(Interaction(f"c{i + 1}", ContactTypes.SURFACE, s1, s2, prop))
    for step in steps:
        a.fem.add_step(step)
    return a


def _deck(a, path) -> str:
    path.mkdir()
    write_abaqus(a, "m", path)
    return (path / "m.inp").read_text()


def _pairs(text: str) -> list[tuple[str, bool]]:
    """Each *Contact Pair's first surface, and whether it names a TYPE."""
    return [(b.data_lines[0].split(",")[0].strip(), "TYPE" in b.params) for b in iter_keywords(text, "CONTACT PAIR")]


@pytest.mark.parametrize("n", [1, 2, 3])
def test_every_interaction_is_in_the_explicit_step_once(tmp_path, n):
    text = _deck(_blocks(n, StepExplicit("ex"), StepExplicit("ex2")), tmp_path / "1")
    model, step = text.split("*Step", 1)
    first, second = step.split("*Step", 1)
    assert _pairs(model) == _pairs(second) == []
    assert _pairs(first) == [(f"P1-1.s0_{i}", False) for i in range(n)]

    back = ada.from_fem(tmp_path / "1" / "m.inp", "abaqus")
    assert {k: (c.surf1.name, c.surf2.name) for k, c in back.fem.interactions.items()} == {
        f"c{i + 1}": (f"s0_{i}", f"s1_{i}") for i in range(n)
    }


@pytest.mark.parametrize("step", [StepExplicit, StepImplicitStatic])
def test_writing_leaves_the_model_as_it_is_and_gives_the_same_deck_again(tmp_path, step):
    a = _blocks(3, step("s"))
    first = _deck(a, tmp_path / "1")
    assert list(a.fem.interactions) == ["c1", "c2", "c3"]
    assert all(c.parent is a.fem for c in a.fem.interactions.values())
    assert not a.fem.steps[0].interactions
    assert _deck(a, tmp_path / "2") == first


def test_a_step_that_is_not_explicit_has_them_as_model_data(tmp_path):
    model, step = _deck(_blocks(2, StepImplicitStatic("s"), StepExplicit("ex")), tmp_path / "1").split("*Step", 1)
    assert _pairs(model) == [("P1-1.s0_0", True), ("P1-1.s0_1", True)]
    assert _pairs(step) == []


def test_an_interaction_the_step_holds_too_is_written_once(tmp_path):
    step = StepExplicit("ex")
    a = _blocks(2, step)
    step._interactions["c2"] = a.fem.interactions["c2"]
    assert sorted(_pairs(_deck(a, tmp_path / "1"))) == [("P1-1.s0_0", False), ("P1-1.s0_1", False)]


def test_general_contact_and_a_pair_are_both_in_the_step(tmp_path):
    a = _blocks(1, StepExplicit("ex"))
    a.fem.add_interaction(Interaction("all", ContactTypes.GENERAL, None, None, a.fem.intprops["ip"]))
    step = _deck(a, tmp_path / "1").split("*Step", 1)[1]
    assert len(list(iter_keywords(step, "CONTACT"))) == len(list(iter_keywords(step, "CONTACT PAIR"))) == 1


def test_a_step_of_verbatim_text_leaves_them_in_the_model_data(tmp_path):
    raw = "*Step, name=raw\n*Dynamic, Explicit\n, 1.0\n*End Step\n"
    model = _deck(_blocks(2, StepExplicit("raw", metadata=dict(aba_inp=raw))), tmp_path / "1").split("*Step", 1)[0]
    assert len(_pairs(model)) == 2


def test_an_explicit_step_of_a_part_is_the_decks_first_step(tmp_path):
    a = _blocks(2)
    a.get_part("P1").fem.add_step(StepExplicit("ex"))
    model, step = _deck(a, tmp_path / "1").split("*Step", 1)
    assert _pairs(model) == [] and len(_pairs(step)) == 2
