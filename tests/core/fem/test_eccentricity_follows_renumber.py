"""An eccentricity end is on a node of the mesh, whatever that node is called later: a renumbering, a merge of
coincident nodes and a removal of others leave the offset on the element's end."""

import numpy as np
import pytest

import ada
from ada.api.mesh.containers import to_array_backed
from ada.config import Config
from ada.fem import Elem
from ada.fem.elements import Eccentricity, EccPoint
from ada.fem.shapes.definitions import LineShapes


def _record(name: str, *values) -> str:
    lines = []
    for i in range(0, len(values), 4):
        lines.append(f"{name if i == 0 else '':<8}" + "".join(f"{float(v):16.8E}" for v in values[i : i + 4]))
    return "\n".join(lines) + "\n"


def _text(name: str, number: int, text: str) -> str:
    return _record(name, 4, number, 100 + len(text), 0) + f"        {text}\n"


def _deck(external_node, offsets: dict[int, tuple[int, int]], n_elem: int) -> str:
    """``n_elem`` line elements of 1 m in line along x, on pipe sections. ``external_node``: the external number of
    an internal one. ``offsets``: ``{element: (ECCNO at end 1, ECCNO at end 2)}``."""
    out = [_record("IDENT", 1, 1, 3, 0)]
    out += [_record("GNODE", external_node(i), i, 6, 123456) for i in range(1, n_elem + 2)]
    out += [_record("GCOORD", i, i - 1, 0, 0) for i in range(1, n_elem + 2)]
    out += [_record("GELMNT1", i, i, 15, 0, i, i + 1) for i in range(1, n_elem + 1)]
    for i in range(1, n_elem + 1):
        head = (i, 1, 0, 0, 0, 0, 0, 0, 1, 0)
        if i in offsets:
            out.append(_record("GELREF1", *head, -1, 1, *offsets[i]))
        else:
            out.append(_record("GELREF1", *head, 0, 1))
    out.append(_record("GUNIVEC", 1, 0, 0, 1))
    out.append(_record("GECCEN", 1, 0, 0, 0.2))
    out.append(_record("GECCEN", 2, 0, 0.1, 0))
    out.append(_record("GPIPE", 1, 0.18, 0.2, 0.01, 1, 1))
    out.append(_text("TDSECT", 1, "PIPE200X10"))
    out.append(_record("MISOSEL", 1, 2.1e11, 0.3, 7850, 0, 0, 1, 3.55e8))
    out.append(_text("TDMATER", 1, "S355"))
    out.append(_record("IEND", 0, 0, 0, 0))
    return "".join(out)


@pytest.fixture(params=[True, False], ids=["array-backed", "objects"])
def array_backed(request, monkeypatch):
    monkeypatch.setattr(Config(), "meshing_array_backed", request.param, raising=False)
    return request.param


@pytest.mark.parametrize(
    "external_node",
    [lambda i: 1000 + i, lambda i: i + 1, lambda i: 6 - i],
    ids=["others", "shifted-into-each-other", "reversed"],
)
def test_the_offsets_of_a_deck_are_on_the_external_node_numbers(tmp_path, array_backed, external_node):
    deck = tmp_path / "deck.FEM"
    deck.write_text(_deck(external_node, {1: (1, 1), 3: (0, 2), 4: (2, 0)}, 4))
    (part,) = [p for p in ada.from_fem(deck).get_all_parts_in_assembly() if len(p.fem.elements)]

    for eid, ends in {1: ((0, 0, 0.2), (0, 0, 0.2)), 3: (None, (0, 0.1, 0)), 4: ((0, 0.1, 0), None)}.items():
        el = part.fem.elements.from_id(eid)
        for end, node, vector in zip((el.eccentricity.end1, el.eccentricity.end2), (el.nodes[0], el.nodes[-1]), ends):
            assert (end is None) == (vector is None)
            if end is not None:
                assert end.node == node
                np.testing.assert_allclose(end.ecc_vector, vector)

    part.create_objects_from_fem()
    beams = {b.name: b for b in part.beams}
    assert {n: (b.e1 is not None, b.e2 is not None) for n, b in beams.items()} == {
        "bm1": (True, True),
        "bm2": (False, False),
        "bm3": (False, True),
        "bm4": (True, False),
    }
    np.testing.assert_allclose(beams["bm1"].e1, (0, 0, -0.2))
    np.testing.assert_allclose(beams["bm3"].e2, (0, -0.1, 0))


def _array_part():
    """Two elements in line, 1 (nodes 1 and 2) and 2 (nodes 3 and 4, where 3 is on 2), and a node no element has
    in the first row."""
    p = ada.Part("p")
    fem = p.fem
    fem.nodes.add(ada.Node((-9.0, 0, 0), 9))
    nodes = [fem.nodes.add(ada.Node((x, 0, 0), i), allow_coincident=True) for i, x in ((1, 0), (2, 1), (3, 1), (4, 2))]
    for i, (n1, n2) in enumerate((nodes[:2], nodes[2:]), 1):
        el = Elem(i, [n1, n2], LineShapes.LINE, parent=fem)
        el.eccentricity = Eccentricity(EccPoint(n1, (0, 0, 0.1 * i)), EccPoint(n2, (0, 0, 0.1 * i)))
        fem.elements.add(el)
    to_array_backed(fem)
    return p


def _assert_on_own_ends(fem):
    for i in (1, 2):
        el = fem.elements.from_id(i)
        assert el.eccentricity.end1.node == el.nodes[0]
        assert el.eccentricity.end2.node == el.nodes[-1]
        np.testing.assert_allclose(el.eccentricity.end1.ecc_vector, (0, 0, 0.1 * i))


def test_an_eccentricity_made_on_node_objects_follows_the_mesh_arrays():
    p = _array_part()
    p.fem.nodes.renumber(renumber_map={9: 90, 1: 40, 2: 30, 3: 20, 4: 10})
    _assert_on_own_ends(p.fem)


def test_an_eccentricity_follows_a_removal_of_other_nodes():
    p = _array_part()
    p.fem.nodes.remove_standalones()
    assert len(p.fem.nodes) == 4
    _assert_on_own_ends(p.fem)


def test_an_eccentricity_follows_a_merge_of_its_node_into_another():
    p = _array_part()
    p.fem.nodes.merge_coincident()
    assert p.fem.elements.from_id(1).nodes[-1] == p.fem.elements.from_id(2).nodes[0]
    _assert_on_own_ends(p.fem)


def test_the_node_of_an_eccentricity_that_was_removed_is_an_error_not_another_node():
    p = _array_part()
    store = p.fem.nodes.store
    end = EccPoint(store.node_proxy_by_id(9), (0, 0, 0.1))
    p.fem.elements.from_id(1).eccentricity = Eccentricity(end1=end)
    store.remove_nodes([store.node_index(9)])
    with pytest.raises(ValueError, match="removed"):
        end.node
