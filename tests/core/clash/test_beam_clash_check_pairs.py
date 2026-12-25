"""``Part.beam_clash_check`` against the test of every beam with every beam."""

import random

import numpy as np
import pytest

import ada
from ada.core.clash_check import basic_intersect
from ada.core.vector_transforms import rotation_matrix_csys_rotate


@pytest.mark.parametrize("margins", [0, 0.05, -0.02])
def test_the_same_pairs_in_the_same_order(margins):
    rnd = random.Random(3)
    part, sub = ada.Part("P"), ada.Part("Sub")
    for i in range(60):
        a = [rnd.uniform(0, 8) for _ in range(3)]
        b = [x + rnd.uniform(-3, 3) for x in a]
        (part if i % 3 else sub).add_beam(ada.Beam(f"b{i}", a, b, rnd.choice(["IPE300", "HP180x8", "TUB200x10"])))
    part.add_part(sub)

    beams = [bm for p in part.get_all_subparts() + [part] for bm in p.beams]
    containers = [p.beams for p in part.get_all_subparts() + [part]]
    expected = [r for r in (basic_intersect(bm, margins, containers) for bm in beams) if r]

    def names(pairs):
        return [(bm.name, [o.name for o in others]) for bm, others in pairs]

    got = names(part.beam_clash_check(margins))
    assert got == names(expected)
    assert sum(len(o) for _, o in got) > 20


def test_a_kept_rotation_can_be_changed_by_its_caller():
    csys = ([1, 0, 0], [0, 1, 0]), ([0, 1, 0], [-1, 0, 0])
    first = rotation_matrix_csys_rotate(*csys)
    kept = first.copy()
    first[:] = 0
    assert (rotation_matrix_csys_rotate(*csys) == kept).all()
    assert np.allclose(rotation_matrix_csys_rotate(*csys, inverse=True), kept.T)
