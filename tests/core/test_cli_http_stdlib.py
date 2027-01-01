"""The CLI's remote commands run on the standard library: no httpx (the conda ada-py has none).

``ada files``, ``ada build upload`` and the ``ada viewer`` remote transport are driven against a
local ``http.server`` with ``httpx`` made unimportable: uploads stream the file (never read whole)
with an explicit Content-Length, downloads stream to disk (gzip bodies decoded), error statuses keep
their messages and exit codes, and redirects are not followed.
"""

from __future__ import annotations

import gzip
import json
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

_http = pytest.importorskip("ada_cli._http")  # not beside the packaged tests

from ada_cli import viewer as cli_viewer  # noqa: E402
from ada_cli.main import main  # noqa: E402

SCOPE = "project:demo"


class _Server:
    """Routes ``(method, path)`` to a ``(status, headers, body)`` and records every request."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], tuple[int, dict, bytes]] = {}
        self.requests: list[dict] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                server.requests.append(
                    {"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body}
                )
                status, headers, payload = server.routes.get(
                    (self.command, self.path.split("?")[0]), (404, {}, b'{"detail":"no route"}')
                )
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = _handle

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def json(self, method: str, path: str, obj, status: int = 200) -> None:
        self.routes[(method, path)] = (status, {"Content-Type": "application/json"}, json.dumps(obj).encode())

    def raw(self, method: str, path: str, body: bytes, status: int = 200, headers: dict | None = None) -> None:
        self.routes[(method, path)] = (status, headers or {}, body)

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setitem(__import__("sys").modules, "httpx", None)  # `import httpx` -> ImportError
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("ADAPY_BASE_URL", "ADAPY_VIEWER_URL", "ADAPY_VIEWER_TOKEN", "ADAPY_VIEWER_SCOPE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # no .env picked up
    srv = _Server()
    monkeypatch.setenv("ADAPY_API_BASE", srv.url)
    monkeypatch.setenv("ADAPY_API_TOKEN", "tok")
    monkeypatch.setenv("ADAPY_API_SCOPE", SCOPE)
    yield srv
    srv.close()


@pytest.fixture
def file_bodies(monkeypatch):
    """Every file object a request streamed, and the size of each block read from it."""
    seen: list[dict] = []
    real_init, real_read = _http._FileBody.__init__, _http._FileBody.read

    def init(self, fh):
        real_init(self, fh)
        self._rec = {"fh": fh, "reads": []}
        seen.append(self._rec)

    def read(self, size=-1):
        block = real_read(self, size)
        self._rec["reads"].append(len(block))
        return block

    monkeypatch.setattr(_http._FileBody, "__init__", init)
    monkeypatch.setattr(_http._FileBody, "read", read)
    return seen


def _assert_streamed(rec: dict, size: int) -> None:
    assert hasattr(rec["fh"], "read") and not isinstance(rec["fh"], (bytes, bytearray))
    assert sum(rec["reads"]) == size
    assert max(rec["reads"]) <= _http.CHUNK_SIZE < size  # several blocks: never the whole file at once


def _big_file(path: pathlib.Path, size: int = 3 * _http.CHUNK_SIZE + 123) -> bytes:
    data = bytes(range(256)) * (size // 256) + b"x" * (size % 256)
    path.write_bytes(data)
    return data


# ── ada files ────────────────────────────────────────────────────────────────────────────────────


def test_files_list(server, capsys):
    server.json(
        "GET", f"/api/scopes/{SCOPE}/files", {"files": [{"key": "b.ifc", "size": 2}, {"key": "a.glb", "size": 1}]}
    )
    assert main(["files", "list", "--long"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[-1] for line in out] == ["a.glb", "b.ifc"]
    assert server.requests[0]["headers"]["Authorization"] == "Bearer tok"


def test_files_list_error_status_keeps_message_and_exit_code(server, capsys):
    server.raw("GET", f"/api/scopes/{SCOPE}/files", b"boom", status=500)
    assert main(["files", "list"]) == 1
    assert "list failed: 500 boom" in capsys.readouterr().err


def test_files_download_presigned_streams_and_decodes_gzip(server, tmp_path, capsys):
    data = _big_file(tmp_path / "src.bin")
    server.json("POST", f"/api/scopes/{SCOPE}/download-url", {"url": f"{server.url}/s3/obj", "size": len(data)})
    server.raw("GET", "/s3/obj", gzip.compress(data), headers={"Content-Encoding": "gzip"})
    dest = tmp_path / "out.bin"
    assert main(["files", "download", "model.bin", str(dest)]) == 0
    assert dest.read_bytes() == data
    presign, get = server.requests
    assert json.loads(presign["body"]) == {"key": "model.bin"}
    assert presign["headers"]["Content-Type"] == "application/json"
    assert "Authorization" not in get["headers"]  # SigV4: no unsigned Authorization on the signed URL
    assert "warning" not in capsys.readouterr().err


def test_files_download_503_falls_back_to_the_api(server, tmp_path):
    server.raw("POST", f"/api/scopes/{SCOPE}/download-url", b"", status=503)
    server.raw("GET", f"/api/scopes/{SCOPE}/blobs/model.bin", b"payload")
    dest = tmp_path / "m.bin"
    assert main(["files", "download", "model.bin", str(dest)]) == 0
    assert dest.read_bytes() == b"payload"
    assert server.requests[-1]["headers"]["Authorization"] == "Bearer tok"


@pytest.mark.parametrize(
    "status, body, message",
    [(404, b"", "not found: model.bin"), (403, b"denied", "download-url failed: 403 denied")],
)
def test_files_download_error_statuses(server, tmp_path, capsys, status, body, message):
    server.raw("POST", f"/api/scopes/{SCOPE}/download-url", body, status=status)
    assert main(["files", "download", "model.bin", str(tmp_path / "m.bin")]) == 1
    assert message in capsys.readouterr().err


def test_files_download_redirect_is_not_followed(server, tmp_path, capsys):
    # As with httpx's default: a 3xx is not followed (and is not an error status).
    server.json("POST", f"/api/scopes/{SCOPE}/download-url", {"url": f"{server.url}/s3/moved"})
    server.raw("GET", "/s3/moved", b"", status=302, headers={"Location": f"{server.url}/s3/elsewhere"})
    assert main(["files", "download", "model.bin", str(tmp_path / "m.bin")]) == 0
    assert [r["path"] for r in server.requests] == [f"/api/scopes/{SCOPE}/download-url", "/s3/moved"]


def test_files_upload_presigned_streams_the_file(server, tmp_path, file_bodies, capsys):
    src = tmp_path / "blob.bin"
    data = _big_file(src)
    server.json("POST", f"/api/scopes/{SCOPE}/upload-url", {"url": f"{server.url}/s3/put"})
    server.raw("PUT", "/s3/put", b"")
    server.json("POST", f"/api/scopes/{SCOPE}/upload-complete", {"size": len(data)})
    assert main(["files", "upload", str(src)]) == 0
    put = server.requests[1]
    assert put["body"] == data
    assert put["headers"]["Content-Length"] == str(len(data))
    assert "Transfer-Encoding" not in put["headers"]
    assert "Content-Type" not in put["headers"]  # nothing urllib-invented stored on the object
    assert "Authorization" not in put["headers"]
    _assert_streamed(file_bodies[0], len(data))
    assert f"uploaded {src} -> {SCOPE}/blob.bin ({len(data)} bytes)" in capsys.readouterr().out


def test_files_upload_presigned_gzips_compressible_types(server, tmp_path):
    src = tmp_path / "model.ifc"
    src.write_text("ISO-10303-21;\n" * 1000)
    server.json("POST", f"/api/scopes/{SCOPE}/upload-url", {"url": f"{server.url}/s3/put"})
    server.raw("PUT", "/s3/put", b"")
    server.json("POST", f"/api/scopes/{SCOPE}/upload-complete", {})
    assert main(["files", "upload", str(src)]) == 0
    put = server.requests[1]
    assert put["headers"]["Content-Encoding"] == "gzip"
    assert gzip.decompress(put["body"]) == src.read_bytes()


def test_files_upload_via_api_streams_with_auth(server, tmp_path, file_bodies):
    src = tmp_path / "blob.bin"
    data = _big_file(src)
    server.raw("PUT", f"/api/scopes/{SCOPE}/blobs/blob.bin", b"{}")
    assert main(["files", "upload", str(src), "--via-api"]) == 0
    put = server.requests[0]
    assert put["body"] == data and put["headers"]["Authorization"] == "Bearer tok"
    _assert_streamed(file_bodies[0], len(data))


@pytest.mark.parametrize(
    "route, message",
    [
        (("POST", f"/api/scopes/{SCOPE}/upload-url"), "upload-url failed: 403 nope"),
        (("PUT", "/s3/put"), "presigned PUT failed: 403 nope"),
        (("POST", f"/api/scopes/{SCOPE}/upload-complete"), "upload-complete failed: 403 nope"),
    ],
)
def test_files_upload_error_statuses(server, tmp_path, capsys, route, message):
    src = tmp_path / "blob.bin"
    src.write_bytes(b"abc")
    server.json("POST", f"/api/scopes/{SCOPE}/upload-url", {"url": f"{server.url}/s3/put"})
    server.raw("PUT", "/s3/put", b"")
    server.json("POST", f"/api/scopes/{SCOPE}/upload-complete", {})
    server.raw(*route, b"nope", status=403)
    assert main(["files", "upload", str(src)]) == 1
    assert message in capsys.readouterr().err


REFUSED = {"detail": "blob.bin is stored already. Store it under another name.", "code": "file_not_yours"}


@pytest.mark.parametrize("asked", ["upload-url", "upload-complete"])
def test_files_upload_tells_a_refusal_in_its_own_words(server, tmp_path, capsys, asked):
    src = tmp_path / "blob.bin"
    src.write_bytes(b"abc")
    server.json("POST", f"/api/scopes/{SCOPE}/upload-url", {"url": f"{server.url}/s3/put"})
    server.raw("PUT", "/s3/put", b"")
    server.json("POST", f"/api/scopes/{SCOPE}/{asked}", REFUSED, status=409)
    assert main(["files", "upload", str(src)]) == 1
    err = capsys.readouterr().err
    assert f"{asked} failed: 409 {REFUSED['detail']}\n" in err
    assert ("sent again" in err) == (asked == "upload-complete")


def test_files_upload_via_api_tells_a_refusal_in_its_own_words(server, tmp_path, capsys):
    src = tmp_path / "blob.bin"
    src.write_bytes(b"abc")
    server.json("POST", f"/api/scopes/{SCOPE}/upload-url", {}, status=503)
    server.json("PUT", f"/api/scopes/{SCOPE}/blobs/blob.bin", REFUSED, status=409)
    assert main(["files", "upload", str(src)]) == 1
    assert f"upload failed: 409 {REFUSED['detail']}\n" in capsys.readouterr().err


@pytest.mark.parametrize(
    "body, text",
    [
        ('{"detail": "a sentence"}', "a sentence"),
        ('{"detail": {"code": "x", "message": "a sentence"}}', "a sentence"),
        ('{"detail": [{"loc": ["body"]}]}', '{"detail": [{"loc": ["body"]}]}'),
        ('{"detail": ""}', '{"detail": ""}'),
        ("[1]", "[1]"),
        ("<html>", "<html>"),
        ("", ""),
    ],
)
def test_error_text_is_the_sentence_or_the_body(body, text):
    assert _http.error_text(body) == text


def test_files_delete(server, capsys):
    server.raw("DELETE", f"/api/scopes/{SCOPE}/blobs/a.glb", b"")
    server.raw("DELETE", f"/api/scopes/{SCOPE}/blobs/b.glb", b"gone", status=410)
    assert main(["files", "delete", "a.glb", "b.glb", "--yes"]) == 1
    captured = capsys.readouterr()
    assert "deleted a.glb" in captured.out
    assert "delete failed: b.glb: 410 gone" in captured.err


def test_a_refused_connection_is_a_failed_operation(server, monkeypatch):
    monkeypatch.setenv("ADAPY_API_BASE", "http://127.0.0.1:1")
    with pytest.raises(OSError):  # uncaught -> exit 1, as httpx's ConnectError was
        main(["files", "list"])


# ── ada build upload ─────────────────────────────────────────────────────────────────────────────


def _build_output(tmp_path: pathlib.Path) -> tuple[pathlib.Path, bytes]:
    out = tmp_path / "out"
    out.mkdir()
    data = _big_file(out / "model.glb")
    meta = {"artefact": "model.glb", "git": {"branch": "feat/x", "commit": "abc123"}}
    (out / "model.glb.build.json").write_text(json.dumps(meta))
    return out, data


def test_build_upload_streams_direct_and_presigned(server, tmp_path, monkeypatch, file_bodies):
    from ada.build import _upload

    # The artefact above the direct-PUT threshold takes the presigned flow; the sidecar goes direct.
    monkeypatch.setattr(_upload, "_DIRECT_PUT_THRESHOLD_BYTES", 1024 * 1024)
    out, data = _build_output(tmp_path)
    key = "versions/feat__x/abc123/model.glb"
    scope = "/api/scopes/project:demo"
    server.json("POST", f"{scope}/upload-url", {"url": f"{server.url}/s3/put"})
    server.raw("PUT", "/s3/put", b"")
    server.json("POST", f"{scope}/upload-complete", {})
    server.raw("PUT", f"{scope}/blobs/{key}.build.json", b"{}")

    cfg = _upload.UploadConfig.from_env()
    assert _upload.upload_output_dir(out, "demo", cfg) == 1

    by_path = {(r["method"], r["path"]): r for r in server.requests}
    put = by_path[("PUT", "/s3/put")]
    assert put["body"] == data and put["headers"]["Content-Length"] == str(len(data))
    assert "Authorization" not in put["headers"] and "Transfer-Encoding" not in put["headers"]
    _assert_streamed(file_bodies[0], len(data))
    assert json.loads(by_path[("POST", f"{scope}/upload-url")]["body"]) == {"key": key}
    sidecar = by_path[("PUT", f"{scope}/blobs/{key}.build.json")]
    assert sidecar["headers"]["Authorization"] == "Bearer tok"
    assert sidecar["headers"]["Content-Type"] == "application/json"
    assert json.loads(sidecar["body"])["artefact"] == "model.glb"


def test_build_upload_error_status_raises_as_before(server, tmp_path):
    from ada.build import _upload

    out, _ = _build_output(tmp_path)
    server.raw("PUT", "/api/scopes/project:demo/blobs/versions/feat__x/abc123/model.glb", b"too big", status=413)
    with pytest.raises(RuntimeError, match="upload failed for versions/feat__x/abc123/model.glb: 413 too big"):
        _upload.upload_output_dir(out, "demo", _upload.UploadConfig.from_env())


def test_build_upload_tells_a_refusal_in_its_own_words(server, tmp_path):
    from ada.build import _upload

    out, _ = _build_output(tmp_path)
    server.json("PUT", "/api/scopes/project:demo/blobs/versions/feat__x/abc123/model.glb", REFUSED, status=409)
    with pytest.raises(RuntimeError, match=f"model.glb: 409 {REFUSED['detail']}$"):
        _upload.upload_output_dir(out, "demo", _upload.UploadConfig.from_env())


# ── ada viewer (remote transport) ────────────────────────────────────────────────────────────────


def test_viewer_remote_uses_the_stdlib_client(server, monkeypatch, capsys):
    monkeypatch.setattr(cli_viewer, "HTTP_FACTORY", None)
    server.json("GET", "/api/viewer/sessions", {"sessions": [{"session_id": "s1", "client": {"title": "tab"}}]})
    assert main(["viewer", "sessions", "--via", "remote", "--url", server.url]) == 0
    assert "s1  tab" in capsys.readouterr().out
    assert server.requests[0]["headers"]["Authorization"] == "Bearer tok"


def test_viewer_remote_query_params_and_error_detail(server, monkeypatch, capsys):
    monkeypatch.setattr(cli_viewer, "HTTP_FACTORY", None)
    server.json("GET", f"/api/scopes/{SCOPE}/clash-contacts/joints", {"detail": "no such run"}, status=404)
    assert main(["viewer", "joints", "--via", "remote", "--url", server.url, "--run", "latest"]) == 1
    assert "ada viewer: 404: no such run" in capsys.readouterr().err
    assert "key=latest" in server.requests[0]["path"]


def test_viewer_remote_post_json(server):
    server.json("POST", "/api/viewer/commands", {"ok": True})
    viewer = cli_viewer.RemoteViewer(server.url, "tok", _http.Client())
    assert viewer.send({"command": "clear_selection"}, "s1", 2.0) == {"ok": True}
    assert json.loads(server.requests[0]["body"]) == {"command": "clear_selection", "wait_s": 2.0, "session_id": "s1"}


def test_viewer_http_factory_fake_still_injects(monkeypatch, capsys):
    monkeypatch.setitem(__import__("sys").modules, "httpx", None)
    calls = []

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"sessions": []}

    class Fake:
        def request(self, method, url, *, headers, timeout, **kw):
            calls.append((method, url, headers, kw))
            return Resp()

    monkeypatch.setattr(cli_viewer, "HTTP_FACTORY", lambda: Fake())
    assert main(["viewer", "sessions", "--via", "remote", "--url", "http://viewer.invalid", "--token", "t"]) == 0
    assert calls == [("GET", "http://viewer.invalid/api/viewer/sessions", {"Authorization": "Bearer t"}, {})]


def test_query_params_encode_like_httpx():
    url = _http._with_params("http://h/p?a=1", {"b": True, "c": None, "d": [1, 2], "e": "x y"})
    assert url == "http://h/p?a=1&b=true&c=&d=1&d=2&e=x+y"


def test_build_upload_strips_the_remote_url_of_an_older_sidecar(server, tmp_path):
    """Sidecars written while adapy still ran git carried the clone URL, credentials included."""
    from ada.build import _upload

    out = tmp_path / "out"
    out.mkdir()
    (out / "model.glb").write_bytes(b"glb")
    meta = {
        "schema_version": 1,
        "artefact": "model.glb",
        "git": {
            "branch": "feat/x",
            "commit": "abc123",
            "author": "dev@example.com",
            "remote_url": "https://ci:s3cr3t@git.example.com/org/repo.git",
            "is_dirty": False,
        },
    }
    (out / "model.glb.build.json").write_text(json.dumps(meta))
    key = "versions/feat__x/abc123/model.glb"
    scope = "/api/scopes/project:demo"
    server.raw("PUT", f"{scope}/blobs/{key}", b"")
    server.raw("PUT", f"{scope}/blobs/{key}.build.json", b"{}")

    assert _upload.upload_output_dir(out, "demo", _upload.UploadConfig.from_env()) == 1

    by_path = {(r["method"], r["path"]): r for r in server.requests}
    body = by_path[("PUT", f"{scope}/blobs/{key}.build.json")]["body"]
    assert b"s3cr3t" not in body and b"remote_url" not in body
    sent = json.loads(body)
    assert sent["git"] == {"branch": "feat/x", "commit": "abc123", "author": "dev@example.com", "is_dirty": False}
    # The local file is left as it was.
    assert "remote_url" in json.loads((out / "model.glb.build.json").read_text())["git"]


def test_build_upload_percent_encodes_the_blob_key(server, tmp_path):
    """A space or '#' in a branch/artefact name must stay in the key, not cut the URL short."""
    from ada.build import _upload

    out = tmp_path / "out"
    out.mkdir()
    (out / "a b#1.glb").write_bytes(b"glb")
    meta = {"artefact": "a b#1.glb", "git": {"branch": "feat/x y#2", "commit": "abc123"}}
    (out / "a b#1.glb.build.json").write_text(json.dumps(meta))
    encoded = "versions/feat__x%20y%232/abc123/a%20b%231.glb"
    scope = "/api/scopes/project:demo"
    server.raw("PUT", f"{scope}/blobs/{encoded}", b"")
    server.raw("PUT", f"{scope}/blobs/{encoded}.build.json", b"{}")

    assert _upload.upload_output_dir(out, "demo", _upload.UploadConfig.from_env()) == 1

    assert sorted(r["path"] for r in server.requests) == [
        f"{scope}/blobs/{encoded}",
        f"{scope}/blobs/{encoded}.build.json",
    ]


def test_build_upload_quotes_the_scope_and_refuses_dot_segments():
    from ada.build import _upload

    cfg = _upload.UploadConfig(base_url="http://h", token="t")
    assert _upload._blob_url(cfg, "my proj", "versions/m/c/x.glb") == (
        "http://h/api/scopes/project:my%20proj/blobs/versions/m/c/x.glb"
    )
    for key in ("versions/../c/x.glb", "versions/./c/x.glb", "versions/m/c/.."):
        with pytest.raises(ValueError):
            _upload._blob_url(cfg, "demo", key)
