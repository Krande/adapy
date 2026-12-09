"""Where the server keeps its metadata is decided once per app (``RestContext.stores``).

Postgres when there is a pool; storage files when there is none and the jobs run in this process;
nothing (the routes answer 503) for a queue without a database, whose workers could not read a
file-stored model.
"""

from __future__ import annotations

import asyncio
import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

import pytest

from ada.comms.rest.catalog_store import DbCatalogStore, FileCatalogStore, catalog_store
from ada.comms.rest.metadata_stores import MetadataStores
from ada.comms.rest.procedural_store import (
    DbProceduralStore,
    FileProceduralStore,
    procedural_store,
)
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import Storage


def test_a_pool_means_postgres_whatever_runs_the_jobs():
    pool = object()
    for local in (True, False):
        stores = MetadataStores(object(), local=local, pool_of=lambda: pool)
        assert isinstance(stores.procedural(), DbProceduralStore)
        assert isinstance(stores.catalog(), DbCatalogStore)


def test_no_pool_means_files_only_where_the_jobs_run_here():
    local = MetadataStores(object(), local=True)
    assert isinstance(local.procedural(), FileProceduralStore)
    assert isinstance(local.catalog(), FileCatalogStore)
    queued = MetadataStores(object(), local=False)
    assert queued.procedural() is None
    assert queued.catalog() is None


def test_the_pool_is_read_when_asked_not_when_built():
    """The app opens its pool in the lifespan, after the context is built."""
    holder: dict = {}
    stores = MetadataStores(object(), local=False, pool_of=lambda: holder.get("pool"))
    assert stores.catalog() is None
    holder["pool"] = object()
    assert isinstance(stores.catalog(), DbCatalogStore)


def test_the_factories_take_no_default_for_local():
    """A caller must say how its jobs run: a default once let a queued path pick the file store."""
    with pytest.raises(TypeError):
        procedural_store(None, object())  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        catalog_store(None, object())  # type: ignore[call-arg]


@pytest.mark.parametrize("queue_url", [None, "nats://unused"])
def test_the_app_decides_local_from_its_job_transport(tmp_path, queue_url):
    from ada.comms.rest.app import create_app
    from ada.comms.rest.config import AuthConfig, LocalConfig, QueueConfig, Settings

    settings = Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(url=queue_url, stream="ada", subject="ada.viewer.jobs.convert", kv_bucket="kv", durable="d"),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )
    ctx = create_app(settings).state.rest  # not started: the context is built before the lifespan
    assert ctx.stores.local is (ctx.jobs.kind == "local")
    assert ctx.stores.local is (queue_url is None)


def test_a_missing_object_is_a_file_not_found(tmp_path):
    """What lets a reader tell "never written" from "could not read"."""
    storage = Storage.from_spec({"storage_kind": "local", "local": {"path": str(tmp_path), "prefix": ""}})
    with pytest.raises(FileNotFoundError):
        asyncio.run(storage.get_bytes(Scope.shared(), "nope.json"))
