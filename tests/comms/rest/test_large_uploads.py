"""Large uploads, which go to the store by a signed address: where they wait, when they reach their key, and
what is left of those that never do (``ada.comms.rest.waiting_uploads``)."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib

import pytest

pytest.importorskip("fastapi")

from ada.comms.rest import db as dbm
from ada.comms.rest import pending_uploads
from ada.comms.rest.app import create_app
from ada.comms.rest.scope import Scope, can_access
from ada.comms.rest.storage import Storage
from ada.comms.rest.waiting_uploads import sweep_waiting, waiting_key

from .report_share_site import S3_URL, _overridden, settings_for, user_of
from .upload_site import KEY, Uploads, fea_object, refused


def test_a_large_upload_is_refused_when_its_address_is_asked_for(ruled):
    assert ruled.put(b"one").status_code == 201
    refused(ruled.as_("second").ask_url())
    # Refused, it is not shown as an upload under way either.
    (row,) = ruled.client.get(ruled.url("files")).json()["files"]
    assert row["key"] == KEY and "status" not in row
    assert ruled.as_("first").ask_url().status_code == 200
    assert ruled.as_("admin", admin=True).ask_url().status_code == 200


def test_a_large_upload_is_its_uploaders(ruled):
    ruled.send_to(ruled.ask_url(), b"large")
    assert ruled.client.get(ruled.url(f"blobs/{KEY}")).status_code == 404  # not there before the end
    r = ruled.complete()
    assert (r.status_code, r.json()) == (201, {"key": KEY, "size": 5, "replaced": False})
    assert (ruled.bytes(), ruled.waiting()) == (b"large", [])
    assert ruled.complete().json() == r.json()  # the answer was lost: asked again
    refused(ruled.as_("second").ask_url())
    ruled.send_to(ruled.as_("first").ask_url(), b"larger")
    r = ruled.complete()
    assert r.json() == {"key": KEY, "size": 6, "replaced": True} == ruled.complete().json()
    # Once another file lies there, the old answer is no longer true.
    assert ruled.as_("admin", admin=True).put(b"other").status_code == 201
    assert ruled.as_("first").complete().status_code == 404


def test_an_answer_is_not_given_for_the_next_upload(ruled):
    ruled.send_to(ruled.ask_url(), b"large")
    assert ruled.complete().status_code == 201
    assert ruled.ask_url().status_code == 200
    assert ruled.complete().status_code == 404  # nothing was sent there


def test_a_file_stored_without_waiting_can_be_ended_by_its_uploader(ruled):
    """By an address signed for its key, as they were before, or by a direct upload."""
    assert ruled.put(b"one").status_code == 201
    r = ruled.complete()
    assert (r.status_code, r.json()["key"], ruled.bytes()) == (201, KEY, b"one")
    assert ruled.as_("second").complete().status_code == 404


def test_a_file_that_came_in_between_stays(ruled):
    address = ruled.ask_url()
    assert ruled.as_("second").put(b"in between").status_code == 201
    ruled.as_("first").send_to(address, b"large")
    assert ruled.bytes() == b"in between"
    refused(ruled.complete())
    assert ruled.bytes() == b"in between"
    # It is stored under another name without being sent again.
    refused(ruled.complete())
    r = ruled.complete("models/mine.ifc", uploaded_as=KEY)
    assert (r.status_code, r.json()) == (201, {"key": "models/mine.ifc", "size": 5, "replaced": False})
    assert (ruled.bytes("models/mine.ifc"), ruled.waiting()) == (b"large", [])
    refused(ruled.as_("second").put(b"two", "models/mine.ifc"))
    # And its uploader replaces it, still.
    assert ruled.as_("second").put(b"again").status_code == 201


def test_an_administrators_large_upload_says_that_it_replaced_a_file(ruled):
    address = ruled.as_("admin", admin=True).ask_url()
    assert ruled.as_("second").put(b"in between").status_code == 201
    ruled.as_("admin", admin=True).send_to(address, b"large")
    r = ruled.complete()
    assert (r.status_code, r.json()["replaced"]) == (201, True)


def test_nobody_ends_the_large_upload_of_another(ruled):
    ruled.send_to(ruled.ask_url(), b"large")
    assert ruled.as_("second").complete().status_code == 404
    assert ruled.as_("first").complete().status_code == 201
    assert ruled.as_("second").complete().status_code == 404


def test_an_end_that_could_not_be_checked_can_be_asked_for_again(ruled, monkeypatch):
    assert ruled.put(b"one").status_code == 201
    ruled.send_to(ruled.ask_url(), b"large")
    look_up = dbm.stored_file_uploader

    async def down(*_a):
        raise ConnectionError("the database is away")

    monkeypatch.setattr(dbm, "stored_file_uploader", down)
    assert ruled.complete().status_code == 503
    monkeypatch.setattr(dbm, "stored_file_uploader", look_up)
    assert ruled.complete().status_code == 201
    assert ruled.bytes() == b"large"


def test_another_name_is_checked_as_the_first_one_was(ruled):
    ruled.send_to(ruled.ask_url(), b"large")
    assert ruled.complete("models/part.exe", uploaded_as=KEY).status_code == 415
    assert ruled.complete("_derived/part.ifc.glb", uploaded_as=KEY).status_code == 403
    assert ruled.as_("second").put(b"theirs", "models/b.ifc").status_code == 201
    refused(ruled.as_("first").complete("models/b.ifc", uploaded_as=KEY))
    assert ruled.as_("second").complete("models/c.ifc", uploaded_as=KEY).status_code == 404
    assert ruled.as_("first").complete().status_code == 201


def test_an_upload_is_found_after_the_server_was_started_anew(tmp_path, running_client, plain):
    plain.send_to(plain.ask_url(), b"large")
    pending_uploads._REGISTRY.clear()
    app = create_app(settings_for(tmp_path))
    anew = Uploads(app, running_client(app))
    _overridden(app, lambda: anew)
    if S3_URL:  # each site keeps its files under a prefix of its own
        app.state.rest.storage._prefix = plain.ctx.storage._prefix
    assert anew.as_("first").complete().status_code == 201
    assert plain.bytes() == b"large"


def test_a_move_that_fails_can_be_asked_for_again(ruled, monkeypatch):
    assert ruled.put(b"one").status_code == 201
    ruled.send_to(ruled.ask_url(), b"large")
    copy = Storage.copy

    async def broken(self, *_a, **_kw):
        raise OSError("the store is away")

    monkeypatch.setattr(Storage, "copy", broken)
    r = ruled.complete()
    assert r.status_code == 500 and "the upload is kept" in r.json()["detail"]
    assert ruled.bytes() == b"one" and len(ruled.waiting()) == 1
    monkeypatch.setattr(Storage, "copy", copy)
    assert ruled.complete().json() == {"key": KEY, "size": 5, "replaced": True}
    assert (ruled.bytes(), ruled.waiting()) == (b"large", [])


@pytest.mark.parametrize("replaces", [False, True])
def test_a_move_that_ended_after_the_copy_goes_on_from_there(ruled, monkeypatch, replaces):
    """The file is at its key and nobody is recorded for it: its own uploader isn't refused for that."""
    if replaces:
        assert ruled.put(b"one").status_code == 201
    ruled.send_to(ruled.ask_url(), b"large")
    copy, head = Storage.copy, Storage.head

    async def head_by_content(self, scope, key):
        """A store's copy has the version of its original; a folder's has not."""
        found = await head(self, scope, key)
        if found is not None and not S3_URL and not key.endswith(".json"):
            found["e_tag"] = hashlib.md5(await self.get_bytes(scope, key)).hexdigest()
        return found

    async def dies_after(self, *args, **kw):
        await copy(self, *args, **kw)
        raise OSError("the answer was lost")

    monkeypatch.setattr(Storage, "head", head_by_content)
    if replaces:
        version = ruled.run(ruled.ctx.storage.head, ruled.stored_in, KEY)["e_tag"].strip('"')
        ruled.run(dbm.record_stored_file_upload, ruled.pool, ruled.stored_in.prefix(), KEY, version, "first")
    monkeypatch.setattr(Storage, "copy", dies_after)
    assert ruled.complete().status_code == 500
    monkeypatch.setattr(Storage, "copy", copy)
    assert ruled.complete().json() == {"key": KEY, "size": 5, "replaced": replaces}
    refused(ruled.as_("second").ask_url())
    assert ruled.as_("first").ask_url().status_code == 200


@pytest.mark.skipif(not S3_URL, reason="ADA_TEST_S3_URL not set")
def test_a_store_that_cannot_copy_only_if_absent_says_so(plain):
    """Why a move asks under the lock and then copies over what is there."""
    plain.job_writes(b"one")
    storage, to = plain.ctx.storage, Scope.shared()
    for key in (KEY, "models/absent.ifc"):
        with pytest.raises(Exception, match="(?i)copy.if.not.exists"):
            plain.run(storage.copy, to, KEY, to, key + ".x", overwrite=False)


def test_uploads_never_ended_are_deleted_after_a_day(plain):
    plain.send_to(plain.ask_url(), b"large")
    storage, now = plain.ctx.storage, dt.datetime.now(dt.timezone.utc)
    assert plain.run(sweep_waiting, storage, now + dt.timedelta(hours=23)) == 0
    assert plain.run(sweep_waiting, storage, now + dt.timedelta(hours=25)) == 2  # the file, and the note about it
    assert plain.stored(Scope.waiting_uploads()) == []


def test_the_sweep_spares_a_file_that_was_sent_anew_since_it_looked(plain, monkeypatch):
    plain.send_to(plain.ask_url(), b"large")
    storage, later = plain.ctx.storage, dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=25)
    head = Storage.head

    async def written_now(self, scope, key):
        found = await head(self, scope, key)
        return found and found | {"last_modified": later.isoformat()}

    monkeypatch.setattr(Storage, "head", written_now)
    assert plain.run(sweep_waiting, storage, later) == 0
    assert len(plain.waiting()) == 1


def test_a_file_that_waits_is_in_no_list(ruled):
    ruled.send_to(ruled.ask_url(), b"large")
    ruled.as_("admin", admin=True)
    for url in (ruled.url("files"), f"/api/admin/scopes/{ruled.scope}/files"):
        r = ruled.client.get(url)
        sizes = [f.get("size") for f in r.json().get("files", []) if f.get("status") != "uploading"]
        assert (r.status_code, sizes) == (200, []), url
    assert not [k for k in ruled.stored(ruled.stored_in) if "waiting" in k]


def test_where_uploads_wait_is_nobodys_to_open(plain):
    scope = Scope.waiting_uploads()
    assert asyncio.run(can_access(user_of("admin", admin=True), scope)) is False
    # A job names its scope by one of these two.
    with pytest.raises(ValueError):
        scope.wire()
    with pytest.raises(ValueError):
        Scope.from_prefix(scope.prefix())
    assert plain.as_("a", admin=True).client.get("/api/scopes/waiting_uploads/files").status_code == 400
    first, second = user_of("first"), user_of("second")
    places = {waiting_key(s, u, k) for s in (Scope.shared(), Scope.user("x")) for u in (first, second) for k in "ab"}
    assert len(places) == 8


def test_a_large_fea_object_is_checked_before_it_takes_its_place(ruled):
    key = "fea-objects/a.adafea"
    ruled.send_to(ruled.ask_url(key), b"not an object")
    assert ruled.complete(key).status_code == 400
    assert ruled.stored(ruled.stored_in) == [] and ruled.waiting() == []
    ruled.send_to(ruled.ask_url(key), fea_object("one"))
    assert ruled.complete(key).status_code == 201
    refused(ruled.as_("second").put(fea_object("two"), key))


def test_without_a_database_a_large_upload_that_came_second_isrefused(plain):
    address = plain.ask_url()
    assert plain.as_("second").put(b"in between").status_code == 201
    plain.as_("first").send_to(address, b"large")
    refused(plain.complete(), known=False)
    assert plain.bytes() == b"in between"
