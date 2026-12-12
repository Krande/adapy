"""The storage-file stores tell a missing record from one they cannot read.

Treated alike, a corrupt ``model.json`` vanished from the listing without a word and its name was
free for a new model, and a storage that failed to list read as an empty catalog: a create could
then take a slug already in use, and the seeding wrote the defaults over a catalog that was not
empty.
"""

from __future__ import annotations

import logging

import pytest

from ada.comms.rest.catalog_store import FileCatalogStore
from ada.comms.rest.file_records import UnreadableRecord
from ada.comms.rest.procedural_store import FileProceduralStore, model_key
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import Storage

SCOPE = Scope.shared()


@pytest.fixture
def warnings_log(caplog, monkeypatch):
    """adapy's logger does not propagate to the root one caplog listens on: hand it caplog's handler."""
    from ada.config import logger

    monkeypatch.setattr(logger, "handlers", [*logger.handlers, caplog.handler])
    with caplog.at_level(logging.WARNING, logger=logger.name):
        yield caplog


def _storage(tmp_path) -> Storage:
    return Storage.from_spec({"storage_kind": "local", "local": {"path": str(tmp_path), "prefix": ""}})


@pytest.mark.asyncio
async def test_a_corrupt_model_is_named_in_the_log_and_an_error_when_asked_for(tmp_path, warnings_log):
    storage = _storage(tmp_path)
    store = FileProceduralStore(storage)
    good = await store.create(SCOPE, name="good", created_by=None)
    bad = await store.create(SCOPE, name="bad", created_by=None)
    await storage.put_bytes(SCOPE, model_key(bad["id"]), b"{truncated")

    listed = await store.list(SCOPE)
    assert [r["name"] for r in listed] == ["good"], "the listing still works"
    assert bad["id"] in warnings_log.text and "unreadable" in warnings_log.text

    with pytest.raises(UnreadableRecord):
        await store.get(SCOPE, bad["id"])
    assert (await store.get(SCOPE, good["id"]))["name"] == "good"
    assert await store.get(SCOPE, "6d1f2c4e-0000-4000-8000-000000000000") is None, "missing is still absent"


@pytest.mark.asyncio
async def test_a_storage_failure_is_not_a_missing_model(tmp_path, monkeypatch):
    storage = _storage(tmp_path)
    store = FileProceduralStore(storage)
    model = await store.create(SCOPE, name="m", created_by=None)

    async def broken(self, scope, key):
        raise OSError("storage unavailable")

    monkeypatch.setattr(Storage, "get_bytes", broken)
    with pytest.raises(OSError):
        await store.get(SCOPE, model["id"])
    with pytest.raises(OSError):
        # A name check that cannot read the models must not let a duplicate through.
        await store.create(SCOPE, name="m", created_by=None)


@pytest.mark.asyncio
async def test_a_corrupt_catalog_entry_is_skipped_with_a_warning(tmp_path, warnings_log):
    storage = _storage(tmp_path)
    store = FileCatalogStore(storage)
    entries = await store.list_equipment(SCOPE)  # seeds the defaults
    victim = entries[0]
    await storage.put_bytes(SCOPE, store._key("equipment", victim["id"]), b"[]")

    after = await store.list_equipment(SCOPE)
    assert victim["id"] not in {r["id"] for r in after}
    assert len(after) == len(entries) - 1, "the defaults were not seeded again"
    assert "unreadable" in warnings_log.text
    with pytest.raises(UnreadableRecord):
        await store.get_equipment(SCOPE, victim["id"])


@pytest.mark.asyncio
async def test_a_catalog_listing_that_fails_is_an_error_not_an_empty_catalog(tmp_path, monkeypatch):
    storage = _storage(tmp_path)
    store = FileCatalogStore(storage)
    first = (await store.list_equipment(SCOPE))[0]

    async def broken(self, scope, prefix):
        raise OSError("storage unavailable")

    monkeypatch.setattr(Storage, "list_prefix", broken)
    with pytest.raises(OSError):
        await store.list_equipment(SCOPE)
    with pytest.raises(OSError):
        await store.create_equipment(SCOPE, slug=first["slug"], name="dup", description=None, created_by=None)
