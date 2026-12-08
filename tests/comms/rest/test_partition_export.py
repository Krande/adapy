"""A feed run's input as one named STEP / IFC file: the partition input by default, every body with
``ignored=include`` (only from the run's ``input_all.step``: never faked from triangles), names from
the JSON beside the STEP. Synthetic runs only."""

import json
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ada
from ada.comms.rest.partition_export import export_input, export_name, solid_products
from ada.comms.rest.partition_feed import FEED_ENV, FeedError, list_runs
from ada.comms.rest.routes.partition_feed import router


def _step(path, n):
    boxes = [ada.PrimBox(f"s{i}", (2 * i, 0, 0), (2 * i + 1, 1, 1)) for i in range(n)]
    (ada.Assembly("a") / (ada.Part("p") / boxes)).to_stp(path)
    return path


@pytest.fixture(scope="module")
def feed(tmp_path_factory):
    root = tmp_path_factory.mktemp("feed")
    full = root / "runs" / "full"
    full.mkdir(parents=True)
    # The partition input: 2 bodies, one split in two by the regularisation (two solids, one name).
    _step(full / "input_regularised.step", 3)
    names = ["PL_A", "PL_B", "PL_B"]
    (full / "input_regularised.json").write_text(
        json.dumps({"bodies": [{"index": i, "name": n} for i, n in enumerate(names)]})
    )
    (full / "input.step").write_bytes((full / "input_regularised.step").read_bytes())
    # Every body, the ignored one too.
    _step(full / "input_all.step", 3)
    (full / "input_all.json").write_text(
        json.dumps({"bodies": [{"index": i, "name": n} for i, n in enumerate(["PL_A", "PL_B", "IGN_1"])]})
    )
    (full / "report.json").write_text(
        json.dumps(
            {
                "bodies": [
                    {"name": "PL_A", "status": "ok"},
                    {"name": "PL_B", "status": "ok"},
                    {"name": "IGN_1", "status": "excluded"},
                ]
            }
        )
    )
    (full / "DONE").write_text("")
    # An older run: only input.step (no names), no input_all.step.
    old = root / "runs" / "old"
    old.mkdir(parents=True)
    _step(old / "input.step", 2)
    (old / "DONE").write_text("")
    return root


def _products(data: bytes) -> list[str]:
    text = data.decode()
    return [re.match(r"#\d+\s*=\s*PRODUCT\s*\(\s*'([^']*)'", text[a:b]).group(1) for a, b in solid_products(text)]


def test_step_without_and_with_the_ignored_bodies(feed):
    data, name, media = export_input(feed, "full", "step", "exclude")
    assert name == "full_input.step" and media == "model/step"
    assert _products(data) == ["PL_A", "PL_B", "PL_B_2"]
    data, name, _ = export_input(feed, "full", "step", "include")
    assert name == "full_input_with_ignored.step"
    assert _products(data) == ["PL_A", "PL_B", "IGN_1"]


def test_ifc_keeps_the_body_names_and_the_exact_breps(feed):
    for ignored, want in (("exclude", ["PL_A", "PL_B", "PL_B_2"]), ("include", ["PL_A", "PL_B", "IGN_1"])):
        data, name, _ = export_input(feed, "full", "ifc", ignored)
        assert name == export_name("full", "ifc", ignored)
        text = data.decode()
        assert sorted(re.findall(r"IFCBUILDINGELEMENTPROXY\('[^']*',#\d+,'([^']*)'", text, re.I)) == sorted(want)
        assert len(re.findall(r"IFCADVANCEDBREP\(", text, re.I)) == 3


def test_a_run_without_input_all_cannot_include_the_ignored_bodies(feed):
    data, _, _ = export_input(feed, "old", "step", "exclude")
    assert len(_products(data)) == 2  # input.step as it is: no names to give
    with pytest.raises(FeedError) as e:
        export_input(feed, "old", "step", "include")
    assert e.value.status == 409 and "input_all.step" in str(e.value)
    for fmt, ignored in (("glb", "exclude"), ("step", "all")):
        with pytest.raises(FeedError) as e:
            export_input(feed, "full", fmt, ignored)
        assert e.value.status == 400
    assert "input_all.step" in next(r for r in list_runs(feed) if r["run_id"] == "full")["files"]


def test_the_export_endpoint_streams_a_named_file(feed, monkeypatch):
    monkeypatch.setenv(FEED_ENV, str(feed))
    app = FastAPI()
    app.include_router(router, prefix="/api")
    client = TestClient(app)
    for fmt in ("step", "ifc"):
        for ignored in ("exclude", "include"):
            r = client.get(f"/api/dev/partition-feed/runs/full/export?format={fmt}&ignored={ignored}")
            assert r.status_code == 200, r.text
            assert r.headers["content-disposition"] == f'attachment; filename="{export_name("full", fmt, ignored)}"'
            assert r.content.startswith(b"ISO-10303-21")
    assert client.get("/api/dev/partition-feed/runs/old/export?format=ifc&ignored=include").status_code == 409
    assert client.get("/api/dev/partition-feed/runs/nope/export").status_code == 404
