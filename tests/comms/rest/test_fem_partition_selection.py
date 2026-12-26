"""``POST /scopes/{scope}/fem/partition-runs/from-selection`` -- a selection of loaded models
partitioned in FEM > Partition, driven by the LOCAL (queue-less) job transport.

Under test: the selection is named the way the export route names it (a published node, a file,
or a group mixing both), refused before anything is queued when there is no exact geometry behind
it (a node delivered as a mesh, a GLB), turned into one spec per solid body named after the object
(a PlateSpec for a flat plate, else a SolidSpec), and partitioned by the existing run -- whose files land under ``run_prefix``. A repeat of a
finished run is answered from the store.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from pathlib import Path

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-partition-selection-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)

# Providers registered in this process: the jobs must run here to see them.
pytestmark = pytest.mark.usefixtures("inline_local_jobs")

SCOPE = "user:me"
SCOPE_DIR = "users/local-dev"
URL = f"/api/scopes/{SCOPE}/fem/partition-runs/from-selection"
RUN = {"config": {"partition": {"procs": 1}}}

PROVIDER = "fixture-boxes"
COLLECTION = "boxes-a"
SUBJECT = "unit-1"
REVISION = "20261201T000000Z"
# name x0 y0 z0 x1 y1 z1: two boxes stacked on a shared face.
SOURCE = b"\n".join([b"box_a 0 0 0 1 1 1", b"box_b 0 0 1 1 1 2"])


def _settings(tmp_path) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None,
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="ada-viewer-jobs",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


@pytest.fixture
def client_and_scope(tmp_path):
    with TestClient(create_app(_settings(tmp_path))) as client:
        yield client, tmp_path / SCOPE_DIR


def _stage(scope_dir: Path, rel_key: str, data: bytes) -> str:
    dest = scope_dir / rel_key
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return rel_key


class _BoxConcepts:
    """One box per line -- a format core has no reader for, so a run that succeeds can only have
    read its bodies through the provider."""

    def concepts(self, options, *, storage, scope=None, node=None):
        import ada

        raw = storage.get_bytes(options["source_key"]).decode()
        part = ada.Part(node or "boxes")
        for line in (ln for ln in raw.splitlines() if ln.strip()):
            name, *xyz = line.split()
            c = [float(v) for v in xyz]
            part.add_shape(ada.PrimBox(name, c[:3], c[3:]))
        return part


def _publish(scope_dir: Path, subject: str, *, delivery: str) -> None:
    from ada.assets.keys import asset_key
    from ada.assets.manifest import (
        MANIFEST_FILENAME,
        ArtefactEntry,
        AssetManifest,
        BuildSpec,
    )

    source_key = asset_key(COLLECTION, SUBJECT, REVISION, "boxes.txt")
    _stage(scope_dir, source_key, SOURCE)
    manifest = AssetManifest(
        provider=PROVIDER,
        collection=COLLECTION,
        subject=subject,
        revision=REVISION,
        node=subject,
        produced_at="2026-12-01T00:00:00Z",
        published_at="2026-12-01T00:00:00Z",
        delivery=delivery,
        build=BuildSpec(capability="build-boxes", options={"source_key": source_key}) if delivery == "build" else None,
        artefacts=(ArtefactEntry(role="source", key=source_key, sha256="", size=len(SOURCE)),),
    )
    _stage(scope_dir, asset_key(COLLECTION, subject, REVISION, MANIFEST_FILENAME), manifest.to_json())


@pytest.fixture
def published_boxes(client_and_scope):
    from ada.assets.concepts import clear_asset_concepts, register_asset_concepts

    _, scope_dir = client_and_scope
    _publish(scope_dir, SUBJECT, delivery="build")
    register_asset_concepts(PROVIDER, lambda: _BoxConcepts())
    yield
    clear_asset_concepts()


@pytest.fixture
def step_source_key(client_and_scope, tmp_path):
    import ada

    _, scope_dir = client_and_scope
    path = tmp_path / "plinth.step"
    (ada.Assembly("asm") / (ada.Part("deck") / ada.PrimBox("plinth", (0, 0, -1), (1, 1, 0)))).to_stp(path)
    return _stage(scope_dir, "models/plinth.step", path.read_bytes())


def _deck_model():
    """A beam and a plate -- the concept objects a Genie XML holds -- in one deck."""
    import ada

    return ada.Assembly("asm") / (
        ada.Part("deck")
        / [
            ada.Beam("bm1", (0, 0, 0), (4, 0, 0), "IPE300"),
            ada.Plate("pl1", [(0, 0), (4, 0), (4, 3), (0, 3)], 0.02, origin=(0, 0, 1)),
        ]
    )


def _write(model, path: Path) -> None:
    ext = path.suffix.lower()
    if ext == ".ifc":
        model.to_ifc(path)
    elif ext == ".step":
        model.to_stp(path)
    else:
        model.to_genie_xml(path)


def _path_in(source: Path, name: str) -> list[str]:
    """The tree path of ``name`` as the model read back from ``source`` places it (the viewer's
    tree is built from the same read): its ancestors below the root."""
    from ada.cadit.load import load_source

    model = load_source(source, source.suffix.lower())
    obj = next(o for o in model.get_all_physical_objects() if o.name == name)
    return [a.name for a in reversed(obj.get_ancestors(include_self=True))][1:]


def _node(element: str | None = None, subject: str = SUBJECT) -> dict:
    return {
        "target": {"kind": "node", "provider": PROVIDER, "collection": COLLECTION, "subject": subject},
        "element": element,
        "path": [element] if element else [],
    }


def _wait_done(client, job_id, *, timeout_s=300.0) -> dict:
    if job_id is None:
        return {"status": "done"}
    status: dict = {}
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        status = client.get(f"/api/convert/{job_id}").json()
        if status["status"] not in ("queued", "running"):
            return status
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish in {timeout_s}s: {status}")


def _run(client, body: dict) -> dict:
    r = client.post(URL, json={**RUN, **body})
    assert r.status_code == 200, r.text
    out = r.json()
    status = _wait_done(client, out["job_id"])
    assert status["status"] == "done", status
    return out


def _specs(scope_dir: Path, out: dict) -> dict:
    return json.loads((scope_dir / out["specs_key"]).read_bytes())


# â”€â”€ the solids of a model â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€


def test_every_solid_body_becomes_a_spec_named_after_its_object():
    import ada
    from ada.comms.rest.formats.selection_specs import specs_from_model
    from ada.fem.hexpipe.cli import _coerce_solid
    from ada.fem.hexpipe.geom.facade import Kernel

    asm = ada.Assembly("a") / [
        ada.Part("p1") / [ada.PrimBox("box", (0, 0, 0), (1, 1, 1)), ada.Beam("bm", (0, 0, 2), (2, 0, 2), "IPE200")],
        ada.Part("p2", placement=ada.Placement((10, 0, 0))) / ada.PrimBox("box", (0, 0, 0), (1, 1, 1)),
    ]
    specs, warnings = specs_from_model(asm)
    assert warnings == []
    names = [s["name"] for s in specs["solids"]]
    assert sorted(names) == ["bm", "box", "box#2"]
    assert {s["metadata"]["source_name"] for s in specs["solids"]} == {"bm", "box"}
    # Readable by the partition's own spec loader and kernel, in WORLD coordinates.
    kernel = Kernel()
    by_name = {s["name"]: _coerce_solid(s) for s in specs["solids"]}
    bboxes = {n: kernel.mass_props(kernel.from_brep([s.brep])).bboxes[0] for n, s in by_name.items()}
    assert max(b[0] for n, b in bboxes.items() if n.startswith("box")) == pytest.approx(10.0, abs=1e-6)


def _built(plate_doc: dict):
    """A PlateSpec document built as the partition builds it: ``(kernel, shape)``."""
    from ada.fem.hexpipe.cli import _coerce_plate
    from ada.fem.hexpipe.geom.facade import Kernel
    from ada.fem.hexpipe.input.build import build_bodies
    from ada.fem.hexpipe.pipeline import DefeatureOptions, OutlineOptions

    kernel = Kernel()
    built = build_bodies(
        kernel, [_coerce_plate(plate_doc)], [], DefeatureOptions(outline=OutlineOptions(negative_radius="center"))
    )
    return kernel, kernel.backend.deserialize_brep(built.bodies[0].shape_brep)


def test_a_flat_plate_is_given_as_a_plate_with_its_fillets_and_cutters():
    import ada
    from ada.comms.rest.formats.selection_specs import specs_from_model

    plate = ada.Plate("pl", [(0, 0), (2, 0), (2, 1, 0.2), (0, 1)], 0.02, origin=(0, 0, 1))
    plate.add_boolean(ada.PrimBox("cut", (0.5, 0.4, 0.5), (0.7, 0.6, 1.5)))
    part = ada.Part("p", placement=ada.Placement((10, 5, 0), xdir=(0, 1, 0), zdir=(0, 0, 1))) / plate
    specs, warnings = specs_from_model(ada.Assembly("a") / part)
    assert warnings == [] and specs["solids"] == []
    (spec,) = json.loads(json.dumps(specs["plates"]))
    assert (spec["name"], spec["thickness"], len(spec["cutters"])) == ("pl", 0.02, 1)
    assert [c[2] for c in spec["corners"] if len(c) > 2] == [pytest.approx(0.2, abs=1e-12)]

    # In the world, the same body the object has.
    kernel, shape = _built(spec)
    assert kernel.backend.volume(shape) == pytest.approx(0.02 * (2.0 - (1 - 0.7853981634) * 0.04 - 0.04), rel=1e-6)
    lo = kernel.backend.bbox(shape)
    assert lo[0] == pytest.approx(9.0, abs=1e-5) and lo[1] == pytest.approx(5.0, abs=1e-5)


def test_a_body_that_is_geometry_only_is_a_plate_when_its_faces_say_so(tmp_path):
    import ada
    from ada.comms.rest.formats.selection_specs import specs_from_model

    plate = ada.Plate("pl", [(0, 0), (2, 0), (2, 0.6), (1.5, 1), (0, 1)], 0.02, origin=(0, 0, 1))
    model = ada.Assembly("a") / (ada.Part("p") / [plate, ada.Beam("bm", (0, 0, 3), (2, 0, 3), "IPE200")])
    model.to_stp(tmp_path / "model.step")
    specs, warnings = specs_from_model(ada.from_step(tmp_path / "model.step"))
    assert warnings == []
    (spec,) = json.loads(json.dumps(specs["plates"]))
    assert spec["thickness"] == pytest.approx(0.02, abs=1e-9)
    assert len(spec["corners"]) == 5
    kernel, shape = _built(spec)
    assert kernel.backend.volume(shape) == pytest.approx(0.02 * 1.9, rel=1e-9)
    (beam,) = specs["solids"]
    assert [abs(x) for x in beam["sweep_dir"]] == pytest.approx([1.0, 0.0, 0.0], abs=1e-9)
    assert beam["metadata"]["not_a_plate"]


def _holed_plate(*holes):
    import ada

    plate = ada.Plate("body", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.02)
    for k, (x, r) in enumerate(holes):
        plate.add_boolean(ada.PrimCyl(f"hole{k}", (x, 0.5, -1), (x, 0.5, 1), r))
    return plate


def _cylinder():
    import ada

    return ada.PrimCyl("body", (0, 0, 0), (0, 0, 1), 0.2)


def _elbow_pipe():
    import ada

    return ada.Pipe("body", [(0, 0, 0), (1, 0, 0), (1, 1, 0)], ada.Section("ps", "PIPE", r=0.1, wt=0.01))


ROUND_BODIES = {
    "one round hole": (lambda: _holed_plate((0.5, 0.2)), [0.02 * (1 - math.pi * 0.04)]),
    "two round holes": (lambda: _holed_plate((0.25, 0.1), (0.75, 0.2)), [0.02 * (1 - math.pi * 0.05)]),
    "cylinder": (_cylinder, [math.pi * 0.04]),
    "pipe": (_elbow_pipe, None),
}


@pytest.mark.parametrize("writer", ["occ", "stream"])
@pytest.mark.parametrize("body", sorted(ROUND_BODIES))
def test_a_body_with_round_faces_read_from_a_step_file_keeps_its_volume(tmp_path, body, writer):
    """The reader gives such a solid as the shell of its faces, a full circle run both ways among its edges."""
    import ada
    from ada.comms.rest.formats.selection_specs import specs_from_model
    from ada.fem.hexpipe.geom.facade import Kernel

    make, volumes = ROUND_BODIES[body]
    path = tmp_path / "model.step"
    (ada.Assembly("a") / (ada.Part("p") / make())).to_stp(path, writer=writer)
    bk = Kernel().backend
    if volumes is None:  # what the kernel itself reads from the file
        volumes = [bk.volume(s) for d in bk.read_step_shapes(path.read_bytes(), "M") for s in bk.solids(d.shape)]
        assert len(volumes) == 3
    specs, warnings = specs_from_model(ada.from_step(path))
    assert not [w for w in warnings if "left out" in w]
    shapes = [bk.deserialize_brep(s["brep"]) for s in specs["solids"]] + [_built(p)[1] for p in specs["plates"]]
    assert all(bk.is_valid(s) for s in shapes)
    assert sorted(bk.volume(s) for s in shapes) == pytest.approx(sorted(volumes), rel=1e-6)


@pytest.mark.parametrize("fault", ["invalid", "inside out", "another volume"])
def test_a_body_that_makes_no_valid_solid_is_left_out_with_the_reason(monkeypatch, tmp_path, fault):
    """Never handed on: the run would mesh and weigh the wrong body."""
    import ada
    from ada.cad import active_backend
    from ada.cadit.step.write import cut_solids
    from ada.comms.rest.formats.selection_specs import specs_from_model

    plates = [_holed_plate((0.5, 0.2)), ada.PrimBox("good", (3, 0, 0), (4, 1, 1))]
    (ada.Assembly("a") / (ada.Part("p") / plates)).to_stp(tmp_path / "model.step")
    model = ada.from_step(tmp_path / "model.step")
    backend = type(active_backend())
    sewn, volume, valid = backend.solid_from_faces, backend.volume, backend.is_valid
    shell_solid = cut_solids.shell_solid
    bad = []

    def spoiled(self, faces, *args):
        bad.append(sewn(self, faces, *args))
        return bad[-1]

    def is_bad(shape):
        return any(shape is b for b in bad)

    monkeypatch.setattr(
        cut_solids, "shell_solid", lambda g, *a, **k: shell_solid(g, *a, **k) if len(g.cfs_faces) == 6 else None
    )
    monkeypatch.setattr(backend, "solid_from_faces", spoiled)
    monkeypatch.setattr(backend, "solids", lambda self, s, _of=backend.solids: [] if is_bad(s) else _of(self, s))
    if fault == "invalid":
        monkeypatch.setattr(backend, "is_valid", lambda self, s: not is_bad(s) and valid(self, s))
    else:
        factor = -1.0 if fault == "inside out" else 1.19
        monkeypatch.setattr(backend, "volume", lambda self, s: volume(self, s) * (factor if is_bad(s) else 1.0))
    specs, warnings = specs_from_model(model)
    assert [s["name"] for s in specs["solids"] + specs["plates"]] == ["good"]
    (warning,) = warnings
    said = {"invalid": "invalid", "inside out": "inside out", "another volume": "its faces enclose"}[fault]
    assert warning.startswith("body: no valid solid, ") and said in warning and warning.endswith("left out")


def test_a_plate_that_its_outline_does_not_describe_is_given_as_its_solid(monkeypatch):
    import ada
    from ada.comms.rest.formats import selection_specs

    monkeypatch.setattr(selection_specs, "outline_corners", lambda *_: [(0, 0), (4, 0), (4, 1), (0, 1)])
    model = ada.Assembly("a") / (ada.Part("p") / ada.Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02))
    specs, warnings = selection_specs.specs_from_model(model)
    assert [s["name"] for s in specs["solids"]] == ["pl"]
    assert specs["plates"] == [] and warnings == []


@pytest.mark.parametrize("check", ["a plate's own description", "the faces of a body"])
def test_a_plate_check_that_fails_is_a_warning_with_the_body_and_the_reason(monkeypatch, tmp_path, check):
    import ada
    from ada.comms.rest.formats import selection_specs
    from ada.fem.hexpipe.extract import body

    def broken(*_):
        raise RuntimeError("no section")

    model = ada.Assembly("a") / (ada.Part("p") / ada.Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02))
    if check == "the faces of a body":
        model.to_stp(tmp_path / "model.step")
        model = ada.from_step(tmp_path / "model.step")
        monkeypatch.setattr(body, "plate_of_solid", broken)
    else:
        monkeypatch.setattr(selection_specs, "outline_corners", broken)
    logged = []
    monkeypatch.setattr(selection_specs.logger, "warning", lambda msg, *args, **_: logged.append(msg % args))
    specs, warnings = selection_specs.specs_from_model(model)
    assert [s["name"] for s in specs["solids"]] == ["pl"] and specs["plates"] == []
    assert warnings == ["pl: given as a plain solid, the plate check failed (RuntimeError: no section)"]
    assert [m for m in logged if warnings[0] in m]


def _arc_plate(points):
    import ada

    return ada.Plate("pl", points, 0.02, origin=(0, 0, 1), xdir=(1, 0, 0), normal=(0, 0, 1))


def test_an_arc_that_is_no_fillet_is_given_by_its_centre():
    """A round end drawn as two quarter turns is one circle, and so is an arc a plate made of segments has."""
    from ada import ArcSegment, LineSegment, Plate
    from ada.comms.rest.formats.selection_specs import outline_corners

    round_end = _arc_plate([(0, 0), (1, 0), (1.3, 0, 0.3), (1.3, 0.3), (1.3, 0.6, 0.3), (1, 0.6), (0, 0.6)])
    corners = outline_corners(round_end.poly.segments)
    centres = [c for c in corners if len(c) > 2]
    assert len(centres) == 2  # half a turn is two arcs: a centre stands for the shorter way round
    assert all(c == pytest.approx((1.0, 0.3, -0.3), abs=1e-9) for c in centres)
    assert len(corners) == 4 + 1 + 2

    # a shallow arc between two edges it is not tangent to
    pts = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    segments = [LineSegment(pts[0], pts[1]), LineSegment(pts[1], pts[2]), LineSegment(pts[3], pts[0])]
    segments.insert(2, ArcSegment(pts[2], pts[3], midpoint=(0.5, 1.2, 0)))
    corners = outline_corners(Plate.from_segments("arc", segments, 0.02).poly.segments)
    (centre,) = [c for c in corners if len(c) > 2]
    assert len(corners) == 5 and centre[2] == pytest.approx(-0.725, abs=1e-9)


def test_a_fillet_longer_than_half_its_edge_is_given_by_its_centre():
    """The partition shares an edge between its two fillets half and half, and would shrink the longer one."""
    from ada.comms.rest.formats.selection_specs import outline_corners, specs_from_model

    plate = _arc_plate([(0, 0), (1, 0, 0.7), (1, 1, 0.2), (0, 1)])
    radii = [c[2] for c in outline_corners(plate.poly.segments) if len(c) > 2]
    assert sorted(radii) == pytest.approx([-0.7, 0.2])
    import ada

    specs, _ = specs_from_model(ada.Assembly("a") / (ada.Part("p") / plate))
    kernel, shape = _built(specs["plates"][0])
    rounded = (1 - math.pi / 4) * (0.7**2 + 0.2**2)
    assert kernel.backend.volume(shape) == pytest.approx(0.02 * (1 - rounded), rel=1e-6)


def test_an_arc_between_two_corners_beside_a_short_edge_keeps_the_plates_shape():
    """The partition merges a 19 mm edge of a loop of corners and fillets, which would move a corner of this one."""
    import ada
    from ada.comms.rest.formats.selection_specs import specs_from_model

    # the arc uses up both edges of its corner, so both its ends are corners of the outline
    plate = _arc_plate(
        [(0, 0), (0.5, 0), (0.519, 0), (0.6, 0.4), (0.4, 0.4), (0.3, 0.3, 0.2 / math.sqrt(2)), (0.2, 0.4), (0, 0.4)]
    )
    volume = plate.poly.get_area() * 0.02
    specs, _ = specs_from_model(ada.Assembly("a") / (ada.Part("p") / plate))
    (spec,) = specs["plates"]
    kernel, shape = _built(spec)
    assert kernel.backend.volume(shape) == pytest.approx(volume, rel=2e-3)


def test_an_outline_drawn_as_chords_stays_as_drawn():
    from ada.comms.rest.formats.selection_specs import outline_corners

    chords = [(0.2 * math.cos(math.pi * k / 40), 0.2 * math.sin(math.pi * k / 40)) for k in range(80)]
    corners = outline_corners(_arc_plate(chords).poly.segments)
    assert len(corners) == 80 and all(len(c) == 2 for c in corners)


def test_a_selection_without_a_solid_body_is_refused_with_the_reason():
    import ada
    from ada.comms.rest.formats.selection_specs import specs_from_model
    from ada.comms.rest.selection_export import SelectionExportError

    with pytest.raises(SelectionExportError, match="has a solid body"):
        specs_from_model(ada.Assembly("empty") / ada.Part("p"))


# â”€â”€ a published node (the main path) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€


def test_a_published_node_is_partitioned_with_its_bodies_named_as_the_scene_names_them(
    client_and_scope, published_boxes
):
    client, scope_dir = client_and_scope
    out = _run(client, {"collection": COLLECTION, "subject": SUBJECT, "provider": PROVIDER, "label": SUBJECT})
    assert out["derived_key"] == f"{out['run_prefix']}/report.json"
    assert out["run_prefix"].startswith("_derived/fem_partition/selection-")
    for name in ("partition.json", "topo.glb", "report.json", "DONE"):
        assert (scope_dir / out["run_prefix"] / name).is_file(), name
    assert sorted(s["name"] for s in _specs(scope_dir, out)["solids"]) == ["box_a", "box_b"]

    # The run's bodies are the scene's names.
    partition = json.loads((scope_dir / out["run_prefix"] / "partition.json").read_bytes())
    assert {"box_a", "box_b"} <= set(json.dumps(partition).replace('"', " ").split())


def test_a_repeat_of_a_finished_run_is_answered_from_the_store(client_and_scope, published_boxes):
    client, _ = client_and_scope
    body = {"collection": COLLECTION, "subject": SUBJECT, "element": "box_a", "path": ["box_a"]}
    first = _run(client, body)
    second = client.post(URL, json={**RUN, **body}).json()
    assert second == {
        "job_id": None,
        "status": "done",
        "cached": True,
        "derived_key": first["derived_key"],
        "run_prefix": first["run_prefix"],
        "specs_key": first["specs_key"],
    }


def test_one_element_and_the_same_element_as_a_group_of_one_are_the_same_run(client_and_scope, published_boxes):
    """The cache key is the selection's identity: the single form IS a group of one, and a different
    element or different run options are a different run."""
    client, _ = client_and_scope
    single = {**RUN, "collection": COLLECTION, "subject": SUBJECT, "element": "box_a", "path": ["box_a"]}
    grouped = {**RUN, "group": {"name": "anything", "members": [_node("box_a")]}}
    a = client.post(URL, json=single).json()
    b = client.post(URL, json=grouped).json()
    assert a["run_prefix"] == b["run_prefix"] and a["specs_key"] == b["specs_key"]
    other = client.post(URL, json={**single, "element": "box_b", "path": ["box_b"]}).json()
    assert other["run_prefix"] != a["run_prefix"]
    meshed = client.post(URL, json={**single, "tag": "selection", "config": {"partition": {"procs": 2}}}).json()
    assert meshed["run_prefix"] != a["run_prefix"]
    for out in (a, b, other, meshed):
        _wait_done(client, out["job_id"])


def test_several_elements_across_a_provider_and_an_imported_step_are_one_run(
    client_and_scope, published_boxes, step_source_key
):
    client, scope_dir = client_and_scope
    group = {
        "name": "picked",
        "members": [
            _node("box_a"),
            # A STEP read back is flat: the body sits right below the root.
            {"target": {"kind": "file", "source_key": step_source_key}, "element": "plinth", "path": ["plinth"]},
        ],
    }
    out = _run(client, {"group": group})
    specs = _specs(scope_dir, out)
    # The STEP body is geometry only: its faces say it is a (thick) plate.
    assert [[s["name"] for s in specs[kind]] for kind in ("solids", "plates")] == [["box_a"], ["plinth"]]
    assert (scope_dir / out["run_prefix"] / "DONE").is_file()


def test_an_imported_step_alone_is_partitioned(client_and_scope, step_source_key):
    """A STEP body read back is a closed shell: it is sewn into the solid it bounds, and read as the plate it is."""
    client, scope_dir = client_and_scope
    out = _run(client, {"source_key": step_source_key, "label": "plinth"})
    specs = _specs(scope_dir, out)
    assert [s["name"] for s in specs["plates"]] == ["plinth"] and specs["solids"] == []


@pytest.mark.parametrize("ext", [".ifc", ".step", ".xml"])
def test_beams_and_plates_of_an_imported_file_become_bodies(client_and_scope, tmp_path, ext):
    """STEP, IFC and Genie XML: whatever a file core reads into objects -- here a beam and a plate,
    the concepts a Genie XML holds -- gives one body per object, selected by its tree path, and the run finishes."""
    client, scope_dir = client_and_scope
    src = tmp_path / f"deck{ext}"
    _write(_deck_model(), src)
    key = _stage(scope_dir, f"models/deck{ext}", src.read_bytes())
    members = [
        {"target": {"kind": "file", "source_key": key}, "element": n, "path": _path_in(src, n)} for n in ("bm1", "pl1")
    ]
    r = client.post(URL, json={**RUN, "group": {"name": "deck", "members": members}})
    assert r.status_code == 200, r.text
    out = r.json()
    status = _wait_done(client, out["job_id"])
    assert status["status"] == "done", status
    assert (scope_dir / out["specs_key"]).is_file(), status
    specs = _specs(scope_dir, out)
    assert sorted(s["name"] for s in (*specs["plates"], *specs["solids"])) == ["bm1", "pl1"]
    # STEP carries no plate, only its body, whose faces say that it is one.
    assert [s["name"] for s in specs["plates"]] == ["pl1"]


# â”€â”€ refused before anything is queued â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€


def test_a_node_delivered_as_a_mesh_is_refused_before_anything_is_queued(client_and_scope, published_boxes):
    client, scope_dir = client_and_scope
    _publish(scope_dir, "mesh-1", delivery="mesh")
    r = client.post(URL, json={"collection": COLLECTION, "subject": "mesh-1"})
    assert r.status_code == 409
    assert "claims delivery 'mesh'" in r.json()["detail"]
    # In a group too, beside a member that could be read.
    r = client.post(URL, json={"group": {"name": "g", "members": [_node("box_a"), _node(None, "mesh-1")]}})
    assert r.status_code == 409
    assert "mesh-1" in r.json()["detail"]


def test_a_glb_is_refused_and_a_missing_file_is_404(client_and_scope):
    client, scope_dir = client_and_scope
    key = _stage(scope_dir, "models/mesh.glb", b"glTF")
    r = client.post(URL, json={"source_key": key})
    assert r.status_code == 415
    assert client.post(URL, json={"source_key": "models/gone.step"}).status_code == 404


@pytest.mark.parametrize(
    "body,fragment",
    [
        ({}, "is required"),
        ({"source_key": "models/a.step", "collection": "c", "subject": "s"}, "ONE way"),
        ({"source_key": "models/a.step", "path": ["x"]}, "'element' is required"),
        ({"group": {"name": "g", "members": []}}, "bad group"),
        ({"group": {"name": "g", "members": [_node("box_a")]}, "source_key": "models/a.step"}, "names the models"),
        ({"source_key": "models/a.step", "config": []}, "'config' must be"),
    ],
)
def test_a_malformed_request_is_400(client_and_scope, body, fragment):
    client, _ = client_and_scope
    r = client.post(URL, json=body)
    assert r.status_code == 400
    assert fragment in r.json()["detail"]


def test_a_selection_whose_element_is_not_there_fails_with_the_reason(client_and_scope, published_boxes):
    client, _ = client_and_scope
    r = client.post(
        URL, json={**RUN, "collection": COLLECTION, "subject": SUBJECT, "element": "nope", "path": ["nope"]}
    )
    assert r.status_code == 200, r.text
    status = _wait_done(client, r.json()["job_id"])
    assert status["status"] == "error"
    assert "nope" in status["error"]


# --- the finished run, downloaded ------------------------------------------------------------------


def test_a_finished_run_downloads_as_acis_cells_and_as_step(client_and_scope):
    pytest.importorskip("adacpp")
    import ada

    client, scope_dir = client_and_scope
    run = "_derived/fem_partition/selection-abc"
    boxes = [ada.PrimBox(f"c{i}", (i, 0, 0), (i + 1, 1, 1)) for i in range(2)]
    step = scope_dir.parent / "cells.step"
    step.parent.mkdir(parents=True, exist_ok=True)
    (ada.Assembly("a") / (ada.Part("p") / boxes)).to_stp(step)
    for name in ("partition.step", "input.step"):
        _stage(scope_dir, f"{run}/{name}", step.read_bytes())
    url = f"/api/scopes/{SCOPE}/fem/partition-runs/selection-abc"
    assert client.get(url).status_code == 404, "not finished yet"
    _stage(scope_dir, f"{run}/DONE", b"")
    assert client.get(url).json() == {"run_id": "selection-abc", "files": ["input.step", "partition.step"]}

    cells = {"geometry": "partitioned", "format": "sat"}
    check = client.get(f"{url}/export/check", params=cells).json()
    assert (check["cells"], check["shared_internal_faces"]) == (2, 1)
    r = client.get(f"{url}/export", params=cells)
    assert r.status_code == 200 and "selection-abc_partitioned_cells.sat" in r.headers["content-disposition"]
    assert r.text.rstrip().endswith("End-of-ACIS-data")
    # The ACIS a run published itself is served as it is.
    _stage(scope_dir, f"{run}/partition.sat", b"published")
    assert client.get(f"{url}/export", params=cells).content == b"published"

    r = client.get(f"{url}/export", params={"format": "step"})
    assert r.status_code == 200 and "selection-abc_input_adjusted.step" in r.headers["content-disposition"]
    # What the run cannot give is refused in words, and another run is not there at all.
    assert "input_all.step" in client.get(f"{url}/export", params={"ignored": "include"}).json()["detail"]
    assert client.get(url.replace("abc", "nope") + "/export").status_code == 404
