"""The partition jobs (``formats/fem_partition.py``) compute in a killable child
(``clash_isolation.run_clash_work``): a cancel stops the computation, and a run's files are published
by the parent after a clean exit, ``DONE`` last.

The handlers' side is driven with a stand-in runner that needs no fork, so it runs everywhere; the
real child is POSIX-only.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-partition-isolation-"))

import pytest  # noqa: E402

from ada.assets.attribute_lookup import StaticAttributeLookup  # noqa: E402
from ada.comms.rest import subprocess_convert  # noqa: E402

# (app creation pulls adacpp in before numpy's BLAS initialises: see the other REST suites)
from ada.comms.rest.app import create_app  # noqa: E402,F401
from ada.comms.rest.formats import (  # noqa: E402
    clash_isolation,
    export_selection,
    fem_partition,
)
from ada.comms.rest.formats.registry import JobContext  # noqa: E402
from ada.comms.rest.queue import Job  # noqa: E402
from ada.comms.rest.scope import Scope  # noqa: E402
from ada.comms.rest.selection_export import SelectionExportError  # noqa: E402
from ada.comms.rest.storage import Storage  # noqa: E402
from ada.comms.rest.subprocess_convert import (  # noqa: E402
    HAVE_POSIX_FORK,
    IsolatedResult,
)

needs_fork = pytest.mark.skipif(not HAVE_POSIX_FORK, reason="run_isolated forks (POSIX only)")

SPECS = "in/specs.json"
RUN = "_derived/fem_partition/run-1"


class _Queue:
    enabled = True

    def __init__(self) -> None:
        self.updates: list[dict] = []
        self.status = "running"

    async def update(self, job_id, **kw):
        self.updates.append(kw)

    async def get(self, job_id):
        return type("Rec", (), {"status": self.status})()


class _Storage:
    """The real storage, remembering the order of the writes."""

    def __init__(self, root) -> None:
        from obstore.store import LocalStore

        self._s = Storage(LocalStore(str(root)), prefix="")
        self.put: list[str] = []

    def __getattr__(self, name):
        return getattr(self._s, name)

    async def put_bytes(self, scope, key, data, **kw):
        self.put.append(key)
        return await self._s.put_bytes(scope, key, data, **kw)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    storage, queue, audits = _Storage(tmp_path), _Queue(), []
    asyncio.run(storage.put_bytes(Scope.shared(), SPECS, json.dumps({"plates": [], "solids": []}).encode()))
    storage.put.clear()

    async def _audit(db_pool, job_id, status, error, started_at, traceback=None, metrics=None):
        audits.append((status, error))

    monkeypatch.setattr(clash_isolation, "_audit_done", _audit)
    monkeypatch.setattr(fem_partition, "_audit_done", _audit)
    ctx = JobContext(
        scope=Scope.shared(), storage=storage, queue=queue, db_pool=None, started_at=time.monotonic(), src_path=None
    )
    return storage, queue, audits, ctx


def _job(kind: str, **options) -> Job:
    return Job(
        job_id="job-1",
        source_key=SPECS,
        derived_key=f"{RUN}/report.json",
        status="queued",
        target_format=kind,
        conversion_options=options,
    )


def _selection_job() -> Job:
    return _job("fem_partition_selection", group={"members": [{}]}, specs_key="_derived/specs/s.json")


@pytest.fixture
def child(monkeypatch):
    """The isolated path without a fork: ``fn`` in a thread, its requests answered by ``serve``."""

    def _use(outcome: str = "run") -> None:
        async def run(fn, *, serve=None, on_progress=None, cancel_check=None, **_kw):
            assert cancel_check is not None
            blank = dict(work_dir=None, traceback=None, samples=[], final_metrics={})
            if outcome == "CANCELLED":
                return IsolatedResult(signal_name="CANCELLED", exit_code=-15, error=None, **blank)
            loop = asyncio.get_running_loop()

            class _Child:
                work_dir = pathlib.Path(tempfile.mkdtemp(prefix="fake-isolated-"))

                def progress(self, stage, frac):
                    asyncio.run_coroutine_threadsafe(on_progress(stage, frac), loop).result()

                def call(self, op, **args):
                    return asyncio.run_coroutine_threadsafe(serve(op, args), loop).result()

            c = _Child()
            try:
                await loop.run_in_executor(None, fn, c)
            except Exception as exc:  # noqa: BLE001 - the child's error.json
                blank["traceback"] = "tb"
                return IsolatedResult(
                    signal_name=None,
                    exit_code=2,
                    error=f"{type(exc).__name__}: {exc}",
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                    **blank,
                )
            blank["work_dir"] = c.work_dir
            return IsolatedResult(signal_name=None, exit_code=0, error=None, **blank)

        monkeypatch.setattr(clash_isolation, "_fork_available", lambda: True)
        monkeypatch.setattr(subprocess_convert, "run_isolated", run)

    return _use


def _fake_run(specs, options, *, put, run_prefix, on_progress=None):
    on_progress("partition", 0.1)
    for name in ("partition.json", "report.json", "DONE"):
        put(f"{run_prefix}/{name}", name.encode())
    return {"run_id": "run-1", "files": ["partition.json", "report.json"]}


@pytest.mark.asyncio
async def test_a_runs_files_are_published_by_the_parent_done_last(rig, child, monkeypatch):
    storage, queue, audits, ctx = rig
    child()
    monkeypatch.setattr(fem_partition, "run_partition", _fake_run)
    await fem_partition.FemPartitionHandler().run(_job("fem_partition"), ctx)
    assert storage.put == [f"{RUN}/partition.json", f"{RUN}/report.json", f"{RUN}/DONE"]
    assert queue.updates[-1]["status"] == "done"
    assert queue.updates[-1]["result"] == {"run_id": "run-1", "files": ["partition.json", "report.json"]}
    assert audits == [("done", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler, job", [("FemPartitionHandler", _job("fem_partition")), ("FemPartitionSelectionHandler", _selection_job())]
)
async def test_a_cancelled_run_publishes_nothing(rig, child, handler, job):
    storage, queue, audits, ctx = rig
    child("CANCELLED")
    await getattr(fem_partition, handler)().run(job, ctx)
    assert queue.updates[-1]["status"] == "cancelled"
    assert storage.put == [] and audits == []


@pytest.mark.asyncio
async def test_an_engine_failure_keeps_its_type_and_message(rig, child, monkeypatch):
    storage, queue, audits, ctx = rig
    child()

    def broken(specs, options, *, put, run_prefix, on_progress=None):
        put(f"{run_prefix}/partition.json", b"half")
        raise ValueError("no cells")

    monkeypatch.setattr(fem_partition, "run_partition", broken)
    await fem_partition.FemPartitionHandler().run(_job("fem_partition"), ctx)
    assert (queue.updates[-1]["status"], queue.updates[-1]["error"]) == ("error", "ValueError: no cells")
    assert audits == [("error", "ValueError: no cells")]
    assert storage.put == []


@pytest.mark.asyncio
async def test_a_selections_own_problem_is_told_in_its_words(rig, child, monkeypatch):
    _storage, queue, _audits, ctx = rig
    child()

    def nothing(*_a, **_k):
        raise SelectionExportError("the selection has no solid body")

    monkeypatch.setattr(fem_partition, "partition_selection", nothing)
    await fem_partition.FemPartitionSelectionHandler().run(_selection_job(), ctx)
    assert queue.updates[-1]["error"] == "the selection has no solid body"


@pytest.mark.asyncio
@pytest.mark.parametrize("forked", [True, False])
async def test_a_selection_reads_storage_and_attributes_through_the_parent(rig, child, monkeypatch, forked):
    _storage, queue, _audits, ctx = rig
    if forked:
        child()
    else:
        monkeypatch.setattr(clash_isolation, "_fork_available", lambda: False)
    rows = [{"node_id": "n1", "full_name": "beam", "attrs": {"a": 1, "b": 2}, "parent_id": "n0"}, {"node_id": "n0"}]
    monkeypatch.setattr(export_selection, "_attribute_lookup", lambda _ctx: StaticAttributeLookup({"c": rows}))
    seen: dict = {}

    def select(group, options, *, storage, put, run_prefix, specs_key, geometry_provider, attributes, on_progress):
        seen["specs"] = storage.get_bytes(SPECS)
        seen["answer"] = attributes.lookup("c", full_names=("beam",), keys=("a",), ancestors=1)
        put(specs_key, b"{}")
        return {**_fake_run({}, options, put=put, run_prefix=run_prefix, on_progress=on_progress), "bodies": ["beam"]}

    monkeypatch.setattr(fem_partition, "partition_selection", select)
    await fem_partition.FemPartitionSelectionHandler().run(_selection_job(), ctx)
    assert queue.updates[-1]["status"] == "done", queue.updates
    assert queue.updates[-1]["result"]["bodies"] == ["beam"]
    assert json.loads(seen["specs"]) == {"plates": [], "solids": []}
    answer = seen["answer"]
    assert answer.indexed and answer.nodes["n1"].attrs == {"a": 1} and set(answer.ancestors) == {"n0"}


# ── the real child (POSIX) ─────────────────────────────────────────────


def _box_specs() -> dict:
    from ada.fem.hexpipe.geom.facade import Kernel

    be = Kernel("adacpp").backend
    return {"plates": [], "solids": [{"name": "box", "brep": be.serialize(be.make_box(1.0, 1.0, 0.1))}]}


@needs_fork
@pytest.mark.asyncio
async def test_a_real_partition_runs_in_the_forked_child(rig):
    storage, queue, _audits, ctx = rig
    await storage.put_bytes(ctx.scope, SPECS, json.dumps(_box_specs()).encode())
    storage.put.clear()
    job = _job("fem_partition", config={"partition": {"procs": 2}})
    await asyncio.wait_for(fem_partition.FemPartitionHandler().run(job, ctx), 120)
    assert queue.updates[-1]["status"] == "done", queue.updates[-1]
    assert f"{RUN}/report.json" in storage.put and storage.put[-1] == f"{RUN}/DONE"


@needs_fork
@pytest.mark.asyncio
async def test_a_cancel_kills_the_computation_and_its_own_processes(rig, monkeypatch, tmp_path):
    storage, queue, audits, ctx = rig
    pid_file = tmp_path / "pid"

    def endless(*_a, **_k):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])  # (a pool process)
        pid_file.write_text(str(p.pid))
        while True:
            pass

    monkeypatch.setattr(fem_partition, "run_partition", endless)
    task = asyncio.ensure_future(fem_partition.FemPartitionHandler().run(_job("fem_partition"), ctx))
    while not pid_file.exists():
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.3)
    queue.status = "cancelled"
    await asyncio.wait_for(task, 20)
    assert queue.updates[-1]["status"] == "cancelled"
    assert storage.put == [] and audits == []
    state = pathlib.Path(f"/proc/{pid_file.read_text()}/stat")
    for _ in range(20):
        if not state.exists() or state.read_text().rsplit(")", 1)[1].split()[0] == "Z":
            return
        await asyncio.sleep(0.1)
    raise AssertionError("the computation's own process is still running")


def test_a_specs_document_s_welds_reach_the_run(monkeypatch):
    import ada.fem.hexpipe as hexpipe
    from ada.comms.rest.formats.fem_partition import run_partition

    class Stop(Exception):
        pass

    seen = {}

    def fake_run(*_args, **kwargs):
        seen.update(kwargs)
        raise Stop

    monkeypatch.setattr(hexpipe, "run", fake_run)
    plate = {
        "name": "P",
        "origin": [0, 0, 0],
        "xdir": [1, 0, 0],
        "normal": [0, 0, 1],
        "corners": [[0, 0], [1, 0], [1, 1], [0, 1]],
        "thickness": 0.02,
    }
    weld = {"name": "W", "plate": "P", "onto": "Q", "leg_plate": 0.03}
    with pytest.raises(Stop):
        run_partition({"plates": [plate], "welds": [weld]}, {}, put=lambda *_: None, run_prefix="r/x")
    assert [(x.name, x.plate, x.onto, x.leg_plate) for x in seen["welds"]] == [("W", "P", "Q", 0.03)]
