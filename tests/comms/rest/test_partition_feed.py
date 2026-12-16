"""The partition run feed (dev only): runs listed once DONE, files served by name only, feedback
written as numbered journal files. Synthetic files only."""

import json
import os
import time

import pytest

from ada.comms.rest.partition_feed import (
    EXCLUDES_SCHEMA,
    FEA_SETUP_SCHEMA,
    FEED_ENV,
    FEEDBACK_SCHEMA,
    FeedError,
    feed_root,
    list_runs,
    read_excludes,
    read_fea_setup,
    run_file,
    update_excludes,
    write_fea_setup,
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


def test_the_step_inputs_and_the_regularised_input_are_run_files(tmp_path):
    run_dir = _run(tmp_path, "run-a", [])
    for name, media in (
        ("input.step", "model/step"),
        ("input_regularised.step", "model/step"),
        ("input_regularised.json", "application/json"),
        ("partition.step", "model/step"),
    ):
        (run_dir / name).write_text("x")
        path, got = run_file(tmp_path, "run-a", name)
        assert path.name == name and got == media
    assert {"input.step", "input_regularised.step", "input_regularised.json", "partition.step"} <= set(
        list_runs(tmp_path)[0]["files"]
    )


def test_a_subset_run_lists_its_scope(tmp_path):
    scope = {"kind": "subset", "bodies": ["plate_a", "plate_b"], "n_bodies": 2, "n_input_bodies": 40}
    excludes = [
        {"match": "name", "resolved": ["x1", "x2"]},
        {"match": "cell_locator", "resolved": ["x2", "x3"]},
        {"match": "name", "resolved": []},
    ]
    _run(tmp_path, "run-a", [], report={"scope": scope, "excludes": excludes})
    _run(tmp_path, "run-b", [], report={})
    rows = {r["run_id"]: r for r in list_runs(tmp_path)}
    assert rows["run-a"]["scope"] == {"kind": "subset", "n_bodies": 2, "n_input_bodies": 40, "n_excluded": 3}
    assert "scope" not in rows["run-b"]


def test_a_subset_run_takes_its_ignored_bodies_from_a_whole_run(tmp_path):
    whole = [{"name": f"p{i}", "status": "excluded" if i < 30 else "ok"} for i in range(40)]
    _run(tmp_path, "run-whole", [], report={"bodies": whole})
    time.sleep(0.02)
    scope = {"kind": "subset", "n_bodies": 2, "n_input_bodies": 40}
    _run(tmp_path, "run-sub", [], report={"scope": scope, "excludes": [{"resolved": ["p1"]}], "bodies": whole[30:32]})
    rows = {r["run_id"]: r for r in list_runs(tmp_path)}
    assert rows["run-whole"]["bodies"] == {"total": 40, "excluded": 30}
    sub = rows["run-sub"]["scope"]
    assert sub["n_excluded"] == 30 and sub["excluded_from"] == "run-whole"
    # The algorithm's own count wins.
    scope2 = {**scope, "n_eligible_bodies": 10}
    _run(tmp_path, "run-sub2", [], report={"scope": scope2})
    assert "excluded_from" not in {r["run_id"]: r for r in list_runs(tmp_path)}["run-sub2"]["scope"]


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


def test_excludes_merge_by_entry_and_keep_others(tmp_path):
    assert read_excludes(tmp_path) == {"schema": EXCLUDES_SCHEMA, "entries": []}
    doc = update_excludes(
        tmp_path, {"upsert": [{"match": "name", "value": "plate_a", "reason": "a bracket"}]}, user="ui"
    )
    assert doc["entries"][0]["added_by"] == "ui" and doc["entries"][0]["reason"] == "a bracket"
    # Someone else adds two entries meanwhile (straight into the file).
    other = json.loads((tmp_path / "excludes.json").read_text())
    other["entries"] += [
        {"match": "prefix", "value": "stiff_", "reason": "theirs", "added_by": "algo", "added_at": "t"},
        {"match": "cell_locator", "value": [0.1, 0.2, 0.3], "reason": "a sliver", "added_by": "algo", "added_at": "t"},
    ]
    (tmp_path / "excludes.json").write_text(json.dumps(other))
    # The UI edits its reason, adds one and removes only its own.
    doc = update_excludes(
        tmp_path,
        {
            "upsert": [
                {"match": "name", "value": "plate_a", "reason": "edited"},
                {"match": "name", "value": "plate_b"},
            ],
            "remove": [{"match": "name", "value": "plate_b"}],
        },
        user="ui",
    )
    keys = [(e["match"], e["value"]) for e in doc["entries"]]
    assert ("prefix", "stiff_") in keys and ("cell_locator", [0.1, 0.2, 0.3]) in keys
    assert ("name", "plate_a") in keys and ("name", "plate_b") in keys
    first = next(e for e in doc["entries"] if e["value"] == "plate_a")
    assert first["reason"] == "edited" and first["added_by"] == "ui"
    doc = update_excludes(tmp_path, {"remove": [{"match": "name", "value": "plate_a"}]})
    assert [e["value"] for e in doc["entries"] if e["match"] == "name"] == ["plate_b"]
    assert read_excludes(tmp_path) == doc
    for bad in ({"upsert": [{"match": "glob", "value": "x"}]}, {"upsert": "x"}, {"remove": [{"match": "name"}]}):
        with pytest.raises(FeedError):
            update_excludes(tmp_path, bad)


def test_fea_setup_round_trip(tmp_path):
    _run(tmp_path, "run-fea", [])
    assert read_fea_setup(tmp_path, "run-fea") is None
    payload = {
        "schema": FEA_SETUP_SCHEMA,
        "name": "joint-setup",
        "bcs": [{"id": "bc-1", "name": "Base", "enabled": True}],
        "loads": [],
        "couplings": [],
    }
    saved = write_fea_setup(tmp_path, "run-fea", payload, user="dev")
    assert saved["path"] == "runs/run-fea/fea_setup.json"
    loaded = read_fea_setup(tmp_path, "run-fea")
    assert loaded is not None
    assert loaded["schema"] == FEA_SETUP_SCHEMA
    assert loaded["runId"] == "run-fea"
    assert loaded["updatedBy"] == "dev"
    assert loaded["bcs"][0]["name"] == "Base"
    with pytest.raises(FeedError):
        write_fea_setup(tmp_path, "run-fea", {"schema": "wrong"})


def test_request_paths_cannot_leave_the_feed_folder(tmp_path):
    """Run ids and file names from a request resolve inside the feed folder or are refused: no
    ``..``, no absolute part, no symlink pointing out of it."""
    from ada.comms.rest.partition_feed import _contained

    root = tmp_path / "feed"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "DONE").write_text("")
    (outside / "topo.glb").write_bytes(b"secret")
    for parts in (("..", "outside"), ("runs", "..", "..", "outside"), (str(outside),), ("",), ("a\x00b",)):
        with pytest.raises(FeedError):
            _contained(root, *parts)
    assert _contained(root, "runs", "run-a") == root.resolve() / "runs" / "run-a"
    # A run folder that is a symlink out of the feed is refused, though its name is a valid run id.
    (root / "runs").mkdir()
    os.symlink(outside, root / "runs" / "run-link")
    with pytest.raises(FeedError):
        run_file(root, "run-link", "topo.glb")
    for run_id in ("..", "/etc", "run-a/../../outside"):
        with pytest.raises(FeedError):
            run_file(root, run_id, "topo.glb")


def test_feedback_path_is_relative_to_the_feed(tmp_path):
    _run(tmp_path, "run-a", [])
    out = write_feedback(tmp_path, "run-a", {"journal": []})
    assert out["path"] == "journal/run-a/0001.json"
    assert (tmp_path / out["path"]).is_file()
