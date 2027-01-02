"""Two questions about one write: may the caller see the simulation run a file belongs to
(``routes.run_access``, 403 ``plugin_access_off``), and may they replace the stored file (``replacing``, 409
``file_not_yours``)? Both are asked before anything is written, the run first. In the shared scope, where a
stored file is its uploader's."""

# ruff: noqa: F811 -- a test takes an imported fixture by its name

from __future__ import annotations

import asyncio
import json
import shutil

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from ada.comms.rest import db as dbm  # noqa: E402
from ada.comms.rest.auth import current_user  # noqa: E402
from ada.comms.rest.replacing import REFUSAL_CODE  # noqa: E402
from ada.comms.rest.scope import Scope  # noqa: E402

from .report_share_site import user_of  # noqa: E402
from .test_plugin_access import (  # noqa: E402, F401 -- fixtures
    _refused,
    _row,
    gated,
    stored_run,
)
from .test_run_file_access import SCOPE, _files, server  # noqa: E402, F401 -- fixtures

API = "/api/scopes/shared"
ADMIN = "/api/admin/scopes/shared"


class _Uploaders:
    """``stored_file_uploads`` in memory, behind the db module's functions: ``{key: (version, user)}``."""

    def __init__(self, monkeypatch) -> None:
        self.rows: dict[str, tuple[str, str]] = {}

        async def uploader(_pool, _scope, key, version):
            held = self.rows.get(key)
            return held[1] if held and held[0] == version else None

        async def record(_pool, _scope, key, version, user):
            self.rows[key] = (version, user)

        async def recorded(_pool, _scope, keys):
            return {k: self.rows[k][0] for k in keys if k in self.rows}

        async def renamed(_pool, _scope, old_key, old, new_key, new):
            if self.rows.get(old_key, ("",))[0] == old:
                self.rows[new_key] = (new, self.rows.pop(old_key)[1])

        async def rewritten(_pool, _scope, key, old, new):
            if self.rows.get(key, ("",))[0] == old:
                self.rows[key] = (new, self.rows[key][1])

        monkeypatch.setattr(dbm, "stored_file_uploader", uploader)
        monkeypatch.setattr(dbm, "record_stored_file_upload", record)
        monkeypatch.setattr(dbm, "stored_files_recorded", recorded)
        monkeypatch.setattr(dbm, "stored_file_renamed", renamed)
        monkeypatch.setattr(dbm, "stored_file_rewritten", rewritten)


@pytest.fixture
def shared(server, monkeypatch):
    """``server`` with its run in the shared scope: ``as_`` says who calls, ``seen`` whether the run's plugin
    is on there, ``uploader`` who a stored file belongs to."""
    shutil.copytree(server.store_root / SCOPE, server.store_root / "shared", dirs_exist_ok=True)
    uploaders = _Uploaders(monkeypatch)

    def as_(sub: str, admin: bool = False):
        server.app.dependency_overrides[current_user] = lambda: user_of(sub, admin)
        return server

    def seen(on: bool) -> None:
        server.switches.rows[:] = [_row("scope", "shared", True)] if on else []

    def put(key: str, data: bytes) -> str:
        path = server.store_root / "shared" / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return asyncio.run(server.app.state.rest.storage.head(Scope.shared(), key))["e_tag"]

    server.as_, server.seen, server.stage = as_, seen, put
    server.uploader = lambda key: uploaders.rows[key][1]
    server.uploaded = lambda key, version, user: uploaders.rows.update({key: (version.strip('"'), user)})
    seen(True)
    return server


def _not_theirs(r) -> bool:
    return r.status_code == 409 and r.json()["code"] == REFUSAL_CODE


def _asked_in_order(shared, write) -> None:
    """``write()`` replaces a file of ``first``'s that belongs to the run: what each user is answered."""
    for on, sub, refusal in ((False, "second", _refused), (False, "first", _refused), (True, "second", _not_theirs)):
        shared.seen(on)
        shared.as_(sub)
        before = _files(shared)
        r = write()
        assert refusal(r), (on, sub, r.status_code, r.text)
        assert _files(shared) == before, (on, sub)
    shared.as_("first")
    r = write()
    assert r.status_code in (200, 201), r.text


def _save(shared, **body):
    return shared.post(f"{API}/fea/objects", json={"key": "fea/one.adafea", **body})


def _object_of_the_run(shared) -> None:
    mesh = f"_simulations/{shared.run_id}/mesh.med"
    shared.stage(mesh, b"mesh")
    shared.as_("first")
    r = _save(shared, mesh_key=mesh, setup={}, append_run={"id": "1", "solver": "s"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("body", [{"name": "two"}, {"append_run": {"id": "1", "solver": "s", "status": "failed"}}])
def test_an_analysis_object_is_changed_by_who_sees_its_run_and_may_replace_it(shared, body):
    _object_of_the_run(shared)
    _asked_in_order(shared, lambda: _save(shared, **body))


def test_a_solver_run_is_added_by_anybody_who_sees_the_run_of_the_mesh(shared):
    _object_of_the_run(shared)
    added = {"append_run": {"id": "2", "solver": "s"}}
    shared.as_("second")
    shared.seen(False)
    before = _files(shared)
    assert _refused(_save(shared, **added))
    assert _files(shared) == before
    shared.seen(True)
    assert _save(shared, **added).status_code == 200
    assert shared.uploader("fea/one.adafea") == "first"


def test_a_conversion_of_a_runs_file_is_replaced_by_who_sees_the_run_and_stored_it(shared):
    source = f"_simulations/{shared.run_id}/model.ifc"
    query = {"source": source, "target": "glb", "source_etag": shared.stage(source, b"ISO-10303-21;")}
    write = lambda: shared.put(f"{API}/derived", params=query, content=b"glTF")  # noqa: E731
    shared.as_("first")
    assert write().status_code == 201
    _asked_in_order(shared, write)


def test_a_bake_of_a_runs_file_is_replaced_by_who_sees_the_run_and_stored_it(shared):
    source = f"_simulations/{shared.run_id}/case.rmed"
    version = shared.stage(source, b"source")
    manifest = json.dumps({"version": 1, "bake_version": 8}).encode()

    def write(name="fea.manifest.json"):
        query = {"source": source, "name": name, "source_etag": version}
        return shared.post(f"{API}/fea/artefact", params=query, content=manifest)

    shared.as_("first")
    assert write().status_code == 201 and write("fea.stamp.json").status_code == 201
    _asked_in_order(shared, write)


def _rename(c):
    return c.post(f"{ADMIN}/keys/rename", json={"old_key": "models/a.step", "new_key": "moved/a.step"})


def _move(c):
    return c.post(f"{ADMIN}/keys/move-to-folder", json={"keys": ["models/a.step"], "folder": "moved"})


def _compress(c):
    return c.post("/api/admin/storage/shared/compress-uncompressed")


@pytest.mark.parametrize("work, at", [(_rename, "moved/a.step"), (_move, "moved/a.step"), (_compress, "models/a.step")])
def test_an_administrators_storage_work_keeps_the_uploader_and_is_asked_neither(shared, work, at):
    """Nobody else may call these routes. A file stays its uploader's through them, whatever is turned on."""
    version = shared.stage("models/a.step", b"ISO-10303-21;" * 50)
    shared.uploaded("models/a.step", version, "first")
    shared.seen(False)
    before = _files(shared)
    assert work(shared.as_("first")).status_code == 403
    assert _files(shared) == before
    r = work(shared.as_("admin", admin=True))
    assert r.status_code in (200, 202), r.text
    assert _files(shared) != before
    assert shared.uploader(at) == "first"


def test_an_administrator_renames_a_runs_file_wherever_its_plugin_is_off(shared):
    key = f"_simulations/{shared.run_id}/model.ifc"
    shared.stage(key, b"ISO-10303-21;")
    shared.seen(False)
    r = shared.as_("admin", admin=True).post(f"{ADMIN}/keys/rename", json={"old_key": key, "new_key": "b.ifc"})
    assert r.status_code == 200, r.text
