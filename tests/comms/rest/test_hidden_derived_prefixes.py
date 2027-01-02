"""Derived and system namespaces are hidden from the storage explorer by ONE list.

``_connections/`` (the connection-inspect tool's built joints) used to show up as files: it was not
in HIDDEN_PREFIXES, and the views that list derived files grouped only ``_derived/`` under its
sources and listed every other key as a file of its own. ``DERIVED_DATA_PREFIXES`` is now the one
list of derived / system namespaces (a subset of HIDDEN_PREFIXES): hidden from the default file
listing, and in the views that show derived files (``include_derived``, the admin Storage tab) only
``_derived/`` appears, under its source. Hidden USER content (procedural models, equipment, ...) is
not derived data and keeps its place in those views.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from obstore.store import LocalStore

from ada.comms.rest.converter import HIDDEN_PREFIXES, is_hidden_key
from ada.comms.rest.converters.keys import DERIVED_DATA_PREFIXES, is_derived_data_key
from ada.comms.rest.routes import admin_storage
from ada.comms.rest.routes import storage as storage_routes
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import Storage

KEYS = (
    "cad/a.stp",
    "root.ifc",
    "_derived/cad/a.stp.glb",
    "_connections/box.box_to_box/0123abcd.glb",
    "_connections/box.box_to_box/0123abcd.weld-assembly.json",
    "_dev/connections/box/ab12.glb",
    "_assoc/clash/doc1.json",
    "_staging/robot-bundles/up1.zip",
    "_overlays/a.diff.glb",
    "_procedural/model-1/r3.glb",
)


def test_derived_data_is_one_list_inside_the_hidden_one():
    assert set(DERIVED_DATA_PREFIXES) <= set(HIDDEN_PREFIXES)
    for key in ("_connections/x/y.glb", "_dev/connections/x.glb", "_assoc/k/d.json", "_staging/r/u.zip", "/_derived/a"):
        assert is_hidden_key(key) and is_derived_data_key(key), key
    # Hidden user content is not derived data; a user's file is neither.
    for key in ("_procedural/m/r1.glb", "_equipment/t/source.step", "_simulations/r/run.json"):
        assert is_hidden_key(key) and not is_derived_data_key(key), key
    for key in ("cad/a.stp", "connections/report.pdf", "my_connections/a.ifc", "assets/c/s/20260101T000000Z/a.glb"):
        assert not is_hidden_key(key) and not is_derived_data_key(key), key


async def _world(tmp_path):
    storage = Storage(LocalStore(str(tmp_path)), prefix="")
    scope = Scope(kind="shared", id=None)
    for key in KEYS:
        await storage.put_bytes(scope, key, b"x")
    return storage, scope, SimpleNamespace(storage=storage)


#: A request to a server without a database: nothing is gated.
_REQUEST = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db_pool=None)), state=SimpleNamespace())


def _body(resp) -> dict:
    return json.loads(resp.body)


@pytest.mark.asyncio
async def test_the_file_listing_hides_the_connection_tools_output(tmp_path):
    storage, scope, ctx = await _world(tmp_path)
    files = _body(
        await storage_routes.api_scope_files(
            request=_REQUEST, scope_obj=scope, include_derived=False, prefix=None, ctx=ctx
        )
    )
    assert sorted(f["key"] for f in files["files"]) == ["cad/a.stp", "root.ifc"]
    # Naming the hidden prefix does not reveal it either.
    files = _body(
        await storage_routes.api_scope_files(
            request=_REQUEST, scope_obj=scope, include_derived=False, prefix="_connections/", ctx=ctx
        )
    )
    assert files["files"] == []


@pytest.mark.asyncio
async def test_where_derived_files_are_shown_only_the_convert_cache_is_and_under_its_source(tmp_path):
    storage, scope, ctx = await _world(tmp_path)
    files = _body(
        await storage_routes.api_scope_files(
            request=_REQUEST, scope_obj=scope, include_derived=True, prefix=None, ctx=ctx
        )
    )
    keys = sorted(f["key"] for f in files["files"])
    assert not any(k.startswith(("_connections/", "_dev/", "_assoc/", "_staging/", "_overlays/")) for k in keys), keys
    a = next(f for f in files["files"] if f["key"] == "cad/a.stp")
    assert [d["key"] for d in a["derived"]] == ["_derived/cad/a.stp.glb"]


@pytest.mark.asyncio
async def test_the_admin_storage_tab_lists_no_derived_data_as_files_and_keeps_user_content(tmp_path):
    storage, scope, ctx = await _world(tmp_path)
    body = _body(await admin_storage.admin_storage_list(request=None, scope_obj=scope, ctx=ctx))
    rows = body["files"] if "files" in body else body["sources"]
    keys = sorted(r["key"] for r in rows)
    assert not any(is_derived_data_key(k) for k in keys), keys
    assert "cad/a.stp" in keys and "root.ifc" in keys
    # Hidden user content stays visible to the admin, as before.
    assert "_procedural/model-1/r3.glb" in keys
