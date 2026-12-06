"""The partition run feed (dev only): runs listed once DONE, files served by name only, feedback
written as numbered journal files. Synthetic files only."""

import json
import os
import time

import pytest

from ada.comms.rest.partition_feed import (
    FEED_ENV,
    FEEDBACK_SCHEMA,
    FeedError,
    feed_root,
    list_runs,
    run_file,
    write_feedback,
)


def _run(root, run_id, cells, done=True, report=None):
    d = root / "runs" / run_id
    d.mkdir(parents=True)
    (d / "partition.json").write_text(json.dumps({"schema": "ada.hexpipe/partition@1", "cells": cells}))
    (d / "topo.glb").write_bytes(b"glTF")
    if report is not None:
        (d / "report.json").write_text(json.dumps(report))
    if done:
        (d / "DONE").write_text("")
    return d


def test_root_only_from_the_environment(tmp_path):
    assert feed_root({}) is None
    assert feed_root({FEED_ENV: "  "}) is None
    assert feed_root({FEED_ENV: str(tmp_path)}) == tmp_path


def test_runs_are_listed_newest_first_and_only_when_done(tmp_path):
    cells = [{"id": 0, "technique": "sweep", "volume": 3.0}, {"id": 1, "technique": "free", "volume": 1.0}]
    a = _run(tmp_path, "run-a", cells)
    _run(tmp_path, "run-b", cells, report={"coverage": 0.5, "stages": [{"stage": "cut", "ok": False}]})
    _run(tmp_path, "run-c", cells, done=False)
    past = time.time() - 60
    os.utime(a / "DONE", (past, past))
    rows = list_runs(tmp_path)
    assert [r["run_id"] for r in rows] == ["run-b", "run-a"]
    assert rows[0]["coverage"] == 0.5 and rows[0]["failed_stages"] == 1
    # Without a report the coverage is the swept volume fraction.
    assert rows[1]["coverage"] == pytest.approx(0.75)
    assert rows[1]["cells"] == 2 and rows[1]["unmeshed"] == 1
    assert rows[1]["files"] == ["partition.json", "topo.glb"]
    assert list_runs(tmp_path / "nowhere") == []


def test_only_contract_files_of_finished_runs_are_served(tmp_path):
    _run(tmp_path, "run-a", [])
    _run(tmp_path, "run-c", [], done=False)
    path, media = run_file(tmp_path, "run-a", "topo.glb")
    assert path.read_bytes() == b"glTF" and media == "model/gltf-binary"
    for run_id, name, status in (
        ("run-a", "DONE", 404),
        ("run-a", "../secret.txt", 404),
        ("run-a", "report.json", 404),
        ("run-c", "topo.glb", 404),
        ("../x", "topo.glb", 400),
    ):
        with pytest.raises(FeedError) as e:
            run_file(tmp_path, run_id, name)
        assert e.value.status == status


def test_feedback_is_written_as_numbered_journal_files(tmp_path):
    _run(tmp_path, "run-a", [])
    body = {
        "build": "abc",
        "journal": [{"op": "set_technique", "targets": [{"kind": "solid", "point": [0, 0, 0]}]}],
        "notes": [{"entity": "C12", "text": "cut here"}],
        "reference": "partition demo build abc: cell C12",
    }
    first = write_feedback(tmp_path, "run-a", body, user="dev")
    second = write_feedback(tmp_path, "run-a", {"journal": "not a list"})
    assert (first["seq"], second["seq"]) == (1, 2)
    assert first["path"] == "journal/run-a/0001.json"
    doc = json.loads((tmp_path / first["path"]).read_text())
    assert doc["schema"] == FEEDBACK_SCHEMA and doc["saved_by"] == "dev"
    assert doc["notes"][0]["text"] == "cut here" and doc["journal"][0]["op"] == "set_technique"
    assert json.loads((tmp_path / second["path"]).read_text())["journal"] == []
    with pytest.raises(FeedError):
        write_feedback(tmp_path, "run-x", body)
