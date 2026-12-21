"""The grid nearest-key lookup returns exactly what a linear scan returns.

The reference below is the scan the beam-edge naming used before the grid: the
closest key within ``tol`` (inclusive), and among keys at the same distance the
one last in the dict's order.
"""

import numpy as np
import pytest

from ada.cadit.sat.write.nearest_key import NearestKeyIndex, nearest_key_in


def _reference(adj, p, tol):
    a = np.asarray(p, dtype=float)
    best, best_d = None, tol
    for key in adj:
        dist = float(np.linalg.norm(np.asarray(key, dtype=float) - a))
        if dist <= best_d:
            best, best_d = key, dist
    return best


def _keys(points, nd=5):
    return {tuple(round(float(c), nd) for c in p): [] for p in points}


def _assert_same(adj, queries, tol):
    index = NearestKeyIndex(adj)
    for q in queries:
        assert index.nearest(q, tol) == _reference(adj, q, tol), q


@pytest.mark.parametrize("origin", [0.0, -37.0, 1e3, -1e3, 1e5, -1e5])
@pytest.mark.parametrize("tol", [1e-3, 1e-4])
def test_random_cloud_matches_linear_scan(origin, tol):
    rng = np.random.default_rng(7)
    # keys clustered at a spacing comparable to tol, so most queries have
    # several candidates and many have none
    base = origin + rng.uniform(-0.02, 0.02, size=(300, 3))
    adj = _keys(base)
    near = base[rng.integers(0, len(base), 400)] + rng.normal(scale=tol, size=(400, 3))
    far = origin + rng.uniform(-0.03, 0.03, size=(100, 3))
    queries = np.vstack([near, far])
    _assert_same(adj, queries, tol)
    # the cloud is dense enough to exercise both outcomes
    hits = sum(_reference(adj, q, tol) is not None for q in near)
    assert 0 < hits < len(near)


def test_key_exactly_at_tol_is_found_and_a_hair_beyond_is_not():
    tol = 2.0**-10  # dyadic, so the distances below are exact
    key = (4.0, -8.0, 1.0)
    adj = {key: []}
    index = NearestKeyIndex(adj)
    at = (4.0 + tol, -8.0, 1.0)
    beyond = (np.nextafter(4.0 + tol, np.inf), -8.0, 1.0)
    assert float(np.linalg.norm(np.asarray(key) - np.asarray(at))) == tol
    assert index.nearest(at, tol) == key == _reference(adj, at, tol)
    assert index.nearest(beyond, tol) is None
    assert _reference(adj, beyond, tol) is None


def test_equal_distance_last_inserted_wins():
    tol = 2.0**-9
    h = 2.0**-11
    q = (10.0, 20.0, 30.0)
    # six keys at exactly distance h along the axes, inserted in this order
    ring = [(10.0 + s * h, 20.0, 30.0) for s in (1, -1)]
    ring += [(10.0, 20.0 + s * h, 30.0) for s in (1, -1)]
    ring += [(10.0, 20.0, 30.0 + s * h) for s in (1, -1)]
    for order in (ring, ring[::-1], ring[2:] + ring[:2]):
        adj = {k: [] for k in order}
        assert NearestKeyIndex(adj).nearest(q, tol) == order[-1] == _reference(adj, q, tol)


def test_closer_key_wins_over_later_tie_candidates():
    tol = 1e-3
    adj = {(1.0, 0.0, 0.0): [], (1.0004, 0.0, 0.0): [], (0.9996, 0.0, 0.0): []}
    q = (1.0001, 0.0, 0.0)
    assert NearestKeyIndex(adj).nearest(q, tol) == (1.0, 0.0, 0.0) == _reference(adj, q, tol)


@pytest.mark.parametrize("tol", [1e-3, 2.0**-10])
def test_keys_and_queries_on_cell_boundaries(tol):
    cell = 2.0 * tol
    # keys exactly on multiples of the cell size, and queries a tol either side
    # of them and on the boundaries themselves, near and far from the origin
    rows = []
    for base in (0.0, 3.0, -3.0, 1e3, 1e5, -1e5):
        b = np.floor(base / cell) * cell
        rows += [(b + i * cell, b + j * cell, -b) for i in range(-2, 3) for j in range(-2, 3)]
    adj = {tuple(map(float, r)): [] for r in rows}
    queries = []
    for k in adj:
        for dx in (-tol, -tol / 2, 0.0, tol / 2, tol, cell):
            queries.append((k[0] + dx, k[1], k[2]))
            queries.append((k[0], k[1] - dx, k[2] + dx))
    _assert_same(adj, queries, tol)


def test_negative_coordinates_match():
    rng = np.random.default_rng(3)
    pts = -rng.uniform(0.0, 0.01, size=(300, 3))
    adj = _keys(pts)
    q = pts + rng.normal(scale=5e-4, size=pts.shape)
    _assert_same(adj, q, 1e-3)


def test_unusual_inputs_fall_back_to_the_scan():
    adj = {(0.0, 0.0, 0.0): [], (float("inf"), 0.0, 0.0): [], (1e300, 0.0, 0.0): [], (float("nan"), 0, 0): []}
    index = NearestKeyIndex(adj)
    for q, tol in [
        ((0.0, 0.0, 5e-4), 1e-3),
        ((float("nan"), 0.0, 0.0), 1e-3),
        ((1e300, 0.0, 0.0), 1e-3),
        ((0.0, 0.0, 0.0), 0.0),
        ((0.0, 0.0, 1e-4), -1.0),
    ]:
        with np.errstate(all="ignore"):  # inf/1e300 overflow in the norm, as in the scan
            assert index.nearest(q, tol) == _reference(adj, q, tol)
    assert NearestKeyIndex({}).nearest((0.0, 0.0, 0.0), 1e-3) is None


def test_index_follows_its_dict():
    cache = {}
    adj = {(0.0, 0.0, 0.0): []}
    assert nearest_key_in(adj, (5e-4, 0.0, 0.0), 1e-3, cache) == (0.0, 0.0, 0.0)
    # a grown dict is re-indexed, never answered from the stale grid
    adj[(6e-4, 0.0, 0.0)] = []
    assert nearest_key_in(adj, (5e-4, 0.0, 0.0), 1e-3, cache) == (6e-4, 0.0, 0.0)
    # a different dict gets its own index
    other = {(1.0, 0.0, 0.0): []}
    assert nearest_key_in(other, (1.0005, 0.0, 0.0), 1e-3, cache) == (1.0, 0.0, 0.0)
    assert nearest_key_in(adj, (1.0005, 0.0, 0.0), 1e-3, cache) is None
