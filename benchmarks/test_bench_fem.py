"""Meshing, FEM containers, decks and results. The deck: 64 plates and 128 beams at 0.2 m, about 6 500 nodes."""

import models
import numpy as np
import pytest

import ada


def test_mesh_deck(measure):
    fem = measure(lambda a: a.parts["P"].to_fem_obj(0.2), lambda: models.stiffened_deck(8))
    assert 6_000 < len(fem.nodes) < 7_000 and 13_000 < len(fem.elements) < 15_000


def test_hanging_nodes(measure):
    from ada.fem.conformality import find_hanging_nodes

    fem = models.patchwork_mesh(14, seed=14)
    hanging = measure(lambda _: find_hanging_nodes(fem))
    assert len(hanging) == 2948  # the count of the loop over every element and edge, for this seed


def test_add_2000_elements_one_by_one(measure):
    from ada import Node
    from ada.fem import Elem

    def setup():
        fem = ada.Part("P").fem
        nodes = [fem.nodes.add(Node((i % 100, i // 100, 0), i + 1), allow_coincident=True) for i in range(2001)]
        return fem, [Elem(i + 1, nodes[i : i + 2], "LINE") for i in range(2000)]

    def add(arg):
        fem, elems = arg
        for e in elems:
            fem.add_elem(e)
        return fem

    fem = measure(add, setup)
    assert len(fem.elements) == 2000 and [len(v) for v in fem.elements.by_types().values()] == [2000]


@pytest.fixture(scope="module")
def deck():
    return models.meshed_deck(8)


FORMATS = {"abaqus": "*.inp", "sesam": "*T1.FEM", "code_aster": "*.med"}


@pytest.mark.parametrize("fmt", FORMATS)
def test_write_deck(measure, deck, tmp_path, fmt):
    measure(lambda _: deck.to_fem("m", fmt, scratch_dir=tmp_path, overwrite=True))
    assert next((tmp_path / "m").glob(FORMATS[fmt])).stat().st_size > 500_000


@pytest.mark.parametrize("fmt", FORMATS)
def test_read_deck(measure, deck, tmp_path, fmt):
    deck.to_fem("m", fmt, scratch_dir=tmp_path, overwrite=True)
    path = next((tmp_path / "m").glob(FORMATS[fmt]))
    a = measure(lambda _: ada.from_fem(path))
    fems = [p.fem for p in a.get_all_parts_in_assembly(include_self=True) if len(p.fem.nodes)]
    assert sum(len(f.nodes) for f in fems) == len(deck.parts["P"].fem.nodes)
    assert sum(len(f.elements) for f in fems) == len(deck.parts["P"].fem.elements)


def test_read_frd_results(measure, tmp_path):
    values = models.write_frd(tmp_path / "r.frd", 20_000, 8)
    res = measure(lambda _: ada.from_fem_res(tmp_path / "r.frd"))
    assert len(res.results) == 8
    for field, v in zip(res.results, values):
        assert np.allclose(np.asarray(field.values)[:, 1:], v, rtol=1e-5)
