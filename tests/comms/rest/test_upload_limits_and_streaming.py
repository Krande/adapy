"""Upload size limits, zip-bomb bounds, job-grant size enforcement, and streamed Range reads."""

from __future__ import annotations

import asyncio
import dataclasses
import gzip
import io
import json
import os
import pathlib
import struct
import tempfile
import time
import tracemalloc
import zipfile
from types import SimpleNamespace

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-upload-limits-"))

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from obstore.store import S3Store  # noqa: E402
from starlette.requests import Request  # noqa: E402

from ada.comms.rest import auth, pending_uploads, waiting_uploads  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
    WorkerGrantsConfig,
)
from ada.comms.rest.job_grants import GrantService, MemoryGrantBindings  # noqa: E402
from ada.comms.rest.queue import Job  # noqa: E402
from ada.comms.rest.routes import browser_jobs as browser_jobs_routes  # noqa: E402
from ada.comms.rest.routes import (  # noqa: E402
    equipment_types as equipment_types_routes,
)
from ada.comms.rest.routes import fea as fea_routes  # noqa: E402
from ada.comms.rest.routes import feedback as feedback_routes  # noqa: E402
from ada.comms.rest.routes import issue_reports as issue_reports_routes  # noqa: E402
from ada.comms.rest.routes import procedural_models as procedural_routes  # noqa: E402
from ada.comms.rest.routes import report_scope  # noqa: E402
from ada.comms.rest.routes import storage as storage_routes  # noqa: E402
from ada.comms.rest.routes.body_limits import (  # noqa: E402
    read_body_limited,
    validate_zip_limits,
)
from ada.comms.rest.scope import Scope  # noqa: E402
from ada.comms.rest.storage import SHARE_MARKER, Storage  # noqa: E402
from ada.simulation.fea_object import (  # noqa: E402
    BUNDLE_MANIFEST_NAME,
    FeaAnalysis,
    FeaMeshRef,
)
from ada.simulation.runs import (  # noqa: E402
    dump_run_record,
    new_run_id,
    new_run_record,
    run_prefix,
    run_record_key,
)

from .test_browser_jobs import _MemQueue  # noqa: E402
from .test_fea_case_upload import BLOB as CASE_BLOB  # noqa: E402
from .test_fea_case_upload import HASH as CASE_HASH
from .test_fea_case_upload import _manifest as _case_manifest
from .test_fea_manifest import _stage_manifest  # noqa: E402
from .test_job_storage_routes import CAP, PROVIDER
from .test_job_storage_routes import SCOPE as JOB_SCOPE  # noqa: E402
from .test_job_storage_routes import FakeJobs, _s3_storage


def _settings(tmp_path: pathlib.Path, *, worker_grants: WorkerGrantsConfig | None = None) -> Settings:
    extra = {"worker_grants": worker_grants} if worker_grants is not None else {}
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
        auth=AuthConfig(
            enabled=False,
            issuer="",
            client_id="",
            audience="",
            admin_group="",
            cli_token_secret="",
        ),
        database_url="",
        **extra,
    )


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _non_admin_user() -> auth.User:
    return auth.User(
        **{
            **{f.name: None for f in dataclasses.fields(auth.User)},
            "sub": "u1",
            "is_admin": False,
            "groups": [],
        }
    )


@pytest.fixture
def client(tmp_path: pathlib.Path):
    app = create_app(_settings(tmp_path))
    app.dependency_overrides[auth.current_user] = _non_admin_user
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _storage(client: TestClient) -> Storage:
    return client.app.state.rest.storage


def _counted_chunks(chunk: bytes, count: int) -> tuple[list[int], object]:
    """An iterable of ``count`` chunks that records how many chunks the server pulled."""
    pulled = [0]

    def _gen():
        for _ in range(count):
            pulled[0] += 1
            yield chunk

    return pulled, _gen()


def _make_zip(entries: dict[str, bytes], *, compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compress) as zf:
        for name, payload in entries.items():
            zf.writestr(name, payload)
    return buf.getvalue()


def _spoof_zip_entry_size(raw: bytes, entry_name: str, fake_size: int) -> bytes:
    """Patch both local file header and central directory uncompressed size for ``entry_name``."""
    data = bytearray(raw)
    name_b = entry_name.encode("utf-8")
    # Local file header signature: PK\x03\x04; uncompressed size is at offset +22 (4 bytes LE)
    pos = 0
    while True:
        idx = data.find(b"PK\x03\x04", pos)
        if idx < 0:
            break
        nlen = struct.unpack_from("<H", data, idx + 26)[0]
        if data[idx + 30 : idx + 30 + nlen] == name_b:
            struct.pack_into("<I", data, idx + 22, fake_size)
        pos = idx + 4
    # Central directory header signature: PK\x01\x02; uncompressed size is at offset +24 (4 bytes LE)
    pos = 0
    while True:
        idx = data.find(b"PK\x01\x02", pos)
        if idx < 0:
            break
        nlen = struct.unpack_from("<H", data, idx + 28)[0]
        if data[idx + 46 : idx + 46 + nlen] == name_b:
            struct.pack_into("<I", data, idx + 24, fake_size)
        pos = idx + 4
    return bytes(data)


# ── 1. Shared streaming helper & chunked uploads without Content-Length ─────────────────────────


def test_read_body_limited_stops_reading_asgi_stream_early():
    """Directly over ASGI ``receive``, ``read_body_limited`` stops pulling chunks as soon as the
    running count exceeds the cap, and pulls 0 chunks when ``Content-Length`` already exceeds it."""

    def _make_request(chunks: list[bytes], headers: list[tuple[bytes, bytes]] | None = None):
        pulled = [0]
        it = iter(chunks)

        async def receive():
            try:
                body = next(it)
            except StopIteration:
                return {"type": "http.request", "body": b"", "more_body": False}
            pulled[0] += 1
            return {"type": "http.request", "body": body, "more_body": True}

        scope = {
            "type": "http",
            "method": "PUT",
            "path": "/test",
            "headers": headers or [],
        }
        return pulled, Request(scope, receive)

    # Chunked (no Content-Length): 1000 chunks of 100 B, limit 1000 B -> stops at chunk 11
    pulled, req = _make_request([b"a" * 100] * 1000)
    with pytest.raises(HTTPException) as exc:
        _run(read_body_limited(req, 1000, detail="too big"))
    assert exc.value.status_code == 413
    assert pulled[0] == 11

    # Fast-reject via Content-Length: pulls 0 chunks
    pulled_cl, req_cl = _make_request([b"a" * 100] * 1000, headers=[(b"content-length", b"50000")])
    with pytest.raises(HTTPException) as exc_cl:
        _run(read_body_limited(req_cl, 1000, detail="too big"))
    assert exc_cl.value.status_code == 413
    assert pulled_cl[0] == 0

    # Lying Content-Length (claims 100, sends 1000 chunks of 100): still stops at chunk 11
    pulled_lie, req_lie = _make_request([b"a" * 100] * 1000, headers=[(b"content-length", b"100")])
    with pytest.raises(HTTPException) as exc_lie:
        _run(read_body_limited(req_lie, 1000, detail="too big"))
    assert exc_lie.value.status_code == 413
    assert pulled_lie[0] == 11

    # Exact limit succeeds
    pulled_ok, req_ok = _make_request([b"a" * 100] * 10)
    assert _run(read_body_limited(req_ok, 1000)) == b"a" * 1000
    assert pulled_ok[0] == 10


def test_blob_put_enforces_limit_on_chunked_stream(client: TestClient, monkeypatch):
    monkeypatch.setattr(storage_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 1000)

    # With Content-Length: rejected with 413
    r_cl = client.put("/api/scopes/shared/blobs/a.step", content=b"0" * 5000)
    assert r_cl.status_code == 413

    # Chunked without Content-Length: rejected with 413 and writes nothing
    _, stream = _counted_chunks(b"0" * 100, 50)
    r_chunked = client.put("/api/scopes/shared/blobs/a.step", content=stream)
    assert r_chunked.status_code == 413
    assert not _run(_storage(client).exists(Scope.shared(), "a.step"))

    # Under the limit in chunks: still accepted
    _, small_stream = _counted_chunks(b"0" * 100, 5)
    r_ok = client.put("/api/scopes/shared/blobs/a.step", content=small_stream)
    assert r_ok.status_code == 201
    assert _run(_storage(client).get_bytes(Scope.shared(), "a.step")) == b"0" * 500


def test_blob_put_enforces_plugin_max_bytes_on_chunked_stream(client: TestClient, monkeypatch):
    async def _fake_spec(_ctx, _pid):
        return {"client_uploads": [{"prefix": "inbox/", "suffixes": [".txt"], "max_bytes": 500}]}

    monkeypatch.setattr("ada.comms.rest.routes.model_actions.plugin_spec", _fake_spec)
    _, stream = _counted_chunks(b"a" * 100, 20)
    r = client.put("/api/scopes/shared/blobs/_derived/myplugin/inbox/note.txt", content=stream)
    assert r.status_code == 403
    assert not _run(_storage(client).exists(Scope.shared(), "_derived/myplugin/inbox/note.txt"))

    # Equality boundary: max_bytes == DIRECT_UPLOAD_THRESHOLD_BYTES must still return 403 (not 413)
    monkeypatch.setattr(storage_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 500)
    _, stream_eq = _counted_chunks(b"a" * 100, 20)
    r_eq = client.put("/api/scopes/shared/blobs/_derived/myplugin/inbox/note.txt", content=stream_eq)
    assert r_eq.status_code == 403
    assert "larger than plugin" in r_eq.text


def test_derived_put_enforces_limit_on_chunked_stream(client: TestClient, monkeypatch):
    _run(_storage(client).put_bytes(Scope.shared(), "a.step", b"ISO-10303-21;"))
    monkeypatch.setattr(storage_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 1000)

    _, stream = _counted_chunks(b"g" * 100, 50)
    r = client.put("/api/scopes/shared/derived?source=a.step&target=glb", content=stream)
    assert r.status_code == 413


def test_fea_artefacts_and_artefact_enforce_limit_on_chunked_stream(
    client: TestClient, tmp_path: pathlib.Path, monkeypatch
):
    _run(_storage(client).put_bytes(Scope.shared(), "models/wall.rmed", b"fake-rmed"))
    monkeypatch.setattr(fea_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 1000)

    _, stream1 = _counted_chunks(b"z" * 100, 50)
    r1 = client.post("/api/scopes/shared/fea/artefacts?source=models/wall.rmed", content=stream1)
    assert r1.status_code == 413

    _, stream2 = _counted_chunks(b"b" * 100, 50)
    r2 = client.post("/api/scopes/shared/fea/artefact?source=models/wall.rmed&name=fea.U.bin", content=stream2)
    assert r2.status_code == 413

    # Case-file upload path (_upload_case_file)
    src_sin = "models/frame.sin"
    _run(_storage(client).put_bytes(Scope.shared(), src_sin, b"sin-source"))
    _stage_manifest(tmp_path, src_sin, _case_manifest(src_sin))
    _, stream3 = _counted_chunks(b"c" * 100, 50)
    r3 = client.post(
        f"/api/scopes/shared/fea/artefact?source={src_sin}&name=cases/101-{CASE_HASH[:8]}/{CASE_BLOB}",
        content=stream3,
    )
    assert r3.status_code == 413


def test_browser_job_output_enforces_limit_on_chunked_stream(tmp_path: pathlib.Path, monkeypatch):
    app = create_app(_settings(tmp_path))
    app.dependency_overrides[auth.current_user] = _non_admin_user
    q = _MemQueue()
    with TestClient(app, raise_server_exceptions=False) as c:
        c.app.state.rest = dataclasses.replace(c.app.state.rest, queue=q)
        job = _run(
            q.enqueue(
                "models/a.ifc",
                target_format="glb",
                derived_key="_derived/models/a.ifc.glb",
                publish=False,
                run_on="browser",
                scope_kind="shared",
            )
        )
        _run(q.update(job.job_id, status="running"))
        monkeypatch.setattr(browser_jobs_routes, "MAX_OUTPUT_BYTES", 1000)

        _, stream = _counted_chunks(b"x" * 100, 50)
        r = c.put(f"/api/scopes/shared/browser-jobs/{job.job_id}/outputs/result.glb", content=stream)
        assert r.status_code == 413


def test_procedural_uploads_enforce_limit_on_chunked_stream(client: TestClient, monkeypatch):
    monkeypatch.setattr(procedural_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 1000)

    # Workbook import upload
    _, stream_xlsx = _counted_chunks(b"w" * 100, 50)
    r_xlsx = client.post("/api/scopes/shared/procedural-models/import-xlsx/upload", content=stream_xlsx)
    assert r_xlsx.status_code == 413

    # Compiled model upload: create a model in the local file store first
    created = client.post("/api/scopes/shared/procedural-models", json={"name": "m1", "doc": {}})
    assert created.status_code == 201, created.text
    model = created.json()
    _, stream_glb = _counted_chunks(b"g" * 100, 50)
    r_glb = client.put(
        f"/api/scopes/shared/procedural-models/{model['id']}/compiled",
        params={"doc_hash": "deadbeef", "revision": model["revision"], "issued_at": time.time()},
        content=stream_glb,
    )
    assert r_glb.status_code == 413


def test_equipment_type_cad_upload_enforces_limit_on_chunked_stream(client: TestClient, monkeypatch):
    created = client.post(
        "/api/scopes/shared/equipment-types",
        json={"name": "limit-pump", "doc": {"schema": "ada.equipment/type@1", "name": "limit-pump"}},
    )
    assert created.status_code == 201, created.text
    eq = created.json()
    monkeypatch.setattr(equipment_types_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 1000)

    _, stream = _counted_chunks(b"c" * 100, 50)
    r = client.post(
        f"/api/scopes/shared/equipment-types/{eq['id']}/cad",
        params={"filename": "limit-pump.glb"},
        content=stream,
    )
    assert r.status_code == 413


# ── 2. Zip-bomb protection on POST /fea/artefacts ───────────────────────────────────────────────


def test_fea_zip_rejects_oversized_member_and_writes_nothing(client: TestClient, monkeypatch):
    src = "models/wall.rmed"
    _run(_storage(client).put_bytes(Scope.shared(), src, b"fake"))
    monkeypatch.setattr(fea_routes, "FEA_ZIP_MAX_MEMBER_BYTES", 1024)

    payload = _make_zip(
        {
            "fea.manifest.json": b'{"version": 2}',
            "fea.U.bin": b"\x00" * 4096,
        }
    )
    r = client.post(f"/api/scopes/shared/fea/artefacts?source={src}", content=payload)
    assert r.status_code == 413
    assert not _run(_storage(client).exists(Scope.shared(), "_derived/models/wall.rmed.fea/fea.manifest.json"))
    assert not _run(_storage(client).exists(Scope.shared(), "_derived/models/wall.rmed.fea/fea.U.bin"))


def test_fea_zip_rejects_high_ratio_and_spoofed_header_with_bounded_memory(client: TestClient, monkeypatch):
    src = "models/wall.rmed"
    _run(_storage(client).put_bytes(Scope.shared(), src, b"fake"))
    monkeypatch.setattr(fea_routes, "FEA_ZIP_MAX_MEMBER_BYTES", 256 * 1024)

    # 8 MiB of zeros compresses to ~8 KB; rejected with 413 and bounded peak memory
    raw_zip = _make_zip(
        {
            "fea.manifest.json": b'{"version": 2}',
            "fea.U.bin": b"\x00" * (8 * 1024 * 1024),
        }
    )
    assert len(raw_zip) < 32 * 1024

    tracemalloc.start()
    try:
        r = client.post(f"/api/scopes/shared/fea/artefacts?source={src}", content=raw_zip)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert r.status_code == 413
    assert peak < 4 * 1024 * 1024, f"peak memory too high: {peak} bytes"
    assert not _run(_storage(client).exists(Scope.shared(), "_derived/models/wall.rmed.fea/fea.manifest.json"))
    assert not _run(_storage(client).exists(Scope.shared(), "_derived/models/wall.rmed.fea/fea.U.bin"))

    # Spoofed header claiming 16 bytes is also refused (400/413) with nothing written
    spoofed = _spoof_zip_entry_size(raw_zip, "fea.U.bin", 16)
    r_spoof = client.post(f"/api/scopes/shared/fea/artefacts?source={src}", content=spoofed)
    assert r_spoof.status_code in (400, 413)
    assert not _run(_storage(client).exists(Scope.shared(), "_derived/models/wall.rmed.fea/fea.U.bin"))

    # Direct check that validate_zip_limits catches a stream emitting more bytes than ZipInfo.file_size
    class _LyingZip:
        def infolist(self):
            info = zipfile.ZipInfo("fea.U.bin")
            info.file_size = 16
            return [info]

        def open(self, _info, _mode="r"):
            return io.BytesIO(b"\x00" * (512 * 1024))

    with pytest.raises(HTTPException) as exc:
        validate_zip_limits(_LyingZip(), max_files=10, max_member_bytes=64 * 1024, max_total_bytes=128 * 1024)
    assert exc.value.status_code == 413


def test_fea_zip_rejects_too_many_members_and_total_uncompressed_size(client: TestClient, monkeypatch):
    src = "models/wall.rmed"
    _run(_storage(client).put_bytes(Scope.shared(), src, b"fake"))

    # Too many members
    monkeypatch.setattr(fea_routes, "FEA_ZIP_MAX_FILES", 5)
    many = {"fea.manifest.json": b'{"version": 2}'}
    for i in range(6):
        many[f"fea.f{i}.bin"] = b"x"
    r_count = client.post(f"/api/scopes/shared/fea/artefacts?source={src}", content=_make_zip(many))
    assert r_count.status_code == 413
    assert not _run(_storage(client).exists(Scope.shared(), "_derived/models/wall.rmed.fea/fea.manifest.json"))

    # Total uncompressed size exceeded while each individual member is within per-member limit
    monkeypatch.setattr(fea_routes, "FEA_ZIP_MAX_FILES", 50)
    monkeypatch.setattr(fea_routes, "FEA_ZIP_MAX_MEMBER_BYTES", 1000)
    monkeypatch.setattr(fea_routes, "FEA_ZIP_MAX_TOTAL_BYTES", 2000)
    entries = {
        "fea.manifest.json": b'{"version": 2}',
        "fea.a.bin": b"a" * 800,
        "fea.b.bin": b"b" * 800,
        "fea.c.bin": b"c" * 800,
    }
    r_total = client.post(f"/api/scopes/shared/fea/artefacts?source={src}", content=_make_zip(entries))
    assert r_total.status_code == 413
    assert not _run(_storage(client).exists(Scope.shared(), "_derived/models/wall.rmed.fea/fea.manifest.json"))


def test_fea_zip_streams_valid_large_member_to_storage(client: TestClient, monkeypatch):
    src = "models/wall.rmed"
    _run(_storage(client).put_bytes(Scope.shared(), src, b"fake"))
    monkeypatch.setattr(fea_routes, "_STREAM_MEMBER_THRESHOLD", 1024)

    big_bin = bytes(range(256)) * 20  # 5120 bytes > 1024
    put_stream_calls: list[str] = []
    orig_put_stream = _storage(client).put_stream

    async def _spy_put_stream(scope, key, chunks, **kw):
        put_stream_calls.append(key)
        return await orig_put_stream(scope, key, chunks, **kw)

    monkeypatch.setattr(_storage(client), "put_stream", _spy_put_stream)

    payload = _make_zip({"fea.manifest.json": b'{"version": 2}', "fea.U.bin": big_bin})
    r = client.post(f"/api/scopes/shared/fea/artefacts?source={src}", content=payload)
    assert r.status_code == 201, r.text
    assert "_derived/models/wall.rmed.fea/fea.U.bin" in put_stream_calls
    assert _run(_storage(client).get_bytes(Scope.shared(), "_derived/models/wall.rmed.fea/fea.U.bin")) == big_bin


# ── 3. upload-complete size check & .adafea ZIP bomb protection ─────────────────────────────────


def test_upload_complete_checks_adafea_size_before_reading(client: TestClient, monkeypatch):
    monkeypatch.setattr(storage_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 500)
    storage = _storage(client)
    user = _non_admin_user()
    key = "analysis.adafea"
    at = waiting_uploads.waiting_key(Scope.shared(), user, key)
    _run(storage.put_bytes(Scope.waiting_uploads(), at, b"{" + b" " * 2000 + b"}"))
    pending_uploads.mark_pending(Scope.shared(), key, user_id=user.sub, size_hint=2002)

    async def _forbid_get_bytes(scope, k):
        if scope == Scope.waiting_uploads() and k == at:
            raise AssertionError("get_bytes must not be called for oversized .adafea waiting upload")
        return await Storage.get_bytes(storage, scope, k)

    async def _forbid_open_stream(scope, k):
        if scope == Scope.waiting_uploads() and k == at:
            raise AssertionError("open_stream must not be called for oversized .adafea waiting upload")
        return await Storage.open_stream(storage, scope, k)

    monkeypatch.setattr(storage, "get_bytes", _forbid_get_bytes)
    monkeypatch.setattr(storage, "open_stream", _forbid_open_stream)
    r = client.post("/api/scopes/shared/upload-complete", json={"key": key})
    assert r.status_code == 413
    assert _run(storage.head(Scope.waiting_uploads(), at)) is None


def test_upload_complete_valid_adafea_succeeds_within_limit(client: TestClient):
    storage = _storage(client)
    user = _non_admin_user()
    key = "valid.adafea"
    obj = FeaAnalysis(id="ok-analysis-1", name="cantilever", mesh=FeaMeshRef(key="m.fem"))
    at = waiting_uploads.waiting_key(Scope.shared(), user, key)
    _run(storage.put_bytes(Scope.waiting_uploads(), at, obj.dumps().encode("utf-8")))
    r = client.post("/api/scopes/shared/upload-complete", json={"key": key})
    assert r.status_code == 201, r.text
    assert _run(storage.exists(Scope.shared(), key))


def test_adafea_zip_bundle_bomb_rejected_on_put_and_upload_complete(client: TestClient, monkeypatch):
    monkeypatch.setattr(storage_routes, "ADAFEA_ZIP_MAX_MEMBER_BYTES", 1024)
    obj = FeaAnalysis(id="a1", name="cantilever", mesh=FeaMeshRef(key="m.fem"))
    manifest = obj.to_dict()
    manifest["bundle"] = {"schema": "ada.fea/bundle@1", "files": {"mesh": "mesh/m.fem"}}
    bomb = _make_zip(
        {
            BUNDLE_MANIFEST_NAME: json.dumps(manifest).encode("utf-8"),
            "mesh/m.fem": b"\x00" * 8192,
        }
    )

    r_put = client.put("/api/scopes/shared/blobs/bomb.adafea", content=bomb)
    assert r_put.status_code == 413
    assert not _run(_storage(client).exists(Scope.shared(), "bomb.adafea"))

    storage = _storage(client)
    user = _non_admin_user()
    at = waiting_uploads.waiting_key(Scope.shared(), user, "bomb2.adafea")
    _run(storage.put_bytes(Scope.waiting_uploads(), at, bomb))
    r_done = client.post("/api/scopes/shared/upload-complete", json={"key": "bomb2.adafea"})
    assert r_done.status_code == 413
    assert not _run(storage.exists(Scope.shared(), "bomb2.adafea"))
    assert _run(storage.head(Scope.waiting_uploads(), at)) is None


# ── 4. Job grant upload size enforcement ────────────────────────────────────────────────────────


def _grant_harness(tmp_path: pathlib.Path, *, cfg: WorkerGrantsConfig, storage_override: Storage | None = None):
    root = tmp_path / "store"
    root.mkdir(exist_ok=True)
    app = create_app(_settings(root, worker_grants=cfg))
    c = TestClient(app, raise_server_exceptions=False)
    c.__enter__()
    jobs = FakeJobs()
    storage = storage_override or app.state.rest.storage
    service = GrantService(cfg, storage, jobs.get, MemoryGrantBindings())
    app.state.job_grants = service
    record = new_run_record(
        run_id=new_run_id(),
        provider={"id": PROVIDER, "domain": "robotics", "engine": "fake"},
        parameters={},
        inputs=[],
        started_by={"id": "tester"},
    )
    rec_key = run_record_key(record["run_id"])
    rec_bytes = dump_run_record(record)
    if storage_override is None:
        _run(storage.put_bytes(JOB_SCOPE, rec_key, rec_bytes, content_encoding="gzip"))
    else:

        async def _fake_get_bytes(scope, k):
            if scope == JOB_SCOPE and k == rec_key:
                return rec_bytes
            raise FileNotFoundError(k)

        storage.get_bytes = _fake_get_bytes  # type: ignore[method-assign]
    jobs.jobs["job-1"] = Job(
        job_id="job-1",
        source_key=rec_key,
        derived_key=rec_key,
        status="running",
        target_format="simulation_run",
        scope_kind="project",
        scope_id="p1",
        conversion_options={"provider_id": PROVIDER, "run_id": record["run_id"]},
        target_capability=CAP,
    )
    reply = _run(service.answer(f"ada.viewer.grants.{CAP}.ws-01", json.dumps({"job_id": "job-1"}).encode()))
    assert reply["ok"]
    return c, service, record, reply["token"]


def test_job_storage_single_and_object_enforce_limits_on_chunked_and_cl(tmp_path: pathlib.Path):
    cfg = WorkerGrantsConfig(secret="s" * 40, part_size=1024, small_object_max=512, max_size=800)
    c, service, record, token = _grant_harness(tmp_path, cfg=cfg)
    try:
        headers = {"Authorization": f"Bearer {token}"}
        key = f"{run_prefix(record['run_id'])}artefacts/out.bin"

        # put_single enforces min(part_size, max_size) = 800 on both Content-Length and chunked
        r_cl = c.put(f"/api/jobs/job-1/storage/upload/single?key={key}", headers=headers, content=b"x" * 900)
        assert r_cl.status_code == 413
        assert not _run(service.storage.exists(JOB_SCOPE, key))

        _, stream = _counted_chunks(b"x" * 100, 50)
        r_ch = c.put(f"/api/jobs/job-1/storage/upload/single?key={key}", headers=headers, content=stream)
        assert r_ch.status_code == 413
        assert not _run(service.storage.exists(JOB_SCOPE, key))

        # put_object enforces small_object_max on chunked and Content-Length
        _, stream_obj = _counted_chunks(b"y" * 100, 20)
        r_obj = c.put(f"/api/jobs/job-1/storage/object?key={key}", headers=headers, content=stream_obj)
        assert r_obj.status_code == 413
    finally:
        c.__exit__(None, None, None)


def test_job_storage_s3_single_upload_never_issues_unchecked_presigned_put(tmp_path: pathlib.Path):
    """On S3 with signing capability, a small upload uses 1-part multipart so /upload/complete
    verifies the actual stored size against the grant's max_size before completing."""
    cfg = WorkerGrantsConfig(secret="s" * 40, part_size=1024, small_object_max=512, max_size=2000)
    s3_storage = _s3_storage()
    c, service, record, token = _grant_harness(tmp_path, cfg=cfg, storage_override=s3_storage)
    try:
        key = f"{run_prefix(record['run_id'])}artefacts/out.bin"

        # Fake S3 multipart server: reports an oversized part (5000 > max_size 2000) on ListParts
        calls: list[tuple[str, dict]] = []

        def fake_s3(request: httpx.Request) -> httpx.Response:
            from urllib.parse import parse_qs

            q = {k: v[0] for k, v in parse_qs(request.url.query.decode(), keep_blank_values=True).items()}
            calls.append((request.method, q))
            if request.method == "POST" and "uploads" in q:
                return httpx.Response(
                    200, text="<InitiateMultipartUploadResult><UploadId>up-9</UploadId></InitiateMultipartUploadResult>"
                )
            if request.method == "GET" and q.get("uploadId") == "up-9":
                return httpx.Response(
                    200,
                    text=(
                        "<ListPartsResult><IsTruncated>false</IsTruncated>"
                        '<Part><PartNumber>1</PartNumber><ETag>"e1"</ETag><Size>5000</Size></Part>'
                        "</ListPartsResult>"
                    ),
                )
            if request.method == "DELETE" and q.get("uploadId") == "up-9":
                return httpx.Response(204)
            return httpx.Response(400)

        service.http_transport = httpx.MockTransport(fake_s3)
        headers = {"Authorization": f"Bearer {token}"}
        plan = c.post("/api/jobs/job-1/storage/upload", headers=headers, json={"key": key, "size": 100})
        assert plan.status_code == 200, plan.text
        body = plan.json()
        # Must NOT issue an unchecked direct-to-key presigned PUT URL (mode == "single", via == "store")
        assert body["mode"] == "multipart"
        assert body["part_count"] == 1

        # Completing with an oversized stored part is rejected (413) and aborted
        done = c.post(
            "/api/jobs/job-1/storage/upload/complete",
            headers=headers,
            json={"key": key, "upload_id": body["upload_id"], "parts": [{"part_number": 1, "etag": '"e1"'}]},
        )
        assert done.status_code == 413
        assert any(method == "DELETE" and q.get("uploadId") == "up-9" for method, q in calls)
    finally:
        c.__exit__(None, None, None)


def test_job_storage_s3_without_signing_secret_uses_api_single_upload(tmp_path: pathlib.Path):
    """When S3 cannot sign multipart requests, single uploads route through the API (bounded)."""
    cfg = WorkerGrantsConfig(secret="s" * 40, part_size=1024, small_object_max=512, max_size=2000)
    store = S3Store(
        "bkt", endpoint="http://s3.test:9000", allow_http=True, region="r", access_key_id="A", secret_access_key="B"
    )
    s3_no_secret = Storage(store, prefix="base")
    assert s3_no_secret.supports_presigned_uploads and not s3_no_secret.can_sign_requests

    c, _, record, token = _grant_harness(tmp_path, cfg=cfg, storage_override=s3_no_secret)
    try:
        key = f"{run_prefix(record['run_id'])}artefacts/small.bin"
        plan = c.post(
            "/api/jobs/job-1/storage/upload",
            headers={"Authorization": f"Bearer {token}"},
            json={"key": key, "size": 100},
        )
        assert plan.status_code == 200, plan.text
        body = plan.json()
        assert body["mode"] == "single" and body["via"] == "api"
    finally:
        c.__exit__(None, None, None)


# ── 5. Streaming Range responses ────────────────────────────────────────────────────────────────


def test_blob_range_streams_in_bounded_pieces(client: TestClient, monkeypatch):
    storage = _storage(client)
    payload = b"AFBL" + os.urandom(200_000)
    key = "_derived/m.sin.fea/fea.U.bin"
    _run(storage.put_bytes(Scope.shared(), key, payload))

    monkeypatch.setattr(storage_routes, "RANGE_CHUNK_BYTES", 32 * 1024)
    seen_lengths: list[int] = []
    orig_get_range = storage.get_range

    async def _spy_get_range(scope, k, start, length):
        if not (start == 0 and length == 2):  # ignore gzip-sniff probe
            seen_lengths.append(length)
        return await orig_get_range(scope, k, start, length)

    monkeypatch.setattr(storage, "get_range", _spy_get_range)

    r = client.get(f"/api/scopes/shared/blobs/{key}", headers={"Range": "bytes=0-"})
    assert r.status_code == 206
    assert r.content == payload
    assert r.headers["content-range"] == f"bytes 0-{len(payload) - 1}/{len(payload)}"
    assert r.headers["content-length"] == str(len(payload))
    assert r.headers["accept-ranges"] == "bytes"
    assert len(seen_lengths) >= 6
    assert max(seen_lengths) <= 32 * 1024


def test_blob_range_streams_through_report_scope_watched_without_buffering(tmp_path: pathlib.Path, monkeypatch):
    app = create_app(_settings(tmp_path))
    storage = app.state.rest.storage
    payload = b"AFBL" + os.urandom(150_000)
    scope = Scope.report("11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222")
    key = "file.bin"
    _run(storage.put_bytes(scope, SHARE_MARKER, b""))
    _run(storage.put_bytes(scope, key, payload))

    monkeypatch.setattr(storage_routes, "RANGE_CHUNK_BYTES", 32 * 1024)
    req = SimpleNamespace(
        app=app,
        state=SimpleNamespace(report_opening=(_non_admin_user(), "rep-1", "open-1"), report_checked=time.monotonic()),
    )

    served = _run(storage_routes._serve_blob_range(storage, req, scope, key, "bytes=0-"))
    assert isinstance(served, StreamingResponse)
    assert served.status_code == 206
    assert served.headers["content-length"] == str(len(payload))

    wrapped = report_scope.watched(served, req, scope)
    assert wrapped is served
    assert wrapped.headers["Cache-Control"] == "private, no-store"

    async def _collect():
        out = bytearray()
        async for piece in wrapped.body_iterator:
            assert len(piece) <= report_scope._PIECE
            out.extend(piece)
        return bytes(out)

    assert _run(_collect()) == payload


def test_blob_range_falls_back_to_whole_when_first_chunk_fails(client: TestClient, monkeypatch):
    storage = _storage(client)
    payload = b"AFBL" + b"x" * 1000
    key = "_derived/m.sin.fea/fea.U.bin"
    _run(storage.put_bytes(Scope.shared(), key, payload))

    orig_get_range = storage.get_range

    async def _fail_range(scope, k, start, length):
        if start == 0 and length == 2:
            return await orig_get_range(scope, k, start, length)
        raise RuntimeError("transient range error")

    monkeypatch.setattr(storage, "get_range", _fail_range)
    r = client.get(f"/api/scopes/shared/blobs/{key}", headers={"Range": "bytes=0-99"})
    assert r.status_code == 200
    assert r.content == payload


# ── 6. Review regression tests: ZIP dir entries, gzip bombs, LZMA/BZIP2, ETag pinning, async stop ─


def _corrupt_zip_member(raw: bytes, entry_name: str) -> bytes:
    """Corrupt the compressed data bytes of ``entry_name`` inside a valid ZIP container."""
    data = bytearray(raw)
    name_b = entry_name.encode("utf-8")
    idx = data.find(b"PK\x03\x04")
    while idx >= 0:
        nlen, elen = struct.unpack_from("<HH", data, idx + 26)
        csize = struct.unpack_from("<I", data, idx + 18)[0]
        if data[idx + 30 : idx + 30 + nlen] == name_b:
            body_start = idx + 30 + nlen + elen
            for i in range(body_start, min(len(data), body_start + max(csize, 8))):
                data[i] ^= 0xFF
            return bytes(data)
        idx = data.find(b"PK\x03\x04", idx + 4)
    raise AssertionError(f"entry {entry_name!r} not found")


def test_trailing_slash_zip_entries_cannot_bypass_limits(client: TestClient, monkeypatch):
    # 1. .adafea ZIP bundle storing an oversized payload under a trailing-slash name ("mesh/bomb/")
    monkeypatch.setattr(storage_routes, "ADAFEA_ZIP_MAX_MEMBER_BYTES", 1024)
    obj = FeaAnalysis(id="dir-bomb-1", name="cantilever", mesh=FeaMeshRef(key="m.fem"))
    manifest = obj.to_dict()
    manifest["bundle"] = {"schema": "ada.fea/bundle@1", "files": {"mesh": "mesh/bomb/"}}
    big_dir_zip = _make_zip(
        {
            BUNDLE_MANIFEST_NAME: json.dumps(manifest).encode("utf-8"),
            "mesh/bomb/": b"\x00" * 8192,
        }
    )
    r_big = client.put("/api/scopes/shared/blobs/dirbomb.adafea", content=big_dir_zip)
    assert r_big.status_code == 413
    assert not _run(_storage(client).exists(Scope.shared(), "dirbomb.adafea"))

    # 2. Small non-empty directory entry is still rejected (400)
    small_dir_zip = _make_zip(
        {
            BUNDLE_MANIFEST_NAME: json.dumps(manifest).encode("utf-8"),
            "mesh/bomb/": b"hidden",
        }
    )
    r_small = client.put("/api/scopes/shared/blobs/dirsmall.adafea", content=small_dir_zip)
    assert r_small.status_code == 400
    assert not _run(_storage(client).exists(Scope.shared(), "dirsmall.adafea"))

    # 3. Flooding > max_files empty trailing-slash entries is rejected (413) on both .adafea and FEA zip
    monkeypatch.setattr(storage_routes, "ADAFEA_ZIP_MAX_FILES", 5)
    flood_adafea = {BUNDLE_MANIFEST_NAME: json.dumps(manifest).encode("utf-8")}
    for i in range(6):
        flood_adafea[f"d{i}/"] = b""
    assert client.put("/api/scopes/shared/blobs/flood.adafea", content=_make_zip(flood_adafea)).status_code == 413

    src = "models/wall.rmed"
    _run(_storage(client).put_bytes(Scope.shared(), src, b"fake"))
    monkeypatch.setattr(fea_routes, "FEA_ZIP_MAX_FILES", 5)
    flood_fea = {"fea.manifest.json": b'{"version": 2}'}
    for i in range(6):
        flood_fea[f"dir{i}/"] = b""
    assert (
        client.post(f"/api/scopes/shared/fea/artefacts?source={src}", content=_make_zip(flood_fea)).status_code == 413
    )


def test_upload_complete_rejects_gzip_bomb_and_corrupt_gzip_adafea(client: TestClient, monkeypatch):
    storage = _storage(client)
    user = _non_admin_user()
    monkeypatch.setattr(storage_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 256 * 1024)

    # 1. Small gzip bomb (< 32 KiB compressed -> 8 MiB uncompressed) rejected with 413 & bounded RAM
    bomb_gz = gzip.compress(b"\x00" * (8 * 1024 * 1024))
    assert len(bomb_gz) < 32 * 1024
    key_bomb = "gzbomb.adafea"
    at_bomb = waiting_uploads.waiting_key(Scope.shared(), user, key_bomb)
    _run(storage.put_bytes(Scope.waiting_uploads(), at_bomb, bomb_gz, content_encoding="gzip", pre_compressed=True))

    tracemalloc.start()
    try:
        r_bomb = client.post("/api/scopes/shared/upload-complete", json={"key": key_bomb})
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert r_bomb.status_code == 413
    assert peak < 4 * 1024 * 1024, f"gzip bomb peak memory too high: {peak} bytes"
    assert _run(storage.head(Scope.waiting_uploads(), at_bomb)) is None
    assert not _run(storage.exists(Scope.shared(), key_bomb))

    # 2. Corrupt gzip header/payload rejected with 400 (never 500) and waiting copy dropped
    key_bad = "gzcorrupt.adafea"
    at_bad = waiting_uploads.waiting_key(Scope.shared(), user, key_bad)
    _run(storage.put_bytes(Scope.waiting_uploads(), at_bad, b"\x1f\x8b\x08\x00corrupt-gzip-bytes"))
    r_bad = client.post("/api/scopes/shared/upload-complete", json={"key": key_bad})
    assert r_bad.status_code == 400
    assert _run(storage.head(Scope.waiting_uploads(), at_bad)) is None

    # 3. Valid gzipped (and multi-member gzip) .adafea within limit still succeeds
    obj = FeaAnalysis(id="gz-valid-1", name="cantilever", mesh=FeaMeshRef(key="m.fem"))
    raw = obj.dumps().encode("utf-8")
    multi_gz = gzip.compress(raw[: len(raw) // 2]) + gzip.compress(raw[len(raw) // 2 :])
    key_ok = "gzok.adafea"
    at_ok = waiting_uploads.waiting_key(Scope.shared(), user, key_ok)
    _run(storage.put_bytes(Scope.waiting_uploads(), at_ok, multi_gz, content_encoding="gzip", pre_compressed=True))
    r_ok = client.post("/api/scopes/shared/upload-complete", json={"key": key_ok})
    assert r_ok.status_code == 201, r_ok.text
    assert _run(storage.exists(Scope.shared(), key_ok))


@pytest.mark.parametrize("compress_type", [zipfile.ZIP_LZMA, zipfile.ZIP_BZIP2])
def test_corrupt_lzma_and_bzip2_zip_entries_return_400_not_500(client: TestClient, compress_type: int):
    src = "models/wall.rmed"
    storage = _storage(client)
    user = _non_admin_user()
    _run(storage.put_bytes(Scope.shared(), src, b"fake"))

    # 1. POST /fea/artefacts
    fea_zip = _make_zip(
        {"fea.manifest.json": b'{"version": 2}', "fea.U.bin": b"hello world " * 200},
        compress=compress_type,
    )
    bad_fea_zip = _corrupt_zip_member(fea_zip, "fea.U.bin")
    r_fea = client.post(f"/api/scopes/shared/fea/artefacts?source={src}", content=bad_fea_zip)
    assert r_fea.status_code == 400

    # 2. PUT /blobs/bad.adafea
    obj = FeaAnalysis(id="corrupt-1", name="cantilever", mesh=FeaMeshRef(key="m.fem"))
    manifest = obj.to_dict()
    manifest["bundle"] = {"schema": "ada.fea/bundle@1", "files": {"mesh": "mesh/m.fem"}}
    adafea_zip = _make_zip(
        {BUNDLE_MANIFEST_NAME: json.dumps(manifest).encode("utf-8"), "mesh/m.fem": b"mesh data " * 200},
        compress=compress_type,
    )
    bad_adafea = _corrupt_zip_member(adafea_zip, "mesh/m.fem")
    r_put = client.put("/api/scopes/shared/blobs/bad.adafea", content=bad_adafea)
    assert r_put.status_code == 400

    # 3. POST /upload-complete drops the waiting copy on 400
    at = waiting_uploads.waiting_key(Scope.shared(), user, "bad2.adafea")
    _run(storage.put_bytes(Scope.waiting_uploads(), at, bad_adafea))
    r_done = client.post("/api/scopes/shared/upload-complete", json={"key": "bad2.adafea"})
    assert r_done.status_code == 400
    assert _run(storage.head(Scope.waiting_uploads(), at)) is None


def test_blob_range_aborts_if_blob_overwritten_mid_stream(tmp_path: pathlib.Path, monkeypatch):
    app = create_app(_settings(tmp_path))
    storage = app.state.rest.storage
    chunk = 32 * 1024
    key = "_derived/m.sin.fea/fea.U.bin"
    _run(storage.put_bytes(Scope.shared(), key, b"A" * (3 * chunk)))
    monkeypatch.setattr(storage_routes, "RANGE_CHUNK_BYTES", chunk)

    orig_get_range = storage.get_range
    overwritten = False

    async def _overwrite_after_first(scope, k, start, length):
        nonlocal overwritten
        data = await orig_get_range(scope, k, start, length)
        if not overwritten and start == 0 and length == chunk:
            overwritten = True
            await storage.put_bytes(Scope.shared(), key, b"B" * (3 * chunk))
        return data

    # Overwrite between chunk 1 (already returned by _serve_blob_range) and chunk 2 fetch
    served = _run(storage_routes._serve_blob_range(storage, None, Scope.shared(), key, "bytes=0-"))
    assert isinstance(served, StreamingResponse)
    assert served.status_code == 206

    async def _read_with_mid_overwrite():
        it = served.body_iterator.__aiter__()
        first = await it.__anext__()
        assert first == b"A" * chunk
        # Overwrite with same-size new version before chunk 2 is read
        await storage.put_bytes(Scope.shared(), key, b"B" * (3 * chunk))
        with pytest.raises(RuntimeError, match="blob changed during range stream"):
            async for _ in it:
                pass

    _run(_read_with_mid_overwrite())

    # Also verify overwrite during first_chunk causes clean fallback (None) before 206 headers are sent
    _run(storage.put_bytes(Scope.shared(), key, b"A" * (3 * chunk)))
    overwritten = False
    monkeypatch.setattr(storage, "get_range", _overwrite_after_first)
    assert _run(storage_routes._serve_blob_range(storage, None, Scope.shared(), key, "bytes=0-")) is None


def test_routes_stop_pulling_chunked_body_early_over_asgi(tmp_path: pathlib.Path, monkeypatch):
    """Stream real async generators through ``httpx.ASGITransport`` so chunks are pulled lazily
    and assert each route returns 413 after pulling only a small prefix of the stream."""
    cfg = WorkerGrantsConfig(secret="s" * 40, part_size=1024, small_object_max=512, max_size=2000)
    app = create_app(_settings(tmp_path, worker_grants=cfg))
    app.dependency_overrides[auth.current_user] = _non_admin_user
    app.state.db_pool = object()

    async def _fake_feedback_target(_pool):
        return {"owner": "o", "repo": "r"}

    monkeypatch.setattr(feedback_routes, "feedback_target", _fake_feedback_target)
    monkeypatch.setattr(storage_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 1000)
    monkeypatch.setattr(procedural_routes, "DIRECT_UPLOAD_THRESHOLD_BYTES", 1000)
    monkeypatch.setattr(feedback_routes.fb, "MAX_REQUEST_BYTES", 1000)
    monkeypatch.setattr(issue_reports_routes, "MAX_REQUEST_BYTES", 1000)

    jobs = FakeJobs()
    storage = app.state.rest.storage
    service = GrantService(cfg, storage, jobs.get, MemoryGrantBindings())
    app.state.job_grants = service
    record = new_run_record(
        run_id=new_run_id(),
        provider={"id": PROVIDER, "domain": "robotics", "engine": "fake"},
        parameters={},
        inputs=[],
        started_by={"id": "tester"},
    )
    rec_key = run_record_key(record["run_id"])
    _run(storage.put_bytes(JOB_SCOPE, rec_key, dump_run_record(record), content_encoding="gzip"))
    jobs.jobs["job-1"] = Job(
        job_id="job-1",
        source_key=rec_key,
        derived_key=rec_key,
        status="running",
        target_format="simulation_run",
        scope_kind="project",
        scope_id="p1",
        conversion_options={"provider_id": PROVIDER, "run_id": record["run_id"]},
        target_capability=CAP,
    )
    reply = _run(service.answer(f"ada.viewer.grants.{CAP}.ws-01", json.dumps({"job_id": "job-1"}).encode()))
    assert reply["ok"]
    token = reply["token"]
    grant_headers = {"Authorization": f"Bearer {token}"}
    job_key = f"{run_prefix(record['run_id'])}artefacts/parted.bin"

    async def _exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:

            async def _send_chunked(method: str, url: str, *, total_chunks: int = 100, headers: dict | None = None):
                pulled = [0]

                async def _gen():
                    for _ in range(total_chunks):
                        pulled[0] += 1
                        yield b"z" * 100

                resp = await ac.request(method, url, content=_gen(), headers=headers)
                return resp, pulled[0]

            # 1. PUT /blobs
            r, n = await _send_chunked("PUT", "/api/scopes/shared/blobs/a.step")
            assert r.status_code == 413 and n < 25, f"PUT /blobs: status={r.status_code}, pulled={n}"

            # 2. POST /procedural-models/import-xlsx/upload
            r, n = await _send_chunked("POST", "/api/scopes/shared/procedural-models/import-xlsx/upload")
            assert r.status_code == 413 and n < 25, f"import-xlsx: status={r.status_code}, pulled={n}"

            # 3. PUT /api/jobs/{job_id}/storage/object (small_object_max=512)
            r, n = await _send_chunked("PUT", f"/api/jobs/job-1/storage/object?key={job_key}", headers=grant_headers)
            assert r.status_code == 413 and n < 20, f"job object: status={r.status_code}, pulled={n}"

            # 4. PUT /api/jobs/{job_id}/storage/upload/part (StagedMultipart, part_size=1024)
            plan = await ac.post(
                "/api/jobs/job-1/storage/upload",
                headers=grant_headers,
                json={"key": job_key, "size": 1500},
            )
            assert plan.status_code == 200, plan.text
            part_url = plan.json()["parts"][0]["url"]
            r, n = await _send_chunked("PUT", part_url, headers=grant_headers)
            assert r.status_code == 413 and n < 25, f"job upload/part: status={r.status_code}, pulled={n}"

            # 5. POST /api/feedback
            r, n = await _send_chunked("POST", "/api/feedback")
            assert r.status_code == 413 and n < 25, f"POST /feedback: status={r.status_code}, pulled={n}"

            # 6. POST /api/issue-reports
            r, n = await _send_chunked("POST", "/api/issue-reports")
            assert r.status_code == 413 and n < 25, f"POST /issue-reports: status={r.status_code}, pulled={n}"

    _run(_exercise())
