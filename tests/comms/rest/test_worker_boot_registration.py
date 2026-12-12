"""``build_registration`` runs end to end against a stub queue.

The worker calls it once at boot, after plugin discovery, and nothing else in the suite did, so
a lazy import inside it could break every worker in a deployment without a test noticing. This
boots it with a queue that records the three calls it makes and asserts the registration carries
the utilities it advertises.
"""

from __future__ import annotations

import asyncio
import json

from ada.comms.rest.worker.registration import Registration, build_registration


class _StubQueue:
    def __init__(self) -> None:
        self.meta: dict[str, str] = {}
        self.registered: list[tuple[str, dict]] = []
        # doc_hash -> doc, exactly like JobQueue's registry-bucket doc store (queue.py's
        # put_template_doc/get_template_doc) -- minus the KV bucket, size limit and cache.
        self.template_docs: dict[str, dict] = {}

    async def set_meta(self, key: str, value: str) -> None:
        self.meta[key] = value

    async def get_meta(self, key: str):
        return self.meta.get(key)

    async def register_worker(self, worker_id: str, payload: dict) -> None:
        self.registered.append((worker_id, payload))

    async def put_template_doc(self, doc_hash: str, doc: dict) -> bool:
        self.template_docs[doc_hash] = doc
        return True

    async def get_template_doc(self, doc_hash: str):
        return self.template_docs.get(doc_hash)


def test_build_registration_boots_against_a_stub_queue(monkeypatch):
    monkeypatch.setenv("ADA_IMAGE_TAG", "test-image")
    queue = _StubQueue()

    async def boot():
        reg = await build_registration(queue)
        published = await reg.publish()
        return reg, published

    reg, published = asyncio.run(boot())
    assert isinstance(reg, Registration)
    assert published is True
    assert queue.meta.get("worker_image_tag") == "test-image"
    assert reg.worker_id
    assert isinstance(reg.source_ext_set, set)
    # The utilities registry is reached through a lazy import inside build_registration and
    # advertised in the registration heartbeat; a payload carrying the key proves the import
    # resolved and the registry was read.
    worker_id, payload = queue.registered[-1]
    assert worker_id == reg.worker_id
    assert "utilities" in payload
    assert isinstance(payload["utilities"], list)
    # The built-in demo templates (ada.topo_model.templates) register themselves at import
    # time, so this worker advertises them -- as a content-hash doc_ref, never the full doc.
    template_specs = payload["procedural_template_specs"]
    assert template_specs
    for s in template_specs:
        assert "doc" not in s
        assert isinstance(s.get("doc_ref"), str) and s["doc_ref"]
        # ... and the doc it refers to actually landed in the doc store.
        assert asyncio.run(queue.get_template_doc(s["doc_ref"])) is not None


def test_a_heartbeat_with_many_sizeable_templates_stays_well_under_max_payload(monkeypatch):
    """The bug this whole change fixes: a plugin registering dozens of templates with a sizeable
    doc each (observed: 35 templates, 801 kB for this one field alone) must not push the
    registration row anywhere near NATS's default 1 MB max_payload."""
    import ada.topo_model as topo_model

    big_specs = [
        {
            "slug": f"demo:big-{i}",
            "name": f"Big demo {i}",
            "engine": "adapy-default",
            "doc": {"spaces": [{"NAME": f"C{i}"}], "blob": "x" * 150_000},
        }
        for i in range(35)
    ]
    monkeypatch.setattr(topo_model, "procedural_template_specs", lambda: big_specs)
    queue = _StubQueue()

    async def boot():
        reg = await build_registration(queue)
        await reg.publish()

    asyncio.run(boot())
    _, payload = queue.registered[-1]

    row_size = len(json.dumps(payload).encode("utf-8"))
    assert row_size < 100_000, f"registration row is {row_size} bytes -- a doc leaked into it"

    specs = payload["procedural_template_specs"]
    assert len(specs) == 35
    for s in specs:
        assert set(s) == {"slug", "name", "engine", "doc_ref"}
    # Every doc is still readable -- content-addressed, so re-running build_registration for
    # the same specs (the slow re-affirmation) would resolve to these same keys.
    for spec, s in zip(big_specs, specs):
        assert queue.template_docs[s["doc_ref"]] == spec["doc"]
