"""Capture of a failed job's input into the admin-only failure corpus.

Pins the two properties that make it safe to run on every failure — one object
per distinct input, and it never raises — plus the eligibility rules.

Storage is faked: what matters is which calls are made, not that an object store
round-trips them.
"""

from __future__ import annotations

import asyncio

import pytest

from ada.comms.rest import failure_capture
from ada.comms.rest.scope import Scope

USER = Scope.user("sub-abc")
OTHER_USER = Scope.user("sub-xyz")
DERIVED = "_derived/m.ifc.glb"


class FakeStorage:
    def __init__(self, objects=None):
        self.objects = objects or {}  # (scope_prefix, key) -> head dict
        self.copies: list[tuple[str, str, str, str]] = []
        self.copy_error: Exception | None = None
        self.copy_delay = 0.0

    async def head(self, scope, key):
        return self.objects.get((scope.prefix(), key))

    async def exists(self, scope, key):
        return (scope.prefix(), key) in self.objects

    async def copy(self, src_scope, src_key, dst_scope, dst_key, *, overwrite=False):
        if self.copy_delay:
            await asyncio.sleep(self.copy_delay)
        if self.copy_error is not None:
            raise self.copy_error
        self.copies.append((src_scope.prefix(), src_key, dst_scope.prefix(), dst_key))
        self.objects[(dst_scope.prefix(), dst_key)] = {"e_tag": "copied", "size": 1}


class FakeDb:
    def __init__(self, corpus=None):
        self.corpus = corpus
        self.created: list[str] = []
        self.rows: dict[str, dict] = {}
        self.persisted: dict[int, str] = {}

    async def get_corpus_by_slug(self, pool, slug):
        return self.corpus

    async def create_corpus(self, pool, *, slug, name, description=None, created_by=None):
        self.created.append(slug)
        self.corpus = {"slug": slug}
        return self.corpus

    async def get_audit_by_job(self, pool, job_id):
        return self.rows.get(job_id)

    async def set_audit_failure_key(self, pool, audit_id, failure_key):
        self.persisted[audit_id] = failure_key
        return True


def _head(etag="etag-1", size=1234, last_modified="2026-01-01T00:00:00+00:00"):
    return {"e_tag": etag, "size": size, "last_modified": last_modified}


def _run(storage, db=None, **kw):
    return asyncio.run(failure_capture.capture(storage, object(), db or FakeDb(), **kw))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(failure_capture.ENABLED_ENV, "true")
    failure_capture._ensured_slugs.clear()


# ── the governance flag ───────────────────────────────────────────────────


def test_capture_is_off_unless_explicitly_enabled(monkeypatch):
    monkeypatch.delenv(failure_capture.ENABLED_ENV, raising=False)
    storage = FakeStorage({(USER.prefix(), "m.ifc"): _head()})
    assert _run(storage, scope=USER, key="m.ifc") is None
    assert storage.copies == [], "must not duplicate user data until an operator opts in"


# ── eligibility ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "scope", [Scope.user("sub-abc"), Scope.shared(), Scope.project("proj-1")], ids=["user", "shared", "project"]
)
def test_live_scopes_are_captured(on, scope):
    storage = FakeStorage({(scope.prefix(), "m.ifc"): _head()})
    assert _run(storage, scope=scope, key="m.ifc") is not None
    assert len(storage.copies) == 1


def test_corpus_sources_are_not_captured(on):
    """Corpus assets are frozen, so a row naming one stays reproducible."""
    corpus = Scope.corpus("cad-baseline")
    storage = FakeStorage({(corpus.prefix(), "m.ifc"): _head()})
    assert _run(storage, scope=corpus, key="m.ifc") is None
    assert storage.copies == []


@pytest.mark.parametrize("action", [None, "convert"])
def test_derived_output_of_a_conversion_is_not_captured(on, action):
    """Rebuildable from the source the same row already points at."""
    storage = FakeStorage({(USER.prefix(), DERIVED): _head()})
    assert _run(storage, scope=USER, key=DERIVED, action=action) is None
    assert storage.copies == []


@pytest.mark.parametrize("action", ["view", "render"])
def test_a_failed_render_captures_the_derived_blob_it_read(on, action):
    """A render's input IS the derived artifact: re-deriving may not reproduce
    the bytes that actually failed, so the blob itself is the evidence."""
    storage = FakeStorage({(USER.prefix(), DERIVED): _head()})
    got = _run(storage, scope=USER, key=DERIVED, action=action)
    assert got is not None and got.endswith(".glb")
    assert len(storage.copies) == 1


@pytest.mark.parametrize(
    ("status", "expected"),
    [("error", True), ("failed", True), ("ok", False), ("done", False), ("cancelled", False), (None, False)],
)
def test_only_failing_statuses_count(status, expected):
    assert failure_capture.is_failure(status) is expected


# ── stored once ───────────────────────────────────────────────────────────


def test_identical_content_from_different_users_shares_one_object(on):
    same = _head(etag="shared-etag", size=999)
    storage = FakeStorage({(USER.prefix(), "a.ifc"): same, (OTHER_USER.prefix(), "b.ifc"): dict(same)})
    db = FakeDb()
    first = _run(storage, db, scope=USER, key="a.ifc")
    second = _run(storage, db, scope=OTHER_USER, key="b.ifc")
    assert first == second and first is not None
    assert len(storage.copies) == 1, "the second capture must not re-copy identical bytes"


def test_repeat_failure_on_one_object_copies_once(on):
    storage = FakeStorage({(USER.prefix(), "m.ifc"): _head()})
    db = FakeDb()
    keys = [_run(storage, db, scope=USER, key="m.ifc") for _ in range(5)]
    assert len(set(keys)) == 1
    assert len(storage.copies) == 1


def test_different_content_gets_different_objects(on):
    storage = FakeStorage(
        {(USER.prefix(), "a.ifc"): _head(etag="etag-a", size=1), (USER.prefix(), "b.ifc"): _head(etag="etag-b", size=2)}
    )
    db = FakeDb()
    assert _run(storage, db, scope=USER, key="a.ifc") != _run(storage, db, scope=USER, key="b.ifc")
    assert len(storage.copies) == 2


def test_same_bytes_under_different_names_share_one_object(on):
    """Dedup survives a rename — the filename is not part of the identity."""
    same = _head(etag="one-etag", size=42)
    storage = FakeStorage({(USER.prefix(), "a.ifc"): same, (USER.prefix(), "renamed.ifc"): dict(same)})
    db = FakeDb()
    assert _run(storage, db, scope=USER, key="a.ifc") == _run(storage, db, scope=USER, key="renamed.ifc")
    assert len(storage.copies) == 1


def test_same_bytes_offered_as_two_formats_stay_separate(on):
    same = _head(etag="one-etag", size=42)
    storage = FakeStorage({(USER.prefix(), "m.ifc"): same, (USER.prefix(), "m.step"): dict(same)})
    db = FakeDb()
    a, b = _run(storage, db, scope=USER, key="m.ifc"), _run(storage, db, scope=USER, key="m.step")
    assert a != b and a.endswith(".ifc") and b.endswith(".step")


def test_destination_keeps_the_extension_but_not_the_name(on):
    storage = FakeStorage({(USER.prefix(), "decks/big model.ifc"): _head()})
    got = _run(storage, scope=USER, key="decks/big model.ifc")
    assert got.endswith(".ifc") and "big model" not in got


def test_without_an_etag_dedup_falls_back_to_object_identity(on):
    """No content signal short of downloading, so repeat failures of one object
    still collapse but two identical files do not."""
    no_etag = {"e_tag": None, "size": 5, "last_modified": "2026-01-01T00:00:00+00:00"}
    storage = FakeStorage({(USER.prefix(), "a.ifc"): no_etag, (OTHER_USER.prefix(), "b.ifc"): dict(no_etag)})
    db = FakeDb()
    a = _run(storage, db, scope=USER, key="a.ifc")
    assert a == _run(storage, db, scope=USER, key="a.ifc")
    assert a != _run(storage, db, scope=OTHER_USER, key="b.ifc")


# ── never raises ──────────────────────────────────────────────────────────


def test_an_input_that_is_already_gone_is_not_an_error(on):
    storage = FakeStorage({})
    assert _run(storage, scope=USER, key="gone.ifc") is None
    assert storage.copies == []


def test_a_failed_copy_never_propagates(on):
    """Recording the failure matters more than preserving its input."""
    storage = FakeStorage({(USER.prefix(), "m.ifc"): _head()})
    storage.copy_error = RuntimeError("object store unavailable")
    assert _run(storage, scope=USER, key="m.ifc") is None


def test_a_slow_copy_is_bounded(on, monkeypatch):
    monkeypatch.setenv(failure_capture.TIMEOUT_ENV, "0.05")
    storage = FakeStorage({(USER.prefix(), "m.ifc"): _head()})
    storage.copy_delay = 5.0
    assert _run(storage, scope=USER, key="m.ifc") is None


def test_corpus_row_is_created_so_the_scope_is_reachable_in_the_ui(on):
    storage = FakeStorage({(USER.prefix(), "m.ifc"): _head()})
    db = FakeDb(corpus=None)
    _run(storage, db, scope=USER, key="m.ifc")
    assert db.created == [failure_capture.slug()]


# ── job-id resolution (the worker's single hook) ──────────────────────────


def test_capture_for_job_resolves_scope_and_action_from_the_row(on):
    storage = FakeStorage({(USER.prefix(), DERIVED): _head()})
    db = FakeDb()
    db.rows["job-1"] = {"scope_kind": "user", "scope_id": "sub-abc", "key": DERIVED, "action": "render"}
    assert asyncio.run(failure_capture.capture_for_job(storage, object(), db, "job-1")) is not None
    assert storage.copies[0][:2] == (USER.prefix(), DERIVED)


def test_capture_for_job_ignores_a_corpus_row(on):
    storage = FakeStorage({(Scope.corpus("base").prefix(), "m.ifc"): _head()})
    db = FakeDb()
    db.rows["job-2"] = {"scope_kind": "corpus", "scope_id": "base", "key": "m.ifc", "action": "convert"}
    assert asyncio.run(failure_capture.capture_for_job(storage, object(), db, "job-2")) is None
    assert storage.copies == []


def test_capture_for_job_tolerates_a_missing_row(on):
    assert asyncio.run(failure_capture.capture_for_job(FakeStorage({}), object(), FakeDb(), "nope")) is None


# ── one hook for every patch-by-job funnel ────────────────────────────────


@pytest.mark.parametrize("status", ["error", "failed", "ERROR"])
def test_capture_if_failed_captures_every_failing_status(on, status):
    """The worker once checked ``== "error"`` only; ``failed`` rows lost their copy."""
    storage = FakeStorage({(USER.prefix(), "m.sin"): _head()})
    db = FakeDb()
    db.rows["job-1"] = {"scope_kind": "user", "scope_id": "sub-abc", "key": "m.sin", "action": "convert"}
    key = asyncio.run(failure_capture.capture_if_failed(storage, object(), db, "job-1", status))
    assert key is not None and key.endswith(".sin")


@pytest.mark.parametrize("status", ["done", "ok", "cancelled", None])
def test_capture_if_failed_ignores_non_failures(on, status):
    storage = FakeStorage({(USER.prefix(), "m.sin"): _head()})
    db = FakeDb()
    db.rows["job-1"] = {"scope_kind": "user", "scope_id": "sub-abc", "key": "m.sin", "action": "convert"}
    assert asyncio.run(failure_capture.capture_if_failed(storage, object(), db, "job-1", status)) is None
    assert storage.copies == []


def test_capture_if_failed_without_storage_or_pool_is_a_no_op(on):
    assert asyncio.run(failure_capture.capture_if_failed(None, object(), FakeDb(), "j", "error")) is None
    assert asyncio.run(failure_capture.capture_if_failed(FakeStorage(), None, FakeDb(), "j", "error")) is None


# ── on demand, at issue recheck ───────────────────────────────────────────


def _fp_row(audit_id, kind="user", scope_id="sub-abc", key="m.sin", **kw):
    row = {
        "id": audit_id,
        "action": "convert",
        "status": "error",
        "scope_kind": kind,
        "scope_id": scope_id,
        "key": key,
        "target_format": "fea_artefacts",
        "failure_key": None,
        "worker_pool": None,
    }
    row.update(kw)
    return row


def _recapture(storage, db, rows, **kw):
    return asyncio.run(failure_capture.capture_missing_for_recheck(storage, object(), db, rows, **kw))


def test_recheck_captures_a_missing_copy_and_records_it(on):
    storage = FakeStorage({(USER.prefix(), "m.sin"): _head()})
    db = FakeDb()
    rows = [_fp_row(7), _fp_row(8)]
    assert _recapture(storage, db, rows) == 2
    # One copy for the two rows naming the same source, read from the user's scope.
    assert len(storage.copies) == 1
    assert storage.copies[0][:2] == (USER.prefix(), "m.sin")
    assert storage.copies[0][2] == failure_capture.failure_scope().prefix()
    key = rows[0]["failure_key"]
    assert key and rows[1]["failure_key"] == key
    assert db.persisted == {7: key, 8: key}


def test_recheck_flags_a_source_that_is_gone(on):
    rows = [_fp_row(7, key="deleted.sin")]
    assert _recapture(FakeStorage({}), FakeDb(), rows) == 0
    assert rows[0][failure_capture.SOURCE_GONE] is True
    assert rows[0]["failure_key"] is None


def test_recheck_leaves_shared_corpus_wasm_and_preserved_rows_alone(on):
    storage = FakeStorage(
        {
            (Scope.shared().prefix(), "s.sin"): _head(),
            (Scope.corpus("c").prefix(), "c.sin"): _head(),
            (USER.prefix(), "w.sin"): _head(),
            (USER.prefix(), "p.sin"): _head(),
        }
    )
    db = FakeDb()
    rows = [
        _fp_row(1, kind="shared", scope_id=None, key="s.sin"),
        _fp_row(2, kind="corpus", scope_id="c", key="c.sin"),
        _fp_row(3, key="w.sin", worker_pool="wasm"),
        _fp_row(4, key="p.sin", failure_key="already.sin"),
    ]
    assert _recapture(storage, db, rows) == 0
    assert storage.copies == [] and db.persisted == {}
    assert rows[3]["failure_key"] == "already.sin"


def test_recheck_respects_the_derived_key_rule(on):
    storage = FakeStorage({(USER.prefix(), DERIVED): _head()})
    rows = [_fp_row(1, key=DERIVED, action="convert"), _fp_row(2, key=DERIVED, action="render")]
    assert _recapture(storage, FakeDb(), rows) == 1
    assert rows[0]["failure_key"] is None and rows[1]["failure_key"]


def test_recheck_capture_is_off_when_capture_is_off(monkeypatch):
    monkeypatch.delenv(failure_capture.ENABLED_ENV, raising=False)
    storage = FakeStorage({(USER.prefix(), "m.sin"): _head()})
    rows = [_fp_row(1)]
    assert _recapture(storage, FakeDb(), rows) == 0
    assert storage.copies == []


def test_recheck_capture_budget_is_shared_and_defers_the_rest(on):
    storage = FakeStorage({(USER.prefix(), f"{i}.sin"): _head(etag=f"e{i}") for i in range(3)})
    budget = failure_capture.RecheckCaptureBudget(limit=2)
    first = [_fp_row(0, key="0.sin"), _fp_row(1, key="1.sin")]
    second = [_fp_row(2, key="2.sin")]
    assert _recapture(storage, FakeDb(), first, budget=budget) == 2
    assert _recapture(storage, FakeDb(), second, budget=budget) == 0
    assert second[0][failure_capture.CAPTURE_DEFERRED] is True
    assert len(storage.copies) == 2


def test_recheck_capture_is_bounded_and_never_raises(on, monkeypatch):
    monkeypatch.setenv(failure_capture.TIMEOUT_ENV, "0.05")
    storage = FakeStorage({(USER.prefix(), "m.sin"): _head()})
    storage.copy_delay = 5.0
    rows = [_fp_row(1)]
    assert _recapture(storage, FakeDb(), rows) == 0
    assert rows[0]["failure_key"] is None
    assert not rows[0].get(failure_capture.SOURCE_GONE)


def test_recheck_on_demand_copy_feeds_recheck_cells(on):
    from ada.comms.rest.audit_issue import recheck_cells

    storage = FakeStorage({(USER.prefix(), "m.sin"): _head()})
    rows = [_fp_row(1), _fp_row(2, kind="project", scope_id="p1", key="gone.sin")]
    _recapture(storage, FakeDb(), rows)
    groups, skipped = recheck_cells(rows, failure_slug=failure_capture.slug())
    assert groups == {(f"corpus:{failure_capture.slug()}", None): [(rows[0]["failure_key"], "fea_artefacts")]}
    assert len(skipped) == 1 and "source no longer exists in its project scope" in skipped[0]
