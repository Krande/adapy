"""``ada build run-and-upload`` uploads what a ``script`` entrypoint produced.

A script entrypoint's artefacts are declared relative to the repository, so they are usually
outside ``--output-dir``, which is the only place the upload looks. The upload itself runs here,
against a fake storage target that records every request."""

from __future__ import annotations

import argparse
import json
import pathlib

import pytest

import ada_cli._http
from ada.build import cli

_COMMIT = "1" * 40
_PREFIX = f"https://viewer.example.org/api/scopes/project:demo/blobs/versions/main/{_COMMIT}/"


class _Response:
    status_code = 200
    text = ""


class _FakeStorage:
    """Stands in for ``ada_cli._http.Client``: keeps the body of every PUT by URL."""

    stored: dict[str, bytes] = {}

    def __init__(self, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def put(self, url, content=None, headers=None, **kw):
        assert headers["Authorization"] == "Bearer t0ken"
        type(self).stored[url] = content if isinstance(content, bytes) else content.read()
        return _Response()


@pytest.fixture
def storage(monkeypatch):
    for name in ("ADAPY_BASE_URL", "ADAPY_VIEWER_URL", "ADAPY_VIEWER_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ADAPY_API_BASE", "https://viewer.example.org")
    monkeypatch.setenv("ADAPY_API_TOKEN", "t0ken")
    monkeypatch.setattr(_FakeStorage, "stored", {})
    monkeypatch.setattr(ada_cli._http, "Client", _FakeStorage)
    return _FakeStorage.stored


def _project(tmp_path: pathlib.Path, script: str, artefacts: list[str]) -> argparse.Namespace:
    (tmp_path / "make.py").write_text(script)
    declared = ", ".join(f'"{a}"' for a in artefacts)
    cfg = tmp_path / "ada_config.toml"
    cfg.write_text(
        f'[project]\nid = "demo"\n\n[[entrypoint]]\nname = "main"\nscript = "make.py"\nartefacts = [{declared}]\n'
    )
    return argparse.Namespace(
        config=str(cfg),
        entrypoint=None,
        output_dir=str(tmp_path / ".ada-build"),
        commit=_COMMIT,
        branch="main",
        dirty=False,
    )


_WRITE = "import pathlib\nfor rel, text in {files!r}.items():\n    p = pathlib.Path(rel)\n    p.parent.mkdir(parents=True, exist_ok=True)\n    p.write_text(text)\n"


def test_script_artefacts_outside_the_output_dir_are_uploaded(tmp_path, storage, capsys):
    files = {"out/model.glb": "glb-bytes", "report.txt": "report"}
    args = _project(tmp_path, _WRITE.format(files=files), list(files))

    assert cli.cmd_run_and_upload(args) == 0

    out = capsys.readouterr().out
    assert "2 artefact(s) ready for upload." in out
    assert "2 artefact(s) uploaded." in out
    assert storage[_PREFIX + "model.glb"] == b"glb-bytes"
    assert storage[_PREFIX + "report.txt"] == b"report"
    sidecar = json.loads(storage[_PREFIX + "model.glb.build.json"])
    assert sidecar["artefact"] == "model.glb" and sidecar["entrypoint"] == "main"
    assert set(storage) == {
        _PREFIX + n for n in ("model.glb", "model.glb.build.json", "report.txt", "report.txt.build.json")
    }
    # the script's own files are left where it wrote them, with no sidecar dropped beside them
    assert (tmp_path / "out" / "model.glb").read_text() == "glb-bytes"
    assert not list(tmp_path.glob("*.build.json")) and not list((tmp_path / "out").glob("*.build.json"))


def test_artefact_already_under_the_output_dir_stays_where_it_is(tmp_path, storage):
    files = {".ada-build/custom/model.glb": "glb-bytes"}
    args = _project(tmp_path, _WRITE.format(files=files), list(files))

    assert cli.cmd_run_and_upload(args) == 0

    assert set(storage) == {_PREFIX + "model.glb", _PREFIX + "model.glb.build.json"}
    assert (tmp_path / ".ada-build" / "custom" / "model.glb.build.json").is_file()
    assert [p.name for p in (tmp_path / ".ada-build").rglob("model.glb")] == ["model.glb"]


def test_a_second_run_uploads_the_new_content(tmp_path, storage):
    args = _project(tmp_path, _WRITE.format(files={"model.glb": "first"}), ["model.glb"])
    assert cli.cmd_run(args) == 0
    (tmp_path / "make.py").write_text(_WRITE.format(files={"model.glb": "second"}))

    assert cli.cmd_run_and_upload(args) == 0

    assert storage[_PREFIX + "model.glb"] == b"second"


def test_same_file_name_from_two_folders_does_not_overwrite(tmp_path, storage):
    files = {"a/model.glb": "from-a", "b/model.glb": "from-b"}
    args = _project(tmp_path, _WRITE.format(files=files), list(files))

    assert cli.cmd_run(args) == 0

    staged = sorted(p.read_text() for p in (tmp_path / ".ada-build").rglob("model.glb"))
    assert staged == ["from-a", "from-b"]


def test_run_and_upload_fails_when_the_upload_would_miss_an_artefact(tmp_path, storage, monkeypatch, capsys):
    args = _project(tmp_path, _WRITE.format(files={"model.glb": "x"}), ["model.glb"])
    # as before the fix: the artefact and its sidecar stay outside the output dir
    monkeypatch.setattr(cli, "_stage", lambda artefact, *a, **kw: artefact, raising=False)

    assert cli.cmd_run_and_upload(args) == 1

    assert "would not be uploaded" in capsys.readouterr().err
    assert storage == {}
