"""Uniting many solids with one: only those whose boxes meet are fused."""

import pytest

import ada
from ada.cad import unite


def _boxes(*corners):
    return [ada.PrimBox(f"b{i}", c, tuple(v + 1 for v in c)).solid_occ() for i, c in enumerate(corners)]


@pytest.mark.parametrize(
    "corners, volumes",
    [
        ([(0, 0, 0)], [1]),
        ([(0, 0, 0), (5, 0, 0), (0, 5, 0)], [1, 1, 1]),
        ([(0, 0, 0), (1, 0, 0), (2, 0, 0)], [3]),
        ([(0, 0, 0), (0.5, 0, 0), (5, 0, 0)], [1, 1.5]),
        ([(0, 0, 0), (1.5, 0, 0), (0.75, 0, 0)], [2.5]),  # the last joins the two before it
        ([(0, 0, 0), (1, 1, 0)], [1, 1]),  # an edge in common is no solid of both
    ],
)
def test_what_is_united(pinned_backend, corners, volumes):
    shape = unite.united(pinned_backend, _boxes(*corners))
    assert pinned_backend.volume(shape) == pytest.approx(sum(volumes))
    assert sum(pinned_backend.volume(s) for s in pinned_backend.solids(shape)) == pytest.approx(sum(volumes))
    if corners[-1] != (1, 1, 0):
        assert sorted(pinned_backend.volume(s) for s in pinned_backend.solids(shape)) == pytest.approx(volumes)


def _twenty_apart():
    return _boxes(*((3 * i, 0, 0) for i in range(20)))


def test_solids_apart_are_not_fused(pinned_backend, monkeypatch):
    boxes = _twenty_apart()
    try:
        pinned_backend.serialize_cells(boxes)
    except NotImplementedError as e:
        pytest.skip(f"this build of the {pinned_backend.name} backend puts no shapes side by side ({e})")
    monkeypatch.setattr(type(pinned_backend), "boolean", lambda *a, **k: pytest.fail("fused"))
    assert len(pinned_backend.solids(unite.united(pinned_backend, boxes))) == 20


def test_solids_apart_stay_apart_where_they_have_to_be_fused(pinned_backend, monkeypatch):
    def lacking(*args, **kwargs):
        raise NotImplementedError("no shapes side by side")

    monkeypatch.setattr(type(pinned_backend), "serialize_cells", lacking)
    shape = unite.united(pinned_backend, _twenty_apart())
    assert [pinned_backend.volume(s) for s in pinned_backend.solids(shape)] == pytest.approx([1] * 20)
