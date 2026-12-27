"""A SIN's record index on its own: the route (``GET /fea/source-index``) and the job (``fea_index``).

The route serves a stored index that is this source's, and otherwise queues the job that writes
it; the job, run against local storage holding a synthetic deck, writes the index a bake writes.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import pathlib
import tempfile
import uuid

import pytest

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest.app import create_app  # noqa: E402

from .stored_results import record_local_result  # noqa: E402
from .test_fea_lazy_cases import _Jobs, _Queue  # noqa: E402
from .test_fea_manifest import _settings, _upload  # noqa: E402


@pytest.fixture(scope="module")
def deck(tmp_path_factory):
    from tests.core.fem.results.lazy_cases.synthetic_sin import build_synthetic_deck

    from ada.fem.formats.sesam.results.sin_index import build_index
    from ada.fem.formats.sesam.results.sin_reader import open_sin

    root = tmp_path_factory.mktemp("sin-index-rest")
    d = build_synthetic_deck(root / "deck.SIN", nx=8, ny=6, n_tri_cols=2, web_rows=2, n_combinations=4)
    with open_sin(str(d.path)) as sin:
        index = build_index(sin)
    return d.path.read_bytes(), index


@pytest.fixture
def client(tmp_path: pathlib.Path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as c:
        jobs = _Jobs()
        app.state.rest = dataclasses.replace(app.state.rest, jobs=jobs)
        c.jobs = jobs
        yield c


def _stage_index(tmp_path: pathlib.Path, src: str, data: bytes, *, recorded: bool = True) -> None:
    target = tmp_path / "shared" / f"_derived/{src}.fea/fea.sin_index.bin"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    if recorded:
        record_local_result(tmp_path, src, f"_derived/{src}.fea/fea.sin_index.bin")


def test_the_route_names_the_file_a_bake_writes():
    from ada.comms.rest.routes.fea import INDEX_NAME
    from ada.fem.formats.sesam.results.sin_index import INDEX_NAME as written

    assert INDEX_NAME == written


def test_no_index_yet_queues_a_job_that_writes_it(client, tmp_path, deck):
    data, _index = deck
    src = f"models/{uuid.uuid4().hex}.SIN"
    _upload(client, src, data)
    r = client.get("/api/scopes/shared/fea/source-index", params={"key": src})
    assert r.status_code == 202, r.text
    (req,) = client.jobs.requests
    key = f"_derived/{src}.fea/fea.sin_index.bin"
    assert (req.target_format, req.feature, req.derived_key, req.force_rebuild) == ("fea_index", "bake", key, False)
    assert r.json()["job_id"] == "job-1" and r.json()["key"] == key


def test_this_sources_index_is_served(client, tmp_path, deck):
    data, index = deck
    src = f"models/{uuid.uuid4().hex}.SIN"
    _upload(client, src, data)
    _stage_index(tmp_path, src, index)
    r = client.get("/api/scopes/shared/fea/source-index", params={"key": src})
    assert r.status_code == 200, r.text
    assert r.json() == {"key": f"_derived/{src}.fea/fea.sin_index.bin", "url": "fea.sin_index.bin", "bytes": len(index)}
    assert client.jobs.requests == []


def test_an_index_from_before_the_source_was_replaced_is_rebuilt(client, tmp_path, deck):
    """Also when the identity in it, a few of the source's numbers, does not tell the two apart."""
    data, index = deck
    src = f"models/{uuid.uuid4().hex}.SIN"
    _upload(client, src, data)
    _stage_index(tmp_path, src, index, recorded=False)
    (stored,) = tmp_path.rglob(f"{src}.fea/fea.sin_index.bin")
    os.utime(stored, (1, 1))
    r = client.get("/api/scopes/shared/fea/source-index", params={"key": src})
    assert r.status_code == 202, r.text
    assert len(client.jobs.requests) == 1


def test_another_versions_index_is_rebuilt(client, tmp_path, deck):
    data, index = deck
    src = f"models/{uuid.uuid4().hex}.SIN"
    # Re-solved under the same name: same size, other bytes at its end.
    _upload(client, src, data[:-8] + b"\x01" * 8)
    _stage_index(tmp_path, src, index)
    r = client.get("/api/scopes/shared/fea/source-index", params={"key": src})
    assert r.status_code == 202, r.text
    assert client.jobs.requests[0].force_rebuild is True
    # And an index that cannot be read is no index.
    other = f"models/{uuid.uuid4().hex}.SIN"
    _upload(client, other, data)
    _stage_index(tmp_path, other, b"not an index")
    assert client.get("/api/scopes/shared/fea/source-index", params={"key": other}).status_code == 202


def test_guards(client, deck):
    data, _ = deck
    assert client.get("/api/scopes/shared/fea/source-index", params={"key": "models/none.SIN"}).status_code == 404
    glb = f"models/{uuid.uuid4().hex}.glb"
    _upload(client, glb, b"glTF")
    assert client.get("/api/scopes/shared/fea/source-index", params={"key": glb}).status_code == 415
    assert client.jobs.requests == []


def test_the_job_writes_the_index_a_bake_writes(tmp_path, deck):
    from ada.comms.rest.formats.fea import _run_fea_source_index
    from ada.comms.rest.queue import Job
    from ada.comms.rest.scope import Scope
    from ada.comms.rest.storage import Storage

    data, index = deck
    src_path = tmp_path / "staged.sin"
    src_path.write_bytes(data)
    (tmp_path / "store").mkdir()
    storage = Storage.from_settings(_settings(tmp_path / "store"))
    scope = Scope.shared()
    key = "_derived/models/deck.SIN.fea/fea.sin_index.bin"
    queue = _Queue()
    job = Job(job_id="j", source_key="models/deck.SIN", status="queued", derived_key=key, target_format="fea_index")

    async def progress(stage, fraction):
        pass

    asyncio.run(
        _run_fea_source_index(
            job=job,
            src_path=src_path,
            scope=scope,
            storage=storage,
            queue=queue,
            db_pool=None,
            started_at=0.0,
            _on_progress=progress,
        )
    )
    assert queue.updates[-1]["status"] == "done", queue.updates
    assert asyncio.run(storage.get_bytes(scope, key)) == index
