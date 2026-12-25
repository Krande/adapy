"""``find_hanging_nodes`` against the plain definition: every node against every edge."""

import random

import numpy as np
import pytest

import ada
from ada import Node
from ada.api.containers import Nodes
from ada.fem import Elem
from ada.fem.conformality import find_hanging_nodes
from ada.fem.containers import FemElements

TOL = 1e-4


def _panels(k: int, seed: int, skew: float, offset: float):
    """``k x k`` unit panels in two planes, each divided at random, so that nodes hang on the edges of the next."""
    rnd = random.Random(seed)
    nodes, quads = {}, []

    def node(plane, u, v):
        c = (u + skew * v, v, 0.0) if plane == 0 else (u, 0.0, v)
        key = tuple(round(x + offset, 9) for x in c)
        if key not in nodes:
            nodes[key] = Node(key, len(nodes) + 1)
        return nodes[key]

    for plane in range(2):
        for i in range(k):
            for j in range(k):
                m = rnd.choice([1, 2, 3, 5])
                for u in range(m):
                    for v in range(m):
                        ring = ((u, v), (u + 1, v), (u + 1, v + 1), (u, v + 1))
                        quads.append([node(plane, i + a / m, j + b / m) for a, b in ring])
    fem = ada.Part("P").fem
    fem.nodes = Nodes(list(nodes.values()), parent=fem)
    fem.elements = FemElements([Elem(i + 1, q, "QUAD") for i, q in enumerate(quads)], fem_obj=fem)
    return fem


def _every_pair(fem):
    found, seen = [], set()
    nodes = {n.id: n for el in fem.elements.shell for n in el.nodes}
    for el in fem.elements.shell:
        own = {n.id for n in el.nodes}
        edges = el.shape.edges
        for a, b in zip(edges[::2], edges[1::2]):
            d = np.asarray(b.p, float) - np.asarray(a.p, float)
            length = np.linalg.norm(d)
            for nid, n in nodes.items():
                key = (nid, frozenset((a.id, b.id)))
                if nid in own or key in seen:
                    continue
                rel = np.asarray(n.p, float) - np.asarray(a.p, float)
                t = rel.dot(d) / length**2
                if TOL / length < t < 1 - TOL / length and np.linalg.norm(rel - t * d) <= TOL:
                    seen.add(key)
                    found.append((nid, el.id, a.id, b.id))
    return found


@pytest.mark.parametrize("seed, skew, offset", [(1, 0.0, 0.0), (2, 0.3, 0.0), (3, 0.0, 1000.0), (4, -0.2, -37.5)])
def test_the_same_incidences_for_the_same_elements(seed, skew, offset):
    fem = _panels(4, seed, skew, offset)
    got = [(h.node.id, h.elem.id, h.edge[0].id, h.edge[1].id) for h in find_hanging_nodes(fem, TOL)]
    expected = _every_pair(fem)
    assert len(expected) > 20
    assert sorted(got) == sorted(expected)
    assert [e for _, e, _, _ in got] == [e for _, e, _, _ in expected]  # in the order of the elements
