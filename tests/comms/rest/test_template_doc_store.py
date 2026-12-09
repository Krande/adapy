"""The registry's procedural-template doc store (``JobQueue.put_template_doc`` /
``get_template_doc`` / ``template_doc_ref``), and ``register_worker``'s own size-aware
failure, against a fake KV bucket -- no real NATS server needed (same pattern as
``test_worker_registry_bucket.py``).

Why this exists: a worker's heartbeat used to carry every advertised procedural template's
full ``doc`` inline. A plugin registering 35 of them made that one field 801 kB, pushed the
whole registration row over NATS's default 1 MB ``max_payload``, and the worker never
registered. The fix moves each doc into its own KV entry, addressed by a content hash, with
the heartbeat carrying only the hash (``doc_ref``) -- this module is the storage half of that;
``test_worker_boot_registration.py`` covers the heartbeat shape it produces, and
``test_procedural_templates_endpoint.py`` the read side that resolves it back.
"""

from __future__ import annotations

import pytest
from nats.errors import MaxPayloadError
from nats.js.errors import KeyNotFoundError

from ada.comms.rest.config import QueueConfig
from ada.comms.rest.queue import JobQueue, TemplateDocTooLarge, template_doc_ref


class FakeEntry:
    def __init__(self, value: bytes | None):
        self.value = value


class FakeKV:
    """Enough of ``nats.js.kv.KeyValue`` for the doc-store and registration methods."""

    def __init__(self, name: str):
        self.name = name
        self.store: dict[str, bytes] = {}

    async def put(self, key: str, value: bytes) -> None:
        self.store[key] = value

    async def get(self, key: str) -> FakeEntry:
        if key not in self.store:
            raise KeyNotFoundError()
        return FakeEntry(self.store[key])


class OverflowingKV(FakeKV):
    """A bucket whose ``put`` always refuses -- the server-side MaxPayloadError, not the
    client-side pre-check :meth:`JobQueue.put_template_doc` raises before ever calling it."""

    async def put(self, key: str, value: bytes) -> None:
        raise MaxPayloadError()


def _queue() -> JobQueue:
    q = JobQueue(QueueConfig(url=None, stream="s", subject="subj", kv_bucket="jobs", durable="d"))
    q._kv = FakeKV("jobs")
    return q


# --- template_doc_ref: content addressing -----------------------------------


def test_doc_ref_is_the_same_regardless_of_key_order():
    a = {"spaces": [{"NAME": "C1"}], "equipments": []}
    b = {"equipments": [], "spaces": [{"NAME": "C1"}]}
    assert template_doc_ref(a) == template_doc_ref(b)


def test_doc_ref_changes_with_the_content():
    assert template_doc_ref({"spaces": []}) != template_doc_ref({"spaces": [{"NAME": "x"}]})


# --- put_template_doc / get_template_doc ------------------------------------


@pytest.mark.asyncio
async def test_put_then_get_round_trips_through_the_bucket():
    q = _queue()
    doc = {"spaces": [{"NAME": "C1", "X": 0}]}
    ref = template_doc_ref(doc)

    assert await q.put_template_doc(ref, doc) is True
    assert await q.get_template_doc(ref) == doc
    assert f"__meta_template_doc__{ref}" in q._kv.store


@pytest.mark.asyncio
async def test_an_unknown_ref_resolves_to_none():
    q = _queue()
    assert await q.get_template_doc("not-a-real-ref") is None


@pytest.mark.asyncio
async def test_a_missing_registry_bucket_is_empty_not_an_error():
    q = _queue()
    q._kv = None
    doc = {"spaces": []}
    ref = template_doc_ref(doc)
    assert await q.put_template_doc(ref, doc) is False
    assert await q.get_template_doc(ref) is None


@pytest.mark.asyncio
async def test_get_is_served_from_the_in_process_cache_once_put():
    """The whole point of the cache: a template doc resolved (or stored) once does not cost a
    second KV round trip -- here proven by making the round trip impossible and still getting
    the doc back."""
    q = _queue()
    doc = {"spaces": [{"NAME": "cached"}]}
    ref = template_doc_ref(doc)
    await q.put_template_doc(ref, doc)

    q._kv.store.clear()  # the bucket "forgot" the key; the cache must not have
    assert await q.get_template_doc(ref) == doc


@pytest.mark.asyncio
async def test_put_is_idempotent_for_the_same_content():
    """Several workers advertising the same template, or one worker's slow re-affirmation,
    write the SAME key every time -- never a second, redundant copy."""
    q = _queue()
    doc = {"spaces": [{"NAME": "shared"}]}
    ref = template_doc_ref(doc)
    await q.put_template_doc(ref, doc)
    await q.put_template_doc(ref, doc)
    assert len(q._kv.store) == 1


@pytest.mark.asyncio
async def test_a_doc_too_big_for_one_kv_value_is_refused_up_front():
    """Checked client-side, against this queue's own ``max_payload``, before ever calling the
    bucket -- the caller (worker/registration.py) catches this and leaves the template out of
    the heartbeat instead of failing the whole registration."""
    q = _queue()
    assert q.max_payload == 1024 * 1024  # nats-py's pre-handshake default; this queue never connected
    big_doc = {"blob": "x" * (2 * 1024 * 1024)}
    ref = template_doc_ref(big_doc)

    with pytest.raises(TemplateDocTooLarge) as exc_info:
        await q.put_template_doc(ref, big_doc)
    assert exc_info.value.size > q.max_payload
    assert ref not in q._kv.store  # the oversized write never reached the bucket


@pytest.mark.asyncio
async def test_a_server_side_write_failure_is_non_fatal():
    """Rejected by the (fake) server rather than refused up front -- still just False, not a
    raised exception, so one bad write does not take the whole heartbeat down with it."""
    q = _queue()
    q._kv = OverflowingKV("jobs")
    doc = {"spaces": []}
    assert await q.put_template_doc(template_doc_ref(doc), doc) is False


# --- register_worker: names the payload size on overflow --------------------


def _captured_ada_log(monkeypatch):
    """Collect records from adapy's own logger: ``caplog`` cannot see them because ``ada``
    does not propagate to the root logger (see ``test_queue_transport_deps.py``'s helper of
    the same shape) -- a warning that plainly reaches stderr never reaches the fixture."""
    import logging

    from ada.config import logger as ada_logger

    records: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    handler = _Collect()
    ada_logger.addHandler(handler)
    monkeypatch.setattr(ada_logger, "level", logging.WARNING, raising=False)
    return records


@pytest.mark.asyncio
async def test_register_worker_names_the_oversized_payload(monkeypatch):
    records = _captured_ada_log(monkeypatch)
    q = _queue()
    q._kv = OverflowingKV("jobs")

    with pytest.raises(MaxPayloadError):
        await q.register_worker("w1", {"capabilities": ["base"], "junk": "x" * 1000})

    text = "\n".join(records)
    assert "registration row for worker w1" in text
    assert "bytes" in text  # names the actual size, not just "too big"
