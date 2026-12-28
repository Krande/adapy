"""No route a browser can call names a place on the server's filesystem.

What a page sends is a storage key (resolved inside its scope by ``Storage``), never a filesystem
path. Pinned here:

* every key is checked once, in ``Storage``: no ``..`` or ``.`` segment, backslash or NUL, so a key
  cannot leave its scope through the object store, nor through a filesystem store's own files
  (``Storage.local_path``, which ``open_seekable`` opens directly; on Windows a backslash would
  separate folders);
* the blob routes answer such a key with 400 and write nothing outside the store;
* no query or path parameter of any route is a filesystem path (the two whose names suggest one
  are listed and checked).

The bridge counterpart (a page naming an output folder on the user's computer) is in
``tests/comms/test_local_bridge_actions.py`` and ``test_local_bridge.py``.
"""

from __future__ import annotations

import os
import re
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

import pytest
from fastapi.testclient import TestClient

from ada.comms.rest.app import create_app
from ada.comms.rest.config import load_settings
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import InvalidKey, Storage, check_key

BAD_KEYS = ["../x.glb", "a/../../x.glb", "./x.glb", "a/./b.glb", "..\\x.glb", "a\\b.glb", "a\x00.glb", ".."]


@pytest.mark.parametrize("key", BAD_KEYS)
def test_a_key_that_could_leave_its_scope_is_refused(key):
    with pytest.raises(InvalidKey):
        check_key(key)


@pytest.mark.parametrize("key", ["a.glb", "folder/a b.glb", "_derived/a.ifc.glb", "a..b.glb", ".hidden/x", "x/"])
def test_ordinary_keys_pass(key):
    assert check_key(key) == key


def test_the_filesystem_store_never_maps_a_bad_key_to_a_file(tmp_path):
    from ada.comms.rest.config import LocalConfig

    storage = Storage._from_config("local", None, LocalConfig(path=str(tmp_path), prefix=""))
    scope = Scope.user("u1")
    for key in BAD_KEYS:
        with pytest.raises(InvalidKey):
            storage.local_path(scope, key)
    assert storage.local_path(scope, "a.glb").is_relative_to(tmp_path)


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setenv("ADA_VIEWER_STORAGE_KIND", "local")
    monkeypatch.setenv("ADA_VIEWER_LOCAL_PATH", str(store))
    monkeypatch.setenv("ADA_VIEWER_AUTH_ENABLED", "false")
    monkeypatch.delenv("ADA_VIEWER_HOST", raising=False)
    with TestClient(create_app(load_settings()), base_url="http://127.0.0.1:8080") as c:
        yield c, tmp_path, store


def _files(folder) -> list:
    """The files below ``folder`` but the server's own state (``_server/``), which no request writes."""
    return [p for p in folder.rglob("*") if p.is_file() and "_server" not in p.parts]


@pytest.mark.parametrize(
    "quoted",
    ["..%2F..%2F..%2Fescape.glb", "%2E%2E/%2E%2E/escape.glb", "x/..%2F..%2F..%2Fescape.glb", "..%5C..%5Cescape.glb"],
)
def test_the_blob_routes_refuse_keys_that_climb_out(client, quoted):
    c, root, store = client
    r = c.put(f"/api/scopes/user:me/blobs/{quoted}", content=b"glTF")
    assert r.status_code == 400, r.text
    assert "invalid key" in r.json()["detail"]
    assert c.get(f"/api/scopes/user:me/blobs/{quoted}").status_code == 400
    outside = [p for p in root.rglob("*") if p.is_file() and store not in p.parents]
    assert outside == []
    assert _files(store) == []


def test_moves_and_renames_stay_inside_the_scope(client):
    c, root, store = client
    assert c.put("/api/scopes/user:me/blobs/a.glb", content=b"glTF").status_code == 201
    r = c.post("/api/scopes/user:me/keys/rename", json={"old_key": "a.glb", "new_key": "../../escape.glb"})
    assert r.status_code == 400
    c.post("/api/scopes/user:me/keys/move-to-folder", json={"keys": ["a.glb"], "folder": "../../.."})
    files = _files(root)
    assert len(files) == 1 and store in files[0].parents


#: Route parameters whose names suggest a place on disk, and what they are instead.
NOT_PATHS = {
    "root": "a node id in an asset hierarchy (GET .../assets/tree/...)",
    "filename": "only its extension is read (POST .../equipment-types/{id}/cad)",
    "file_id": "the UUID of a shared file (POST .../share/files/{file_id}/open), refused unless it is one",
}
PATH_LIKE = re.compile(r"path|dir|folder|file|dest|output|root|location", re.I)


def test_no_route_parameter_is_a_filesystem_path(client):
    c, _, _ = client
    spec = c.app.openapi()
    found = {
        p["name"]
        for ops in spec["paths"].values()
        for op in ops.values()
        if isinstance(op, dict)
        for p in op.get("parameters", [])
        if p["in"] in ("query", "path") and PATH_LIKE.search(p["name"])
    }
    assert found <= set(NOT_PATHS), f"new path-like route parameters: {sorted(found - set(NOT_PATHS))}"
