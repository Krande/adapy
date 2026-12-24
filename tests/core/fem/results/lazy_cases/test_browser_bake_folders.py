"""Every run of the browser's dispatcher (``ada.cadit.wasm_convert``) writes into a folder of its own.

Two runs at the same time never read or delete each other's files, and no run leaves a folder
behind, whether it succeeds or fails (under Pyodide the file system is memory).

The overlap is forced, not left to luck: each of the two runs waits, with its output written and
not yet read, until the other one is there too.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import tempfile
import threading
import zipfile

import pytest

from ada.cadit import wasm_convert


class _Fetcher:
    def __init__(self, path: pathlib.Path) -> None:
        self._data = path.read_bytes()

    def size(self) -> int:
        return len(self._data)

    def fetch(self, offset: int, length: int) -> bytes:
        return self._data[offset : offset + length]

    def close(self) -> None:
        pass


class _PathSink:
    """An ``upload`` that takes paths, as the browser worker's does."""

    takes_path = True

    def __init__(self, fail_at: int | None = None) -> None:
        self.files: dict[str, bytes] = {}
        self.folders: set[pathlib.Path] = set()
        self.fail_at = fail_at

    def __call__(self, name: str, path: str) -> None:
        self.folders.add(pathlib.Path(path).parent)
        if len(self.files) == self.fail_at:
            raise OSError("upload refused")
        self.files[name] = pathlib.Path(path).read_bytes()


def _side_by_side(run, meet: threading.Barrier) -> dict:
    """``{key: run(key)}`` of the keys "a" and "b", each on a thread of its own."""
    out, errors = {}, []

    def work(key):
        try:
            out[key] = run(key)
        except BaseException as exc:  # noqa: BLE001 - raised again on the test's thread
            errors.append(exc)
            meet.abort()

    threads = [threading.Thread(target=work, args=(key,)) for key in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    # The run that failed first, not the broken barrier it left the other one with.
    errors.sort(key=lambda exc: isinstance(exc, threading.BrokenBarrierError))
    if errors:
        raise errors[0]
    return out


@pytest.fixture
def scratch(tmp_path, monkeypatch) -> pathlib.Path:
    """The temporary directory of this test alone."""
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.mark.parametrize("streamed", [True, False], ids=["run_stream", "run"])
def test_two_bakes_at_the_same_time_each_zip_their_own_files(synthetic_deck, monkeypatch, scratch, streamed):
    deck = synthetic_deck.deck.path
    meet = threading.Barrier(2, timeout=120)
    zip_bake_dir = wasm_convert._zip_bake_dir

    def zip_once_both_are_written(out_dir):
        meet.wait()
        return zip_bake_dir(out_dir)

    monkeypatch.setattr(wasm_convert, "_zip_bake_dir", zip_once_both_are_written)

    def bake(key):
        if streamed:
            return wasm_convert.run_stream("fea", "sin", "glb", _Fetcher(deck), src_key=f"{key}.sin")
        return wasm_convert.run("fea", "sin", "glb", str(deck), src_key=f"{key}.sin")

    out = _side_by_side(bake, meet)

    for key, data in out.items():
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            assert json.loads(zf.read("fea.manifest.json"))["src"] == f"{key}.sin"
    assert os.listdir(scratch) == []


@pytest.mark.parametrize(
    "target, writer", [("step", "to_stp"), ("xml", "to_genie_xml"), ("gnx", "to_gnx"), ("ifc", "to_ifc")]
)
def test_two_exports_at_the_same_time_each_return_their_own_file(scratch, target, writer):
    meet = threading.Barrier(2, timeout=30)

    class _Model:
        def __init__(self, key):
            self.key = key

        def write(self, path):
            pathlib.Path(path).write_text(self.key)
            meet.wait()

    setattr(_Model, writer, _Model.write)

    out = _side_by_side(lambda key: wasm_convert._export_assembly(_Model(key), target), meet)

    assert out == {"a": b"a", "b": b"b"}
    assert os.listdir(scratch) == []


def test_two_result_glbs_at_the_same_time_each_return_their_own_file(scratch):
    meet = threading.Barrier(2, timeout=30)

    class _Result:
        def __init__(self, key):
            self.key = key

        def get_steps(self):
            return [1]

        def get_results_grouped_by_field_value(self):
            return {"field": None}

        def to_gltf(self, path, **_):
            pathlib.Path(path).write_text(self.key)
            meet.wait()

    out = _side_by_side(lambda key: wasm_convert._fea_result_glb_bytes(_Result(key)), meet)

    assert out == {"a": b"a", "b": b"b"}
    assert os.listdir(scratch) == []


@pytest.mark.parametrize("fail_at", [None, 3], ids=["succeeds", "upload-fails"])
@pytest.mark.parametrize("streamed", [True, False], ids=["run_stream", "run"])
def test_a_shipped_bake_leaves_no_folder(synthetic_deck, scratch, streamed, fail_at):
    deck = synthetic_deck.deck.path
    sink = _PathSink(fail_at)

    def bake():
        if streamed:
            return wasm_convert.run_stream("fea", "sin", "glb", _Fetcher(deck), upload=sink)
        return wasm_convert.run("fea", "sin", "glb", str(deck), upload=sink)

    if fail_at is None:
        assert json.loads(bake())["count"]
    else:
        with pytest.raises(OSError, match="upload refused"):
            bake()

    assert sink.folders and all(folder.parent == scratch for folder in sink.folders)
    assert os.listdir(scratch) == []


@pytest.mark.parametrize("fails", [False, True], ids=["succeeds", "zip-fails"])
def test_a_zipped_bake_leaves_no_folder(synthetic_deck, monkeypatch, scratch, fails):
    folders = []
    zip_bake_dir = wasm_convert._zip_bake_dir

    def zip_and_note(out_dir):
        folders.append(pathlib.Path(out_dir))
        if fails:
            raise OSError("no room for the zip")
        return zip_bake_dir(out_dir)

    monkeypatch.setattr(wasm_convert, "_zip_bake_dir", zip_and_note)

    def bake():
        return wasm_convert.run_stream("fea", "sin", "glb", _Fetcher(synthetic_deck.deck.path))

    if fails:
        with pytest.raises(OSError, match="no room"):
            bake()
    else:
        assert bake()

    assert [folder.parent for folder in folders] == [scratch]
    assert os.listdir(scratch) == []


@pytest.mark.parametrize("fail_at", [None, 0], ids=["succeeds", "upload-fails"])
def test_a_one_case_bake_leaves_no_folder(synthetic_deck, scratch, fail_at):
    deck = synthetic_deck.deck.path
    with zipfile.ZipFile(io.BytesIO(wasm_convert.run_stream("fea", "sin", "glb", _Fetcher(deck)))) as zf:
        manifest = json.loads(zf.read("fea.manifest.json"))
    case = next(e["n"] for e in manifest["combination_steps"] if e.get("stored"))
    sink = _PathSink(fail_at)

    def bake():
        return wasm_convert.run_stream(
            "fea_case", "sin", "glb", _Fetcher(deck), upload=sink, manifest=manifest, case=case
        )

    if fail_at is None:
        assert json.loads(bake())["files"]
    else:
        with pytest.raises(OSError, match="upload refused"):
            bake()

    assert sink.folders and all(folder.parent == scratch for folder in sink.folders)
    assert os.listdir(scratch) == []
