"""``Justification.CUSTOM`` says that ``e1`` / ``e2`` place the beam, so it needs one of them."""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.api.beams.justification import Justification


def _beam(**kwargs) -> ada.Beam:
    return ada.Beam("bm1", (0, 0, 0), (4, 0, 0), "IPE300", up=(0, 0, 1), justification=Justification.CUSTOM, **kwargs)


@pytest.mark.parametrize(
    "ask",
    [
        lambda bm: bm.offset_helper.curve_offset_local(),
        lambda bm: bm.get_cog(),
        lambda bm: bm.get_volume(),
        lambda bm: bm.solid_geom(),
    ],
    ids=["offset", "cog", "volume", "solid"],
)
def test_custom_without_e1_and_e2_says_which_beam_and_what_it_needs(ask):
    with pytest.raises(ValueError, match="'bm1': custom justification needs e1 or e2"):
        ask(_beam())


@pytest.mark.parametrize(
    "ends, want1, want2",
    [
        (dict(e1=(0, 0, 0.2)), (0, 0, -0.2), (0, 0, 0)),
        (dict(e2=(0, 0.1, 0)), (0, 0, 0), (0, -0.1, 0)),
        (dict(e1=(0, 0, 0.2), e2=(0, 0.1, 0.3)), (0, 0, -0.2), (0, -0.1, -0.3)),
    ],
    ids=["e1", "e2", "both"],
)
def test_custom_with_one_or_both_places_the_ends(ends, want1, want2):
    """An end that is not given has no offset."""
    data = _beam(**ends).offset_helper.curve_offset_local()
    np.testing.assert_allclose(data.end1, want1, atol=1e-12)
    np.testing.assert_allclose(data.end2, want2, atol=1e-12)
