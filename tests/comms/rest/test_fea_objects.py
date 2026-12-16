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


def test_full_pipeline_source_cad_provider_runs_and_listing(client, store):
    """Raw CAD (with provider provenance) -> volume mesh -> FEA setup -> solver runs (.odb/.rmed/.sin)."""
    vol = store / SCOPE_DIR / "models" / "joint" / "mesh.vol.bin"
    vol.parent.mkdir(parents=True)
    vol.write_bytes(b"ADAMVOL1\x00\x00\x00\x00")
    cad = store / SCOPE_DIR / "models" / "joint" / "raw.step"
    cad.write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")

    key = "models/joint/joint_analysis.adafea"
    source_cad = {
        "kind": "provider",
        "key": "models/joint/raw.step",
        "label": "Structural Joint CAD",
        "provider": "cad-vault",
        "collection": "structural-nodes",
        "subject": "node-001",
        "revision": "rev-3",
        "url": "https://example.invalid/providers/cad-vault/node-001?rev=3",
        "partition_key": "models/joint/topo.glb",
    }
    fea_setup = {
        "schema": "ada.hexpipe/fea-setup@1",
        "name": "joint-validation",
        "material": {"name": "STEEL_S355", "E": 210e9, "nu": 0.3, "rho": 7850.0},
        "bcs": [],
        "loads": [],
    }
    part_doc = store / SCOPE_DIR / "models" / "joint" / "partition.json"
    part_doc.write_bytes(b'{"schema":"ada.hexpipe/partition-doc@1","journal":[]}')

    # Managed assets live under hidden _fea_objects/: upload succeeds, hidden from user /files listing
    up_vol = client.put(f"/api/scopes/{SCOPE}/blobs/_fea_objects/joint/mesh.vol.bin", content=b"ADAMVOL1")
    assert up_vol.status_code in (200, 201), up_vol.text
    up_pdoc = client.put(f"/api/scopes/{SCOPE}/blobs/_fea_objects/joint/partition.json", content=b"{}")
    assert up_pdoc.status_code in (200, 201), up_pdoc.text
    refused_hidden = _save(client, key="_fea_objects/x.adafea", mesh_key="models/joint/mesh.vol.bin", setup={})
    assert refused_hidden.status_code == 403
    files_resp = client.get(f"/api/scopes/{SCOPE}/files")
    assert files_resp.status_code == 200
    listed_names = [f.get("key") or f.get("name", "") for f in files_resp.json().get("files", [])]
    assert not any(n.startswith("_fea_objects/") for n in listed_names), listed_names

    r = _save(
        client,
        key=key,
        name="Joint Validation",
        mesh_key="models/joint/mesh.vol.bin",
        setup={},
        source_cad=source_cad,
        partition={
            "partition_doc_key": "models/joint/partition.json",
            "topo_key": "models/joint/topo.glb",
            "report_key": "models/joint/report.json",
            "build": "abc12345",
            "coverage": 1.0,
            "cell_count": 42,
        },
        fea_setup=fea_setup,
    )
    assert r.status_code == 200, r.text
    obj = r.json()["object"]
    assert obj["mesh"]["format"] == "hexpipe-vol"
    assert obj["source_cad"]["kind"] == "provider"
    assert obj["source_cad"]["provider"] == "cad-vault"
    assert obj["source_cad"]["subject"] == "node-001"
    assert obj["source_cad"]["sha256"] == hashlib.sha256(cad.read_bytes()).hexdigest()
    assert obj["partition"]["cell_count"] == 42
    assert obj["partition"]["coverage"] == 1.0
    assert obj["partition"]["sha256"] == hashlib.sha256(part_doc.read_bytes()).hexdigest()
    assert obj["fea_setup"]["name"] == "joint-validation"

    # Append 3 solver runs without bumping model revision
    for solver, fmt, res_key in (
        ("abaqus", "odb", "fea-results/joint/node_abq.odb"),
        ("code_aster", "rmed", "fea-results/joint/node_ca.rmed"),
        ("sestra", "sin", "fea-results/joint/node_sesR1.SIN"),
    ):
        rr = _save(
            client,
            key=key,
            append_run={
                "id": f"{solver}-1",
                "solver": solver,
                "status": "done",
                "revision": 1,
                "result_key": res_key,
                "result_format": fmt,
                "solve_s": 12.5,
                "summary": {"steps": [{"max_u_mm": 1.25}]},
            },
        )
        assert rr.status_code == 200, rr.text
        assert rr.json()["object"]["revision"] == 1

    got = client.get(f"/api/scopes/{SCOPE}/fea/objects/{key}")
    assert got.status_code == 200, got.text
    full = got.json()["object"]
    assert [r["solver"] for r in full["runs"]] == ["abaqus", "code_aster", "sestra"]

    listed = client.get(f"/api/scopes/{SCOPE}/fea/objects")
    assert listed.status_code == 200, listed.text
    items = listed.json()["objects"]
    assert len(items) == 1
    assert items[0]["key"] == key
    assert items[0]["run_count"] == 3
    assert items[0]["solvers"] == ["abaqus", "code_aster", "sestra"]
    assert items[0]["source_cad"]["provider"] == "cad-vault"


def test_self_contained_adafea_bundle_download_and_mesh_bound_warnings(client, store):
    """Downloading an .adafea returns a self-contained ZIP bundle with toggles for mesh and results,
    and reports mesh-bound FEA conditions (node/element/face targets) so the UI warns when excluding mesh."""
    import io
    import json
    import zipfile

    from ada.simulation.fea_object import (
        BUNDLE_MANIFEST_NAME,
        BUNDLE_SCHEMA,
        FeaAnalysis,
        mesh_bound_conditions,
    )

    base = store / SCOPE_DIR / "_fea_objects" / "node"
    base.mkdir(parents=True)
    (base / "raw_input.step").write_bytes(b"ISO-10303-21;\nRAW\nEND-ISO-10303-21;\n")
    (base / "input_regularised.step").write_bytes(b"ISO-10303-21;\nADJ\nEND-ISO-10303-21;\n")
    (base / "partition.json").write_bytes(b'{"schema":"ada.hexpipe/partition@1","options":{"target_size":0.05}}')
    (base / "partition.step").write_bytes(b"ISO-10303-21;\nPART\nEND-ISO-10303-21;\n")
    (base / "excludes.json").write_bytes(b'{"schema":"ada.hexpipe/excludes@1","entries":[{"body":"99PL01"}]}')
    (base / "report.json").write_bytes(b'{"coverage":1.0}')
    (base / "mesh.vol.bin").write_bytes(b"ADAMVOL1MESHBYTES")
    (base / "mesh.npz").write_bytes(b"NPZBYTES")
    (base / "node_abq.odb").write_bytes(b"ODBRESULTBYTES")

    key = "fea-objects/node.adafea"
    fea_setup = {
        "schema": "ada.hexpipe/fea-setup@1",
        "name": "node",
        "bcs": [
            {
                "id": "bc1",
                "name": "Base Fixed",
                "enabled": True,
                "target": {"kind": "mesh-node", "nodeIds": [1, 2, 3]},
            },
            {
                "id": "bc_geo",
                "name": "Geo Face Pin",
                "enabled": True,
                "target": {"kind": "geo-face", "source": "partition", "ids": [7], "locators": []},
            },
            {
                "id": "bc_disabled",
                "name": "Disabled Node BC",
                "enabled": False,
                "target": {"kind": "mesh-node", "nodeIds": [9]},
            },
        ],
        "loads": [
            {
                "id": "ld1",
                "name": "Tip Pressure",
                "kind": "surface-pressure",
                "enabled": True,
                "target": {"kind": "mesh-face", "faces": [{"element": 10, "localFace": 0}]},
            }
        ],
        "couplings": [
            {
                "id": "cp1",
                "name": "Rigid Link",
                "enabled": True,
                "master": {"kind": "mesh-node", "nodeId": 42},
                "slave": {"kind": "geo-face", "source": "adjusted", "ids": [2], "locators": []},
            }
        ],
    }

    r = _save(
        client,
        key=key,
        name="Node Self Contained",
        mesh_key="_fea_objects/node/mesh.vol.bin",
        mesh_npz_key="_fea_objects/node/mesh.npz",
        setup={},
        source_cad={
            "kind": "file",
            "key": "_fea_objects/node/raw_input.step",
            "adjusted_step_key": "_fea_objects/node/input_regularised.step",
        },
        partition={
            "partition_doc_key": "_fea_objects/node/partition.json",
            "partition_step_key": "_fea_objects/node/partition.step",
            "excludes_key": "_fea_objects/node/excludes.json",
            "report_key": "_fea_objects/node/report.json",
            "coverage": 1.0,
            "cell_count": 346,
        },
        fea_setup=fea_setup,
        runs=[
            {
                "id": "abaqus-1",
                "solver": "abaqus",
                "status": "done",
                "revision": 1,
                "result_key": "_fea_objects/node/node_abq.odb",
                "result_format": "odb",
            }
        ],
    )
    assert r.status_code == 200, r.text

    # GET reports the 3 enabled mesh-bound conditions (ignoring geo-face and disabled BC)
    got = client.get(f"/api/scopes/{SCOPE}/fea/objects/{key}")
    assert got.status_code == 200, got.text
    bound = got.json()["mesh_bound_conditions"]
    assert [(b["category"], b["name"], b["target_kind"]) for b in bound] == [
        ("BC", "Base Fixed", "mesh-node"),
        ("Load", "Tip Pressure", "mesh-face"),
        ("Coupling", "Rigid Link", "mesh-node"),
    ]

    # 1. Default download (include_mesh=true, include_results=true): full self-contained ZIP
    dl_full = client.get(f"/api/scopes/{SCOPE}/fea/objects/download/{key}")
    assert dl_full.status_code == 200, dl_full.text
    assert dl_full.headers["content-type"] == "application/zip"
    assert dl_full.headers["x-adafea-mesh-bound-count"] == "3"
    with zipfile.ZipFile(io.BytesIO(dl_full.content), "r") as zf:
        names = set(zf.namelist())
        assert {
            BUNDLE_MANIFEST_NAME,
            "cad/raw_input.step",
            "cad/input_regularised.step",
            "partition/partition.json",
            "partition/partition.step",
            "partition/excludes.json",
            "partition/report.json",
            "fea/fea_setup.json",
            "mesh/mesh.vol.bin",
            "mesh/mesh.npz",
            "results/abaqus_1/node_abq.odb",
        } <= names
        manifest = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
        assert manifest["bundle"]["schema"] == BUNDLE_SCHEMA
        assert manifest["bundle"]["include_mesh"] is True
        assert manifest["bundle"]["include_results"] is True
        assert len(manifest["bundle"]["mesh_bound_conditions"]) == 3

    # FeaAnalysis.loads() transparently reads the downloaded ZIP bundle too
    reloaded = FeaAnalysis.loads(dl_full.content)
    assert reloaded.name == "Node Self Contained"
    assert len(mesh_bound_conditions(reloaded)) == 3

    # 2. Download with mesh & results toggled OFF: CAD + partition + FEA conditions remain; mesh & results omitted
    dl_light = client.get(f"/api/scopes/{SCOPE}/fea/objects/download/{key}?include_mesh=false&include_results=false")
    assert dl_light.status_code == 200, dl_light.text
    with zipfile.ZipFile(io.BytesIO(dl_light.content), "r") as zf:
        names = set(zf.namelist())
        assert "cad/raw_input.step" in names
        assert "partition/partition.json" in names
        assert "partition/excludes.json" in names
        assert "fea/fea_setup.json" in names
        assert not any(n.startswith("mesh/") for n in names)
        assert not any(n.startswith("results/") for n in names)
        manifest = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
        assert manifest["bundle"]["include_mesh"] is False
        assert manifest["bundle"]["include_results"] is False

    # 3. Re-import the downloaded full ZIP bundle under a new key: unpacks assets into an isolated _fea_objects/ prefix
    up_full = client.put(f"/api/scopes/{SCOPE}/blobs/reimported_full.adafea", content=dl_full.content)
    assert up_full.status_code == 201, up_full.text
    assert up_full.json()["unpacked_assets"] >= 8
    imp_full = client.get(f"/api/scopes/{SCOPE}/fea/objects/reimported_full.adafea")
    assert imp_full.status_code == 200, imp_full.text
    imp_obj = imp_full.json()["object"]
    assert imp_obj["source_cad"]["key"].startswith("_fea_objects/reimported_full_")
    assert imp_obj["partition"]["partition_step_key"].startswith("_fea_objects/reimported_full_")
    assert imp_obj["mesh"]["key"].startswith("_fea_objects/reimported_full_")
    assert imp_obj["runs"][0]["result_key"].startswith("_fea_objects/reimported_full_")
    # Unpacked assets are genuinely stored and readable independently of the original object
    assert client.get(f"/api/scopes/{SCOPE}/blobs/{imp_obj['source_cad']['key']}").status_code == 200
    assert client.get(f"/api/scopes/{SCOPE}/blobs/{imp_obj['partition']['partition_step_key']}").status_code == 200
    assert client.get(f"/api/scopes/{SCOPE}/blobs/{imp_obj['mesh']['key']}").status_code == 200
    assert client.get(f"/api/scopes/{SCOPE}/blobs/{imp_obj['runs'][0]['result_key']}").status_code == 200

    # 4. Re-import the light ZIP bundle (mesh & results OFF): CAD/partition unpacked, runs cleared, mesh isolated
    up_light = client.put(f"/api/scopes/{SCOPE}/blobs/reimported_light.adafea", content=dl_light.content)
    assert up_light.status_code == 201, up_light.text
    imp_light = client.get(f"/api/scopes/{SCOPE}/fea/objects/reimported_light.adafea")
    assert imp_light.status_code == 200, imp_light.text
    imp_light_obj = imp_light.json()["object"]
    assert imp_light_obj["source_cad"]["key"].startswith("_fea_objects/reimported_light_")
    assert imp_light_obj["partition"]["partition_doc_key"].startswith("_fea_objects/reimported_light_")
    assert imp_light_obj.get("runs", []) == []
    assert imp_light_obj["mesh"]["key"].startswith("_fea_objects/reimported_light_")
    assert imp_light_obj["mesh"]["size"] == 0
