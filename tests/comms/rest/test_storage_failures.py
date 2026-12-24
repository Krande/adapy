"""A route that reads the storage tells a missing object (404, nothing recorded) from a storage that
is down (5xx, recorded once under the storage's own error), and an invalid key stays a 400."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("obstore")

from obstore.exceptions import GenericError, PermissionDeniedError  # noqa: E402

from ada.comms.rest.routes import equipment_types  # noqa: E402

from .test_failures import _waiting, app, client  # noqa: E402, F401

S = "/api/scopes/shared"
PICTURE = "/api/admin/geometry-compare/picture"

#: name: (method, url with ``{key}``, extension, JSON body with ``{key}``, the route's template)
ROUTES = {
    "fea-zip": ("POST", f"{S}/fea/artefacts?source={{key}}", ".rmed", None, "/fea/artefacts"),
    "fea-file": ("POST", f"{S}/fea/artefact?source={{key}}&name=fea.mesh.glb", ".rmed", None, "/fea/artefact"),
    "equipment-cad": (
        *("POST", f"{S}/equipment-types/t1/cad-from-scope", ".step"),
        *({"source_key": "{key}"}, "/equipment-types/{type_id}/cad-from-scope"),
    ),
    "fea-object-mesh": ("POST", f"{S}/fea/objects", ".med", {"key": "new.adafea", "mesh_key": "{key}"}, "/fea/objects"),
    "fea-object": ("GET", f"{S}/fea/objects/{{key}}", ".adafea", None, "/fea/objects/{key:path}"),
    "picture": ("GET", PICTURE + "?key={key}", ".png", None, PICTURE),
}


@pytest.fixture(params=ROUTES)
def ask(request, client, monkeypatch):  # noqa: F811
    method, url, ext, body, template = ROUTES[request.param]

    async def there(*_a, **_k):
        return {}

    monkeypatch.setattr(equipment_types, "_get_equipment_in_scope", there)
    monkeypatch.setattr(equipment_types, "_catalogs", lambda *_: None)

    def send(name: str):
        from ada.comms.rest.routes.geometry_compare import DERIVED_PREFIX

        key = (f"{DERIVED_PREFIX}/" if request.param == "picture" else "") + name + ext
        filled = {k: v.replace("{key}", key) for k, v in body.items()} if body else None
        kw = {"json": filled} if filled else {"content": b"x"} if method == "POST" else {}
        return client.request(method, url.replace("{key}", key), **kw)

    send.template = template
    return send


def test_a_missing_object_is_a_404_and_not_recorded(ask, app):  # noqa: F811
    answer = ask("missing")
    assert answer.status_code == 404, answer.text
    assert _waiting(app) == []


@pytest.mark.parametrize("error", [GenericError, PermissionDeniedError, ConnectionResetError])
def test_a_broken_storage_is_a_5xx_recorded_once(ask, app, monkeypatch, error):  # noqa: F811
    storage = app.state.rest.storage

    class Broken:
        """The store, down for the object asked for."""

        def __init__(self, store) -> None:
            self._store = store

        def __getattr__(self, name):
            return getattr(self._store, name)

        async def head_async(self, path):
            return await self._ask("head_async", path)

        async def get_async(self, path):
            return await self._ask("get_async", path)

        async def _ask(self, name, path):
            if "wanted" in path:
                raise error("the message with wanted.step")
            return await getattr(self._store, name)(path)

    monkeypatch.setattr(storage, "_store", Broken(storage._store))
    answer = ask("wanted")
    assert answer.status_code == 500 and "the message" not in answer.text
    (failure,) = _waiting(app)
    assert failure.count == 1 and failure.route.endswith(ask.template)
    assert failure.exc_type.endswith(error.__name__) and failure.frames[-1].startswith("ada.comms.rest.storage:")


def test_an_invalid_key_is_a_400(ask, app):  # noqa: F811
    assert ask("a\\b" if ask.template != PICTURE else "a%5Cb").status_code == 400
    assert _waiting(app) == []


def test_different_faults_behind_one_500_are_different_failures(app, client, monkeypatch):  # noqa: F811
    """``raise HTTPException(500, detail=str(exc)) from exc``, as the blob route does, is told by the
    class and the frames of its cause."""
    storage = app.state.rest.storage

    class Down:
        def __init__(self, exc) -> None:
            self.exc = exc

        async def get_async(self, _path):
            raise self.exc("the message")  # a new one each time: the heartbeat asks too

    async def elsewhere(*_a, **_k):
        await storage.head(*_a)

    def ask() -> None:
        assert client.get(f"{S}/blobs/wanted.ifc").status_code == 500

    for exc in (GenericError, GenericError, PermissionDeniedError):
        monkeypatch.setattr(storage, "_store", Down(exc))
        ask()
    # The same class from another function of ours.
    Down.head_async = Down.get_async
    monkeypatch.setattr(storage, "_store", Down(GenericError))
    monkeypatch.setattr(storage, "open_stream", elsewhere)
    ask()
    told = [(f.exc_type.rsplit(".", 1)[-1], f.frames[-1].rsplit(":", 1)[-1], f.count) for f in _waiting(app)]
    assert told == [
        ("GenericError", "open_stream", 2),
        ("PermissionDeniedError", "open_stream", 1),
        ("GenericError", "head", 1),
    ]
