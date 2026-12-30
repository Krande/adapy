"""STEP to STEP gives back the bodies of its source, by both ways a server can take: adacpp's own writer first, and
the Python writer alone. What each file holds is worked out here, not taken from a reader."""

from __future__ import annotations

import math
import re
import shutil
from collections import Counter

import numpy as np
import pytest

from ada.cadit.step._native_audit import (
    BodiesLeftOut,
    bodies_out,
    require_complete_native_output,
)
from ada.cadit.step.read.stream_reader import _Places, stream_read_step
from ada.cadit.step.write import _solid_source
from ada.cadit.step.write.stream_step_to_step import stream_step_to_step
from ada.comms.rest.converters import step_stream
from ada.fem.formats import conversion_report

from .step_bodies import (
    UNITS,
    StepFile,
    assert_bodies,
    block,
    bodies,
    round_block,
    statements,
)

pytestmark = pytest.mark.adacpp
#: For the tests that read a result back, which is done by what only adacpp has.
needs_adacpp = pytest.mark.parametrize("backend", [pytest.param("adacpp", marks=pytest.mark.adacpp)], indirect=True)


@pytest.fixture(params=["server", "python"])
def convert(request, tmp_path):
    """Convert a :class:`StepFile`; the new file, and the findings of the conversion report."""

    def run(source: StepFile):
        src, out = source.write(tmp_path / "in.stp"), tmp_path / "out.stp"
        with conversion_report.collect() as report:
            if request.param == "python":
                stream_step_to_step(src, out)
            else:
                shutil.move(step_stream._via_step_stream_to_step(src, lambda *_: None), out)
        return out, {(f.kind, f.keyword): f.count for f in report.findings}

    return run


# -- surfaces --------------------------------------------------------------------------------------- #
@needs_adacpp
def test_a_file_of_open_surfaces_alone(pinned_backend, convert):
    f = StepFile()
    mm = f.context("mm")
    first, second = f.surface("a", f.box((100, 200, 300), open_=True)), f.surface("b", f.cone(50, 50, 100, open_=True))
    f.product("first", f.representation([first], mm, "MANIFOLD_SURFACE"))
    f.product("second", f.representation([second], mm, ""))

    out, findings = convert(f)

    wanted = [block("first", (0.1, 0.2, 0.3), open_=True), round_block("second", 0.05, 0.05, 0.1, open_=True)]
    assert_bodies(out, pinned_backend, wanted)
    assert statements(out, "MANIFOLD_SOLID_BREP") == 0 and statements(out, "SHELL_BASED_SURFACE_MODEL") == 2
    assert statements(out, "OPEN_SHELL") == 2 and statements(out, "CYLINDRICAL_SURFACE") == 1
    assert findings == {}


@needs_adacpp
def test_surfaces_beside_solids(pinned_backend, convert):
    """One of the surfaces is closed, and no solid for that; one is in a part with a solid, one in a placed part."""
    f = StepFile()
    mm = f.context("mm")
    whole = f.product("whole", f.representation([], mm, ""))
    f.product("block", f.representation([f.solid("", f.box((100, 200, 300)))], mm))
    f.product("skin", f.representation([f.surface("", f.box((100, 200, 300), (500, 0, 0)))], mm, "MANIFOLD_SURFACE"))
    pair = [f.solid("", f.box((10, 20, 30))), f.surface("", f.box((10, 20, 30), (100, 0, 0), open_=True))]
    f.place(f.product("pair", f.representation(pair, mm, "")), whole, (0, 1000, 0))
    sheet = f.representation([f.surface("", f.cone(50, 20, 100, open_=True))], mm, "MANIFOLD_SURFACE")
    sheet = f.product("sheet", sheet, by=f.representation([], mm, ""))
    f.place(sheet, whole, (2000, 0, 0))

    out, findings = convert(f)

    skin = block("skin", (0.1, 0.2, 0.3), (0.5, 0, 0))._replace(volume=None)
    wanted = [
        block("block", (0.1, 0.2, 0.3)),
        skin,
        block("pair", (0.01, 0.02, 0.03), (0, 1, 0)),
        block("pair", (0.01, 0.02, 0.03), (0.1, 1, 0), open_=True),
        round_block("sheet", 0.05, 0.02, 0.1, (2, 0, 0), open_=True),
    ]
    assert_bodies(out, pinned_backend, wanted)
    assert statements(out, "MANIFOLD_SOLID_BREP") == 2 and statements(out, "SHELL_BASED_SURFACE_MODEL") == 3
    assert statements(out, "OPEN_SHELL") == 2 and statements(out, "CONICAL_SURFACE") == 1
    assert findings == {}


def _count_readers(monkeypatch) -> dict:
    """What each STEP reader gives from here on, by type."""
    from ada.cadit.step.read import native_reader, stream_reader

    given = {"native": Counter(), "python": Counter()}

    def counted(reader, of):
        def run(*args, **kwargs):
            for geom in reader(*args, **kwargs):
                of[type(geom.geometry).__name__] += 1
                yield geom

        return run

    for module, name, of in (
        (native_reader, "native_stream_read_step", "native"),
        (stream_reader, "_read_two_pass_lazy", "python"),
    ):
        monkeypatch.setattr(module, name, counted(getattr(module, name), given[of]))
    return given


def _solids_and_surfaces(name: str = "s") -> tuple[StepFile, list]:
    f = StepFile()
    mm, wanted = f.context("mm"), []
    for k in range(4):
        f.product(f"b{k}", f.representation([f.solid("", f.box((100, 200, 300), (500 * k, 0, 0)))], mm))
        wanted.append(block(f"b{k}", (0.1, 0.2, 0.3), (0.5 * k, 0, 0)))
    sheet = f.surface("", f.box((100, 200, 300), (0, 1000, 0), open_=True))
    f.product(name, f.representation([sheet], mm, "MANIFOLD_SURFACE"))
    return f, [*wanted, block(name, (0.1, 0.2, 0.3), (0, 1, 0), open_=True)]


@needs_adacpp
@pytest.mark.parametrize("chunk", [None, 5000, 5001, 5007, 5019])
def test_only_the_surfaces_go_to_the_slow_reader(pinned_backend, tmp_path, monkeypatch, chunk):
    """The pure-Python reader is several times slower than adacpp's: one surface is no reason to read all with it.
    The file is copied in portions, and a statement may lie across two of them."""
    f, wanted = _solids_and_surfaces()
    src, out = f.write(tmp_path / "in.stp"), tmp_path / "out.stp"
    if chunk:
        monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", chunk)
    given = _count_readers(monkeypatch)
    before = src.read_bytes()

    stream_step_to_step(src, out)

    assert given == {"native": {"ConnectedFaceSet": 4}, "python": {"ShellBasedSurfaceModel": 1}}
    assert_bodies(out, pinned_backend, wanted)
    assert src.read_bytes() == before


@needs_adacpp
@pytest.mark.parametrize("fails", ["error", "nothing"])
def test_each_surface_once_when_adacpp_reads_no_solid(pinned_backend, tmp_path, monkeypatch, fails):
    from ada.cadit.step.read import native_reader

    def read(*args, **kwargs):
        if fails == "error":
            raise _solid_source.NATIVE_DECODE_ERRORS[0]("no")
        yield from ()

    monkeypatch.setattr(native_reader, "native_stream_read_step", read)
    f, wanted = _solids_and_surfaces()
    stream_step_to_step(f.write(tmp_path / "in.stp"), tmp_path / "out.stp")
    assert_bodies(tmp_path / "out.stp", pinned_backend, wanted)


@needs_adacpp
def test_a_name_that_reads_like_a_surface_is_kept(pinned_backend, tmp_path):
    name = "#1=SHELL_BASED_SURFACE_MODEL("
    f, wanted = _solids_and_surfaces(name)
    stream_step_to_step(f.write(tmp_path / "in.stp"), tmp_path / "out.stp")
    assert_bodies(tmp_path / "out.stp", pinned_backend, wanted)


def test_a_surface_beside_a_solid_only_adacpp_reads(tmp_path):
    """The Python writer has both, or says what it has not."""
    f = StepFile()
    ends = [f._triple("CARTESIAN_POINT", (0, 0, z)) for z in (0, 100)]
    path = f.add(f"POLYLINE('',(#{ends[0]},#{ends[1]}))")
    rod = f.add(f"SWEPT_DISK_SOLID('rod',#{path},5.,$,$,$)")
    f.product("both", f.representation([rod, f.surface("", f.box((1, 2, 3), open_=True))], f.context("mm")))
    out = tmp_path / "out.stp"
    with conversion_report.collect() as report:
        stream_step_to_step(f.write(tmp_path / "in.stp"), out)
    assert statements(out, "SHELL_BASED_SURFACE_MODEL") == 1
    solids = statements(out, "SWEPT_DISK_SOLID") + statements(out, "MANIFOLD_SOLID_BREP")
    assert solids + sum(x.count for x in report.findings if x.kind == "omitted") == 1


_STATS = {"solids_in": 3, "faces_dropped": 0, "drop_reasons": {}, "not_kept": {}, "not_exact": {}, "shell_notes": {}}


@pytest.mark.parametrize(
    ("out", "twice", "why", "right"),
    [
        # no count: a solid was made of each
        ({"solids_out": 3}, False, "wrote 2 of 2 surface models of a.stp as solids", 1),
        ({"solids_out": 2, "surfaces_out": 1}, False, "wrote 1 of 2 surface models of a.stp as solids", 2),
        ({"solids_out": 1, "surfaces_out": 2}, False, None, 3),
        ({"solids_out": 1, "surfaces_out": 2}, True, "a surface may have several places", 1),
        ({"solids_out": 0, "surfaces_out": 3}, False, "counts 3 surfaces of 2", 0),
        # surfaces that solids_in or solids_out count otherwise than is known
        ({"solids_out": 3, "surfaces_out": 2}, False, "counts 5 bodies written of 3 read", 3),
        ({"solids_out": 1, "surfaces_out": 2, "solids_in": 1}, False, "counts 3 bodies written of 1 read", 1),
    ],
)
def test_the_native_result_is_kept_by_the_surfaces_it_counts(out, twice, why, right):
    """Three bodies, two of them surfaces, by made-up statistics: no released build has the count."""
    stats, more = {**_STATS, **out}, {"surfaces": 2, "placed_often": lambda: twice}
    if why is None:
        require_complete_native_output(stats, "STEP->STEP", "a.stp", **more)
        assert bodies_out(stats) == right
        return
    with pytest.raises(BodiesLeftOut, match=why) as refused:
        require_complete_native_output(stats, "STEP->STEP", "a.stp", **more)
    assert refused.value.written == right
    require_complete_native_output(stats, "STEP->STEP", "a.stp", **more, refuse_missing_bodies=False)


def test_a_missing_solid_does_not_hide_behind_a_surface():
    stats = {**_STATS, "solids_out": 0, "surfaces_out": 2}
    with pytest.raises(RuntimeError, match="incomplete"):
        require_complete_native_output(stats, "STEP->STEP", "a.stp", surfaces=2)


@pytest.mark.parametrize("twice", [True, False])
def test_a_part_that_is_used_twice(tmp_path, twice):
    from ada.cadit.step.read.stream_reader import uses_a_part_twice

    f = StepFile()
    mm = f.context("mm")
    whole = f.product("whole", f.representation([], mm, ""))
    for part in [f.product(name, f.representation([], mm, "")) for name in "ab"] * (1 + twice):
        f.place(part, whole)
    assert uses_a_part_twice(f.write(tmp_path / "in.stp")) is twice


def test_a_surface_is_no_reason_to_lose_a_solid_only_adacpp_writes(tmp_path):
    """The Python writer would keep the surface and lose the rod, so the surface becomes a solid, and that is said."""
    f = StepFile()
    ends = [f._triple("CARTESIAN_POINT", (0, 0, z)) for z in (0, 100)]
    path = f.add(f"POLYLINE('',(#{ends[0]},#{ends[1]}))")
    rod = f.add(f"SWEPT_DISK_SOLID('rod',#{path},5.,$,$,$)")
    f.product("both", f.representation([rod, f.surface("", f.box((1, 2, 3), open_=True))], f.context("mm")))
    with conversion_report.collect() as report:
        out = step_stream._via_step_stream_to_step(f.write(tmp_path / "in.stp"), lambda *_: None)
    text = out.read_text()
    out.unlink()
    assert "SWEPT_DISK_SOLID(" in text or text.count("MANIFOLD_SOLID_BREP(") == 2
    if "SHELL_BASED_SURFACE_MODEL(" not in text:
        findings = {(f.kind, f.keyword): f.count for f in report.findings}
        assert findings["approximated", "SHELL_BASED_SURFACE_MODEL"] == 1


# -- mapped items ------------------------------------------------------------------------------------ #
@needs_adacpp
def test_two_solids_mapped_to_three_places(pinned_backend, convert):
    f = StepFile()
    mm = f.context("mm")
    part = f.representation([f.solid("a", f.box((100, 200, 300))), f.solid("b", f.cone(50, 50, 100))], mm)
    of = f.map_of(part)
    turned = [f.placement(), f.placement((1000, 0, 0), ref=(0, 1, 0)), f.placement((2000, 0, 0), ref=(-1, 0, 0))]
    f.product("whole", f.representation([f.mapped(of, at) for at in turned], mm, ""))

    out, findings = convert(f)

    boxes = [block("a", (0.1, 0.2, 0.3)), block("a", (0.2, 0.1, 0.3), (0.8, 0, 0))]
    boxes += [block("a", (0.1, 0.2, 0.3), (1.9, -0.2, 0))]
    assert_bodies(out, pinned_backend, boxes + [round_block("b", 0.05, 0.05, 0.1, (x, 0, 0)) for x in (0, 1, 2)])
    assert statements(out, "MANIFOLD_SOLID_BREP") == 2  # each solid once, as in the source
    assert findings == {}


@needs_adacpp
def test_nested_mapped_items(pinned_backend, convert):
    """The solid is mapped twice into a group, which is mapped twice. An origin that is moved and turned comes to lie
    on the target: the corner at x 100 on the point, and the edge along y on the target's x."""
    f = StepFile()
    mm = f.context("mm")
    solid = f.map_of(
        f.representation([f.solid("a", f.box((100, 200, 300)))], mm), f.placement((100, 0, 0), ref=(0, 1, 0))
    )
    targets = f.placement((0, 0, 0)), f.placement((0, 0, 500), ref=(0, 1, 0))
    group = f.map_of(f.representation([f.mapped(solid, at) for at in targets], mm, ""), f.placement((0, 0, 100)))
    f.product("whole", f.representation([f.mapped(group, f.placement((x, 0, 0))) for x in (0, 2000)], mm, ""))

    out, findings = convert(f)

    wanted = []
    for x in (0, 2):
        wanted.append(block("a", (0.2, 0.1, 0.3), (x, 0, -0.1)))  # its own y runs along x, and x along -y
        wanted.append(block("a", (0.1, 0.2, 0.3), (x - 0.1, 0, 0.4)))  # turned back by the target
    assert_bodies(out, pinned_backend, wanted)
    assert findings == {}


@needs_adacpp
@pytest.mark.parametrize("used", ["alone", "in-an-assembly"])
def test_a_mapped_part_that_is_a_product_too(pinned_backend, convert, used):
    """In no assembly it stands at its own place as well; one that is used has only the places it is given, and one
    that is stated twice, as a link and as a mapped item, counts once."""
    f = StepFile()
    mm = f.context("mm")
    part = f.product("part", f.representation([f.solid("a", f.box((100, 200, 300)))], mm))
    mapped = [f.mapped(f.map_of(part.rep), f.placement((x, 0, 0))) for x in (1000, 2000)]
    whole = f.product("whole", f.representation(mapped, mm, ""))
    if used != "alone":
        f.place(part, whole, (1000, 0, 0))

    out, _ = convert(f)

    places = (0, 1, 2) if used == "alone" else (1, 2)
    assert_bodies(out, pinned_backend, [block("part", (0.1, 0.2, 0.3), (x, 0, 0)) for x in places])


@needs_adacpp
def test_a_solid_that_stands_and_is_mapped(pinned_backend, convert):
    f = StepFile()
    mm = f.context("mm")
    solid = f.solid("a", f.box((100, 200, 300)))
    f.product("part", f.representation([solid], mm))
    of = f.map_of(f.representation([solid], mm))
    f.product("whole", f.representation([f.mapped(of, f.placement((1000, 0, 0)))], mm, ""))
    out, _ = convert(f)
    found = sorted(b.box[0] for b in bodies(out, pinned_backend))
    assert found == pytest.approx([0, 1], abs=1e-6)


@needs_adacpp
def test_a_mapped_item_that_mirrors(pinned_backend, convert):
    """An assembly has no form for that one, which gets geometry of its own."""
    f = StepFile()
    mm = f.context("mm")
    of = f.map_of(f.representation([f.solid("a", f.box((100, 200, 300)))], mm))
    items = [f.mapped(of, f.operator((1000, 0, 0))), f.mapped(of, f.operator((2000, 0, 0), y=(0, -1, 0)))]
    f.product("whole", f.representation(items, mm, ""))

    out, findings = convert(f)

    assert_bodies(
        out, pinned_backend, [block("a", (0.1, 0.2, 0.3), (1, 0, 0)), block("a", (0.1, 0.2, 0.3), (2, -0.2, 0))]
    )
    assert statements(out, "MANIFOLD_SOLID_BREP") == 2 and findings == {}


def test_a_mapped_item_that_places_nothing_keeps_the_native_way(tmp_path):
    from ada.cadit.step.write._solid_source import file_census, what_native_cannot_read

    f = StepFile()
    mm = f.context("mm")
    empty = f.map_of(f.representation([], mm, ""))
    items = [f.solid("a", f.box((100, 200, 300))), f.mapped(empty, f.placement())]
    f.product("whole", f.representation(items, mm))
    census = file_census(f.write(tmp_path / "in.stp"))
    assert (census.mapped_items, census.mapped_bodies, what_native_cannot_read(census)) == (1, 0, None)


def test_the_python_ifc_writer_and_the_import_have_every_place(tmp_path):
    import ada
    from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc

    f = StepFile()
    mm = f.context("mm")
    of = f.map_of(f.representation([f.solid("a", f.box((100, 200, 300)))], mm))
    f.product("whole", f.representation([f.mapped(of, f.placement((x, 0, 0))) for x in (0, 1000, 2000)], mm, ""))
    src = f.write(tmp_path / "in.stp")
    stats = stream_step_to_ifc(src, tmp_path / "out.ifc")
    assert (stats["emitted"], stats["instances"], stats["skipped"]) == (1, 3, 0)
    assert (tmp_path / "out.ifc").read_text().upper().count("IFCADVANCEDBREP(") == 3
    (shape,) = ada.from_step(src).get_all_physical_objects()
    assert sorted(m[0, 3] for m in shape.geom.transforms) == pytest.approx([0, 1, 2])  # in metres


def _matrix(at=(0, 0, 0), turn: float = 0.0) -> np.ndarray:
    m = np.eye(4)
    m[:2, :2] = [[math.cos(turn), -math.sin(turn)], [math.sin(turn), math.cos(turn)]]
    m[:3, 3] = at
    return m


def test_a_place_is_looked_up_with_few_comparisons(monkeypatch):
    compared = []
    same = _Places._same
    monkeypatch.setattr(_Places, "_same", staticmethod(lambda *a: compared.append(1) or same(*a)))
    grid = [_matrix((0.5 * x, 0.5 * y, z)) for x in range(20) for y in range(20) for z in range(5)]
    turned = [_matrix((3, 4, 5), 0.001 * k) for k in range(1, 1000)]
    places = _Places(grid + turned)
    assert all(m.copy() in places for m in grid + turned)
    assert _matrix((0.25, 0, 0)) not in places and _matrix((3, 4, 5), 0.0005) not in places
    assert len(compared) < 2 * len(grid + turned)


@pytest.mark.parametrize("size", [0.0, 1.0, 12345.678, 1e7])
def test_a_place_is_known_up_to_rounding(size):
    """The same answer as from a comparison with every place, close to the tolerance too."""
    rng = np.random.default_rng(1)
    known = [_matrix(size * rng.uniform(-1, 1, 3), turn) for turn in rng.uniform(0, 6, 40)]
    places = _Places(known)
    seen = set()
    for m in known:
        for part in (0.0, 0.5, 0.99, 1.01, 3.0):
            asked = m.copy()
            asked[:3] += part * 1e-7 * (1 + abs(m).max()) * rng.choice([-1, 1], (3, 4))
            near = 1e-7 * (1 + abs(asked).max())
            wanted = any(abs(asked - other).max() <= near for other in known)
            assert (asked in places) is wanted
            seen.add(wanted)
    assert seen == {True, False}


@pytest.mark.parametrize("way", ["both ways", "two representations"])
def test_places_do_not_multiply_the_comparisons(tmp_path, monkeypatch, way):
    """Every place is stated as a link and as a mapped item, or a solid is in two representations with as many."""
    n = 60
    f = StepFile()
    mm = f.context("mm")
    solid = f.solid("", f.box((1, 1, 1)))
    rep = f.representation([solid], mm)
    source, items = f.map_of(rep), []
    if way == "both ways":
        items = [f.mapped(source, f.placement((10 * k, 0, 0))) for k in range(n)]
        whole = f.product("whole", f.representation(items, mm, ""))
        part = f.product("part", rep)
        for k in range(n):
            f.place(part, whole, (10 * k, 0, 0))
        wanted = n
    else:
        other = f.map_of(f.representation([solid], mm))
        for of, shift in ((source, 0), (other, 5)):
            items += [f.mapped(of, f.placement((10 * k + shift, 0, 0))) for k in range(n)]
        f.product("whole", f.representation(items, mm, ""))
        wanted = 2 * n
    compared = []
    same = _Places._same
    monkeypatch.setattr(_Places, "_same", staticmethod(lambda *a: compared.append(1) or same(*a)))

    [geom] = stream_read_step(f.write(tmp_path / "in.stp"), local_pool=False)

    assert len(geom.transforms) == wanted
    assert len(compared) <= 2 * n


# -- units ------------------------------------------------------------------------------------------- #
def _parts_in_units(place: bool) -> tuple[StepFile, list]:
    """A box and a cylinder for each unit, all of one size but for the length of the box. The assembly is in mm, its
    first part is not."""
    f = StepFile()
    whole = f.product("whole", f.representation([], f.context("mm"), "")) if place else None
    wanted = []
    for i, (unit, (metres, _)) in enumerate(UNITS.items()):
        k, at = 1 / metres, 0 if place else i
        solids = [f.solid("", f.box((k * 0.1 * (i + 1), k * 0.2, k * 0.3), (k * at, k, 0)))]
        solids.append(f.solid("", f.cone(k * 0.05, k * 0.05, k * 0.1)))
        part = f.product(unit, f.representation(solids, f.context(unit)))
        wanted.append(block(unit, (0.1 * (i + 1), 0.2, 0.3), (i, 1, 0)))
        wanted.append(round_block(unit, 0.05, 0.05, 0.1, (i if place else 0, 0, 0)))
        if place:
            f.place(part, whole, (1000 * i, 0, 0))
    return f, wanted


@needs_adacpp
@pytest.mark.parametrize("place", [True, False], ids=["placed", "side-by-side"])
def test_parts_in_units_of_their_own(pinned_backend, convert, place):
    f, wanted = _parts_in_units(place)
    out, findings = convert(f)
    assert_bodies(out, pinned_backend, wanted)
    assert findings == {}


@needs_adacpp
def test_a_mapped_item_across_units(pinned_backend, convert):
    """The solid is in mm; what it is mapped into is in m, and has a solid of its own."""
    f = StepFile()
    mm, m = f.context("mm"), f.context("m")
    of = f.map_of(f.representation([f.solid("a", f.cone(50, 50, 100))], mm), f.placement((10, 0, 0)))
    items = [f.mapped(of, f.placement((x, 0, 0))) for x in (0, 1)]
    f.product("own", f.representation([*items, f.solid("", f.box((0.1, 0.1, 0.1), (0, 3, 0)))], m, ""))
    out, findings = convert(f)
    wanted = [round_block("a", 0.05, 0.05, 0.1, (x - 0.01, 0, 0)) for x in (0, 1)]
    assert_bodies(out, pinned_backend, [*wanted, block("own", (0.1, 0.1, 0.1), (0, 3, 0))])
    assert findings == {}


def _cones_in_two_angle_units(first: str) -> tuple[StepFile, list]:
    f = StepFile()
    for name in ("radian", "degree") if first == "radian" else ("degree", "radian"):
        cone = f.cone(50, 20, 100 if name == "radian" else 120, degrees=name == "degree")
        f.product(name, f.representation([f.solid("", cone)], f.context("mm", name)))
    return f, [round_block("radian", 0.05, 0.02, 0.1), round_block("degree", 0.05, 0.02, 0.12)]


@needs_adacpp
@pytest.mark.parametrize("first", ["radian", "degree"])
def test_cones_in_two_angle_units(pinned_backend, convert, first):
    f, wanted = _cones_in_two_angle_units(first)
    out, findings = convert(f)
    assert_bodies(out, pinned_backend, wanted)
    assert statements(out, "CONICAL_SURFACE") == 2 and findings == {}


def test_every_reader_has_the_angle_unit_of_each_part(tmp_path):
    from ada.cadit.step.read.stream_reader import _read_two_pass

    f, _ = _cones_in_two_angle_units("degree")
    src = f.write(tmp_path / "in.stp")
    wanted = {"radian": math.atan(0.3), "degree": math.atan(0.25)}
    reads = stream_read_step(src), *(_read_two_pass(src, low_memory=low) for low in (False, True))
    for read in reads:
        cones = {
            g.id: next(c for face in _faces(g) if (c := getattr(face.face_surface, "semi_angle", None))) for g in read
        }
        assert cones == pytest.approx(wanted)


def _faces(geom):
    return geom.geometry.cfs_faces


@pytest.mark.parametrize("target", ["glb", "stl", "ifc", "step"])
def test_adacpp_is_not_given_two_angle_units(tmp_path, target):
    """It has one for the whole file, and says nothing."""
    from ada.cadit.step.native_step_to_glb import (
        NativeStepUnitUnsupported,
        native_step_to_glb,
    )
    from ada.cadit.step.native_step_to_ifc import native_step_to_ifc
    from ada.cadit.step.native_step_to_mesh import native_step_to_mesh
    from ada.cadit.step.native_step_to_step import native_step_to_step

    f, _ = _cones_in_two_angle_units("radian")
    native = {"glb": native_step_to_glb, "ifc": native_step_to_ifc, "step": native_step_to_step}
    native["stl"] = lambda src, out: native_step_to_mesh(src, out, "stl")
    with pytest.raises(NativeStepUnitUnsupported, match="plane angles in 2 units"):
        native[target](f.write(tmp_path / "in.stp"), tmp_path / f"out.{target}")


@pytest.mark.parametrize("what", ["cone-in-degrees-beside-an-empty-one", "boxes"])
def test_a_second_angle_unit_nothing_uses_is_no_reason(tmp_path, what):
    from ada.cadit.step.write._solid_source import file_census, what_native_cannot_read

    f = StepFile()
    cone = what != "boxes"
    shell = f.cone(50, 20, 100, degrees=True) if cone else f.box((1, 2, 3))
    f.product("a", f.representation([f.solid("", shell)], f.context("mm", "degree")))
    f.product("b", f.representation([] if cone else [f.solid("", f.box((1, 2, 3)))], f.context("mm")))
    census = file_census(f.write(tmp_path / "in.stp"))
    assert census.may_mix_angles and census.angle_units <= 1 and what_native_cannot_read(census) is None


@pytest.mark.parametrize("chunk", [None, 9000])
@pytest.mark.parametrize("units", [("degree", "degree"), ("degree", "radian")])
def test_many_contexts_with_one_angle_unit_need_no_second_pass(tmp_path, monkeypatch, units, chunk):
    from ada.cadit.step.write import _solid_source

    if chunk:
        monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", chunk)
    f = StepFile()
    for unit in units:
        cone = f.cone(50, 20, 100, degrees=unit == "degree")
        f.product(unit, f.representation([f.solid("", cone)], f.context("mm", unit)))
    census = _solid_source.step_root_census(f.write(tmp_path / "in.stp"))
    assert census.may_mix_angles is (units[0] != units[1]) and census.angle_units == len(set(units))


@pytest.mark.parametrize("reader", ["kernel_free", "stream"])
def test_the_import_has_parts_of_several_units_in_their_size(tmp_path, reader):
    import ada
    from ada.geom.scaling import scale_geometry

    f, _ = _parts_in_units(True)
    boxes = {}
    for shape in ada.from_step(f.write(tmp_path / "in.stp"), reader=reader).get_all_physical_objects():
        (m,) = shape.geom.transforms or [np.eye(4)]
        size = np.cbrt(np.linalg.det(m[:3, :3]))
        bounds = [b.bound for face in _faces(scale_geometry(shape.geom, size)) for b in face.bounds]
        points = [edge.start for bound in bounds for edge in bound.edge_list]
        boxes.setdefault(shape.name, []).append(np.ptp(points, axis=0) * {"m": 1.0, "mm": 1e-3}[str(shape.units.value)])
    assert sorted(boxes) == sorted(UNITS)
    for i, unit in enumerate(UNITS):
        assert max(b[0] for b in boxes[unit]) == pytest.approx(0.1 * (i + 1), rel=1e-6)


def test_the_mesh_and_ifc_writers_have_parts_of_several_units_in_their_size(tmp_path):
    from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc
    from ada.cadit.step.write.stream_step_to_mesh import stream_step_to_mesh

    f, _ = _parts_in_units(True)
    src = f.write(tmp_path / "in.stp")
    stream_step_to_mesh(src, tmp_path / "out.stl", "stl")
    triangles = np.frombuffer((tmp_path / "out.stl").read_bytes()[84:], np.dtype([("f", "<f4", 12), ("a", "<u2")]))
    points = triangles["f"][:, 3:].reshape(-1, 3)
    assert [*points.min(0), *points.max(0)] == pytest.approx([-0.05, -0.05, 0, 3.4, 1.2, 0.3], abs=1e-6)

    stream_step_to_ifc(src, tmp_path / "out.ifc")
    text = (tmp_path / "out.ifc").read_text()
    radii = [float(r) for r in re.findall(r"IfcCylindricalSurface\(#\d+,([^)]*)\)", text, re.I)]
    assert ".MILLI." in text.upper() and radii == pytest.approx([50] * 4, rel=1e-6)


def test_the_ifc_writer_states_a_cone_as_a_surface_of_revolution(tmp_path):
    """IFC has no entity for a cone."""
    import ifcopenshell
    import ifcopenshell.geom

    from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc

    f, wanted = _cones_in_two_angle_units("radian")
    stream_step_to_ifc(f.write(tmp_path / "in.stp"), tmp_path / "out.ifc")
    model = ifcopenshell.open(tmp_path / "out.ifc")
    assert len(model.by_type("IfcSurfaceOfRevolution")) == 2
    settings = ifcopenshell.geom.settings()
    settings.set("mesher-linear-deflection", 1e-5)
    settings.set("mesher-angular-deflection", 0.02)
    for proxy, cone in zip(model.by_type("IfcBuildingElementProxy"), wanted):
        mesh = ifcopenshell.geom.create_shape(settings, proxy).geometry
        a, b, c = np.reshape(mesh.verts, (-1, 3))[np.reshape(mesh.faces, (-1, 3))].transpose(1, 0, 2)
        assert proxy.Name == cone.name
        assert np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6 == pytest.approx(cone.volume, rel=1e-3)


def test_the_scale_of_a_placement():
    """As adacpp gives it, in single precision: turned and moved, in inches of a file in mm."""
    from ada.geom.scaling import scale_apart

    turned = np.eye(4)
    turned[:3, :3] = [[0.36, 0.48, -0.8], [-0.8, 0.6, 0.0], [0.48, 0.64, 0.6]]
    turned[:3, 3] = 1000, 2000, 3000
    assert scale_apart(None) == (1.0, None)
    plain = turned.astype(np.float32).astype(float).ravel().tolist()
    assert scale_apart(plain) == (1.0, plain)
    for sign in (1.0, -1.0):  # -1 mirrors
        moved = turned @ np.diag([25.4 * sign, 25.4, 25.4, 1.0])
        scale, rigid = scale_apart(moved.astype(np.float32).astype(float).ravel().tolist())
        assert scale == 25.4 and np.allclose(np.reshape(rigid, (4, 4)), turned @ np.diag([sign, 1, 1, 1]), atol=1e-7)


# -- names ------------------------------------------------------------------------------------------- #
def _written_names(out) -> list[str]:
    """The names of the solids themselves: a CAD kernel gives those of their products."""
    return sorted(re.findall(r"MANIFOLD_SOLID_BREP\('([^']*)'", out.read_text()))


@pytest.mark.parametrize("place", [True, False], ids=["placed", "at-the-origin"])
def test_a_solid_whose_product_has_no_name_keeps_its_own(convert, place):
    f = StepFile()
    mm = f.context("mm")
    whole = f.product("whole", f.representation([], mm, "")) if place else None
    boxes = [f.solid(name, f.box((100, 200, 300), (x, 0, 0))) for name, x in (("left", 0), ("right", 500))]
    parts = [f.product("", f.representation(boxes, mm))]
    parts.append(f.product("named", f.representation([f.solid("other", f.box((100, 200, 300), (0, 500, 0)))], mm)))
    for part in parts if place else ():
        f.place(part, whole, (1000, 0, 0))

    out, _ = convert(f)

    names = _written_names(out)
    assert names[0] == "left" and names[2] == "right" and names[1] in ("named", "other") and len(names) == 3


@pytest.mark.parametrize("reader", ["auto", "native", "stream", "tolerant"])
def test_every_reader_names_a_solid_of_a_product_without_a_name(tmp_path, reader):
    import ada

    f = StepFile()
    mm = f.context("mm")
    f.product("", f.representation([f.solid("own", f.box((100, 200, 300)))], mm))
    f.product("part", f.representation([f.solid("own", f.box((100, 200, 300), (500, 0, 0)))], mm))
    found = [str(g.id) for g in ada.iter_from_step(f.write(tmp_path / "in.stp"), reader=reader)]
    assert found == ["own", "part"]


# -- the same from IFC ------------------------------------------------------------------------------ #
def _ifc_of_a_surface(path, model: str, open_: bool):
    """An IFC file of one box as an ``IfcShellBasedSurfaceModel`` or an ``IfcFaceBasedSurfaceModel``."""
    import ada
    from ada.geom import Geometry

    from .box_with_more import box_faces

    shape = ada.Shape("s", Geometry("s", box_faces(open_)), color=(0.8, 0.2, 0.1))
    (ada.Assembly("a") / (ada.Part("p") / shape)).to_ifc(path)
    text = path.read_text()  # adapy's writer states the faces as those of a solid
    solid = re.search(r"IfcAdvancedBrep\((#\d+)\)", text, re.I)
    if model == "IfcShellBasedSurfaceModel":
        shell = "IfcOpenShell" if open_ else "IfcClosedShell"
    else:
        shell = "IfcConnectedFaceSet"
    text = re.sub(rf"({solid[1]}\s*=\s*)Ifc\w+Shell", rf"\1{shell}", text, flags=re.I)
    text = text.replace(solid[0], f"{model}(({solid[1]}))").replace("'AdvancedBrep'", "'SurfaceModel'")
    path.write_text(text)
    return path


@needs_adacpp
@pytest.mark.parametrize("model", ["IfcShellBasedSurfaceModel", "IfcFaceBasedSurfaceModel"])
@pytest.mark.parametrize("way", ["server", "python"])
def test_an_open_surface_from_ifc(pinned_backend, tmp_path, way, model):
    from ada.comms.rest.converters.mesh_step import _via_ada_to_step

    src, out = _ifc_of_a_surface(tmp_path / "in.ifc", model, True), tmp_path / "out.stp"
    if way == "server":
        made = step_stream._via_ifc_to_step(src, lambda *_: None)
    else:
        made = _via_ada_to_step(src, ".ifc", lambda *_: None)
    shutil.move(made, out)

    assert_bodies(out, pinned_backend, [block("s", (1, 2, 3), open_=True)])
    assert statements(out, "MANIFOLD_SOLID_BREP") == 0 and statements(out, "OPEN_SHELL") == 1


@pytest.mark.parametrize("model", ["IfcShellBasedSurfaceModel", "IfcFaceBasedSurfaceModel"])
def test_a_closed_surface_from_ifc_that_becomes_a_solid_is_reported(tmp_path, model):
    from ada.cadit.step._native_audit import native_ifc_to_step_fault
    from ada.cadit.step.native_ifc_to_step import native_ifc_to_step

    if native_ifc_to_step_fault():
        pytest.skip("this adacpp's IFC to STEP writer is not used")
    out = tmp_path / "out.stp"
    with conversion_report.collect() as report:
        native_ifc_to_step(_ifc_of_a_surface(tmp_path / "in.ifc", model, False), out)
    changed = {(f.kind, f.keyword): f.count for f in report.findings} == {("approximated", "surface model"): 1}
    assert statements(out, "MANIFOLD_SOLID_BREP") == changed
