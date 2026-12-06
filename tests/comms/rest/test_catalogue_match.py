"""``POST /api/scopes/{scope}/catalogue/match``: the request is checked, the scope's catalogue rows
are read (here: a stand-in for the database read) and matched, and the answer says how many rows it
matched against."""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

import pytest  # noqa: E402

from ada.comms.rest.routes import reference_data  # noqa: E402

ROWS = {
    "sections": [
        {"ref": "/LIB/I200", "name": "I200", "use": "section", "gtype": "BEAM",
         "section": {"type": "I", "dims": {"h": 200, "w_top": 100, "t_w": 5.6}, "units": "mm"}},
        {"ref": "/LIB/PL10", "name": "PL10", "use": "plate", "section": {"type": "PLATE", "dims": {"t": 10}, "units": "mm"}},
    ],
    "materials": [{"ref": "/MAT/S355", "name": "S355", "material": {"effective": {"grade": "S355", "sig_y": 3.55e8}}}],
}  # fmt: skip


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from ada.comms.rest.app import create_app
    from ada.comms.rest.config import AuthConfig, LocalConfig, QueueConfig, Settings

    calls: list[tuple[str, dict]] = []

    async def rows(request, scope_obj, user, what, query):
        calls.append((what, query))
        return ROWS[what]

    monkeypatch.setattr(reference_data, "catalogue_rows", rows)
    settings = Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(url=None, stream="ada", subject="ada.viewer.jobs.convert", kv_bucket="ada-viewer-jobs",
                          durable="ada-viewer-worker"),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )  # fmt: skip
    with TestClient(create_app(settings)) as c:
        c.calls = calls
        yield c


def test_references_are_matched_against_the_scopes_catalogue(client):
    body = {
        "sections": [{"key": "I200", "type": "I", "dims_mm": {"h": 200, "w_top": 100, "t_w": 5.6}},
                     {"key": "OTHER", "type": "I", "dims_mm": {"h": 400, "w_top": 180, "t_w": 9}}],
        "plates": [{"key": "PL10", "thickness_mm": 10}],
        "materials": [{"key": "S355", "sig_y": 3.55e8}],
        "collection": "Lib",
    }  # fmt: skip
    r = client.post("/api/scopes/shared/catalogue/match", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["resolved"], out["total"]) == (3, 4)
    assert out["catalogue"] == {"sections": 2, "materials": 1}
    by = {(x["kind"], x["key"]): x for x in out["results"]}
    assert by["section", "I200"]["chosen"]["source"] == "name"
    assert by["section", "OTHER"]["chosen"] is None and by["section", "OTHER"]["alternatives"][0]["ref"] == "/LIB/I200"
    assert by["plate", "PL10"]["chosen"]["ref"] == "/LIB/PL10"
    assert [w for w, _ in client.calls] == ["sections", "materials"]
    assert client.calls[0][1]["collection"] == "lib", "the catalogue read is narrowed as the GET routes narrow it"


def test_only_the_kinds_asked_for_are_read(client):
    r = client.post("/api/scopes/shared/catalogue/match", json={"materials": [{"key": "S355"}]})
    assert r.status_code == 200 and [w for w, _ in client.calls] == ["materials"]


@pytest.mark.parametrize(
    "body, detail",
    [
        ([1, 2], "JSON object"),
        ({"sections": [{"type": "I"}]}, "'sections' must be a list"),
        ({"plates": "PL10"}, "'plates' must be a list"),
        ({"materials": [{"key": "S"}], "options": {"dim_tol_mm": -1}}, "must not be negative"),
    ],
)
def test_bad_requests_are_refused_by_name(client, body, detail):
    r = client.post("/api/scopes/shared/catalogue/match", json=body)
    assert r.status_code == 400 and detail in r.json()["detail"]
