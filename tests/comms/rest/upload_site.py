"""A server and the uploads of several users to one of its scopes, for the tests of who may replace a file and
of the large uploads."""

from __future__ import annotations

import io
import urllib.request
import zipfile

from ada.comms.rest import db as dbm
from ada.comms.rest.app import create_app
from ada.comms.rest.replacing import REFUSAL_CODE
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import Storage
from ada.simulation.fea_object import FeaAnalysis, FeaMeshRef

from .report_share_site import POSTGRES_URL, S3_URL, Site, _overridden, settings_for

KEY = "models/part.ifc"
FEA = "results/case.rmed"
MANIFEST = f"_derived/{FEA}.fea/fea.manifest.json"
BAKE = {"version": 1, "bake_version": 8}


class Uploads(Site):
    """The site, with the uploads of one scope at a time."""

    scope, stored_in = "shared", Scope.shared()

    def in_(self, scope: str, stored_in: Scope) -> "Uploads":
        self.scope, self.stored_in = scope, stored_in
        return self

    def url(self, rest: str) -> str:
        return f"/api/scopes/{self.scope}/{rest}"

    def put(self, data: bytes, key: str = KEY):
        return self.client.put(self.url(f"blobs/{key}"), content=data)

    def job_writes(self, data: bytes, key: str = KEY) -> None:
        """As a job does, and as files got here before their uploaders were recorded."""
        self.run(self.ctx.storage.put_bytes, self.stored_in, key, data)

    def bytes(self, key: str = KEY) -> bytes:
        return self.run(self.ctx.storage.get_bytes, self.stored_in, key)

    def ask_url(self, key: str = KEY):
        return self.client.post(self.url("upload-url"), json={"key": key})

    def send_to(self, answer, data: bytes) -> None:
        """What the browser does with a signed address: write where it points, past the API."""
        if S3_URL:
            url = answer.json()["url"]
            assert "/waiting_uploads/" in url
            with urllib.request.urlopen(
                urllib.request.Request(url, data, {"Content-Type": "application/octet-stream"}, method="PUT")
            ) as r:
                assert r.status == 200
            return
        place = answer.json()["url"].removeprefix("https://store.invalid/")
        kind, _, at = place.partition("/")
        assert kind == "waiting_uploads"  # never the file's own key
        self.run(self.ctx.storage.put_bytes, Scope.waiting_uploads(), at, data)

    def complete(self, key: str = KEY, **more):
        return self.client.post(self.url("upload-complete"), json={"key": key, **more})

    def waiting(self) -> list[str]:
        """The files that wait, without the notes about those that did."""
        return [k for k in self.stored(Scope.waiting_uploads()) if not k.endswith(".note.json")]

    def bake(self, name: str, data: bytes, **query):
        return self.client.post(self.url("fea/artefact"), params={"source": FEA, "name": name, **query}, content=data)

    def bake_zip(self, **files: bytes):
        body = io.BytesIO()
        with zipfile.ZipFile(body, "w") as z:
            for name, data in files.items():
                z.writestr(name.replace("__", "."), data)
        return self.client.post(self.url("fea/artefacts"), params={"source": FEA}, content=body.getvalue())


def refused(r, *, known: bool = True) -> None:
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["code"] == REFUSAL_CODE
    assert "only an administrator" in body["detail"] and "ask an administrator" in body["detail"]
    assert ("the person who uploaded it" in body["detail"]) == known
    for name in ("first", "second"):
        assert name not in body["detail"]


def sign_addresses(monkeypatch) -> None:
    """A folder signs no addresses: this one hands out where the address would point. With ADA_TEST_S3_URL
    the store signs its own, and the uploads go there."""
    if S3_URL:
        return

    async def signed(self, scope, key, expires_in_seconds=3600):
        return f"https://store.invalid/{scope.prefix()}/{key}"

    monkeypatch.setattr(Storage, "supports_presigned_uploads", property(lambda self: True))
    monkeypatch.setattr(Storage, "presigned_put_url", signed)


def started(tmp_path, running_client, url: str) -> Uploads:
    app = create_app(settings_for(tmp_path, url))
    made = Uploads(app, running_client(app))
    _overridden(app, lambda: made)
    return made


def ruled_site(tmp_path, running_client, kind: str):
    """The ``ruled`` fixture (conftest)."""
    made = started(tmp_path, running_client, POSTGRES_URL)
    pool = made.pool
    made.run(pool.execute, "DELETE FROM stored_file_uploads")
    if kind == "project":
        made.run(pool.execute, "DELETE FROM projects WHERE slug = 'replacing'")
        project = str(made.run(dbm.create_project, pool, "replacing", "Replacing")["id"])
        for sub in ("first", "second", "admin", "ci:replacing"):
            made.run(dbm.add_project_member, pool, project, sub)
        made.in_(f"project:{project}", Scope.project(project))
    yield made.as_("first")
    made.app.state.db_pool = pool
    made.run(pool.close)


def fea_object(name: str) -> bytes:
    return FeaAnalysis(name=name, mesh=FeaMeshRef("m.npz", "0" * 64, 1, "npz"), setup={}).dumps().encode()
