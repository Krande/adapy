"""On a user's own computer every operation of the execution policy has a worker leg, so nothing
needs the browser's Pyodide.

The whole policy table is walked on a queue-less server (``LocalJobTransport``): every row lists
the worker, every job feature an operation submits is one this server runs itself, and every
worker kind those features submit has a handler here (the worker's own, run in a job process).
Then the FEM jobs, the newest worker legs, run end to end through the routes.
"""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import time
from typing import get_args

import pytest

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest import execution_policy as ep  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.job_transport import (  # noqa: E402
    _WORKER_PROCESS_KINDS,
    LocalJobTransport,
    TransportFeature,
)


def _settings(tmp_path: pathlib.Path) -> Settings:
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
def client(tmp_path: pathlib.Path):
    with TestClient(create_app(_settings(tmp_path))) as c:
        yield c


def _own_policy(jobs) -> dict[str, dict[str, list[str]]]:
    """The default policy of a server whose worker is the user's own computer, built from what
    its job transport runs."""
    return ep.default_policy("own", supports=jobs.supports)


def _features_of(operation: str, qualifier: str) -> set[str]:
    """Every transport feature whose submission the policy judges under ``(operation, qualifier)``
    (``job_operation``, inverted). The ``"*"`` row of an operation answers for every qualifier."""
    out: set[str] = set()
    for feature in get_args(TransportFeature):
        for requested in (None, "read", "fea_index"):
            key = ep.job_operation(
                feature, source_key="x" + (qualifier if qualifier.startswith(".") else ""), requested=requested
            )
            if key is None or key[0] != operation:
                continue
            if operation == "core_job" and qualifier != ep.WILDCARD and key[1] != qualifier:
                continue
            out.add(feature)
    return out


def _rows(policy) -> list[tuple[str, str, list[str]]]:
    return [(op, q, engines) for op, table in policy.items() for q, engines in table.items()]


def test_every_policy_row_lists_the_worker():
    for op, q, engines in _rows(ep.default_policy()):
        assert "worker" in engines, f"{op} {q}: {engines} has no worker leg"


def test_with_an_own_worker_every_row_is_worker_first(client: TestClient):
    """On a queue-less own server every row of the default policy puts the installed Python first."""
    jobs = client.app.state.rest.jobs
    assert isinstance(jobs, LocalJobTransport)
    policy = _own_policy(jobs)
    assert {op for op, *_ in _rows(policy)} == set(ep.OPERATIONS)
    assert len(_rows(policy)) == len(_rows(ep.default_policy()))
    for op, q, engines in _rows(policy):
        assert engines[0] == "worker", f"{op} {q}: {engines} is not worker-first on an own worker"
    # What the page gets: the same table through /api/me on a server launched as the user's own.
    import dataclasses

    own_app = create_app(dataclasses.replace(client.app.state.rest.settings, worker_scope="own"))
    with TestClient(own_app) as own_client:
        assert own_client.get("/api/me").json()["execution_policy"] == policy


def test_a_local_server_runs_every_operation_of_the_policy(client: TestClient):
    jobs = client.app.state.rest.jobs
    assert isinstance(jobs, LocalJobTransport)
    from ada.comms.rest import formats

    for op, q, _engines in _rows(ep.default_policy()):
        features = _features_of(op, q)
        assert features, f"{op} {q}: no job feature submits it"
        for feature in features:
            assert jobs.supports(feature), f"{op} {q}: {feature} has no local leg"
            # A worker kind runs here by the worker's own handler, in a job process.
            for kind in _WORKER_PROCESS_KINDS.get(feature, ()):
                assert any(h.kind == kind for h in formats.handlers()), f"{feature}: no handler for {kind!r}"
    # Every core job family, not only the rows the defaults spell out.
    for feature in ep.CORE_JOB_FAMILIES:
        assert jobs.supports(feature), f"core job {feature} has no local leg"


def _wait_done(client: TestClient, job_id: str, *, timeout_s: float = 300.0) -> dict:
    status: dict = {}
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        status = client.get(f"/api/convert/{job_id}").json()
        if status["status"] not in ("queued", "running"):
            return status
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} did not finish in {timeout_s}s: {status}")


def test_fem_partition_mesh_and_quality_run_on_a_local_server(client: TestClient, tmp_path: pathlib.Path):
    pytest.importorskip("gmsh")
    from ada.fem.hexpipe.fixtures import gate_case

    specs = {"plates": [p.to_dict() for p in gate_case("stiffened_panel")]}
    src = tmp_path / "shared" / "fem" / "panel.specs.json"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(json.dumps(specs), encoding="utf-8")

    body = {"specs_key": "fem/panel.specs.json", "mesh": True, "config": {"partition": {"procs": 1}}}
    r = client.post("/api/scopes/shared/fem/partition-runs", json=body)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["derived_key"] == f"{run['run_prefix']}/report.json"
    status = _wait_done(client, run["job_id"])
    assert status["status"] == "done", status
    for name in ("partition.json", "topo.glb", "mesh.vol.bin", "report.json", "DONE"):
        assert (tmp_path / "shared" / run["run_prefix"] / name).is_file(), name

    r = client.post("/api/scopes/shared/fem/mesh-quality", json={"mesh_key": f"{run['run_prefix']}/mesh.vol.bin"})
    assert r.status_code == 200, r.text
    quality = r.json()
    status = _wait_done(client, quality["job_id"])
    assert status["status"] == "done", status
    blob = client.get(f"/api/scopes/shared/blobs/{quality['derived_key']}")
    assert blob.status_code == 200, blob.text
    doc = blob.json()
    assert doc["schema"] == "ada.hexpipe/mesh-quality@1"
    assert doc["elements"] == len(doc["sj"]) == len(doc["ar"]) == len(doc["inverted"]) > 0
    assert sum(b["count"] for b in doc["blocks"]) == doc["elements"]
    assert doc["summary"]["inverted"] == 0 and 0 < doc["summary"]["sj_min"] <= 1


def test_fem_routes_refuse_bad_input(client: TestClient):
    assert client.post("/api/scopes/shared/fem/partition-runs", json={}).status_code == 400
    assert client.post("/api/scopes/shared/fem/partition-runs", json={"specs_key": "a.pkl"}).status_code == 400
    assert client.post("/api/scopes/shared/fem/partition-runs", json={"specs_key": "none.json"}).status_code == 404
    assert client.post("/api/scopes/shared/fem/mesh-quality", json={"mesh_key": "mesh.npz"}).status_code == 400
