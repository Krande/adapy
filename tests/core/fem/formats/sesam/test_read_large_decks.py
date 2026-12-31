"""Reading what a large deck has many of costs as much as there is of it: a beam's axes once for each direction, and the
sets of a coupling by their nodes. The counts are of calls, which don't depend on the machine."""

import numpy as np
import pytest

import ada
from ada.fem.common import LinDep
from ada.fem.formats.sesam.read import read_constraints, read_sections
from ada.fem.formats.sesam.write.write_sets import CONSTRAINT_TAG


def _record(name: str, *values) -> str:
    lines = []
    for i in range(0, len(values), 4):
        lines.append(f"{name if i == 0 else '':<8}" + "".join(f"{float(v):16.8E}" for v in values[i : i + 4]))
    return "\n".join(lines) + "\n"


def _text(name: str, number: int, text: str, comment: str | None = None) -> str:
    head = _record(name, 4, number, 100 + len(text), 0 if comment is None else 100 + len(comment))
    return head + f"        {text}\n" + ("" if comment is None else f"        {comment}\n")


def _nodes(points: dict[int, tuple]) -> str:
    return "".join(_record("GNODE", n, n, 6, 123456) + _record("GCOORD", n, *p) for n, p in points.items())


def _read(tmp_path, text: str):
    deck = tmp_path / "deck.FEM"
    deck.write_text(_record("IDENT", 1, 1, 3, 0) + text + _record("IEND", 0, 0, 0, 0))
    (part,) = [p for p in ada.from_fem(deck).get_all_parts_in_assembly() if len(p.fem.nodes)]
    return part


def test_the_axes_of_beams_are_worked_out_once_for_each_direction(tmp_path, monkeypatch):
    """Two directions and two GUNIVECs, one of them along the beams of one direction, on 60 elements with a release
    at every tenth."""
    n = 30
    points = {i: (float(i), 0.0, 0.0) for i in range(1, n + 2)}
    points |= {100 + i: (0.0, float(i), 0.0) for i in range(1, n + 2)}
    out = [_nodes(points)]
    for e in range(1, 2 * n + 1):
        first = e if e <= n else 100 + e - n
        out.append(_record("GELMNT1", e, e, 15, 0, first, first + 1))
        transno = 1 + e % 2
        if e % 10:
            out.append(_record("GELREF1", e, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, transno))
        else:
            out.append(_record("GELREF1", e, 1, 0, 0, 0, 0, 0, 0, 1, -1, 0, transno, 1, 0))
    out += [
        _record("GUNIVEC", 1, 0, 0, 1),
        _record("GUNIVEC", 2, 1, 0, 0),
        _record("BELFIX", 1, 1, 0, 0, 1, 1, 1, 0, 0, 0),
    ]
    out += [_record("GPIPE", 1, 0.18, 0.2, 0.01, 1, 1), _text("TDSECT", 1, "PIPE")]
    out += [_record("MISOSEL", 1, 2.1e11, 0.3, 7850, 0, 0, 1, 3.55e8), _text("TDMATER", 1, "S355")]

    calls = []
    cross = read_sections._cross
    monkeypatch.setattr(read_sections, "_cross", lambda a, b: (calls.append(1), cross(a, b))[1])
    fem = _read(tmp_path, "".join(out)).fem

    assert len(calls) <= 2 * 4 + len(fem.sections)
    for e in range(1, 2 * n + 1):
        el = fem.elements.from_id(e)
        along_x, by_z = e <= n, 1 + e % 2 == 1
        z = (0, 0, 1) if by_z or along_x else (1, 0, 0)  # GUNIVEC 2 is no orientation of a beam along x
        np.testing.assert_allclose(el.fem_sec.local_z, z)
        np.testing.assert_allclose(el.fem_sec.local_y, np.cross(z, (1, 0, 0) if along_x else (0, 1, 0)))
        assert (el.hinge_prop is not None) == (e % 10 == 0)
        if el.hinge_prop is not None:
            csys = el.hinge_prop.end1.csys
            np.testing.assert_allclose(csys.coords[0] - el.nodes[0].p, (1, 0, 0) if along_x else (0, 1, 0))
            np.testing.assert_allclose(csys.coords[1] - el.nodes[0].p, el.fem_sec.local_y)


def _couplings(n: int, sets: str) -> str:
    """``n`` couplings of 4 nodes to one. ``sets``: "none", or a node set of the deck for the dependent nodes of each,
    "plain" or "named" for the coupling."""
    points, links, named = {}, [], []
    for c in range(n):
        ids = [5 * c + i for i in range(1, 6)]
        at = [(2.0 * c, 0.1 * i, 0.1 * (i % 2)) for i in range(5)]
        points |= dict(zip(ids, at))
        for node, p in zip(ids[1:], at[1:]):
            terms = LinDep(np.array(at[0]), np.array(p)).to_integer_list()
            links.append(_record("BLDEP", node, ids[0], 6, len(terms), *(v for t in terms for v in (*t, 0))))
        if sets != "none":
            named.append(_record("GSETMEMB", 9, c + 1, 1, 1, 0, *ids[1:]))
            named.append(_text("TDSETNAM", c + 1, f"dep{c}", f"{CONSTRAINT_TAG} Coup{c}" if sets == "named" else None))
    return _nodes(points) + "".join(links + named)


@pytest.mark.parametrize("sets", ["none", "plain", "named"])
def test_a_coupling_finds_its_sets_by_their_nodes(tmp_path, monkeypatch, sets):
    looked_at = []
    nodes_of = read_constraints._set_nodes
    monkeypatch.setattr(read_constraints, "_set_nodes", lambda fs: (looked_at.append(1), nodes_of(fs))[1])
    n = 40
    fem = _read(tmp_path, _couplings(n, sets)).fem

    assert len(looked_at) <= 12 * n  # every coupling against every set was 1600 and more
    assert len(fem.constraints) == n
    for c in range(n):
        master = 5 * c + 1
        con = fem.constraints[f"Coup{c}" if sets == "named" else f"co{master}"]
        assert con.s_set.name == (f"co{master}_s" if sets == "none" else f"dep{c}")
        assert con.m_set.name == f"co{master}_m"
        assert [m.id for m in con.m_set.members] == [master]
        assert sorted(m.id for m in con.s_set.members) == [master + i for i in range(1, 5)]


def test_a_generated_set_that_goes_into_one_of_its_name_is_found_by_its_new_nodes(tmp_path):
    """The deck has a set by the name the first coupling's generated set gets, with a node of the second in it."""
    text = _couplings(2, "none") + _record("GSETMEMB", 6, 1, 1, 1, 0, 7) + _text("TDSETNAM", 1, "co1_s")
    fem = _read(tmp_path, text).fem
    assert sorted(m.id for m in fem.sets.get_nset_from_name("co1_s").members) == [2, 3, 4, 5, 7]
    assert fem.constraints["co6"].s_set.name == "co6_s"
    assert sorted(m.id for m in fem.constraints["co6"].s_set.members) == [7, 8, 9, 10]
