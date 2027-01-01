"""Who may replace a stored file (``ada.comms.rest.replacing``), on every route a client uploads by, in each
kind of scope, with a database and without one."""

from __future__ import annotations

import asyncio
import io
import json
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("fastapi")

from ada.comms.rest import db as dbm
from ada.comms.rest.app import create_app
from ada.comms.rest.converters.keys import is_viewer_shared_file
from ada.comms.rest.replacing import one_writer
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import Storage

from .report_share_site import S3_URL, settings_for, user_of
from .upload_site import BAKE, FEA, KEY, MANIFEST, Uploads, fea_object, refused

# -- one file, by the direct upload ---------------------------------------------------------------


def test_the_uploader_and_an_administrator_replace_a_file_and_nobody_else(ruled):
    r = ruled.put(b"one")
    assert (r.status_code, r.json()["replaced"]) == (201, False)
    refused(ruled.as_("second").put(b"two"))
    assert ruled.bytes() == b"one"
    r = ruled.as_("first").put(b"three")
    assert (r.status_code, r.json()["replaced"]) == (201, True)
    r = ruled.as_("admin", admin=True).put(b"four")
    assert (r.status_code, r.json()["replaced"]) == (201, True)
    assert ruled.bytes() == b"four"
    # It is the administrator's file now.
    refused(ruled.as_("first").put(b"five"))
    assert ruled.as_("second").put(b"other", "models/other.ifc").status_code == 201


def test_a_file_from_before_or_of_a_job_is_only_an_administrators_to_replace(ruled):
    ruled.job_writes(b"before")
    refused(ruled.put(b"one"), known=False)
    # What the uploader of an earlier version is worth ends when a job writes the file.
    assert ruled.put(b"one", "models/b.ifc").status_code == 201
    ruled.job_writes(b"made by a job", "models/b.ifc")
    refused(ruled.put(b"two", "models/b.ifc"), known=False)
    assert ruled.as_("admin", admin=True).put(b"two").status_code == 201


def test_a_key_is_free_again_once_its_file_is_gone(ruled):
    assert ruled.put(b"one").status_code == 201
    ruled.run(ruled.ctx.storage.delete, ruled.stored_in, KEY)
    assert ruled.as_("second").put(b"two").status_code == 201
    refused(ruled.as_("first").put(b"three"))


@pytest.mark.parametrize(
    "key", ["versions/main/abc/part.glb", "assets/a/b/r1/index.json", "images/view.png", "part.csv.ifc"]
)
def test_every_kind_of_key_follows_the_rule(ruled, key):
    machine = ruled.as_("ci:replacing")
    assert machine.put(b"one", key).status_code == 201
    assert machine.put(b"two", key).status_code == 201
    refused(ruled.as_("second").put(b"three", key))


def test_another_spelling_of_a_key_is_no_way_round(ruled):
    assert ruled.put(b"one").status_code == 201
    for spelling in (f"/{KEY}", f"{KEY}/"):
        r = ruled.as_("second").put(b"two", spelling)
        assert r.status_code in (400, 409, 415), (spelling, r.status_code)
        assert ruled.bytes() == b"one"


def test_what_the_viewer_keeps_for_everybody_stays_open_to_all(ruled):
    keys = ["_groups/groups.json", "_scenes/states.json"] + [f"assets/_{n}/c.json" for n in ("sets", "view", "options")]
    for key in keys:
        assert ruled.as_("first").put(b"{}", key).status_code == 201
        assert ruled.as_("second").put(b'{"a":1}', key).status_code == 201
    # A file beside them is not open by lying there.
    assert ruled.as_("first").put(b"{}", "_groups/mine.json").status_code == 201
    refused(ruled.as_("second").put(b"[]", "_groups/mine.json"))


def test_the_list_of_everybodys_files_names_no_more_than_them():
    assert is_viewer_shared_file("/_groups/groups.json") and is_viewer_shared_file("assets/_sets/c.json")
    for key in ("_groups/groups.json.ifc", "x/_groups/groups.json", "assets/_sets/a/b.json", "assets/sets/c.json"):
        assert not is_viewer_shared_file(key)


def test_a_personal_scope_is_its_users_own(ruled):
    ruled.in_("user:me", Scope.user("first"))
    ruled.job_writes(b"before")
    assert ruled.put(b"one").status_code == 201
    assert ruled.put(b"two").json()["replaced"] is True


def test_the_uploader_goes_with_the_user(ruled):
    assert ruled.put(b"one").status_code == 201
    ruled.run(ruled.pool.execute, "DELETE FROM users WHERE sub = 'first'")
    assert ruled.sql("SELECT * FROM stored_file_uploads") == []


def test_no_one_replaces_while_the_uploader_cannot_be_looked_up(ruled, monkeypatch):
    assert ruled.put(b"one").status_code == 201

    async def down(*_a):
        raise ConnectionError("the database is away")

    monkeypatch.setattr(dbm, "stored_file_uploader", down)
    assert ruled.put(b"two").status_code == 503
    assert ruled.bytes() == b"one"
    assert ruled.put(b"new", "models/new.ifc").status_code == 201


def test_compressing_a_stored_file_keeps_its_uploader(ruled):
    from ada.comms.rest.routes.admin_storage_compression import _compression_sweep

    key, text = "models/part.step", b"ISO-10303-21;" * 50
    scope = ruled.stored_in
    ruled.job_writes(text, key)
    head = ruled.run(ruled.ctx.storage.head, scope, key)
    version = head["e_tag"].strip('"')
    ruled.run(dbm.record_stored_file_upload, ruled.pool, scope.prefix(), key, version, "first")
    ruled.ctx.compression_state["x"] = {"cancelled": False, "errors": []} | dict.fromkeys(
        ("total", "processed", "compressed", "already_gzipped", "bytes_before", "bytes_after"), 0
    )
    ruled.run(_compression_sweep, ruled.ctx, scope, "x", ruled.pool)
    assert ruled.ctx.compression_state["x"]["compressed"] == 1
    assert ruled.bytes(key) == text
    refused(ruled.as_("second").put(b"two", key))
    assert ruled.as_("first").put(b"two", key).status_code == 201


def test_a_file_an_administrator_renames_or_moves_stays_its_uploaders(ruled):
    old, new = "versions/a/part.ifc", "versions/a/new.ifc"
    assert ruled.put(b"one", old).status_code == 201
    assert ruled.put(b"meta", "versions/a/part.meta.json").status_code == 201
    ruled.job_writes(b"a job's", "models/job.ifc")
    admin, manage = ruled.as_("admin", admin=True), f"/api/admin/scopes/{ruled.scope}/keys"
    r = admin.client.post(f"{manage}/rename", json={"old_key": old, "new_key": new})
    assert r.status_code == 200, r.text
    r = admin.client.post(f"{manage}/move-to-folder", json={"keys": [new, "models/job.ifc"], "folder": "versions/b"})
    assert (r.status_code, len(r.json()["moved"])) == (200, 2), r.text
    for key in ("versions/b/new.ifc", "versions/b/new.meta.json"):
        refused(ruled.as_("second").put(b"two", key))
        assert ruled.as_("first").put(b"two", key).status_code == 201
    refused(ruled.put(b"two", "versions/b/job.ifc"), known=False)
    assert ruled.as_("second").put(b"free again", old).status_code == 201


# -- two at once ----------------------------------------------------------------------------------


def test_of_two_uploads_at_the_same_moment_one_isrefused(ruled, monkeypatch):
    storage, put = ruled.ctx.storage, Storage.put_bytes

    async def slow(self, scope, key, data, **kw):
        await asyncio.sleep(0.05)  # both have looked by now, if nothing keeps them apart
        return await put(self, scope, key, data, **kw)

    monkeypatch.setattr(Storage, "put_bytes", slow)

    async def both():
        from ada.comms.rest.replacing import may_write

        async def upload(sub: str):
            async with may_write(storage, ruled.pool, user_of(sub), ruled.stored_in, KEY) as write:
                await write.stored(await storage.put_bytes(ruled.stored_in, KEY, sub.encode()))

        return await asyncio.gather(upload("first"), upload("second"), return_exceptions=True)

    one, two = ruled.run(both)
    assert one is None and getattr(two, "status_code", None) == 409
    assert ruled.bytes() == b"first"


def test_one_writer_leaves_other_keys_alone():
    async def go():
        async with one_writer(Scope.shared(), "a"):
            async with asyncio.timeout(1):
                async with one_writer(Scope.shared(), "b"):
                    pass
                async with one_writer(Scope.project("p"), "a"):
                    return True

    assert asyncio.run(go())


# -- FEA objects ----------------------------------------------------------------------------------


def test_fea_objects_follow_the_rule_on_both_their_routes(ruled):
    key = "fea-objects/a.adafea"
    assert ruled.put(fea_object("one"), key).status_code == 201
    refused(ruled.as_("second").put(fea_object("two"), key))
    ruled.job_writes(b"mesh", "m.npz")
    refused(_save(ruled, key, setup={}))
    assert _save(ruled.as_("first"), key, setup={}).status_code == 200
    assert ruled.put(fea_object("three"), key).status_code == 201


def _save(site: Uploads, key: str, **body):
    return site.client.post(site.url("fea/objects"), json={"key": key, **body})


def _run(name: str, **more) -> dict:
    return {"id": name, "solver": "s", "status": "done", **more}


def test_anybody_adds_a_solver_run_and_the_object_stays_its_uploaders(ruled):
    key = "fea-objects/a.adafea"
    ruled.job_writes(b"mesh", "m.npz")
    assert ruled.put(fea_object("one"), key).status_code == 201
    r = _save(ruled.as_("second"), key, append_run=_run("mine"))
    assert r.status_code == 200, r.text
    assert _save(ruled, key, append_run=[_run("mine"), _run("another")]).status_code == 200  # sent again
    assert _save(ruled.as_("admin", admin=True), key, append_run=_run("third")).status_code == 200
    assert [run["id"] for run in json.loads(ruled.bytes(key))["runs"]] == ["mine", "another", "third"]
    # With anything else in it, or in the place of a run that is there, it replaces.
    for body in (
        {"append_run": _run("fourth"), "name": "mine now"},
        {"append_run": _run("fourth"), "setup": {}},
        {"runs": []},
        {"append_run": _run("mine", status="failed")},
    ):
        refused(_save(ruled.as_("second"), key, **body))
    refused(ruled.as_("second").put(fea_object("two"), key))
    assert ruled.as_("first").put(fea_object("two"), key).status_code == 201


def test_a_run_added_to_an_object_of_nobody_known_leaves_it_so(ruled):
    key = "fea-objects/a.adafea"
    ruled.job_writes(fea_object("one"), key)
    assert _save(ruled, key, append_run=_run("mine")).status_code == 200
    refused(ruled.put(fea_object("two"), key), known=False)


def test_of_two_runs_added_at_once_both_are_kept(ruled, monkeypatch):
    key, put = "fea-objects/a.adafea", Storage.put_bytes
    assert ruled.put(fea_object("one"), key).status_code == 201

    async def slow(self, *args, **kw):
        await asyncio.sleep(0.05)
        return await put(self, *args, **kw)

    monkeypatch.setattr(Storage, "put_bytes", slow)
    with ThreadPoolExecutor(2) as threads:
        both = list(threads.map(lambda name: _save(ruled, key, append_run=_run(name)).status_code, "ab"))
    assert both == [200, 200]
    assert sorted(run["id"] for run in json.loads(ruled.bytes(key))["runs"]) == ["a", "b"]


def test_a_refused_bundle_leaves_nothing_behind(ruled):
    key = "fea-objects/a.adafea"
    assert ruled.put(fea_object("one"), key).status_code == 201
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as z:
        z.writestr("manifest.json", fea_object("two"))
        z.writestr("mesh.npz", b"mesh")
    before = ruled.stored(ruled.stored_in)
    refused(ruled.as_("second").put(body.getvalue(), key))
    assert ruled.stored(ruled.stored_in) == before


# -- products of a source -------------------------------------------------------------------------


def _etag(site: Uploads, key: str) -> str:
    return site.run(site.ctx.storage.head, site.stored_in, key)["e_tag"]


def _bake_all(site: Uploads):
    """A browser's bake, file by file, in the order it ships them."""
    version = {"source_etag": _etag(site, FEA)}
    for name, data in (
        ("fea.u.bin", b"field"),
        ("fea.manifest.json", json.dumps(BAKE).encode()),
        ("fea.stamp.json", json.dumps(BAKE).encode()),
    ):
        r = site.bake(name, data, **version)
        if r.status_code != 201:
            break
    return r


def test_a_current_bake_is_its_uploaders_and_an_outdated_one_anybodys(ruled):
    assert ruled.put(b"source one", FEA).status_code == 201
    assert _bake_all(ruled.as_("second")).status_code == 201
    refused(_bake_all(ruled.as_("first")))
    refused(ruled.bake_zip(fea__manifest__json=b"{}"))
    assert json.loads(ruled.bytes(MANIFEST)) == BAKE
    assert _bake_all(ruled.as_("second")).status_code == 201
    # Another version of the source: the bake is of no use, and whoever opens the file makes it again.
    assert ruled.as_("first").put(b"source two", FEA).status_code == 201
    assert _bake_all(ruled.as_("admin", admin=False)).status_code == 201


def test_of_two_bakes_at_once_the_second_finds_the_stored_one_current(ruled):
    """Each ships file by file, and the other one's manifest comes in between."""
    assert ruled.put(b"source", FEA).status_code == 201
    version, manifest = {"source_etag": _etag(ruled, FEA)}, json.dumps(BAKE).encode()
    for sub in ("first", "second"):
        assert ruled.as_(sub).bake("fea.u.bin", b"field", **version).status_code == 201
    assert ruled.as_("first").bake("fea.manifest.json", manifest, **version).status_code == 201
    refused(ruled.as_("second").bake("fea.manifest.json", manifest, **version))
    refused(ruled.bake("fea.v.bin", b"field", **version))
    # What the page asks then: the stored bake is the one to use.
    state = ruled.client.get(ruled.url("derived"), params={"source": FEA, "target": "fea_artefacts"}).json()
    assert state["valid"] is True
    assert ruled.as_("first").bake("fea.stamp.json", manifest, **version).status_code == 201


def test_a_bake_a_job_made_is_replaced_once_it_is_outdated(ruled):
    assert ruled.put(b"source", FEA).status_code == 201
    old = json.dumps({"version": 1, "bake_version": 1}).encode()
    ruled.job_writes(old, MANIFEST)
    assert _bake_all(ruled).status_code == 201


def _convert(site: Uploads, data: bytes):
    query = {"source": KEY, "target": "glb", "source_etag": _etag(site, KEY)}
    return site.client.put(site.url("derived"), params=query, content=data)


def test_a_current_conversion_is_its_uploaders_and_an_outdated_one_anybodys(ruled):
    assert ruled.put(b"source one").status_code == 201
    assert _convert(ruled.as_("second"), b"glb one").status_code == 201
    refused(_convert(ruled.as_("first"), b"another"))
    assert ruled.bytes(f"_derived/{KEY}.glb") == b"glb one"
    assert _convert(ruled.as_("second"), b"glb two").status_code == 201
    assert ruled.as_("first").put(b"source two").status_code == 201
    assert _convert(ruled, b"glb three").status_code == 201


def test_a_plugins_uploads_follow_the_rule(ruled, monkeypatch):
    from ada.comms.rest.routes import model_actions

    async def spec(_ctx, _pid):
        return {"client_uploads": [{"prefix": "in/"}]}

    monkeypatch.setattr(model_actions, "plugin_spec", spec)
    key = "_derived/tool/in/a.dat"
    assert ruled.put(b"one", key).status_code == 201
    refused(ruled.as_("second").put(b"two", key))
    assert ruled.as_("first").put(b"three", key).status_code == 201


# -- without a database ---------------------------------------------------------------------------


def test_without_a_database_anybody_adds_and_an_administrator_replaces(plain):
    assert plain.put(b"one").status_code == 201
    refused(plain.put(b"two"), known=False)
    refused(plain.ask_url(), known=False)
    assert plain.put(b"{}", "_groups/groups.json").status_code == 201
    assert plain.as_("second").put(b"[]", "_groups/groups.json").status_code == 201
    assert plain.as_("admin", admin=True).put(b"two").status_code == 201
    plain.as_("first").in_("user:me", Scope.user("first"))
    assert [plain.put(b"one").status_code, plain.put(b"two").status_code] == [201, 201]


def test_without_a_database_a_whole_bake_can_be_made_again(plain):
    """Its last file, the stamp, comes after the manifest that makes the bake current."""
    assert plain.put(b"source", FEA).status_code == 201
    assert _bake_all(plain).status_code == 201
    refused(_bake_all(plain), known=False)
    if S3_URL:
        time.sleep(1.1)  # its times are whole seconds: the old stamp has to be older than the new manifest
    plain.as_("admin", admin=True).put(b"source two", FEA)
    assert _bake_all(plain.as_("second")).status_code == 201


def test_the_one_user_of_a_server_without_sign_in_replaces_anything(tmp_path, running_client):
    client = running_client(create_app(settings_for(tmp_path)))
    for data in (b"one", b"two"):
        assert client.put(f"/api/scopes/shared/blobs/{KEY}", content=data).status_code == 201
