"""Cross-format visual-parity validation (ada.cadit.visual_parity).

The same model exported to structure-preserving formats (IFC / Genie XML / STEP)
and reloaded must show the same number of visualized elements. These tests run
purely in-process (no audit stack) on a known-good 4-object assembly.
"""

from pathlib import Path

import pytest
import trimesh

import ada
from ada import Beam, Plate, Section
from ada.cadit import visual_parity
from ada.cadit.visual_parity import (
    ParityResult,
    cross_format_parity,
    visualized_element_count,
)


def _model():
    # A 4-object mix incl. a cylindrical tube — the STEP round-trip reconstructs
    # analytic curved AdvancedFaces, which both OCC and ada-cpp (>=0.7.0, cylindrical/
    # conical/toroidal builders) now build, so parity holds under either backend.
    tub = Beam("tub", (0, 0, 0), (0, 0, 3), Section("tub", from_str="TUB300x20"))
    box = Beam("box", (1, 0, 0), (1, 0, 3), Section("box", from_str="BOX400x400x20x20"))
    ipe = Beam("ipe", (2, 0, 0), (6, 0, 0), Section("ipe", from_str="IPE300"))
    pl = Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02)
    return ada.Assembly("m") / (ada.Part("pp") / [tub, box, ipe, pl])


def test_parity_consistent_on_good_model():
    r = cross_format_parity(_model())

    assert isinstance(r, ParityResult)
    assert r.expected == 4
    assert r.counts["ifc"] == r.counts["xml"] == r.counts["step"] == 4
    assert r.errors == {}
    assert r.mismatches == {}
    assert r.consistent is True


def test_parity_flags_dropped_element(monkeypatch):
    # Wrap the IFC reader so it drops one part on reload -> a real divergence the
    # parity check must catch (deterministic, no dependency on a real converter bug).
    writer, reader, suffix = visual_parity._FORMAT_IO["ifc"]

    def _lossy_reader(path):
        a = reader(path)
        part = next(iter(a.parts.values()))
        # remove one physical object from the loaded model
        victim = next(iter(part.plates))
        part.plates.remove(victim)
        return a

    monkeypatch.setitem(visual_parity._FORMAT_IO, "ifc", (writer, _lossy_reader, suffix))

    r = cross_format_parity(_model(), formats=("ifc", "xml", "step"))

    assert r.consistent is False
    assert r.mismatches.get("ifc") == 3
    # the other formats are unaffected
    assert r.counts["xml"] == 4
    assert r.counts["step"] == 4


def test_parity_records_reader_errors(monkeypatch):
    writer, reader, suffix = visual_parity._FORMAT_IO["xml"]

    def _boom_reader(path):
        raise RuntimeError("synthetic reader failure")

    monkeypatch.setitem(visual_parity._FORMAT_IO, "xml", (writer, _boom_reader, suffix))

    r = cross_format_parity(_model(), formats=("ifc", "xml", "step"))

    assert "xml" in r.errors
    assert "synthetic reader failure" in r.errors["xml"]
    assert r.consistent is False
    # other formats still produce counts despite the one failure
    assert r.counts["ifc"] == 4
    assert r.counts["step"] == 4


def test_visualized_element_count_excludes_placeholder():
    scene = trimesh.Scene()
    scene.add_geometry(trimesh.creation.box((1, 1, 1)), node_name="real")
    scene.add_geometry(trimesh.PointCloud([[0, 0, 0]]), node_name="empty")

    assert visualized_element_count(scene) == 1


def test_parity_for_source_file_fem_offline_geometry(tmp_path):
    """The offline FEM parity fallback derives the PRODUCTION outputs (analytic
    cylinder for step/ifc/xml, to_gltf for glb) and compares the geometry invariant
    — NOT the retired merge_strategy=None + entity-count design. A clean plate-only
    FEM source round-trips consistently: every format spans the same bounding box.

    (The counts are now per-format ``{"area","bbox","tris"}`` geometry measures, so
    the old ``counts[ifc] == counts[step]`` entity-count assertion is gone — the
    formats use different dimensional representations, e.g. STEP emits a plate as a
    mid-surface while Genie-XML emits it as a thin solid, so their areas legitimately
    differ while the geometry is the same.)"""
    inp = _fem_plate_inp(tmp_path)
    r = visual_parity.parity_for_source_file(inp)
    assert r.errors == {}
    assert r.consistent is True
    # bbox agrees across the produced formats (the representation-independent gate)
    bboxes = [m["bbox"] for m in r.counts.values()]
    assert max(bboxes) - min(bboxes) < 0.02 * max(bboxes)


def test_parity_skips_xml_for_generic_solid_source():
    """A source made of generic solids (no Beam/Plate) can't round-trip through
    Genie XML — it carries only structural concepts. Parity must SKIP xml (a
    permanent format limit, not a converter fault) and stay consistent on the
    formats that can carry solids."""
    box = ada.PrimBox("b", (0, 0, 0), (1, 1, 1))
    asm = ada.Assembly("m") / (ada.Part("p") / box)

    r = cross_format_parity(asm, ("ifc", "xml", "step"))

    assert "xml" in r.skipped
    assert "xml" not in r.counts and "xml" not in r.mismatches
    assert r.counts["ifc"] == r.counts["step"] == r.expected
    assert r.consistent is True


def test_parity_for_step_file_uses_writer_counts(tmp_path):
    """The STEP fast-path counts placed instances from the streaming writers'
    own emission (no re-parse of the multi-GB outputs). A clean STEP source must
    round-trip consistently and skip xml (raw B-rep has no Genie concept)."""
    from ada.cadit.visual_parity import parity_for_step_file

    src = tmp_path / "boxes.step"
    (ada.Assembly("m") / (ada.Part("p") / [ada.PrimBox("b1", (0, 0, 0), (1, 1, 1))])).to_stp(src)

    r = parity_for_step_file(src, ("ifc", "xml", "step"))

    assert r.expected >= 1  # source instance count, from the writers' parse
    assert r.counts["source"] == r.expected
    assert r.counts["step"] == r.expected  # nothing dropped by the STEP re-emit
    assert r.counts["ifc"] == r.expected  # nor by the IFC emit
    assert "xml" in r.skipped
    assert r.consistent is True


def test_parity_for_step_file_flags_a_dropped_solid(tmp_path, monkeypatch):
    """When the IFC writer drops a solid (emits fewer instances than it saw), parity
    must flag ifc as a mismatch — the drop is detected from the writer's own
    instances/total_instances split, no output re-scan."""
    from ada.cadit import visual_parity as vp

    src = tmp_path / "one.step"
    (ada.Assembly("m") / (ada.Part("p") / [ada.PrimBox("b1", (0, 0, 0), (1, 1, 1))])).to_stp(src)

    def _drop_ifc(path, out_path, **_kw):
        # A writer that saw 1 instance but emitted 0 (unsupported geometry dropped).
        open(out_path, "w").close()
        return {"emitted": 0, "skipped": 1, "total": 1, "instances": 0, "total_instances": 1, "reasons": {}}

    # Force the per-writer path (the native step_parity fast-path would bypass the writers),
    # then patch the source module — parity_for_step_file imports the writer locally each call,
    # so the `from ... import` re-binds from there at call time.
    monkeypatch.setattr(vp, "_native_step_parity", lambda *a, **k: None)
    monkeypatch.setattr("ada.cadit.step.write.stream_step_to_ifc.stream_step_to_ifc", _drop_ifc)

    r = vp.parity_for_step_file(src, ("ifc", "step"))

    assert r.counts["ifc"] == 0
    assert r.expected >= 1
    assert "ifc" in r.mismatches
    assert r.consistent is False


def _has_step_parity() -> bool:
    try:
        import adacpp

        from ada.cadit.step.read.native_reader import native_adacpp_step_available

        return native_adacpp_step_available() and hasattr(adacpp.cad, "step_parity")
    except Exception:
        return False


@pytest.mark.adacpp  # needs the adacpp kernel; deselected where it is absent
@pytest.mark.skipif(not _has_step_parity(), reason="adacpp.cad.step_parity unavailable (pre-branch / no overlay)")
def test_native_step_parity_single_parse_matches(tmp_path):
    """The native single-parse fan-out (adacpp.cad.step_parity) returns a consistent
    ParityResult on a clean STEP source: source == ifc == step instance counts, xml skipped."""
    from ada.cadit.visual_parity import _native_step_parity

    src = tmp_path / "boxes.step"
    (ada.Assembly("m") / (ada.Part("p") / [ada.PrimBox("b1", (0, 0, 0), (1, 1, 1))])).to_stp(src)

    r = _native_step_parity(src, ("ifc", "xml", "step"))
    assert r is not None  # the verb is present (guarded by the skipif)
    assert r.expected >= 1
    assert r.counts["source"] == r.counts["ifc"] == r.counts["step"] == r.expected
    assert "xml" in r.skipped
    assert r.consistent is True


def _fem_plate_inp(tmp_path):
    """Write a small plate-only FEM to Abaqus .inp and return its path. Plate-only
    (no line beams) so every produced format — including the STEP stream writer —
    carries the geometry, giving a clean cross-format consistency baseline."""
    import glob

    pl = Plate("P", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02)
    part = ada.Part("pp")
    part.fem = pl.to_fem_obj(0.5, "shell")
    (ada.Assembly("A") / part).to_fem("m", "abaqus", scratch_dir=str(tmp_path), overwrite=True)
    return glob.glob(str(tmp_path / "**" / "*.inp"), recursive=True)[0]


# ── Geometry-invariant parity over produced files ───────────────────────────
#
# These pin the verdict logic deterministically by feeding crafted geometry
# measures (no heavy tessellation), then a couple of real-file smoke tests.


def _gm(area, bbox, tris=100, empty=False):
    from ada.cadit.visual_parity import _GeomMeasure

    return _GeomMeasure(area=area, bbox=bbox, tris=tris, empty=empty)


def _run_verdict(monkeypatch, measures):
    """Run parity_from_produced_files with _measure_produced_file stubbed to return
    ``measures`` (a {fmt: _GeomMeasure} map)."""
    from ada.cadit import visual_parity as vp

    monkeypatch.setattr(vp, "_measure_produced_file", lambda fmt, path: measures[fmt])
    produced = {fmt: Path(f"produced.{fmt}") for fmt in measures}
    return vp.parity_from_produced_files("m.fem", produced)


def test_produced_verdict_consistent_across_representations(monkeypatch):
    """The KEY design property: absolute AREA legitimately differs across formats
    that use different dimensional representations (STEP mid-surface = 2, Genie-XML
    thin solid = 4.12, glb mesh = 2) yet the model is identical. The bbox is the
    same for all, and the area floor sits well below the ~0.5 solid-vs-surface
    ratio — so this must NOT flag a mismatch."""
    r = _run_verdict(
        monkeypatch,
        {"step": _gm(2.0, 5.0, 2), "ifc": _gm(2.0, 5.0, 2), "xml": _gm(4.12, 5.0, 12), "glb": _gm(2.0, 5.0, 16)},
    )
    assert r.consistent is True
    assert r.mismatches == {} and r.errors == {}
    # counts carry the per-format geometry measure, not an entity count
    assert r.counts["xml"] == {"area": 4.12, "bbox": 5.0, "tris": 12}


def test_produced_verdict_flags_shrunk_bbox(monkeypatch):
    """A concept format that dropped a solid/region shrinks its bounding box — the
    strict gate among step/ifc/xml flags it."""
    r = _run_verdict(
        monkeypatch,
        {"ifc": _gm(10.0, 10.0), "step": _gm(8.0, 8.0), "glb": _gm(6.0, 10.0)},  # step bbox -20%
    )
    assert r.consistent is False
    assert "step" in r.mismatches and "bbox" in r.mismatches["step"]
    assert "ifc" not in r.mismatches and "glb" not in r.mismatches


def test_produced_verdict_fem_glb_beam_lines_are_not_a_drop(monkeypatch):
    """The FEM glb draws beams as lines at the node line, while step/ifc/xml sweep the
    section and apply eccentricity offsets, so the mesh spans less than the concepts
    (-2.5 % .. -18 % on the repo's beam decks) without anything being dropped."""
    r = _run_verdict(
        monkeypatch,
        {"ifc": _gm(360.9, 16.41), "step": _gm(361.5, 16.41), "xml": _gm(461.7, 16.41), "glb": _gm(100.0, 15.0)},
    )
    assert r.consistent is True, r.mismatches


def test_produced_verdict_fem_solids_in_mesh_only_are_not_a_drop(monkeypatch):
    """A deck mixing shells/beams with solid elements: the glb carries the solid
    region, the concept formats (shells/beams only) legitimately do not, so their
    extent is far below the mesh's. Not a concept-format drop."""
    r = _run_verdict(
        monkeypatch,
        {"ifc": _gm(12.75, 4.52), "step": _gm(12.83, 4.52), "xml": _gm(20.87, 4.52), "glb": _gm(3184.0, 16.76)},
    )
    assert r.consistent is True, r.mismatches


def test_produced_verdict_flags_gross_glb_drop(monkeypatch):
    """A glb spanning under half the concept extent lost most of the model."""
    r = _run_verdict(
        monkeypatch,
        {"ifc": _gm(10.0, 10.0), "step": _gm(10.0, 10.0), "glb": _gm(2.0, 4.0)},
    )
    assert r.consistent is False
    assert "glb" in r.mismatches and "bbox" in r.mismatches["glb"]


def _write_fem_glb_stub(path, solids):
    """A minimal GLB whose JSON chunk carries the FEM element counts the FEM glb records."""
    import json
    import struct

    j = {
        "asset": {"version": "2.0"},
        "extensions": {
            "ADA_EXT_data": {
                "simulation_objects": [{"stats": {"element_counts": {"beam": 4, "shell": 8, "solid": solids}}}]
            }
        },
    }
    b = json.dumps(j).encode()
    b += b" " * (-len(b) % 4)
    path.write_bytes(struct.pack("<III", 0x46546C67, 2, 20 + len(b)) + struct.pack("<II", len(b), 0x4E4F534A) + b)


@pytest.mark.parametrize("solids, flagged", [(0, True), (12, False)])
def test_produced_verdict_concepts_vs_solid_free_mesh(monkeypatch, tmp_path, solids, flagged):
    """When the glb reports no solid elements, everything it draws should come back as
    a concept, so concept formats spanning under half the mesh are flagged; with solids
    in the mesh the same numbers are a legitimate representation gap."""
    from ada.cadit import visual_parity as vp

    glb = tmp_path / "produced.glb"
    _write_fem_glb_stub(glb, solids)
    measures = {"ifc": _gm(5.0, 4.0), "step": _gm(5.0, 4.0), "glb": _gm(50.0, 10.0)}
    monkeypatch.setattr(vp, "_measure_produced_file", lambda fmt, path: measures[fmt])
    produced = {"ifc": Path("produced.ifc"), "step": Path("produced.step"), "glb": glb}
    r = vp.parity_from_produced_files("m.fem", produced)
    assert r.consistent is (not flagged), r.mismatches
    if flagged:
        assert set(r.mismatches) == {"ifc", "step"} and "no solids" in r.mismatches["ifc"]


def test_fem_beam_deck_parity_through_the_production_converters(tmp_path):
    """A shell+beam Sesam deck converted to step/ifc/xml/glb by the same converters the
    REST registry dispatches is consistent (it used to fail on the glb's beam lines
    spanning less than the swept sections)."""
    pytest.importorskip("ada.comms.rest.converter")
    from ada.cadit.visual_parity import parity_from_produced_files
    from ada.comms.rest.converter import convert

    src = Path(__file__).resolve().parents[3] / "files" / "fem_files" / "sesam" / "beamMassT1.FEM"
    produced = {}
    for fmt in ("step", "ifc", "xml", "glb"):
        out = tmp_path / f"produced.{fmt}"
        res = convert(src, src.name, fmt)
        out.write_bytes(res if isinstance(res, (bytes, bytearray)) else Path(res).read_bytes())
        produced[fmt] = out
    r = parity_from_produced_files(src.name, produced)
    assert r.consistent is True, r.summary() + f" {r.mismatches} {r.errors}"
    assert r.counts["glb"]["bbox"] < r.counts["ifc"]["bbox"]  # the representation gap is real


def test_produced_verdict_area_floor_catches_gross_drop(monkeypatch):
    """A CAD format that keeps its bbox but grossly loses surface area (near-empty)
    is caught by the coarse area floor — a backstop below the bbox gate."""
    r = _run_verdict(
        monkeypatch,
        {"ifc": _gm(10.0, 10.0), "step": _gm(0.5, 10.0), "glb": _gm(8.0, 10.0)},  # step area 0.5 << 10
    )
    assert r.consistent is False
    assert "step" in r.mismatches and "area" in r.mismatches["step"]


def test_produced_verdict_area_floor_tolerates_inflated_representation(monkeypatch):
    """A single format legitimately carrying several× the area (Genie-XML emits
    thick solids that tessellate to ~5× the mid-surface area STEP/IFC carry) must
    NOT trip the gross-loss floor. The floor references the MEDIAN concept area, so
    the inflated xml can't penalise the correct mid-surface formats. bbox agrees
    across all four (mirrors a real shell-FEM parity cell)."""
    r = _run_verdict(
        monkeypatch,
        {
            "glb": _gm(5622.0, 59.33, 82006),
            "ifc": _gm(6288.0, 59.39, 87976),
            "step": _gm(4671.0, 59.33, 29662),
            "xml": _gm(29462.0, 59.63, 352856),  # ~5x — thick-solid representation
        },
    )
    assert r.consistent is True, r.mismatches
    assert r.mismatches == {}


def test_produced_verdict_skips_unmeasurable_crash(monkeypatch):
    """A format whose measurement HARD-crashes (a native SIGSEGV contained in the
    isolated measurement subprocess -> _MeasureUnavailable) is recorded as skipped,
    NOT an error: the formats that DO measure still decide the verdict. This is the
    class that failed the two largest FEM parity cells (step/ifc re-tessellation
    SIGSEGV in OCC)."""
    from ada.cadit import visual_parity as vp

    good = {"glb": _gm(100.0, 10.0), "xml": _gm(120.0, 10.05)}

    def fake_measure(fmt, path):
        if fmt in ("step", "ifc"):
            raise vp._MeasureUnavailable("measurement subprocess died (exit -11 — a native tessellation crash)")
        return good[fmt]

    monkeypatch.setattr(vp, "_measure_produced_file", fake_measure)
    produced = {f: Path(f"p.{f}") for f in ("glb", "xml", "step", "ifc")}
    r = vp.parity_from_produced_files("m.fem", produced)
    assert r.consistent is True
    assert set(r.skipped) == {"step", "ifc"} and "unmeasurable" in r.skipped["step"]
    assert r.mismatches == {} and r.errors == {}


def test_produced_verdict_flags_empty(monkeypatch):
    """A format that produced no renderable geometry at all (empty scene / IFC that
    imported nothing) is flagged."""
    r = _run_verdict(monkeypatch, {"ifc": _gm(10.0, 10.0), "glb": _gm(0.0, 0.0, 0, empty=True)})
    assert r.consistent is False
    assert "glb" in r.mismatches and "no renderable geometry" in r.mismatches["glb"]


def test_produced_verdict_skips_solid_only_concepts(monkeypatch):
    """A solid-only / mesh-only FEM has no shells or beams to reconstruct, so its
    step/ifc/xml exports are legitimately EMPTY while the glb still carries the
    element mesh. The empty concept formats are SKIPPED (not flagged as a drop),
    and the source is consistent — this is the class that erroneously failed every
    solid FEM parity cell."""
    r = _run_verdict(
        monkeypatch,
        {
            "step": _gm(0.0, 0.0, 0, empty=True),
            "ifc": _gm(0.0, 0.0, 0, empty=True),
            "xml": _gm(0.0, 0.0, 0, empty=True),
            "glb": _gm(1.2, 0.3, 6000),
        },
    )
    assert r.consistent is True
    assert r.mismatches == {} and r.errors == {}
    assert set(r.skipped) == {"step", "ifc", "xml"}


def test_produced_verdict_records_missing_format_without_rederiving(monkeypatch):
    """A format whose conversion failed/was skipped comes in as None: it is RECORDED
    in ``skipped`` (never re-derived) and excluded from the verdict — the present
    formats still decide consistency."""
    from ada.cadit import visual_parity as vp

    measures = {"ifc": _gm(10.0, 10.0), "glb": _gm(10.0, 10.0)}
    monkeypatch.setattr(vp, "_measure_produced_file", lambda fmt, path: measures[fmt])
    produced = {"ifc": Path("produced.ifc"), "glb": Path("produced.glb"), "step": None}
    r = vp.parity_from_produced_files("m.fem", produced)
    assert r.consistent is True
    assert "step" in r.skipped
    assert "step" not in r.counts and "step" not in r.mismatches


def test_measure_produced_file_reads_glb_directly(tmp_path):
    """Smoke test the mesh-direct measure path on a real GLB: a 2×1×3 box scene
    reports the expected bbox diagonal and a positive area/triangle count."""
    from ada.cadit.visual_parity import _measure_produced_file

    p = tmp_path / "box.glb"
    trimesh.Scene(trimesh.creation.box((2, 1, 3))).export(str(p))
    m = _measure_produced_file("glb", p)
    assert m.tris > 0 and m.area > 0
    assert abs(m.bbox - (2**2 + 1**2 + 3**2) ** 0.5) < 1e-6
    assert m.empty is False


def test_an_empty_glb_measures_as_no_renderable_geometry(tmp_path, monkeypatch):
    """to_gltf writes a model with nothing to draw as an empty GLB; the measurement counts it as empty explicitly."""
    import ada
    from ada.cadit import visual_parity

    # a physical object, so the measurement goes through to_gltf, but one that draws nothing
    model = ada.Assembly("a") / (ada.Part("p") / ada.Shape("no_geom", None))
    assert any(True for _ in model.get_all_physical_objects())
    monkeypatch.setattr(visual_parity, "load_assembly_auto", lambda path: model)
    measure = visual_parity._measure_cad_scene(tmp_path / "unused.ifc")
    assert measure.empty is True


def test_parity_of_a_genie_workspace_source(tmp_path):
    """A ``.gnx`` (a GeniE workspace) is loaded as its concept model, as a ``.xml`` is: the
    parity check of one used to fail with "no loader for source suffix '.gnx'"."""
    from ada.cadit.gxml.write.write_gnx import write_gnx
    from ada.cadit.visual_parity import load_assembly_auto, parity_for_source_file

    asm = _model()
    gnx = write_gnx(asm, tmp_path / "model.gnx")
    xml = tmp_path / "model.xml"
    asm.to_genie_xml(xml)

    from_gnx, from_xml = load_assembly_auto(gnx), load_assembly_auto(xml)

    def objects(a) -> list[str]:
        return sorted(o.name for o in a.get_all_physical_objects())

    assert objects(from_gnx) == objects(from_xml) and len(objects(from_gnx)) == 4

    r = parity_for_source_file(gnx, ("ifc", "xml", "step"))
    assert r.errors == {} and r.mismatches == {}
    assert r.consistent is True and r.expected == 4


def test_cross_format_parity_names_objects_that_failed_to_tessellate(monkeypatch, tmp_path):
    """A read-back that counts short because objects raised while tessellating (skipped and
    logged, never fatal) says which in ``errors``, so the mismatch can be diagnosed from the
    parity record alone; a format that counts right carries no error."""
    from ada.cadit import visual_parity as vp
    from ada.visit.tessellate import record_tessellation_failure

    source = ada.Assembly("src") / (ada.Part("p") / ada.Shape("s", None))
    reloaded = {"ifc": ada.Assembly("ifc"), "xml": ada.Assembly("xml")}

    def fake_count(asm):
        if asm is source:
            return 1
        if asm is reloaded["ifc"]:
            record_tessellation_failure(ada.Shape("shape0", None), "geometry", ValueError("bad brep"), log=False)
            return 0
        return 1

    monkeypatch.setattr(
        vp, "_FORMAT_IO", {f: (lambda a, p: p.write_text("x"), lambda p, f=f: reloaded[f], f".{f}") for f in reloaded}
    )
    monkeypatch.setattr(vp, "_unrepresentable_reason", lambda fmt, asm: None)
    monkeypatch.setattr(vp, "assembly_element_count", fake_count)
    r = vp.cross_format_parity(source, ("ifc", "xml"), work_dir=tmp_path)
    assert r.counts == {"source": 1, "ifc": 0, "xml": 1}
    assert r.mismatches == {"ifc": 0}
    assert "1 object(s) failed to tessellate" in r.errors["ifc"] and "bad brep" in r.errors["ifc"]
    assert "xml" not in r.errors
