"""ADA Studio FEA objects over the API (``routes/fea_objects.py``): saved with the mesh's hash, a new
revision only when the settings or the mesh change, refused when not one; exported on a worker; their
runs are a batch with an ``fea-object`` source."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-fea-objects-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.simulation.batches import check_batch  # noqa: E402
from ada.simulation.fea_object import SCHEMA, FeaAnalysis  # noqa: E402

SCOPE = "user:me"
SCOPE_DIR = "users/local-dev"
SETUP = {
    "steps": [{"name": "grav", "type": "static"}, {"name": "modes", "type": "eigen", "num_modes": 5}],
    "boundary_conditions": [{"name": "fix", "target": {"axis": "x", "at": "min"}, "dofs": [1, 2, 3, 4, 5, 6]}],
    "loads": [{"name": "g", "type": "gravity", "step": "grav", "acceleration": -9.81}],
}


def _settings(path) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None, stream="ada", subject="ada.viewer.jobs.convert", kv_bucket="ada-viewer-jobs", durable="w"
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


@pytest.fixture
def store(tmp_path):
    root = tmp_path / "store"
    mesh = root / SCOPE_DIR / "fea-dev" / "cantileverT1.FEM"
    mesh.parent.mkdir(parents=True)
    mesh.write_bytes(b"IDENT     1.00000000E+00\n")
    return root


@pytest.fixture
def client(store):
    with TestClient(create_app(_settings(store))) as c:
        yield c


def _save(client, **body):
    return client.post(f"/api/scopes/{SCOPE}/fea/objects", json=body)


def test_save_create_then_revise(client, store):
    key = "fea-dev/cantilever.adafea"
    r = _save(client, key=key, name="cantilever", mesh_key="fea-dev/cantileverT1.FEM", setup=SETUP)
    assert r.status_code == 200, r.text
    obj = r.json()["object"]
    assert obj["schema"] == SCHEMA and obj["revision"] == 1 and obj["name"] == "cantilever"
    mesh_bytes = (store / SCOPE_DIR / "fea-dev" / "cantileverT1.FEM").read_bytes()
    assert obj["mesh"] == {
        "key": "fea-dev/cantileverT1.FEM",
        "sha256": hashlib.sha256(mesh_bytes).hexdigest(),
        "size": len(mesh_bytes),
        "format": "sesam",
    }
    stored = FeaAnalysis.loads((store / SCOPE_DIR / "fea-dev" / "cantilever.adafea").read_bytes())
    assert stored.id == obj["id"]

    # the same settings: same revision; changed settings: the next, same id
    again = _save(client, key=key, setup=SETUP).json()
    assert again["object"]["revision"] == 1 and not again["changed"]
    changed = _save(client, key=key, setup={**SETUP, "solver": {"cpus": 2}}).json()
    assert changed["object"]["revision"] == 2 and changed["changed"] and changed["object"]["id"] == obj["id"]
    # a changed mesh is a new revision too
    (store / SCOPE_DIR / "fea-dev" / "cantileverT1.FEM").write_bytes(b"IDENT     2.00000000E+00\n")
    moved = _save(client, key=key).json()
    assert moved["object"]["revision"] == 3 and moved["object"]["setup"]["solver"] == {"cpus": 2}


@pytest.mark.parametrize(
    "body, status, text",
    [
        ({"key": "x.json", "mesh_key": "fea-dev/cantileverT1.FEM", "setup": SETUP}, 400, ".adafea"),
        ({"key": "_simulations/x.adafea", "mesh_key": "fea-dev/cantileverT1.FEM", "setup": SETUP}, 403, "_simulations"),
        ({"key": "a.adafea", "mesh_key": "fea-dev/nope.FEM", "setup": SETUP}, 404, "no mesh"),
        ({"key": "a.adafea", "mesh_key": "fea-dev/cantileverT1.FEM", "setup": {"stepz": []}}, 400, "stepz"),
    ],
)
def test_save_refuses(client, body, status, text):
    r = _save(client, **body)
    assert r.status_code == status and text in r.text, r.text


def test_export_needs_a_worker_here(client):
    """Writing decks needs adapy's FEM stack: a worker job. A server without a queue says so."""
    key = "fea-dev/cantilever.adafea"
    assert _save(client, key=key, mesh_key="fea-dev/cantileverT1.FEM", setup=SETUP).status_code == 200
    r = client.post(f"/api/scopes/{SCOPE}/fea/objects/export", json={"key": key, "format": "abaqus"})
    assert r.status_code == 503 and "FEA object export" in r.text, r.text
    bad = client.post(f"/api/scopes/{SCOPE}/fea/objects/export", json={"key": key, "format": "nastran"})
    assert bad.status_code == 400


def test_an_objects_runs_are_its_batch(client, store):
    obj = FeaAnalysis.new("c", "fea-dev/cantileverT1.FEM", SETUP)
    batch = check_batch(obj.batch("fea-dev/c.adafea"))
    assert batch["id"] == f"fea-{obj.id}" and batch["source"] == {"kind": "fea-object", "key": "fea-dev/c.adafea"}
    # the object file goes through the blob route (download, upload again) like a subject's file
    r = client.put(f"/api/scopes/{SCOPE}/blobs/fea-dev/c.adafea", content=json.dumps(obj.to_dict()).encode())
    assert r.status_code in (200, 201), r.text


def test_the_export_job_writes_every_format(store, tmp_path):
    """The worker side of the export (formats/fea_object.py) on a real mesh."""
    import zipfile

    import ada
    from ada.comms.rest.formats.fea_object import export_zip

    bm = ada.Beam("bm", (0, 0, 0), (2, 0, 0), "IPE300", ada.Material("S355"))
    p = ada.Part("cantilever") / bm
    a = ada.Assembly("cantilever") / p
    p.fem = bm.to_fem_obj(0.25, "line")
    a.to_fem("cantilever", "sesam", scratch_dir=tmp_path, overwrite=True, write_input_files_only=True)
    (mesh,) = (tmp_path / "cantilever").glob("*T1.FEM")
    obj = FeaAnalysis.new("cantilever", "fea-dev/cantileverT1.FEM", SETUP, mesh)
    for fmt, must in {
        "abaqus": [".inp"],
        "sesam": ["grav/", "modes/", "sestra.inp"],
        "code_aster": [".comm", ".med", ".export"],
        "calculix": [".inp"],
    }.items():
        with zipfile.ZipFile(__import__("io").BytesIO(export_zip(obj.dumps().encode(), mesh, fmt))) as zf:
            names = zf.namelist()
            info = json.loads(zf.read("export.json"))
        assert info["format"] == fmt and info["fea_object"]["id"] == obj.id and info["mesh_changed"] is False
        for m in must:
            assert any(m in n for n in names), (fmt, m, names)


def test_an_fea_object_is_listed_in_storage():
    from ada.comms.rest.handlers import _infer_file_type

    assert _infer_file_type("fea-dev/cantilever.adafea") is not None
