"""Whether any two of many boxes share more than a side"""

import numpy as np
import pytest

from ada.cadit.ngeom import serialize_geometries
from ada.cadit.ngeom.faceted import boxes_overlap, drawn_buffer
from ada.geom import surfaces as su
from ada.geom.curves import PolyLoop
from ada.geom.points import Point


@pytest.mark.parametrize("n", [1, 2, 64, 65, 200])
def test_boxes_side_by_side_do_not_overlap_until_one_is_moved(n):
    low = np.array([(i, 0.0, 0.0) for i in range(n)])
    assert not boxes_overlap(low, low + 1)
    for i in {0, n // 2, n - 1} if n > 1 else ():
        moved = low.copy()
        moved[i, 0] += 0.1 if i < n - 1 else -0.1
        assert boxes_overlap(moved, moved + 1)


def test_one_box_inside_another_overlaps():
    assert boxes_overlap(np.array([(0.0, 0, 0), (1, 1, 1)]), np.array([(3.0, 3, 3), (2, 2, 2)]))


def test_a_scaled_buffer_is_that_of_the_scaled_faces():
    """Its planes too: each face has one, whose place is a length and whose axes are none"""

    def box(x, k):
        corners = [Point(k * (x + i), k * j, k * h) for h in (0, 1) for j in (0, 1) for i in (0, 1)]
        loops = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
        return [su.Face([su.FaceBound(PolyLoop([corners[i] for i in loop]), True)]) for loop in loops]

    def buffer(k):
        return serialize_geometries([("boxes", su.ClosedShell(box(0, k) + box(1, k)))])

    assert drawn_buffer(buffer(1), (6, 6)) == buffer(1)
    assert drawn_buffer(buffer(1), (6, 6), 4.0) == buffer(4)
    assert drawn_buffer(buffer(1), (6, 5)) is None
