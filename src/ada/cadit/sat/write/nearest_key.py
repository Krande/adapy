"""Nearest vertex-key lookup within a tolerance, through a uniform grid.

The beam-edge naming walks look a beam endpoint up in a vertex-key adjacency
(``dict[tuple, ...]``). The exact rounded key usually hits; when it misses, the
answer is defined by a linear scan over every key in the dict's iteration
order::

    best, best_d = None, tol
    for key in keys:
        d = float(np.linalg.norm(np.asarray(key, dtype=float) - a))
        if d <= best_d:
            best, best_d = key, d

i.e. the closest key within ``tol`` (inclusive), and among keys at the same
minimal distance the one last in iteration order. That scan is O(keys) per
miss, which dominates the writer when many beam ends are not weld vertices.

:class:`NearestKeyIndex` returns exactly what that scan returns. It buckets the
keys into cubic cells of edge ``2 * tol`` and evaluates only the keys in the 27
cells around the query, in their original order, with the same distance
expression and the same ``<=`` update. Skipping a key changes the scan's result
only if that key would have been accepted, i.e. its computed distance is
``<= tol``; such a key always lies in a neighbouring cell:

* every coordinate difference of a key at computed distance ``<= tol`` is at
  most ``tol * (1 + ~5 eps)`` in exact arithmetic (subtraction and ``norm`` each
  carry a relative error of a few ulps), so its exact cell-coordinate
  difference is at most ``~0.5``;
* the computed quotients ``x / cell`` carry an absolute error of at most
  ``2**-53 * |x| / cell`` each, so as long as ``|x| / cell <= 2**50`` the
  computed difference stays below ``0.51`` and the floors differ by at most 1.

Coordinates beyond that bound, or not finite, are not bucketed: such keys are
evaluated for every query, and such a query falls back to the full scan. A
tolerance that is not a positive finite number also falls back to the full
scan, as do keys of mixed or mismatched dimension.
"""

from __future__ import annotations

import itertools

import numpy as np

# |coordinate / cell| at or below this is bucketed (see the module docstring).
_MAX_CELL_COORD = float(2**50)


def linear_nearest_key(keys, a: np.ndarray, tol: float):
    """The reference scan: the key within ``tol`` of ``a``, last wins a tie."""
    best, best_d = None, tol
    for key in keys:
        dist = float(np.linalg.norm(np.asarray(key, dtype=float) - a))
        if dist <= best_d:
            best, best_d = key, dist
    return best


class _Grid:
    __slots__ = ("cell", "cells", "always", "dim")

    def __init__(self, keys: list, cell: float):
        self.cell = cell
        self.cells: dict[tuple, list[int]] | None = {}
        self.always: list[int] = []
        self.dim: int | None = None
        if not keys:
            return
        try:
            arr = np.asarray(keys, dtype=float)
        except (TypeError, ValueError):
            self.cells = None  # ragged or non-numeric keys: scan everything
            return
        if arr.ndim != 2:
            self.cells = None
            return
        self.dim = arr.shape[1]
        with np.errstate(all="ignore"):
            q = arr / cell
            ok = np.all(np.isfinite(q) & (np.abs(q) <= _MAX_CELL_COORD), axis=1)
            idx = np.floor(np.where(ok[:, None], q, 0.0)).astype(np.int64)
        cells = self.cells
        for i, (good, row) in enumerate(zip(ok.tolist(), idx.tolist())):
            if good:
                cells.setdefault(tuple(row), []).append(i)
            else:
                self.always.append(i)


class NearestKeyIndex:
    """A grid over the keys of one dict, valid while that dict is unchanged.

    The dict is held by reference and its size recorded; :meth:`indexes` tells
    whether the index still describes it. The vertex-key adjacencies this is
    used for only ever grow while they are built and are read-only afterwards,
    so identity plus size is a sufficient staleness check for them.
    """

    def __init__(self, adj: dict):
        self._adj = adj
        self._n = len(adj)
        self._keys = list(adj)
        self._grids: dict[float, _Grid] = {}
        self._offsets: dict[int, list[tuple]] = {}

    def indexes(self, adj: dict) -> bool:
        return adj is self._adj and len(adj) == self._n

    def nearest(self, p, tol: float):
        """Exactly :func:`linear_nearest_key` over the dict's keys."""
        a = np.asarray(p, dtype=float)
        keys = self._keys
        if not (tol > 0.0 and np.isfinite(tol)) or a.ndim != 1:
            return linear_nearest_key(keys, a, tol)
        cell = 2.0 * float(tol)
        grid = self._grids.get(cell)
        if grid is None:
            grid = self._grids[cell] = _Grid(keys, cell)
        if grid.cells is None or (keys and grid.dim != a.shape[0]):
            return linear_nearest_key(keys, a, tol)
        with np.errstate(all="ignore"):
            q = a / cell
        if not (np.all(np.isfinite(q)) and np.all(np.abs(q) <= _MAX_CELL_COORD)):
            return linear_nearest_key(keys, a, tol)
        base = np.floor(q).astype(np.int64).tolist()
        offsets = self._offsets.get(len(base))
        if offsets is None:
            offsets = self._offsets[len(base)] = list(itertools.product((-1, 0, 1), repeat=len(base)))
        cand: list[int] = list(grid.always)
        cells = grid.cells
        for off in offsets:
            hit = cells.get(tuple(b + o for b, o in zip(base, off)))
            if hit:
                cand.extend(hit)
        if not cand:
            return None
        cand.sort()  # the dict's iteration order decides ties
        return linear_nearest_key((keys[i] for i in cand), a, tol)


def nearest_key_in(adj: dict, p, tol: float, cache: dict[int, NearestKeyIndex]):
    """:meth:`NearestKeyIndex.nearest` over ``adj``, with the index kept in ``cache``.

    ``cache`` maps ``id(adj)`` to its index; the index holds ``adj`` itself, so
    the id cannot be reused while the entry lives, and a grown dict is
    re-indexed rather than answered from a stale grid.
    """
    index = cache.get(id(adj))
    if index is None or not index.indexes(adj):
        index = cache[id(adj)] = NearestKeyIndex(adj)
    return index.nearest(p, tol)
