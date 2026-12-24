"""Members to STEP and back: descriptions in the file, from the source model, and from the faces alone."""

from __future__ import annotations

import json
import math
import re
import tracemalloc

import numpy as np
import pytest

from ada.cad import available_backends
from ada.cad.step_members import (
    StepText,
    step_string,
    step_text,
    with_members,
    with_solid_names,
    with_written_names,
)
from ada.fem.hexpipe.cli import main
from ada.fem.hexpipe.extract.body import (
    NotRecognised,
    built_solids,
    compare_solids,
    plate_of_solid,
    sweep_of_solid,
)
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.input.step_model import read_model, write_model
from ada.fem.hexpipe.models import PlateSpec, SolidSpec
from ada.fem.hexpipe.report.step import export_bodies_step
from ada.geom.booleans import BoolOpEnum


@pytest.fixture(scope="module")
def kernel():
    if "adacpp" not in [b.value for b in available_backends()]:
        pytest.skip("adacpp is not installed")
    return Kernel("adacpp")


#: Far from the origin, as a part of a large plant is.
FAR = np.array([1000.0, -400.0, 250.0])


def _prism(kernel, points, along):
    bk = kernel.backend
    loop = [tuple(map(float, p)) for p in points]
    return bk.extrude(bk.face_from_loops([[(loop[i], loop[(i + 1) % len(loop)]) for i in range(len(loop))]]), along)


def _block(kernel, low, high):
    (x0, y0, z0), (x1, y1, z1) = low, high
    base = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0)]
    return _prism(kernel, base, np.array([0.0, 0.0, z1 - z0]))


def _cut(kernel, body, tool):
    return kernel.backend.solids(kernel.backend.boolean(BoolOpEnum.DIFFERENCE, body, tool))[0]


def _circle(x, y, r):
    at = [(x + r * math.cos(a), y + r * math.sin(a)) for a in (0.0, 2 * math.pi / 3, 4 * math.pi / 3)]
    return tuple(c for p in at for c in (p, (x, y, -r)))


def _tilted():
    """A frame that is parallel to no axis."""
    n = np.array([0.3, -0.5, 0.81])
    n /= np.linalg.norm(n)
    x = np.cross([0.0, 0.0, 1.0], n)
    return n, x / np.linalg.norm(x)


def _plates(kernel) -> list[PlateSpec]:
    n, x = _tilted()
    flat = dict(xdir=(1.0, 0.0, 0.0), normal=(0.0, 0.0, 1.0))
    # a bevel on one edge: 10 mm of the 20 mm thickness left at the edge
    o = FAR + [0.0, 0.0, 1.0]
    wedge = [o + p for p in ([0.94, -0.1, 0.03], [1.1, -0.1, 0.03], [1.1, -0.1, 0.003], [0.98, -0.1, 0.02 - 0.0066])]
    bevel = kernel.backend.serialize(_prism(kernel, wedge, np.array([0.0, 0.8, 0.0])))
    return [
        PlateSpec(
            "model_deck",
            tuple(FAR),
            thickness=0.03,
            corners=((0, 0), (1.2, 0), (1.2, 0.8, 0.1), (0, 0.8)),
            holes=(_circle(0.4, 0.4, 0.06),),
            metadata={"type": "Plate", "guid": "deck-guid", "source_name": "model_deck"},
            **flat,
        ),
        PlateSpec(
            "model_bevel",
            tuple(o),
            thickness=0.02,
            corners=((0, 0), (1, 0), (1, 0.5), (0, 0.5)),
            cutters=(bevel,),
            **flat,
        ),
        PlateSpec(
            "model_tilted",
            tuple(FAR + [3.0, 0.0, 0.0]),
            tuple(x),
            tuple(n),
            0.025,
            (
                (0, 0),
                (0.7, 0),
                (0.7, 0.3),
                (0.45, 0.3),
                (0.35, 0.3, -0.1),
                (0.35, 0.2),
                (0.35, 0.3, -0.1),
                (0.25, 0.3),
                (0, 0.3),
            ),
        ),
    ]


def _beam(kernel):
    """An I-section 2 m long with a notch cut out of one end's top flange and web, and a bolt-size hole."""
    h, b, tf, tw = 0.3, 0.2, 0.015, 0.01
    half = [(-b / 2, 0), (b / 2, 0), (b / 2, tf), (tw / 2, tf), (tw / 2, h - tf), (b / 2, h - tf), (b / 2, h)]
    ring = half + [(-y, z) for y, z in reversed(half) if (-y, z) not in half]
    ring = [p for i, p in enumerate(ring) if p != ring[i - 1]]
    at = FAR + [0.0, 5.0, 0.0]
    body = _prism(kernel, [at + [0.0, y, z] for y, z in ring], np.array([2.0, 0.0, 0.0]))
    return _cut(kernel, body, _block(kernel, at + [1.8, -0.2, 0.2], at + [2.1, 0.2, 0.4]))


@pytest.fixture(scope="module")
def model(kernel):
    beam = SolidSpec(
        "model_beam", kernel.backend.serialize(_beam(kernel)), metadata={"type": "Beam", "guid": "beam-guid"}
    )
    return _plates(kernel), [beam]


@pytest.fixture(scope="module")
def written(kernel, model, tmp_path_factory):
    path = tmp_path_factory.mktemp("step_model") / "model.step"
    rec = write_model(kernel, *model, path)
    assert rec["ok"] and rec["products"] == rec["members"] == 4 and not rec["failed"]
    return path


def _elsewhere(kernel, bodies: dict, path):
    """``{name: solid}`` as a CAD program writes them: millimetres, names, no member data."""
    names = list(bodies)
    mm = np.diag([1000.0, 1000.0, 1000.0, 1.0])
    shapes = [kernel.backend.transform(bodies[n], mm) for n in names]
    kernel.backend.write_step(shapes, names, [(0.5, 0.5, 0.5)] * len(names), str(path), unit="mm", schema="AP214")
    return path


def _solids(kernel, model) -> dict:
    plates, solids = model
    out = {p.name: built_solids(kernel, p)[0] for p in plates}
    for s in solids:
        out[s.name] = kernel.backend.solids(kernel.backend.deserialize_brep(s.brep))[0]
    return out


def test_member_data_brings_every_member_back_as_it_was(kernel, model, written):
    back = read_model(kernel, written)
    assert back.plates == model[0]
    assert [r["how"] for r in back.rows] == ["member data in the file"] * 4
    (beam,) = back.solids
    assert (beam.name, beam.metadata["type"], beam.metadata["guid"]) == ("model_beam", "Beam", "beam-guid")
    assert beam.sweep_dir is None  # as it was given
    assert not back.missing and not back.warnings and not back.report()["edited"]


def test_the_file_says_what_each_body_is(written):
    step = StepText(written.read_text(encoding="utf-8"))
    deck = next(m for m in step.members() if m["name"] == "model_deck")
    assert (deck["product"], deck["kind"], deck["type"], deck["id"]) == ("model_deck", "plate", "Plate", "deck-guid")
    assert float(deck["thickness [m]"]) == 0.03
    assert sorted(s.names for s in step.solids()) == [
        ("model_beam",),
        ("model_bevel",),
        ("model_deck",),
        ("model_tilted",),
    ]


def test_without_member_data_the_source_model_is_matched_by_name(kernel, model, tmp_path):
    path = _elsewhere(kernel, _solids(kernel, model), tmp_path / "back.step")
    back = read_model(kernel, path, model)
    assert back.plates == model[0]
    assert {r["how"] for r in back.rows} == {"source model"}
    assert [s.name for s in back.solids] == ["model_beam"]


def test_a_solid_that_is_not_what_its_member_data_was_written_with_is_read_from_its_faces(kernel, model, tmp_path):
    given = model[1][0]
    at = FAR + [0.0, 5.0, 0.0]
    opened = _cut(kernel, _beam(kernel), _block(kernel, at + [0.8, -0.1, 0.1], at + [1.0, 0.1, 0.2]))
    path = tmp_path / "beam.step"
    write_model(kernel, [], [given], path)
    text, stale = path.read_text(encoding="utf-8"), tmp_path / "stale.step"
    write_model(kernel, [], [given.replace(brep=kernel.backend.serialize(opened))], stale)
    said = next(m for m in StepText(text).members())["volume [m3]"]
    now = next(m for m in StepText(stale.read_text(encoding="utf-8")).members())["volume [m3]"]
    stale.write_text(stale.read_text(encoding="utf-8").replace(now, said), encoding="utf-8")
    back = read_model(kernel, stale)
    (beam,) = back.solids
    assert back.rows[0]["edited"] and beam.metadata["edited_in_step"] and beam.metadata["guid"] == "beam-guid"
    assert np.allclose(np.abs(beam.sweep_dir), (1, 0, 0), atol=1e-9)


def test_short_and_changed_names_find_their_member(kernel, model, tmp_path):
    solids = _solids(kernel, model)
    named = {"deck": solids["model_deck"], "Something else": solids["model_bevel"], "model_beam": solids["model_beam"]}
    back = read_model(kernel, _elsewhere(kernel, named, tmp_path / "back.step"), model)
    assert back.plates == model[0][:2]
    assert back.missing == ["model_tilted"]


def test_an_edited_member_comes_in_as_edited(kernel, model, tmp_path):
    """The name still finds the description, which no longer builds the body: it must not be used."""
    solids = _solids(kernel, model)
    drilled = PlateSpec.from_dict(
        {**model[0][0].to_dict(), "holes": [_circle(0.4, 0.4, 0.06), _circle(0.8, 0.3, 0.03)]}
    )
    solids["model_deck"] = built_solids(kernel, drilled)[0]
    solids["new plate"] = _block(kernel, FAR + [0.1, 0.1, 0.03], FAR + [0.12, 0.5, 0.2])
    back = read_model(kernel, _elsewhere(kernel, solids, tmp_path / "back.step"), model)
    rows = {r["name"]: r for r in back.rows}
    plates = {p.name: p for p in back.plates}
    assert rows["model_deck"]["edited"] and "volume differs" in rows["model_deck"]["why"]
    deck = plates["model_deck"]
    assert len(deck.holes) == 2 and deck.metadata["guid"] == "deck-guid" and deck.metadata["edited_in_step"]
    assert compare_solids(kernel, solids["model_deck"], built_solids(kernel, deck)[0]).ok
    assert not rows["new plate"]["edited"] and plates["new plate"].thickness == pytest.approx(0.02, abs=1e-9)
    assert not rows["model_bevel"]["edited"]


def test_member_data_that_does_not_fit_its_body_is_refused(kernel, model, tmp_path):
    thicker = model[0][0].replace(thickness=0.031)
    path = tmp_path / "stale.step"
    brep = kernel.backend.serialize(built_solids(kernel, model[0][0])[0])
    export_bodies_step(kernel, {thicker.name: brep}, path, names_mode="full", members={thicker.name: thicker})
    back = read_model(kernel, path)
    assert back.rows[0]["edited"] and back.rows[0]["how"] == "recognised"
    assert back.plates[0].thickness == pytest.approx(0.03, abs=1e-9)


@pytest.mark.parametrize("k", [0, 1, 2])
def test_a_plate_is_recognised_from_its_faces(kernel, model, k):
    given = model[0][k]
    body = built_solids(kernel, given)[0]
    plate, fit = plate_of_solid(kernel, body, "found")
    assert fit.ok and fit.deviation <= 1e-6 and abs(fit.volume_delta) < 1e-10
    assert plate.thickness == pytest.approx(given.thickness, abs=1e-9)
    assert abs(np.dot(plate.normal, given.normal)) == pytest.approx(1.0, abs=1e-9)
    assert (len(plate.holes), len(plate.cutters)) == (len(given.holes), len(given.cutters))

    # arcs are the body's own circles, none of them a chain of chords
    def radii(spec):
        return sorted({round(abs(c[2]), 9) for lp in (spec.corners, *spec.holes) for c in lp if len(c) == 3})

    assert radii(plate) == radii(given)


def test_edges_shorter_than_the_partition_keeps_become_cuts(kernel):
    """The builder merges an outline edge under 20 mm: a small chamfer must survive as a cut."""
    body = _prism(kernel, [(0, 0, 0), (0.5, 0, 0), (0.5, 0.39, 0), (0.49, 0.4, 0), (0, 0.4, 0)], np.array([0, 0, 0.02]))
    plate, fit = plate_of_solid(kernel, body, "chamfered")
    assert fit.ok and len(plate.corners) == 4 and len(plate.cutters) == 1


def test_a_beam_is_no_plate_and_has_its_sweep_direction(kernel):
    beam = _beam(kernel)
    with pytest.raises(NotRecognised):
        plate_of_solid(kernel, beam, "beam")
    direction, fill = sweep_of_solid(kernel, beam)
    assert np.allclose(np.abs(direction), (1, 0, 0), atol=1e-9)
    assert 0.9 < fill < 1.0  # the notch is missing from the profile's prism


def test_a_body_that_is_neither_stays_a_solid_and_says_why(kernel, tmp_path):
    wedge = _prism(kernel, [(0, 0, 0), (1, 0, 0), (0, 0, 1)], np.array([0.1, 0.9, 0.2]))
    tip = _cut(
        kernel, wedge, _prism(kernel, [(-1, 0.1, -1), (2, 0.3, -1), (2, 0.0, 3), (-1, -0.2, 3)], np.array([0, -3, 0]))
    )
    back = read_model(kernel, _elsewhere(kernel, {"lump": tip}, tmp_path / "lump.step"))
    assert not back.plates and back.solids[0].name == "lump"
    assert back.report()["plain_solids"][0]["why"].startswith("no plate: ")


class _Unify:
    """A backend whose ``unify_coplanar_faces`` changes the shape it is given, as the kernel's can, and gives a
    shape of the tolerance ``after``. A shape is ``[tolerance]``."""

    def __init__(self, after):
        self.after = after

    def serialize(self, shape):
        return json.dumps(shape)

    def deserialize_brep(self, text):
        return json.loads(text)

    def max_tolerance(self, shape):
        return shape[0]

    def unify_coplanar_faces(self, shape):
        shape[0] = 1.0
        return [self.after]


def test_merging_faces_leaves_the_body_alone_and_refuses_a_grown_tolerance():
    body = [1e-6]
    assert Kernel(_Unify(2e-6)).unified_faces(body) == [2e-6]
    with pytest.raises(ValueError, match="raised the tolerance"):
        Kernel(_Unify(0.6)).unified_faces(body)
    assert body == [1e-6]


def test_step_strings_go_both_ways():
    text = "it's 5\\6 \u00d8 \u2205 caf\u00e9"
    coded = step_string(text)
    assert coded.isascii() and step_text(coded[1:-1]) == text
    assert step_text("a\\X\\D8b") == "a\u00d8b"


@pytest.mark.parametrize(
    "raw, name",
    [
        (b"pl\xe5te", "pl\u00e5te"),  # Latin-1
        (b"pl\xc3\r\n\xa5te", "pl\u00e5te"),  # UTF-8, the line broken inside a character
        (b"\xe5 pl\xc3\xa5te", "\u00e5 pl\u00e5te"),
    ],
)
def test_a_name_with_a_byte_that_is_no_utf8_is_written_readable(kernel, tmp_path, raw, name):
    out = tmp_path / "b.step"
    kernel.backend.write_step([_block(kernel, (0, 0, 0), (1, 1, 1))], ["XX"], [(0.5, 0.5, 0.5)], str(out))
    data = out.read_bytes().replace(b"PRODUCT('XX','XX'", b"PRODUCT('" + raw + b"','" + raw + b"'")
    text = re.sub(r"(MANIFOLD_SOLID_BREP\()'XX'", r"\1''", data.decode("utf-8", errors="surrogateescape"))
    (product,) = {s.product for s in StepText(text).solids()}
    written = with_members(with_solid_names(text), {product: {"name": product}})
    back = StepText(written)
    assert [back.string(i) for i in back.of("MANIFOLD_SOLID_BREP")] == [name]
    assert [m["name"] for m in back.members()] == [name]
    shapes = kernel.backend.read_step_shapes(written.encode("utf-8", errors="surrogateescape"), "M")
    assert sum(len(kernel.backend.solids(s.shape)) for s in shapes) >= 1


def test_a_surrogate_that_stands_for_no_byte_is_written_as_the_replacement_character():
    assert step_text(step_string("a\ud800b")[1:-1]) == "a\ufffdb"


def _faces_text(n: int) -> str:
    """A body named only as a product, its member data, a surface written as several entities in one and ``n`` faces
    with a 2D curve each, as statements only."""
    head = """DATA;
#1 = PRODUCT('deck','deck','',(#9));
#2 = PRODUCT_DEFINITION_FORMATION('','',#1);
#3 = PRODUCT_DEFINITION('design','',#2,#9);
#4 = PRODUCT_DEFINITION_SHAPE('','',#3);
#5 = ADVANCED_BREP_SHAPE_REPRESENTATION('',(#7),#8);
#6 = SHAPE_DEFINITION_REPRESENTATION(#4,#5);
#7 = MANIFOLD_SOLID_BREP('',#10);
#8 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3) REPRESENTATION_CONTEXT('a;b','3D') );
#9 = PRODUCT_CONTEXT('',#8,'mechanical');
#10 = CLOSED_SHELL('',(#100));
#11 = ( BOUNDED_SURFACE() B_SPLINE_SURFACE(1,1,((#100)),.UNSPECIFIED.,.F.,.F.,.F.)
  GEOMETRIC_REPRESENTATION_ITEM() REPRESENTATION_ITEM('') SURFACE() );
"""
    face = """#%d = CARTESIAN_POINT('it''s; one',(%d.25,0.,1.));
#%d = ADVANCED_FACE('',(#%d),#11,.T.);
#%d = DEFINITIONAL_REPRESENTATION('',(#%d),#%d);
#%d = ( GEOMETRIC_REPRESENTATION_CONTEXT(2) PARAMETRIC_REPRESENTATION_CONTEXT() REPRESENTATION_CONTEXT('2D','') );
"""
    faces = [face % (i, i, i + 1, i, i + 2, i, i + 3, i + 3) for i in range(100, 100 + 4 * n, 4)]
    return head + "".join(faces) + "ENDSEC;\nEND-ISO-10303-21;\n"


def test_only_the_statements_about_the_bodies_are_kept():
    text = with_members(_faces_text(500), {"deck": {"name": "deck", "spec": {"a": 1}}})
    step = StepText(text)
    assert len(step.body) < 25
    assert step.last_id > 2000  # new statements are numbered on from all of them
    assert [(s.product, s.faces) for s in step.solids()] == [("deck", 1)]
    assert [(m["product"], m["spec"]) for m in step.members()] == [("deck", {"a": 1})]
    assert all(text[a:b].startswith(f"#{i} = ") and text[a:b].endswith(";") for i, (a, b) in step.span.items())


@pytest.mark.parametrize(
    "work, texts",
    [
        (StepText, 0),
        (with_solid_names, 2),  # the result, and what it is joined from
        (lambda text: with_members(text, {"deck": {"name": "deck"}}), 2),
    ],
    ids=["read", "solid names", "members"],
)
def test_a_step_text_is_not_held_in_pieces(work, texts):
    """Each statement as a string with its references is several times the text."""
    text = _faces_text(8000)
    tracemalloc.start()
    try:
        done = work(text)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert done is not text
    assert peak < (texts + 0.5) * len(text)


def test_only_names_the_writer_got_wrong_are_corrected():
    def written(name):
        return name.encode("utf-8").decode("latin-1")

    asked = ["deck", "pl\u00e5te", "\u677f's"]
    text = "HEADER;\n'pl\u00c3\u00a5te'\nDATA;\n#1 = PRODUCT('deck','it''s');\n#2 = PRODUCT('%s','%s');\n#3 = PRODUCT('%s');\n"
    text %= (written(asked[1]), "caf\u00e9", written(asked[2]).replace("'", "''"))
    assert with_written_names(text, ["deck", "it's"]) is text
    fixed = with_written_names(text, asked)
    assert fixed == text[: text.index("#2")] + (
        f"#2 = PRODUCT({step_string(asked[1])},'caf\u00e9');\n#3 = PRODUCT({step_string(asked[2])});\n"
    )


def test_cli_exports_and_reads_step(kernel, model, tmp_path, capsys):
    plates = model[0][:1]
    specs, step = tmp_path / "specs.json", tmp_path / "out.step"
    specs.write_text(json.dumps({"plates": [p.to_dict() for p in plates], "solids": []}), encoding="utf-8")
    assert main(["--specs", str(specs), "--export-step", str(step)]) == 0
    assert step.is_file()
    bare = _elsewhere(kernel, {"model_deck": built_solids(kernel, plates[0])[0]}, tmp_path / "bare.step")
    args = ["--step", str(bare), "--source", str(step), "--no-mesh", "--procs", "1", "--out", str(tmp_path / "o")]
    capsys.readouterr()
    assert main(args) == 0
    summary = capsys.readouterr().out
    assert '"source model": 1' in summary
    report = json.loads((tmp_path / "o" / "run.step_input.json").read_text(encoding="utf-8"))
    assert report["rows"][0]["name"] == "model_deck"
    with pytest.raises(SystemExit):
        main(["--specs", str(specs), "--source", str(step)])
