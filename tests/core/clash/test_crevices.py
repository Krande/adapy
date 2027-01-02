"""The Python mirror of the viewer's crevice check (:mod:`ada.clash.crevices`) on the cases the
viewer's test runs too (``src/frontend/src/__tests__/topo/fixtures/crevice_cases.json``).
Synthetic boxes only."""

from __future__ import annotations

import json
import math
import pathlib

import numpy as np
import pytest

from ada.clash.crevices import CreviceOptions, find_crevices, planar_faces

CASES = pathlib.Path(__file__).parents[3] / "src/frontend/src/__tests__/topo/fixtures/crevice_cases.json"
if not CASES.exists():  # the packaged test run (conda recipe) ships tests/ but not src/frontend
    pytest.skip("frontend fixtures not in this checkout", allow_module_level=True)
DOC = json.loads(CASES.read_text(encoding="utf-8"))
OPTS = CreviceOptions.from_mm(1000.0, DOC["options"]["max_gap_mm"], DOC["options"]["max_angle_deg"])


def box_soup(spec: dict) -> np.ndarray:
    """A body as an outward-facing triangle soup: a box, optionally turned about y round a pivot, or several."""
    if "boxes" in spec:
        return np.concatenate([box_soup(box) for box in spec["boxes"]])
    (x0, y0, z0), (x1, y1, z1) = spec["min"], spec["max"]
    v = np.array([[x1 if i & 1 else x0, y1 if i & 2 else y0, z1 if i & 4 else z0] for i in range(8)], dtype=float)
    th = math.radians(spec.get("rotate_y_deg", 0.0))
    p = np.asarray(spec.get("pivot", [0, 0, 0]), dtype=float)
    d = v - p
    v = np.column_stack(
        [
            p[0] + d[:, 0] * math.cos(th) + d[:, 2] * math.sin(th),
            v[:, 1],
            p[2] - d[:, 0] * math.sin(th) + d[:, 2] * math.cos(th),
        ]
    )
    quads = [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]]
    return np.array([[v[k] for k in tri] for a, b, c, e in quads for tri in ([a, b, c], [a, c, e])])


@pytest.mark.parametrize("case", DOC["cases"], ids=[c["name"] for c in DOC["cases"]])
def test_shared_crevice_cases(case):
    soups = {b["name"]: box_soup(b) for b in case["bodies"]}
    # A body pair has no first and second: the same crevices whichever is given first.
    for names in (list(soups), list(soups)[::-1]):
        got = find_crevices({n: soups[n] for n in names}, OPTS, joints=case.get("joints", []))
        assert len(got) == len(case["expect"]), [c.to_dict() for c in got]
        got.sort(key=lambda c: c.location[1])
        for g, e in zip(got, case["expect"]):
            assert g.kind == e["kind"]
            assert list(g.bodies) == [n for n in names if n in e["bodies"]]
            if "gap" in e:
                assert g.gap == pytest.approx(e["gap"], abs=1e-6)
            if "area" in e:
                assert g.area == pytest.approx(e["area"], abs=1e-4)
            if "angle_deg" in e:
                assert g.angle_deg == pytest.approx(e["angle_deg"], abs=1e-3)
            if "length" in e:
                assert g.length == pytest.approx(e["length"], abs=1e-4)
            if "location" in e:
                assert g.location == pytest.approx(e["location"], abs=1e-4)


def test_locations_and_options():
    partial = {b["name"]: box_soup(b) for b in DOC["cases"][3]["bodies"]}
    (gap,) = find_crevices(partial, OPTS)
    assert gap.location[0] == pytest.approx(0.75) and gap.location[2] == pytest.approx(0.0105)
    acute = {b["name"]: box_soup(b) for b in DOC["cases"][4]["bodies"]}
    (cr,) = find_crevices(acute, OPTS)
    assert abs(cr.location[0]) < 1e-6 and abs(cr.location[2]) < 1e-6 and len(cr.segment) == 6
    assert cr.to_dict()["kind"] == "acute"
    # The limits are the user's: a 35 degree opening is a crevice once the limit is 40.
    wide = dict(DOC["cases"][4]["bodies"][1], rotate_y_deg=-35)
    bodies = {"A": box_soup(DOC["cases"][4]["bodies"][0]), "B": box_soup(wide)}
    assert find_crevices(bodies, OPTS) == []
    assert len(find_crevices(bodies, CreviceOptions.from_mm(1000.0, 3.0, 40.0))) == 1
    assert CreviceOptions.from_mm(1.0).max_gap == 3.0
    assert len(planar_faces(box_soup(DOC["cases"][0]["bodies"][0]), 1e-9)) == 6


def test_given_pairs_limit_the_check():
    bodies = {b["name"]: box_soup(b) for b in DOC["cases"][0]["bodies"]}
    assert find_crevices(bodies, OPTS, pairs=[]) == []
    assert len(find_crevices(bodies, OPTS, pairs=[(1, 0)])) == 1
