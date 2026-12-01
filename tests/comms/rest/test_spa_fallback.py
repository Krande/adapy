"""The viewer's SPA fallback: client routes get the shell, missing assets do not."""

import os
import tempfile

import pytest

# The app module builds its app at import: give it local storage, as the other REST tests do.
os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-spa-"))

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest.app import _wire_spa_fallback  # noqa: E402


@pytest.fixture
def client(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>shell</title>")
    (tmp_path / "assets" / "index-abc123.js").write_text("export {};")
    (tmp_path / "favicon.svg").write_text("<svg/>")
    app = fastapi.FastAPI()
    _wire_spa_fallback(app, tmp_path)
    return TestClient(app)


def test_a_client_route_gets_the_shell_and_it_is_always_revalidated(client):
    r = client.get("/auth/callback")
    assert r.status_code == 200 and "shell" in r.text
    assert r.headers["cache-control"] == "no-cache"


def test_a_hashed_asset_is_immutable(client):
    r = client.get("/assets/index-abc123.js")
    assert r.status_code == 200
    assert "immutable" in r.headers["cache-control"]


@pytest.mark.parametrize(
    "path",
    ["/assets/index-gone.js", "/assets/style-gone.css", "/wasm/adacpp_render.js", "/lazy-gone.mjs", "/x.wasm"],
)
def test_a_missing_asset_is_a_404_not_the_shell(client, path):
    # A tab opened before a deploy asks for chunks the deploy removed: HTML in their place is
    # refused as a module ("Failed to load module script"); a 404 lets the page recover.
    assert client.get(path).status_code == 404


def test_other_files_and_the_api_behave_as_before(client):
    assert client.get("/favicon.svg").status_code == 200
    assert client.get("/api/nope").status_code == 404


# ── wheels, wasm: caching and compression ────────────────────────────────────

WASM = bytes(range(256)) * 64  # 16 KiB, compressible


@pytest.fixture
def static_client(tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html><title>shell</title>")
    (tmp_path / "wheels").mkdir()
    (tmp_path / "wasm").mkdir()
    (tmp_path / "wheels" / "adapy-1.2.3-py3-none-any.whl").write_bytes(b"PK" + b"\0" * 4000)
    (tmp_path / "wheels" / "adapy-manifest.json").write_text('{"adapy": "adapy-1.2.3-py3-none-any.whl"}' * 40)
    (tmp_path / "wasm" / "adacpp_sin.wasm").write_bytes(WASM)
    (tmp_path / "wasm" / "adacpp_sin.js").write_text("export default function f() {}\n" * 100)
    app = fastapi.FastAPI()
    _wire_spa_fallback(app, tmp_path)
    return TestClient(app)


def test_a_versioned_wheel_is_immutable_and_never_recompressed(static_client):
    r = static_client.get("/wheels/adapy-1.2.3-py3-none-any.whl", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert "immutable" in r.headers["cache-control"]
    assert "content-encoding" not in r.headers


def test_manifests_and_wasm_modules_are_revalidated(static_client):
    for path in ("/wheels/adapy-manifest.json", "/wasm/adacpp_sin.wasm", "/wasm/adacpp_sin.js"):
        r = static_client.get(path)
        assert r.headers["cache-control"] == "no-cache", path
        assert r.headers.get("etag"), path


def test_wasm_and_scripts_go_out_gzipped_to_a_client_that_takes_it(static_client):
    r = static_client.get("/wasm/adacpp_sin.wasm", headers={"Accept-Encoding": "gzip, br"})
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["content-type"] == "application/wasm"
    assert r.headers["vary"] == "Accept-Encoding"
    assert r.content == WASM  # the client inflates it
    assert int(r.headers["content-length"]) < len(WASM) // 2
    assert r.headers["etag"].endswith('-gzip"')
    # Not to a client that does not.
    plain = static_client.get("/wasm/adacpp_sin.wasm", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and plain.content == WASM
    assert plain.headers["etag"] != r.headers["etag"]


def test_a_range_request_gets_the_files_own_bytes(static_client):
    r = static_client.get("/wasm/adacpp_sin.wasm", headers={"Accept-Encoding": "gzip", "Range": "bytes=10-19"})
    assert r.status_code == 206
    assert "content-encoding" not in r.headers
    assert r.content == WASM[10:20]


def test_an_unchanged_file_is_a_304(static_client):
    for enc in ("gzip", "identity"):
        first = static_client.get("/wasm/adacpp_sin.js", headers={"Accept-Encoding": enc})
        again = static_client.get(
            "/wasm/adacpp_sin.js", headers={"Accept-Encoding": enc, "If-None-Match": first.headers["etag"]}
        )
        assert again.status_code == 304, enc
        assert again.content == b""
    # The other encoding's tag does not validate this one.
    gz = static_client.get("/wasm/adacpp_sin.js", headers={"Accept-Encoding": "gzip"})
    other = static_client.get(
        "/wasm/adacpp_sin.js", headers={"Accept-Encoding": "identity", "If-None-Match": gz.headers["etag"]}
    )
    assert other.status_code == 200
