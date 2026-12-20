"""``add_boolean`` takes a primitive (wrapped in a ``Boolean``) or a ``Boolean``; anything else is a ``ValueError``."""

import pytest

import ada
from ada.geom.booleans import BoolOpEnum


def _beam() -> ada.Beam:
    return ada.Beam("bm", (0, 0, 0), (2, 0, 0), "IPE300")


def test_half_space_is_added_as_a_boolean():
    bm = _beam()
    hs = ada.BoolHalfSpace(origin=(1.5, 0, 0), normal=(1, 0, 0), name="cut")

    bm.add_boolean(hs)

    assert len(bm.booleans) == 1
    boolean = bm.booleans[0]
    assert isinstance(boolean, ada.Boolean)
    assert boolean.primitive is hs
    assert boolean.bool_op == BoolOpEnum.DIFFERENCE
    assert boolean.parent is bm


def test_a_boolean_is_added_as_it_is():
    bm = _beam()
    boolean = ada.Boolean(ada.PrimBox("box", (0.5, -1, -1), (1, 1, 1)), BoolOpEnum.DIFFERENCE)

    bm.add_boolean(boolean)

    assert bm.booleans == [boolean]
    assert boolean.parent is bm


@pytest.mark.parametrize("unsupported", [_beam(), "a string", 3, None], ids=["beam", "str", "int", "none"])
def test_unsupported_type_raises_value_error(unsupported):
    bm = _beam()
    parent_before = getattr(unsupported, "parent", None)

    with pytest.raises(ValueError, match="Cannot add"):
        bm.add_boolean(unsupported)

    assert bm.booleans == []
    # refused before anything was touched
    assert getattr(unsupported, "parent", None) is parent_before
