"""The additive ``LoftStation``/``TopoLoftMember`` fields --
station ``NAME``/``INCLUDE``, the ``"intersection"`` station type, and member
``LOFT_AXIS`` -- and how :meth:`TopoLoftMember._station_poly_loops` resolves
them. All additive: a station/member that never sets any of these compiles
exactly as before (pinned by the existing loft tests staying green).
"""

from __future__ import annotations

import pytest

from ada.topology.entities import LoftStation, TopoLoftMember


def _rect(z: float, w: float, *, include: bool = True, name: str | None = None) -> LoftStation:
    return LoftStation(TYPE="rectangle", X=0, Y=0, Z=z, WIDTH=w, HEIGHT=w, INCLUDE=include, NAME=name)


# --- NAME / INCLUDE defaults (additive) ------------------------------------ #


def test_station_name_and_include_default():
    st = LoftStation(TYPE="rectangle", X=0, Y=0, Z=0, WIDTH=2, HEIGHT=2)
    assert st.NAME is None
    assert st.INCLUDE is True


def test_station_extra_fields_round_trip():
    # extra="allow": an unknown per-station column survives, mirroring the
    # doc-only extra="allow" subclasses the REST round trip already uses for
    # the sibling entities.
    st = LoftStation(TYPE="rectangle", X=0, Y=0, Z=0, WIDTH=2, HEIGHT=2, SOME_ENGINE_FIELD="kept")
    dumped = st.model_dump(mode="json")
    assert dumped["SOME_ENGINE_FIELD"] == "kept"


# --- INCLUDE=False stations are skipped ------------------------------------ #


def test_excluded_station_is_skipped():
    m = TopoLoftMember(
        NAME="m",
        STATIONS=[
            _rect(0.0, 4.0),
            _rect(5.0, 3.0, include=False),
            _rect(10.0, 2.0),
        ],
    )
    loops = m._station_poly_loops()
    # the excluded station contributes no loop: 2 explicit stations -> 1 band.
    assert len(loops) == 2
    zs = sorted({round(p.z, 6) for loop in loops for p in loop.polygon})
    assert zs == [0.0, 10.0]


def test_member_level_include_still_works_unchanged():
    # Pre-existing member-level INCLUDE is untouched by the new station-level flag.
    m = TopoLoftMember(NAME="m", INCLUDE=False, STATIONS=[_rect(0.0, 4.0), _rect(5.0, 4.0)])
    assert m.INCLUDE is False
    # station-level stack is unaffected and still resolves normally.
    assert len(m._station_poly_loops()) == 2


# --- "intersection" stations interpolate between their explicit neighbours - #


def test_intersection_station_outline_is_the_linear_interpolation():
    lo = _rect(0.0, 4.0)
    hi = _rect(10.0, 2.0)
    mid = LoftStation(TYPE="intersection", X=0, Y=0, Z=4.0)
    m = TopoLoftMember(NAME="m", STATIONS=[lo, mid, hi])
    loops = m._station_poly_loops()
    assert len(loops) == 3

    lo_loop, mid_loop, hi_loop = loops
    t = 0.4  # (4 - 0) / (10 - 0)
    expected = [
        (
            pytest.approx(lp.x + t * (hp.x - lp.x)),
            pytest.approx(lp.y + t * (hp.y - lp.y)),
        )
        for lp, hp in zip(lo_loop.polygon, hi_loop.polygon)
    ]
    got = [(p.x, p.y) for p in mid_loop.polygon]
    for (ex, ey), (gx, gy) in zip(expected, got):
        assert gx == ex
        assert gy == ey
    assert all(p.z == pytest.approx(4.0) for p in mid_loop.polygon)


def test_intersection_bracketed_by_z_not_authored_position():
    # Authored out of spine (Z) order: the "hi" explicit station comes FIRST, then "lo", then the
    # intersection -- _station_poly_loops must still bracket the intersection by Z (its own
    # docstring says so), never by its authored POSITION among the included stations. Bracketing
    # by position would have put the intersection (authored last) past BOTH explicit stations,
    # finding no neighbour above it at all even though Z=4 sits cleanly between Z=0 and Z=10.
    hi = _rect(10.0, 2.0)
    lo = _rect(0.0, 4.0)
    mid = LoftStation(TYPE="intersection", X=0, Y=0, Z=4.0)
    m = TopoLoftMember(NAME="m", STATIONS=[hi, lo, mid])
    loops = m._station_poly_loops()
    assert len(loops) == 3

    hi_loop, lo_loop, mid_loop = loops  # authored order: hi, lo, mid
    t = 0.4  # (4 - 0) / (10 - 0)
    expected = [
        (
            pytest.approx(lp.x + t * (hp.x - lp.x)),
            pytest.approx(lp.y + t * (hp.y - lp.y)),
        )
        for lp, hp in zip(lo_loop.polygon, hi_loop.polygon)
    ]
    got = [(p.x, p.y) for p in mid_loop.polygon]
    for (ex, ey), (gx, gy) in zip(expected, got):
        assert gx == ex
        assert gy == ey


def test_intersection_station_at_an_explicit_stations_own_z_reuses_its_loop():
    # The bracket search (`<=`/`>=`) finds the SAME explicit station on both sides when the
    # intersection's own Z exactly matches one -- that station's own loop is the right answer,
    # not a "stations bracketing it share the same Z; cannot interpolate" failure.
    lo = _rect(0.0, 4.0)
    exact = _rect(5.0, 3.0)
    hi = _rect(10.0, 2.0)
    mid = LoftStation(TYPE="intersection", X=0, Y=0, Z=5.0)
    m = TopoLoftMember(NAME="m", STATIONS=[lo, exact, mid, hi])
    loops = m._station_poly_loops()
    assert len(loops) == 4

    lo_loop, exact_loop, mid_loop, hi_loop = loops
    # Exactly the explicit station's own outline, not a (0/0) interpolation between it and itself.
    for ep, mp in zip(exact_loop.polygon, mid_loop.polygon):
        assert mp.x == ep.x
        assert mp.y == ep.y
        assert mp.z == ep.z == pytest.approx(5.0)


def test_intersection_station_skipped_when_excluded():
    m = TopoLoftMember(
        NAME="m",
        STATIONS=[
            _rect(0.0, 4.0),
            LoftStation(TYPE="intersection", X=0, Y=0, Z=4.0, INCLUDE=False),
            _rect(10.0, 2.0),
        ],
    )
    loops = m._station_poly_loops()
    assert len(loops) == 2


def test_intersection_needs_an_explicit_station_on_both_sides():
    m = TopoLoftMember(
        NAME="m",
        STATIONS=[
            LoftStation(TYPE="intersection", X=0, Y=0, Z=0.0),
            _rect(5.0, 2.0),
            _rect(10.0, 2.0),
        ],
    )
    with pytest.raises(ValueError, match="intersection station"):
        m._station_poly_loops()


def test_fewer_than_two_explicit_included_stations_rejected():
    m = TopoLoftMember(
        NAME="m",
        STATIONS=[
            _rect(0.0, 2.0, include=False),
            LoftStation(TYPE="intersection", X=0, Y=0, Z=5.0),
            _rect(10.0, 2.0),
        ],
    )
    with pytest.raises(ValueError, match=">= 2 included explicit"):
        m._station_poly_loops()


# --- LOFT_AXIS rotates the stack before PLACEMENT --------------------------- #


def test_loft_axis_default_z_is_identity():
    m = TopoLoftMember(NAME="m", STATIONS=[_rect(0.0, 2.0), _rect(5.0, 2.0)])
    assert m.LOFT_AXIS == "Z"
    loops = m._station_poly_loops()
    zs = {round(p.z, 6) for loop in loops for p in loop.polygon}
    assert zs == {0.0, 5.0}


def test_loft_axis_x_rotates_the_spine_onto_global_x():
    m = TopoLoftMember(NAME="m", LOFT_AXIS="X", STATIONS=[_rect(0.0, 2.0), _rect(5.0, 2.0)])
    lo_loop, hi_loop = m._station_poly_loops()
    # the authored Z (the spine) now reads off the loop's x coordinate.
    assert {round(p.x, 6) for p in lo_loop.polygon} == {0.0}
    assert {round(p.x, 6) for p in hi_loop.polygon} == {5.0}
    # the authored in-plane X (profile half-width) now reads off -z.
    assert {round(p.z, 6) for p in lo_loop.polygon} == {-1.0, 1.0}


def test_loft_axis_y_rotates_the_spine_onto_global_y():
    m = TopoLoftMember(NAME="m", LOFT_AXIS="Y", STATIONS=[_rect(0.0, 2.0), _rect(5.0, 2.0)])
    lo_loop, hi_loop = m._station_poly_loops()
    assert {round(p.y, 6) for p in lo_loop.polygon} == {0.0}
    assert {round(p.y, 6) for p in hi_loop.polygon} == {5.0}


def test_loft_axis_x_member_compiles_as_a_horizontal_brace():
    from ada.topo_model import ProceduralBuilder

    m = TopoLoftMember(NAME="brace", LOFT_AXIS="X", SURFACE_ONLY=True, STATIONS=[_rect(0.0, 1.0), _rect(6.0, 1.0)])
    pb = ProceduralBuilder(spaces=[], loft_members=[m])
    glb = pb.compile()
    assert glb[:4] == b"glTF"
    # band cell spans x in [0, 6] (not z), confirming the build itself -- not
    # just the raw station loops -- ran along the rotated axis.
    cell = pb.loft_cell_graph.cells[0]
    xs = [p[0] for p in cell.metadata.properties["profile_lo_pts"]] + [
        p[0] for p in cell.metadata.properties["profile_hi_pts"]
    ]
    assert min(xs) == pytest.approx(0.0, abs=1e-6)
    assert max(xs) == pytest.approx(6.0, abs=1e-6)
