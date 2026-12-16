"""A clash detail names a connection spec that only some workers register.

* The API routes the job to the pool that advertises its spec, and refuses (409, naming that spec)
  one that no live worker advertises -- it used to send it to the default pool, which failed it.
* A worker that gets a detail for a spec it does not register still finishes it: the clashes are
  left without that spec and reported (``not_built`` kind ``"unavailable"``), not a failed job.
* The forked child that runs a clash job sees what the worker registered, a spec from a plugin too.
"""

from __future__ import annotations

import asyncio
import json
import struct

import pytest
from fastapi import HTTPException

from ada.api.connections.spec import (
    _REGISTRY,
    ConnectionSpec,
    MemberCriteria,
    MemberRole,
    register_connection,
)
from ada.clash.sidecar import ContactRecord, ContactRun, contact_id
from ada.visit.glb_export import EMPTY_GLB

PARENT_ONLY = "test.parent_only_gusset"
#: A clash's id is its members' (``ada.clash.sidecar.contact_id``).
CLASH_ID = contact_id(["0", "1"])


class _Jobs:
    def __init__(self, kind: str, advertised: dict) -> None:
        self.kind = kind
        self._advertised = advertised

    async def advertised_specs(self, field, fallback_field=None):
        assert field == "connection_specs"
        return self._advertised


class _Ctx:
    def __init__(self, kind="queue", advertised=None) -> None:
        self.jobs = _Jobs(kind, advertised or {})


def _route(ctx, spec):
    from ada.comms.rest.routes.clash_check import _spec_capability

    return asyncio.run(_spec_capability(ctx, spec))


def test_a_spec_no_live_worker_advertises_is_refused_by_name():
    with pytest.raises(HTTPException) as err:
        _route(_Ctx(advertised={}), "acme.stiffener")
    assert err.value.status_code == 409
    assert "'acme.stiffener'" in err.value.detail and "no worker" in err.value.detail


def test_a_spec_is_routed_to_the_pool_that_advertises_it():
    ctx = _Ctx(advertised={"acme.stiffener": {"slug": "acme.stiffener", "capability": "acme"}})
    assert _route(ctx, "acme.stiffener") == "acme"
    # Advertised by a worker on the default pool: routed there.
    ctx = _Ctx(advertised={"acme.stiffener": {"slug": "acme.stiffener", "capability": None}})
    assert _route(ctx, "acme.stiffener") is None


def test_builtins_and_queue_less_servers_are_not_asked_about_pools():
    from ada.clash.builtin_specs import BUILTIN_SPEC_NAMES

    assert _route(_Ctx(advertised={}), sorted(BUILTIN_SPEC_NAMES)[0]) is None
    # A queue-less server checks its own registry when the job is submitted instead.
    assert _route(_Ctx(kind="local", advertised={}), "acme.stiffener") is None


def _run() -> ContactRun:
    pts = ((0.0, 0.0, 0.0), (0.1, 0.0, 0.0), (0.1, 0.1, 0.0))
    from ada.clash.sidecar import ContactPatch

    record = ContactRecord(
        id=CLASH_ID,
        members=(0, 1),
        near_points=((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),
        normal=(0.0, 0.0, 1.0),
        distance=-1e-4,
        contact_area=0.01,
        patches=(ContactPatch(normal=(0.0, 0.0, 1.0), points1=pts, points2=pts),),
    )
    return ContactRun(
        run_id="r1",
        created_at="2026-01-01T00:00:00Z",
        engine="worker",
        target={"kind": "file", "source_key": "m.ifc"},
        geometry={"key": "m.glb", "sha256": "0" * 64, "up_axis": "z"},
        options={"security_margin": 0.01},
        members=({"id": "0", "name": "a"}, {"id": "1", "name": "b"}),
        contacts=(record,),
    )


class _Storage:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs

    def get_bytes(self, key: str) -> bytes:
        return self.blobs[key]


def test_a_detail_with_a_spec_this_worker_lacks_reports_its_clashes_instead_of_failing():
    from ada.comms.rest.clash_contacts_work import contacts_work

    storage = _Storage({"_clash/runs/r1.json": json.dumps(_run().to_dict()).encode("utf-8")})
    out = contacts_work(
        {
            "mode": "detail",
            "run_key": "_clash/runs/r1.json",
            "contact_ids": [CLASH_ID],
            "spec": "acme.not_here",
            "make_subjects": True,
            "detail_id": "d1",
        },
        storage,
        lambda stage, frac: None,
    )
    stats = json.loads(out["stats"])
    assert stats["built_by"] == {} and stats["connections"] == []
    assert stats["spec_unavailable"] == "acme.not_here"
    (nb,) = stats["not_built"]
    assert nb["joint_id"] == CLASH_ID and nb["kind"] == "unavailable" and "'acme.not_here'" in nb["reason"]
    assert json.loads(out["subjects"]) == {"subjects": [], "errors": []}
    # A valid, empty GLB: the one every writer hands back for a model with nothing to draw.
    glb = out["glb"]
    assert glb == EMPTY_GLB
    magic, version, length = struct.unpack_from("<4sII", glb)
    assert (magic, version, length) == (b"glTF", 2, len(glb))
    n, kind = struct.unpack_from("<I4s", glb, 12)
    assert kind == b"JSON" and json.loads(glb[20 : 20 + n])["scenes"] == [{}]


@pytest.fixture
def parent_only_spec():
    """A spec registered in this process alone, as a plugin's ``register()`` does on a worker."""
    spec = ConnectionSpec(
        name=PARENT_ONLY,
        roles=(MemberCriteria(role=MemberRole.INCOMING), MemberCriteria(role=MemberRole.LANDING)),
        capability="acme",
    )
    register_connection(spec)(lambda *a, **kw: [])
    yield spec
    _REGISTRY.pop(PARENT_ONLY, None)


class _Queue:
    def __init__(self) -> None:
        self.updates: list[dict] = []

    async def update(self, job_id, **kw):
        self.updates.append(kw)


def test_the_isolated_clash_child_sees_what_the_worker_registered(parent_only_spec):
    import shutil
    import time

    from ada.comms.rest.formats.clash_isolation import run_clash_work
    from ada.comms.rest.queue import Job

    def work(out_dir, storage, progress):
        from ada.api.connections.spec import get_registered

        (out_dir / "spec").write_text(get_registered(PARENT_ONLY).spec.capability or "")

    job = Job(job_id="job-iso", source_key="r", derived_key="d", status="queued", target_format="clash_contacts")
    queue = _Queue()
    out_dir = asyncio.run(
        run_clash_work(work, job=job, queue=queue, db_pool=None, started_at=time.time(), stage="clash")
    )
    assert out_dir is not None, queue.updates
    try:
        assert (out_dir / "spec").read_text() == "acme"
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
