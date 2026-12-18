"""``POST /scopes/{scope}/fem/partition-runs/from-selection`` -- a selection of loaded models
partitioned in FEM > Partition, driven by the LOCAL (queue-less) job transport.

Under test: the selection is named the way the export route names it (a published node, a file,
or a group mixing both), refused before anything is queued when there is no exact geometry behind
it (a node delivered as a mesh, a GLB), turned into one SolidSpec per solid body named after the
object, and partitioned by the existing run -- whose files land under ``run_prefix``. A repeat of a
finished run is answered from the store.
"""

from __future__ import annotations

import json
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
    from ada.comms.rest.selection_partition import solid_specs_from_model
    from ada.fem.hexpipe.cli import _coerce_solid
    from ada.fem.hexpipe.geom.facade import Kernel

    asm = ada.Assembly("a") / [
        ada.Part("p1") / [ada.PrimBox("box", (0, 0, 0), (1, 1, 1)), ada.Beam("bm", (0, 0, 2), (2, 0, 2), "IPE200")],
        ada.Part("p2", placement=ada.Placement((10, 0, 0))) / ada.PrimBox("box", (0, 0, 0), (1, 1, 1)),
    ]
    specs, warnings = solid_specs_from_model(asm)
    assert warnings == []
    names = [s["name"] for s in specs["solids"]]
    assert sorted(names) == ["bm", "box", "box#2"]
    assert {s["metadata"]["source_name"] for s in specs["solids"]} == {"bm", "box"}
    # Readable by the partition's own spec loader and kernel, in WORLD coordinates.
    kernel = Kernel()
    by_name = {s["name"]: _coerce_solid(s) for s in specs["solids"]}
    bboxes = {n: kernel.mass_props(kernel.from_brep([s.brep])).bboxes[0] for n, s in by_name.items()}
    assert max(b[0] for n, b in bboxes.items() if n.startswith("box")) == pytest.approx(10.0, abs=1e-6)


def test_a_selection_without_a_solid_body_is_refused_with_the_reason():
    import ada
    from ada.comms.rest.selection_export import SelectionExportError
    from ada.comms.rest.selection_partition import solid_specs_from_model

    with pytest.raises(SelectionExportError, match="has a solid body"):
        solid_specs_from_model(ada.Assembly("empty") / ada.Part("p"))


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
    names = sorted(s["name"] for s in _specs(scope_dir, out)["solids"])
    assert names == ["box_a", "plinth"]
    assert (scope_dir / out["run_prefix"] / "DONE").is_file()


def test_an_imported_step_alone_is_partitioned(client_and_scope, step_source_key):
    """A STEP body read back is a closed shell: it is sewn into the solid it bounds."""
    client, scope_dir = client_and_scope
    out = _run(client, {"source_key": step_source_key, "label": "plinth"})
    assert [s["name"] for s in _specs(scope_dir, out)["solids"]] == ["plinth"]


@pytest.mark.parametrize("ext", [".ifc", ".step", ".xml"])
def test_beams_and_plates_of_an_imported_file_become_solids(client_and_scope, tmp_path, ext):
    """STEP, IFC and Genie XML: whatever a file core reads into objects -- here a beam and a plate,
    the concepts a Genie XML holds -- gives one solid per object, selected by its tree path, and the run finishes."""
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
    assert sorted(s["name"] for s in _specs(scope_dir, out)["solids"]) == ["bm1", "pl1"]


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
