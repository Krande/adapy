"""The source archive is attached to its release once, and never changed after that.

Runs scripts/packaging/attach_archive.py against a server on this machine in place of GitHub's.
"""

from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import pathlib
import re
import threading
import urllib.parse

import pytest

_SCRIPT = pathlib.Path(__file__).parents[3] / "scripts" / "packaging" / "attach_archive.py"
if not _SCRIPT.is_file():
    pytest.skip("no repo tree (sdist/wheel test env)", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("attach_archive", _SCRIPT)
attach_archive = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(attach_archive)

TAG = "v1.2.3"
NAME = "adapy-1.2.3-with-viewer.tar.gz"
DATA = b"the archive"
SHA = hashlib.sha256(DATA).hexdigest()
SUM = f"{SHA}  {NAME}\n".encode()


class _GitHub(http.server.BaseHTTPRequestHandler):
    def _answer(self, code: int, body: bytes | dict | list = b"") -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _asset(self, number: int) -> dict:
        name, data, state = self.server.assets[number]
        asset = {"id": number, "name": name, "state": state, "browser_download_url": f"{self.server.url}/get/{number}"}
        if self.server.digests:
            asset["digest"] = f"sha256:{hashlib.sha256(data).hexdigest()}"
        return asset

    def _handle(self) -> None:
        server, method = self.server, self.command
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path, _, query = self.path.partition("?")
        if method != "GET":
            server.writes.append(f"{method} {path}")
        if path.startswith("/get/"):
            assert self.headers["Authorization"] is None  # it leads on to another host
            self._answer(200, server.assets[int(path.rsplit("/", 1)[1])][1])
            return
        assert self.headers["Authorization"] == "Bearer t0ken"
        if server.faults:
            fault = server.faults.pop(0)
            if fault:
                self._answer(fault)
                return
        if path == f"/repos/o/r/releases/tags/{TAG}":
            server.asked += 1
            upload = f"{server.url}/upload/7/assets{{?name,label}}"
            found = server.asked > server.release_after
            self._answer(200 if found else 404, {"id": 7, "tag_name": TAG, "upload_url": upload} if found else {})
        elif path == "/repos/o/r/releases/7/assets":
            self._answer(200, [self._asset(number) for number in server.assets])
        elif method == "DELETE" and (match := re.fullmatch(r"/repos/o/r/releases/assets/(\d+)", path)):
            del server.assets[int(match[1])]
            self._answer(204)
        elif method == "POST" and path == "/upload/7/assets":
            name = urllib.parse.parse_qs(query)["name"][0]
            if name in [asset[0] for asset in server.assets.values()]:
                self._answer(422, {"message": "already_exists"})
                return
            number = len(server.writes) + 100
            broken = server.broken_uploads > 0
            server.broken_uploads -= broken
            server.assets[number] = (name, body, "starter" if broken else "uploaded")
            self._answer(502) if broken else self._answer(201, self._asset(number))
        else:
            self._answer(400)

    do_GET = do_POST = do_DELETE = _handle

    def log_message(self, *args):
        pass


@pytest.fixture
def github(monkeypatch):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _GitHub)
    server.url = f"http://127.0.0.1:{server.server_port}"
    server.assets, server.writes, server.faults = {}, [], []
    server.asked, server.release_after, server.broken_uploads, server.digests = 0, 0, 0, True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    for name, value in {
        "GITHUB_API_URL": server.url,
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_TOKEN": "t0ken",
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(attach_archive, "WAIT_DELAY_S", 0)
    monkeypatch.setattr(attach_archive, "RETRY_DELAY_S", 0)
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def run(tmp_path):
    def run(data: bytes = DATA, sha: str | None = None, name: str = NAME, tag: str = TAG) -> int:
        (tmp_path / name).write_bytes(data)
        sha = sha or hashlib.sha256(data).hexdigest()
        return attach_archive.main([str(tmp_path / name), "--tag", tag, "--sha256", sha])

    return run


def _attached(github) -> dict[str, bytes]:
    return {name: data for name, data, state in github.assets.values() if state == "uploaded"}


def test_the_archive_and_then_its_checksum_are_attached(github, run, capsys):
    assert run() == 0
    assert list(_attached(github).items()) == [(NAME, DATA), (f"{NAME}.sha256", SUM)]
    assert SHA in capsys.readouterr().out


@pytest.mark.parametrize("digests", [True, False])
def test_running_again_with_the_same_bytes_changes_nothing(github, run, digests):
    github.digests = digests
    run()
    before = list(github.writes)
    assert run() == 0
    assert github.writes == before


@pytest.mark.parametrize("digests", [True, False])
def test_other_bytes_stop_and_replace_nothing(github, run, digests):
    github.digests = digests
    run()
    before, writes = dict(github.assets), list(github.writes)
    with pytest.raises(SystemExit, match="other bytes.*not replaced"):
        run(b"another build")
    assert github.assets == before and github.writes == writes


def test_a_release_that_comes_later_is_waited_for(github, run):
    github.release_after = 3
    assert run() == 0
    assert NAME in _attached(github)


def test_a_release_that_never_comes_is_an_error_that_says_what_to_do(github, run):
    github.release_after = 10**6
    with pytest.raises(SystemExit, match="no GitHub release.*gh release create v1.2.3"):
        run()
    assert github.asked == attach_archive.WAIT_ATTEMPTS and not github.writes


def test_an_upload_that_broke_off_is_done_again(github, run):
    github.broken_uploads = 2
    assert run() == 0
    assert _attached(github) == {NAME: DATA, f"{NAME}.sha256": SUM}
    assert len(github.assets) == 2


def test_an_answer_that_fails_for_a_moment_is_asked_for_again(github, run):
    github.faults = [502, 0, 503, 0, 500]
    assert run() == 0
    assert _attached(github) == {NAME: DATA, f"{NAME}.sha256": SUM}


def test_uploads_that_keep_failing_are_an_error(github, run):
    github.broken_uploads = 100
    with pytest.raises(SystemExit, match="could not be attached"):
        run()


@pytest.mark.parametrize(
    "wrong",
    [
        {"sha": "0" * 64},
        {"name": "adapy-1.2.4-with-viewer.tar.gz"},
        {"name": "adapy-1.2.30-with-viewer.tar.gz"},
        {"name": "adapy-11.2.3-with-viewer.tar.gz"},
        {"name": "adapy-1.2.3.tar.gz"},
        {"tag": "v"},
    ],
)
def test_a_file_that_is_not_the_one_that_was_built_is_not_attached(github, run, wrong):
    with pytest.raises(SystemExit, match="reported|not the archive of"):
        run(**wrong)
    assert not github.asked and not github.writes
