"""Storage-key access enforcement on FEA objects and other routes that fetch referenced keys.

Covers:
* Preference keys (``_prefs/`` including leading slashes, dot segments, backslashes, ``.gz``
  and derived variants) refused across every key field of an FEA object on save, plain-JSON
  upload, export, and download (omitted from the ZIP archive and named in ``bundle.missing``).
* Simulation run keys (``_simulations/<run>/``) refused on save, plain-JSON upload, and download
  when the run's gated plugin is off for the caller, and included normally when access is on.
* Regression tests for other REST routes that fetch keys referenced in requests or stored
  documents (``/rpc``, ``/files/meta``, ``/clash-detail``, ``/clash-check``,
  ``/fem/partition-runs``, ``/simulations``, ``/convert``, ``/utility``, ``/derived``,
  ``/fea/result-meta``, ``/equipment-types/.../cad-from-scope``, ``/procedural-engines/.../resolve``).
* Real-PostgreSQL end-to-end verification (when ``ADA_TEST_POSTGRES_URL`` is set).
"""

# ruff: noqa: F811 -- pytest fixtures imported from sibling modules

from __future__ import annotations

import hashlib
import io
import json
import os
import pathlib
import tempfile
import zipfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-fea-auth-"))

import pytest  # noqa: E402

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.fb_wrap_model_gen import (  # noqa: E402
    CommandTypeDC,
    MessageDC,
    ServerDC,
    TargetTypeDC,
)
from ada.comms.fb_wrap_serializer import serialize_root_message  # noqa: E402
from ada.comms.rest import auth as auth_module  # noqa: E402
from ada.comms.rest import simulation_runs  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.auth import User  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.converters.keys import is_preference_key  # noqa: E402
from ada.comms.rest.routes.preferences import preference_file_key  # noqa: E402
from ada.simulation.fea_object import BUNDLE_MANIFEST_NAME, SCHEMA  # noqa: E402
from ada.simulation.runs import new_run_record, run_record_key  # noqa: E402

from .test_plugin_access import GATE, _refused, gated, stored_run  # noqa: E402, F401
from .test_run_file_access import API as USER_API  # noqa: E402
from .test_run_file_access import SCOPE as USER_SCOPE  # noqa: E402
from .test_run_file_access import _turn_on, member, server  # noqa: E402, F401

POSTGRES_URL = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip()
needs_postgres = pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")

SHARED_API = "/api/scopes/shared"
PREF_SECRET = b'{"secret_layout":"do-not-leak-9f8e7d"}'
PREF_HASH = hashlib.sha256(PREF_SECRET).hexdigest()
PREF_KEY = preference_file_key("other-user-sub", "layout")
PREF_FEM_KEY = f"{PREF_KEY.rsplit('/', 1)[0]}/secret.fem"
MESH_BYTES = b"IDENT     1.00000000E+00\n"
MESH_KEY = "models/own.fem"


def _settings(path: pathlib.Path, database_url: str = "") -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None,
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="ada-viewer-jobs",
            durable="w",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url=database_url,
    )


def _write(root: pathlib.Path, scope_dir: str, key: str, data: bytes) -> pathlib.Path:
    p = root / scope_dir / key
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


# Every one of the 20 key fields on FeaAnalysis: (label, post_body_patch, stored_dict_patch)
def _all_fea_key_fields(target_key: str, mesh_target_key: str | None = None) -> list[tuple[str, dict, dict]]:
    mt = mesh_target_key or target_key
    base_mesh = {"key": MESH_KEY, "format": "sesam"}
    return [
        # FeaMeshRef (3)
        ("mesh.key", {"mesh_key": mt}, {"mesh": {"key": mt, "format": "sesam"}}),
        ("mesh.glb_key", {"mesh_glb_key": target_key}, {"mesh": {**base_mesh, "glb_key": target_key}}),
        ("mesh.npz_key", {"mesh_npz_key": target_key}, {"mesh": {**base_mesh, "npz_key": target_key}}),
        # FeaSourceCadRef (8)
        (
            "source_cad.key",
            {"source_cad": {"kind": "file", "key": target_key}},
            {"source_cad": {"kind": "file", "key": target_key}},
        ),
        (
            "source_cad.input_glb_key",
            {"source_cad": {"kind": "file", "input_glb_key": target_key}},
            {"source_cad": {"kind": "file", "input_glb_key": target_key}},
        ),
        (
            "source_cad.input_topo_key",
            {"source_cad": {"kind": "file", "input_topo_key": target_key}},
            {"source_cad": {"kind": "file", "input_topo_key": target_key}},
        ),
        (
            "source_cad.input_manifest_key",
            {"source_cad": {"kind": "file", "input_manifest_key": target_key}},
            {"source_cad": {"kind": "file", "input_manifest_key": target_key}},
        ),
        (
            "source_cad.adjusted_step_key",
            {"source_cad": {"kind": "file", "adjusted_step_key": target_key}},
            {"source_cad": {"kind": "file", "adjusted_step_key": target_key}},
        ),
        (
            "source_cad.adjusted_glb_key",
            {"source_cad": {"kind": "file", "adjusted_glb_key": target_key}},
            {"source_cad": {"kind": "file", "adjusted_glb_key": target_key}},
        ),
        (
            "source_cad.adjusted_key",
            {"source_cad": {"kind": "file", "adjusted_key": target_key}},
            {"source_cad": {"kind": "file", "adjusted_key": target_key}},
        ),
        (
            "source_cad.partition_key",
            {"source_cad": {"kind": "file", "partition_key": target_key}},
            {"source_cad": {"kind": "file", "partition_key": target_key}},
        ),
        # FeaPartitionRef (7)
        (
            "partition.partition_doc_key",
            {"partition": {"partition_doc_key": target_key}},
            {"partition": {"partition_doc_key": target_key}},
        ),
        (
            "partition.partition_step_key",
            {"partition": {"partition_step_key": target_key}},
            {"partition": {"partition_step_key": target_key}},
        ),
        ("partition.topo_key", {"partition": {"topo_key": target_key}}, {"partition": {"topo_key": target_key}}),
        ("partition.report_key", {"partition": {"report_key": target_key}}, {"partition": {"report_key": target_key}}),
        (
            "partition.excludes_key",
            {"partition": {"excludes_key": target_key}},
            {"partition": {"excludes_key": target_key}},
        ),
        (
            "partition.journal_key",
            {"partition": {"journal_key": target_key}},
            {"partition": {"journal_key": target_key}},
        ),
        ("partition.specs_key", {"partition": {"specs_key": target_key}}, {"partition": {"specs_key": target_key}}),
        # FeaSolverRunRecord (2)
        (
            "runs.result_key",
            {"runs": [{"id": "r1", "solver": "calculix", "result_key": target_key}]},
            {"runs": [{"id": "r1", "solver": "calculix", "result_key": target_key}]},
        ),
        (
            "runs.deck_key",
            {"runs": [{"id": "r1", "solver": "calculix", "deck_key": target_key}]},
            {"runs": [{"id": "r1", "solver": "calculix", "deck_key": target_key}]},
        ),
    ]


def _stored_obj_bytes(patch: dict) -> bytes:
    doc = {
        "schema": SCHEMA,
        "id": "obj-00000001",
        "name": "o",
        "revision": 1,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "mesh": {"key": MESH_KEY, "format": "sesam"},
        "setup": {},
        **patch,
    }
    return json.dumps(doc).encode("utf-8")


# ── Pure preference-key detection ────────────────────────────────────────────


@pytest.mark.parametrize(
    "key",
    [
        "_prefs/0123456789abcdef/layout.json",
        "/_prefs/0123456789abcdef/layout.json",
        "///_prefs/0123456789abcdef/layout.json",
        "./_prefs/0123456789abcdef/layout.json",
        "a/../_prefs/0123456789abcdef/layout.json",
        "../_prefs/0123456789abcdef/layout.json",
        "_prefs\\0123456789abcdef\\layout.json",
        "_prefs/0123456789abcdef/layout.json.gz",
        " _prefs/0123456789abcdef/layout.json ",
        "_prefs",
        "_prefs/",
        "_derived/_prefs/0123456789abcdef/layout.json.glb",
        "_reconvert/_prefs/0123456789abcdef/layout.json.glb",
        "_derived/some-plugin/v1/file/_prefs/0123456789abcdef/layout.json/out.json",
    ],
)
def test_is_preference_key_matches_all_variants(key):
    assert is_preference_key(key) is True


@pytest.mark.parametrize(
    "key",
    [
        "",
        "models/a.ifc",
        "models/_prefs/layout.json",
        "_prefs_other/layout.json",
        "_derived/models/a.ifc.glb",
    ],
)
def test_is_preference_key_ignores_ordinary_keys(key):
    assert is_preference_key(key) is False


# ── Non-admin shared scope fixture (no DB) ──────────────────────────────────


@pytest.fixture
def shared_client(tmp_path):
    root = tmp_path / "store"
    _write(root, "shared", MESH_KEY, MESH_BYTES)
    _write(root, "shared", PREF_KEY, PREF_SECRET)
    _write(root, "shared", PREF_FEM_KEY, PREF_SECRET)
    app = create_app(_settings(root))
    non_admin = User(sub="regular-member", email="m@example.test", display_name="Member", groups=(), is_admin=False)
    app.dependency_overrides[auth_module.current_user] = lambda: non_admin
    with TestClient(app) as c:
        c.store_root = root
        yield c


# ── FEA objects: _prefs/ refused on save, upload, export, omitted on download ─


@pytest.mark.parametrize("field_name, post_patch, _", _all_fea_key_fields(PREF_KEY, PREF_FEM_KEY))
def test_fea_object_save_refuses_preference_key_in_every_field(shared_client, field_name, post_patch, _):
    # Sanity: blob route refuses the preference file with 404.
    assert shared_client.get(f"{SHARED_API}/blobs/{PREF_KEY}").status_code == 404

    body = {"key": f"o-{field_name}.adafea", "mesh_key": MESH_KEY, "setup": {}, **post_patch}
    r = shared_client.post(f"{SHARED_API}/fea/objects", json=body)
    assert r.status_code == 404, (field_name, r.status_code, r.text)
    assert PREF_HASH not in r.text
    assert str(len(PREF_SECRET)) not in r.text
    assert not (shared_client.store_root / "shared" / f"o-{field_name}.adafea").exists()


def test_fea_object_save_refuses_preference_key_in_append_run_and_object_key(shared_client):
    assert (
        shared_client.post(
            f"{SHARED_API}/fea/objects",
            json={"key": "o.adafea", "mesh_key": MESH_KEY, "setup": {}},
        ).status_code
        == 200
    )
    for field in ("result_key", "deck_key"):
        r = shared_client.post(
            f"{SHARED_API}/fea/objects",
            json={"key": "o.adafea", "append_run": {"id": "r1", "solver": "calculix", field: PREF_KEY}},
        )
        assert r.status_code == 404, (field, r.status_code, r.text)
    # Object key itself under _prefs/
    r_key = shared_client.post(
        f"{SHARED_API}/fea/objects",
        json={"key": "_prefs/0123456789abcdef/evil.adafea", "mesh_key": MESH_KEY, "setup": {}},
    )
    assert r_key.status_code == 404


def test_fea_object_plain_json_upload_refuses_preference_key(shared_client):
    raw = _stored_obj_bytes({"mesh": {"key": MESH_KEY, "glb_key": PREF_KEY, "format": "sesam"}})
    r = shared_client.put(f"{SHARED_API}/blobs/uploaded.adafea", content=raw)
    assert r.status_code == 404, r.text
    assert not (shared_client.store_root / "shared" / "uploaded.adafea").exists()


@pytest.mark.parametrize("field_name, _, stored_patch", _all_fea_key_fields(PREF_KEY, PREF_FEM_KEY))
def test_fea_object_download_omits_preference_key_in_every_field_and_names_it_in_manifest(
    shared_client, field_name, _, stored_patch
):
    obj_key = f"preexisting-{field_name}.adafea"
    _write(shared_client.store_root, "shared", obj_key, _stored_obj_bytes(stored_patch))

    r = shared_client.get(f"{SHARED_API}/fea/objects/download/{obj_key}")
    assert r.status_code == 200, (field_name, r.status_code, r.text)
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        names = zf.namelist()
        for name in names:
            assert PREF_SECRET not in zf.read(name), (field_name, name)
        assert not any(name.endswith("layout.json") or name.endswith("secret.fem") for name in names), names
        manifest = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
    expected_missing = PREF_FEM_KEY if field_name == "mesh.key" else PREF_KEY
    assert expected_missing in manifest["bundle"].get("missing", []), (field_name, manifest["bundle"])


@pytest.mark.parametrize(
    "variant",
    [
        f"/{PREF_KEY}",
        f"models/../{PREF_KEY}",
        f"./{PREF_KEY}",
        f"{PREF_KEY}.gz",
        f"_derived/{PREF_KEY}.glb",
    ],
)
def test_fea_object_save_and_download_refuse_preference_key_variants(shared_client, variant):
    # Save refused with 404
    r = shared_client.post(
        f"{SHARED_API}/fea/objects",
        json={"key": "v.adafea", "mesh_key": MESH_KEY, "mesh_glb_key": variant, "setup": {}},
    )
    assert r.status_code == 404, (variant, r.status_code, r.text)

    # Pre-existing object on disk omits the file and names it in manifest
    _write(
        shared_client.store_root,
        "shared",
        "pre.adafea",
        _stored_obj_bytes({"mesh": {"key": MESH_KEY, "glb_key": variant, "format": "sesam"}}),
    )
    dl = shared_client.get(f"{SHARED_API}/fea/objects/download/pre.adafea")
    assert dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
        for name in zf.namelist():
            assert PREF_SECRET not in zf.read(name)
        manifest = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
    assert variant in manifest["bundle"].get("missing", [])


def test_fea_object_export_refuses_preexisting_preference_mesh(shared_client):
    _write(
        shared_client.store_root,
        "shared",
        "pref-export.adafea",
        _stored_obj_bytes({"mesh": {"key": PREF_FEM_KEY, "format": "sesam"}}),
    )
    r = shared_client.post(f"{SHARED_API}/fea/objects/export", json={"key": "pref-export.adafea", "format": "abaqus"})
    assert r.status_code == 404, r.text


# ── Simulation run access on FEA objects (save, upload, download) ────────────


def test_fea_object_run_file_refused_when_plugin_off_and_included_when_on(server):
    run_mesh = f"_simulations/{server.run_id}/mesh.fem"
    run_glb = f"_simulations/{server.run_id}/mesh.glb"
    run_secret = b"SIM-RUN-SECRET-PAYLOAD"
    _write(server.store_root, USER_SCOPE, MESH_KEY, MESH_BYTES)
    _write(server.store_root, USER_SCOPE, run_mesh, run_secret)
    _write(server.store_root, USER_SCOPE, run_glb, run_secret)
    run_hash = hashlib.sha256(run_secret).hexdigest()

    # Plugin off: save refuses without leaking sha256/size
    for body in (
        {"key": "o1.adafea", "mesh_key": run_mesh, "setup": {}},
        {"key": "o1.adafea", "mesh_key": MESH_KEY, "mesh_glb_key": run_glb, "setup": {}},
        {"key": "o1.adafea", "mesh_key": MESH_KEY, "source_cad": {"kind": "file", "key": run_glb}, "setup": {}},
        {"key": "o1.adafea", "mesh_key": MESH_KEY, "partition": {"partition_doc_key": run_glb}, "setup": {}},
    ):
        r = server.post(f"{USER_API}/fea/objects", json=body)
        assert _refused(r), (body, r.status_code, r.text)
        assert run_hash not in r.text

    # Plugin off: plain JSON .adafea upload via PUT /blobs refused
    raw = _stored_obj_bytes({"mesh": {"key": MESH_KEY, "glb_key": run_glb, "format": "sesam"}})
    assert _refused(server.put(f"{USER_API}/blobs/uploaded.adafea", content=raw))

    # Pre-existing object referencing run file: download refused when plugin off
    _write(server.store_root, USER_SCOPE, "pre-run.adafea", raw)
    assert _refused(server.get(f"{USER_API}/fea/objects/download/pre-run.adafea"))

    # Turn plugin ON: save and download both work and include the run's file
    _turn_on(server)
    r_ok = server.post(
        f"{USER_API}/fea/objects",
        json={"key": "allowed.adafea", "mesh_key": MESH_KEY, "mesh_glb_key": run_glb, "setup": {}},
    )
    assert r_ok.status_code == 200, r_ok.text
    dl = server.get(f"{USER_API}/fea/objects/download/allowed.adafea")
    assert dl.status_code == 200, dl.text
    with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
        assert zf.read("mesh/mesh.glb") == run_secret


# ── Other audited routes refuse _prefs/ via the shared helper ────────────────


def test_other_routes_refuse_preference_keys(shared_client):
    root = shared_client.store_root
    pref_dir = PREF_KEY.rsplit("/", 1)[0]
    pref_glb = f"{pref_dir}/secret.glb"
    pref_meta = f"{pref_dir}/secret.meta.json"
    pref_step = f"{pref_dir}/secret.step"
    _write(root, "shared", pref_glb, b"glTF-secret")
    _write(root, "shared", pref_meta, json.dumps({"schema": "ada.files/meta@1", "secret": True}).encode())
    _write(root, "shared", pref_step, b"ISO-10303-21;\nEND-ISO-10303-21;\n")

    # 1. GET /files/meta
    r = shared_client.get(f"{SHARED_API}/files/meta", params={"key": pref_meta})
    assert r.status_code == 404, r.text
    assert shared_client.get(f"{SHARED_API}/files/meta", params={"key": pref_glb}).status_code == 404

    # 2. POST /rpc VIEW_FILE_OBJECT
    msg = MessageDC(
        instance_id=1,
        command_type=CommandTypeDC.VIEW_FILE_OBJECT,
        target_group=TargetTypeDC.SERVER,
        client_type=TargetTypeDC.WEB,
        server=ServerDC(get_file_object_by_name=pref_glb),
    )
    rpc_r = shared_client.post("/api/rpc", content=serialize_root_message(msg), headers={"X-Scope": "shared"})
    assert rpc_r.status_code == 404, rpc_r.text

    # 3. POST /clash-detail (direct result_key and stored group provenance)
    assert (
        shared_client.post(
            f"{SHARED_API}/clash-detail",
            json={"result_key": PREF_KEY, "joint_ids": ["j1"], "spec": "s"},
        ).status_code
        == 404
    )
    from ada.clash.result import ClashResult

    group_result = ClashResult(
        source_key="group:tok-1",
        options={},
        joints=(),
        groups=(),
        provenance={
            "group": {
                "name": "g",
                "members": [{"target": {"kind": "file", "source_key": PREF_KEY}, "element": "b1", "path": ["b1"]}],
            }
        },
    )
    group_result_key = "_derived/clash/group-tok/result.json"
    _write(root, "shared", group_result_key, group_result.to_json())
    assert (
        shared_client.post(
            f"{SHARED_API}/clash-detail",
            json={"result_key": group_result_key, "joint_ids": ["j1"], "spec": "s"},
        ).status_code
        == 404
    )

    # 4. POST /clash-check & POST /clash-check/geometry-plan
    assert shared_client.post(f"{SHARED_API}/clash-check", json={"source_key": PREF_KEY}).status_code == 404
    assert (
        shared_client.post(
            f"{SHARED_API}/clash-check/geometry-plan",
            json={
                "geometry_provider": "prov",
                "group": {
                    "name": "g",
                    "members": [{"target": {"kind": "file", "source_key": PREF_KEY}, "element": "b1"}],
                },
            },
        ).status_code
        == 404
    )

    # 5. POST /fem/partition-runs
    assert shared_client.post(f"{SHARED_API}/fem/partition-runs", json={"specs_key": PREF_KEY}).status_code == 404

    # 6. POST /convert & POST /utility
    assert (
        shared_client.post(f"{SHARED_API}/convert", json={"source_key": pref_step, "target_format": "glb"}).status_code
        == 404
    )
    assert (
        shared_client.post(f"{SHARED_API}/utility", json={"source_key": pref_glb, "utility_name": "any"}).status_code
        == 404
    )

    # 7. GET /derived
    assert shared_client.get(f"{SHARED_API}/derived", params={"source": pref_step}).status_code == 404

    # 8. GET /result-meta, POST /fea/artefacts, POST /fea/artefact
    # Confirm ordinary non-FEA extensions hit 415 so the 404 for _prefs/ proves require_key_access ran.
    assert shared_client.get(f"{SHARED_API}/result-meta", params={"key": "models/not-fea.json"}).status_code == 415
    assert shared_client.get(f"{SHARED_API}/result-meta", params={"key": PREF_KEY}).status_code == 404
    assert (
        shared_client.post(
            f"{SHARED_API}/fea/artefacts", params={"source": "models/not-fea.json"}, content=b"x"
        ).status_code
        == 415
    )
    assert (
        shared_client.post(f"{SHARED_API}/fea/artefacts", params={"source": PREF_KEY}, content=b"x").status_code == 404
    )
    assert (
        shared_client.post(
            f"{SHARED_API}/fea/artefact",
            params={"source": "models/not-fea.json", "name": "fea.manifest.json"},
            content=b"x",
        ).status_code
        == 415
    )
    assert (
        shared_client.post(
            f"{SHARED_API}/fea/artefact", params={"source": PREF_KEY, "name": "fea.manifest.json"}, content=b"x"
        ).status_code
        == 404
    )

    # 9. POST /equipment-types/{id}/cad-from-scope
    eq = shared_client.post(f"{SHARED_API}/equipment-types", json={"name": "Custom Unit"})
    assert eq.status_code == 201, eq.text
    tid = eq.json()["id"]
    assert (
        shared_client.post(
            f"{SHARED_API}/equipment-types/{tid}/cad-from-scope",
            json={"source_key": pref_step},
        ).status_code
        == 404
    )

    # 10. POST /simulations
    from ada import plugins
    from ada.simulation import register_simulation_provider
    from ada.simulation.testing import FakeSimulationProvider

    plugins.reset_registry()
    try:
        register_simulation_provider(FakeSimulationProvider("plain-sim"))
        sim_r = shared_client.post(
            f"{SHARED_API}/simulations",
            json={"provider": "plain-sim", "parameters": {"steps": 1}, "inputs": [PREF_KEY]},
        )
        assert sim_r.status_code == 404, sim_r.text
    finally:
        plugins.reset_registry()


def test_fea_object_save_allows_resending_existing_deleted_run_but_refuses_new_deleted_run(shared_client):
    """Updating setup on an existing FEA object that already references a deleted simulation run
    succeeds when the full object is resent, while introducing a brand-new reference to a deleted
    run is refused with 404."""
    from ada.simulation.runs import deleted_key

    scope_dir = "users/regular-member"
    api = "/api/scopes/user:me"
    deleted_run_id = "11111111222222223333333344444444"
    other_deleted_id = "55555555666666667777777788888888"
    deleted_cad = f"_simulations/{deleted_run_id}/cad.step"
    other_deleted_cad = f"_simulations/{other_deleted_id}/cad.step"
    _write(shared_client.store_root, scope_dir, MESH_KEY, MESH_BYTES)
    _write(shared_client.store_root, scope_dir, deleted_cad, b"ISO-10303-21;\n")
    _write(shared_client.store_root, scope_dir, deleted_key(other_deleted_id), b"")

    # Save while the run exists, then mark the run deleted.
    r_init = shared_client.post(
        f"{api}/fea/objects",
        json={
            "key": "with-deleted.adafea",
            "mesh_key": MESH_KEY,
            "source_cad": {"kind": "file", "key": deleted_cad},
            "setup": {},
        },
    )
    assert r_init.status_code == 200, r_init.text
    (shared_client.store_root / scope_dir / deleted_cad).unlink()
    _write(shared_client.store_root, scope_dir, deleted_key(deleted_run_id), b"")

    # Resending the existing deleted-run reference while updating setup succeeds.
    r_ok = shared_client.post(
        f"{api}/fea/objects",
        json={
            "key": "with-deleted.adafea",
            "mesh_key": MESH_KEY,
            "source_cad": {"kind": "file", "key": deleted_cad},
            "setup": {"solver": {"cpus": 2}},
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["object"]["setup"] == {"solver": {"cpus": 2}}

    # Introducing a newly supplied reference to another deleted run is refused with 404.
    r_new = shared_client.post(
        f"{api}/fea/objects",
        json={
            "key": "with-deleted.adafea",
            "mesh_key": MESH_KEY,
            "source_cad": {"kind": "file", "key": other_deleted_cad},
            "setup": {},
        },
    )
    assert r_new.status_code == 404, r_new.text


# ── Real PostgreSQL end-to-end tests ─────────────────────────────────────────


@needs_postgres
def test_postgres_fea_object_and_procedural_engine_key_access(tmp_path, monkeypatch):
    """End-to-end against real PostgreSQL:
    * Non-admin without plugin access: _prefs/ -> 404, restricted _simulations/<run>/ -> 403.
    * Granting plugin access in real Postgres allows save + download of the run's files.
    * Admin can access the gated run's files when switched on, and still cannot read _prefs/ via FEA download.
    * Procedural engine update ignores user-injected wheel_key and /resolve refuses forbidden wheel_key.
    """
    from ada import plugins
    from ada.comms.rest import db as db_module
    from ada.simulation import declare_access_gate, register_simulation_provider
    from ada.simulation.testing import FakeSimulationProvider

    class Gated(FakeSimulationProvider):
        access_gate = GATE

    root = tmp_path / "pg-store"
    _write(root, "shared", MESH_KEY, MESH_BYTES)
    _write(root, "shared", PREF_KEY, PREF_SECRET)

    run_id = "abcdef0123456789abcdef0123456789"
    run_glb = f"_simulations/{run_id}/mesh.glb"
    run_payload = b"PG-REAL-RUN-DATA"
    _write(root, "shared", run_glb, run_payload)

    regular = User(sub="pg-member-1", email="m1@example.test", display_name="Member 1", groups=(), is_admin=False)
    admin = User(sub="pg-admin-1", email="a1@example.test", display_name="Admin 1", groups=("admins",), is_admin=True)
    active = {"user": regular}

    plugins.reset_registry()
    simulation_runs.SETTLED.clear()
    try:
        declare_access_gate("gated-sim", GATE)
        register_simulation_provider(Gated("gated-sim"))

        # Write a real settled run record owned by the gated provider.
        rec = new_run_record(
            run_id=run_id,
            provider={"id": "gated-sim", "label": "Gated", "access_gate": GATE},
            parameters={},
            inputs=[],
            started_by={"id": admin.sub, "display": admin.sub},
        )
        rec["status"] = "done"
        _write(root, "shared", run_record_key(run_id), json.dumps(rec).encode("utf-8"))

        app = create_app(_settings(root, database_url=POSTGRES_URL))
        app.dependency_overrides[auth_module.current_user] = lambda: active["user"]

        with TestClient(app) as c:
            # 1. Preference key refused on save, omitted on pre-existing download.
            assert (
                c.post(
                    f"{SHARED_API}/fea/objects",
                    json={"key": "pg-pref.adafea", "mesh_key": MESH_KEY, "mesh_glb_key": PREF_KEY, "setup": {}},
                ).status_code
                == 404
            )
            _write(
                root,
                "shared",
                "pg-pre-pref.adafea",
                _stored_obj_bytes({"mesh": {"key": MESH_KEY, "glb_key": PREF_KEY, "format": "sesam"}}),
            )
            dl_pref = c.get(f"{SHARED_API}/fea/objects/download/pg-pre-pref.adafea")
            assert dl_pref.status_code == 200
            with zipfile.ZipFile(io.BytesIO(dl_pref.content)) as zf:
                assert not any(PREF_SECRET in zf.read(n) for n in zf.namelist())
                manifest = json.loads(zf.read(BUNDLE_MANIFEST_NAME))
                assert PREF_KEY in manifest["bundle"].get("missing", [])

            # 2. Restricted run file refused for regular user with plugin access off.
            assert _refused(
                c.post(
                    f"{SHARED_API}/fea/objects",
                    json={"key": "pg-run.adafea", "mesh_key": MESH_KEY, "mesh_glb_key": run_glb, "setup": {}},
                )
            )
            _write(
                root,
                "shared",
                "pg-pre-run.adafea",
                _stored_obj_bytes({"mesh": {"key": MESH_KEY, "glb_key": run_glb, "format": "sesam"}}),
            )
            assert _refused(c.get(f"{SHARED_API}/fea/objects/download/pg-pre-run.adafea"))

            # 3. Admin turns plugin access ON for regular user via real Postgres route.
            active["user"] = admin
            grant = c.put(
                "/api/admin/plugin-access",
                json={"principal_kind": "user", "principal": regular.sub, "plugin_id": GATE, "enabled": True},
            )
            assert grant.status_code == 200, grant.text

            # Regular user can now save and download with the run's file included.
            active["user"] = regular
            saved = c.post(
                f"{SHARED_API}/fea/objects",
                json={"key": "pg-run.adafea", "mesh_key": MESH_KEY, "mesh_glb_key": run_glb, "setup": {}},
            )
            assert saved.status_code == 200, saved.text
            dl_run = c.get(f"{SHARED_API}/fea/objects/download/pg-run.adafea")
            assert dl_run.status_code == 200, dl_run.text
            with zipfile.ZipFile(io.BytesIO(dl_run.content)) as zf:
                assert zf.read("mesh/mesh.glb") == run_payload

            # Clean up plugin_access row in real Postgres.
            active["user"] = admin
            c.request(
                "DELETE",
                "/api/admin/plugin-access",
                json={"principal_kind": "user", "principal": regular.sub, "plugin_id": GATE},
            )

            # 4. Procedural engine wheel_key: user update cannot inject _prefs/, and /resolve refuses it.
            active["user"] = regular
            eng = c.post(f"{SHARED_API}/procedural-engines", json={"name": "Wheel Auth Test"})
            assert eng.status_code == 201, eng.text
            eid = eng.json()["id"]
            try:
                up = c.put(
                    f"{SHARED_API}/procedural-engines/{eid}",
                    json={
                        "name": "Wheel Auth Test",
                        "doc": {
                            "kind": "wheel",
                            "repo_url": "https://example.invalid/repo.git",
                            "entrypoint": "m:run",
                            "wheel_key": PREF_KEY,
                        },
                        "base_revision": 0,
                    },
                )
                assert up.status_code == 200, up.text
                got = c.get(f"{SHARED_API}/procedural-engines/{eid}").json()
                assert got["doc"].get("wheel_key") is None

                # Even if a forbidden wheel_key is already stored in DB, /resolve refuses to presign it.
                pool = app.state.db_pool
                storage = app.state.rest.storage
                monkeypatch.setattr(type(storage), "supports_presigned_uploads", property(lambda self: True))

                async def _fake_presign(scope, key, **kw):
                    return f"https://s3.invalid/{scope.prefix()}/{key}"

                monkeypatch.setattr(storage, "presigned_get_url", _fake_presign)
                c.portal.call(db_module.set_procedural_engine_wheel, pool, eid, PREF_KEY)
                res_pref = c.get(f"{SHARED_API}/procedural-engines/{eid}/resolve")
                assert res_pref.status_code == 404, res_pref.text

                c.portal.call(db_module.set_procedural_engine_wheel, pool, eid, run_glb)
                res_run = c.get(f"{SHARED_API}/procedural-engines/{eid}/resolve")
                assert _refused(res_run), (res_run.status_code, res_run.text)
            finally:
                c.delete(f"{SHARED_API}/procedural-engines/{eid}")
    finally:
        simulation_runs.SETTLED.clear()
        plugins.reset_registry()
