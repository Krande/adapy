"""``ada files`` percent-encodes the scope and blob key it puts in a URL path.

A key with a space, ``#``, ``?``, ``%`` or non-ASCII text must reach the server as that key: not cut
at ``#`` / ``?``, not decoded twice at ``%``. A ``.`` / ``..`` segment is refused before any request,
since URL normalisation (here or in a proxy) would point it at another key.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import pytest

from ada_cli.main import main

SCOPE = "project:demo"

KEYS = [
    "dir with space/model file.ifc",
    "a#b/c.bin",
    "what?x=1.bin",
    "100%/50%20off.bin",
    "modèl/日本語 ✓.glb",
]


class _FakeViewer:
    """Answers the blob routes for any key and records each request's raw (still-encoded) path.

    Presign requests get 503, so download and upload take the ``/blobs/{key}`` route.
    """

    def __init__(self, files: list[str] | None = None) -> None:
        self.raw_paths: list[tuple[str, str]] = []
        self.bodies: dict[str, bytes] = {}
        self.files = files or []
        viewer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                viewer.raw_paths.append((self.command, self.path))
                path = urlsplit(self.path).path  # a query or fragment would be split off here
                if path.endswith(("/download-url", "/upload-url")):
                    return self._reply(503, b'{"detail":"no presign"}')
                if path.endswith("/files"):
                    files = [{"key": k, "size": 1} for k in viewer.files]
                    return self._reply(200, json.dumps({"files": files}).encode())
                if "/blobs/" in path:
                    key = unquote(path.split("/blobs/", 1)[1])
                    if self.command == "PUT":
                        viewer.bodies[key] = body
                    elif self.command == "GET":
                        return self._reply(200, viewer.bodies.get(key, b"payload"))
                    return self._reply(200, b"{}")
                return self._reply(404, b'{"detail":"no route"}')

            do_GET = do_POST = do_PUT = do_DELETE = _handle

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def blob_paths(self, method: str) -> list[str]:
        return [p for m, p in self.raw_paths if m == method and "/blobs/" in p]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def viewer(monkeypatch, tmp_path):
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("ADAPY_BASE_URL", "ADAPY_VIEWER_URL", "ADAPY_VIEWER_TOKEN", "ADAPY_VIEWER_SCOPE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # no .env picked up
    srv = _FakeViewer()
    monkeypatch.setenv("ADAPY_API_BASE", srv.url)
    monkeypatch.setenv("ADAPY_API_TOKEN", "tok")
    monkeypatch.setenv("ADAPY_API_SCOPE", SCOPE)
    yield srv
    srv.close()


def _blob_key(raw_path: str) -> str:
    """The key the server sees: everything after ``/blobs/`` up to a query or fragment, decoded once."""
    return unquote(urlsplit(raw_path).path.split("/blobs/", 1)[1])


@pytest.mark.parametrize("key", KEYS)
def test_upload_download_delete_send_the_key_intact(viewer, tmp_path, key):
    src = tmp_path / "src.bin"
    src.write_bytes(b"hello")

    assert main(["files", "upload", str(src), key]) == 0
    assert main(["files", "download", key, str(tmp_path / "out.bin")]) == 0
    assert main(["files", "delete", "--yes", key]) == 0

    for method in ("PUT", "GET", "DELETE"):
        (raw,) = viewer.blob_paths(method)
        assert raw.startswith("/api/scopes/project:demo/blobs/")
        assert "?" not in raw and "#" not in raw and " " not in raw and raw.isascii()
        assert _blob_key(raw) == key
    assert viewer.bodies[key] == b"hello"
    assert (tmp_path / "out.bin").read_bytes() == b"hello"


@pytest.mark.parametrize("key", KEYS)
def test_via_api_flags_send_the_key_intact(viewer, tmp_path, key):
    src = tmp_path / "src.bin"
    src.write_bytes(b"x")
    assert main(["files", "upload", "--via-api", str(src), key]) == 0
    assert main(["files", "download", "--via-api", key, str(tmp_path / "o.bin")]) == 0
    assert [_blob_key(p) for p in viewer.blob_paths("PUT") + viewer.blob_paths("GET")] == [key, key]
    assert not any("-url" in p for _, p in viewer.raw_paths)  # presign skipped


def test_delete_by_prefix_quotes_listed_keys(viewer):
    viewer.files = ["p/a b.bin", "p/c#d.bin", "p/e?f.bin", "other.bin"]
    assert main(["files", "delete", "--yes", "--prefix", "p/"]) == 0
    assert sorted(_blob_key(p) for p in viewer.blob_paths("DELETE")) == ["p/a b.bin", "p/c#d.bin", "p/e?f.bin"]


def test_scope_is_one_encoded_segment(viewer, monkeypatch, capsys):
    monkeypatch.setenv("ADAPY_API_SCOPE", "project:a b/c?d")
    assert main(["files", "list"]) == 0
    ((_, raw),) = viewer.raw_paths
    assert raw == "/api/scopes/project:a%20b%2Fc%3Fd/files"


BAD_KEYS = ["../other.bin", "a/../../b.bin", "a/./b.bin", "a/..", "."]


@pytest.mark.parametrize("key", BAD_KEYS)
def test_dot_segments_are_refused_before_any_request(viewer, tmp_path, capsys, key):
    src = tmp_path / "src.bin"
    src.write_bytes(b"x")
    assert main(["files", "upload", str(src), key]) == 2
    assert main(["files", "upload", "--via-api", str(src), key]) == 2
    assert main(["files", "download", key, str(tmp_path / "o.bin")]) == 2
    assert main(["files", "delete", "--yes", "ok.bin", key]) == 2
    assert viewer.raw_paths == []
    assert "'..' path segments" in capsys.readouterr().err


def test_dots_inside_a_segment_are_fine(viewer, tmp_path):
    src = tmp_path / "src.bin"
    src.write_bytes(b"x")
    assert main(["files", "upload", str(src), "a..b/..c/d...ifc"]) == 0
    (raw,) = viewer.blob_paths("PUT")
    assert _blob_key(raw) == "a..b/..c/d...ifc"


def test_delete_by_prefix_skips_a_listed_dot_segment_key(viewer, capsys):
    viewer.files = ["p/ok.bin", "p/../escape.bin"]
    assert main(["files", "delete", "--yes", "--prefix", "p/"]) == 1
    assert [_blob_key(p) for p in viewer.blob_paths("DELETE")] == ["p/ok.bin"]
    assert "delete skipped" in capsys.readouterr().err
