"""``ada.comms.rest.wasm_jobs``: the core jobs the browser runs, on the worker handler's own work.

Run here under CPython against an in-memory storage facade -- what the browser's Pyodide worker
runs with blob GETs over the API. That the same calls give the same answers under Pyodide is
checked with node-Pyodide outside this suite (the adacpp wasm wheel cannot load in CPython).
"""

from __future__ import annotations

import io
import json
import pathlib

import pytest

import ada
from ada.comms.rest import browser_jobs, wasm_jobs


class _Store:
    def __init__(self, files: dict[str, bytes]):
        self.files = dict(files)

    def get_bytes(self, key):
        if key not in self.files:
            raise FileNotFoundError(key)
        return self.files[key]

    def list_keys(self, prefix=""):
        return sorted(k for k in self.files if k.startswith(prefix))

    def fetch_to_path(self, key, dest):
        pathlib.Path(dest).write_bytes(self.get_bytes(key))
        return dest


def _frame() -> ada.Assembly:
    a = ada.Assembly("Frame")
    p = ada.Part("Deck")
    a.add_part(p)
    p.add_beam(ada.Beam("g1", (0, 0, 0), (4, 0, 0), "IPE300"))
    p.add_beam(ada.Beam("g2", (2, 0, 0), (2, 3, 0), "IPE300"))
    return a


@pytest.fixture(scope="module")
def frame_files(tmp_path_factory) -> dict[str, bytes]:
    d = tmp_path_factory.mktemp("frame")
    _frame().to_ifc(d / "frame.ifc")
    buf = io.BytesIO()
    _frame().to_gltf(buf)
    return {"models/frame.ifc": (d / "frame.ifc").read_bytes(), "models/frame.glb": buf.getvalue()}


def test_the_kinds_are_the_ones_the_api_claims():
    assert set(wasm_jobs.KINDS) == set(browser_jobs.BROWSER_KINDS)


def test_an_unknown_kind_is_an_error_not_an_exception():
    res = wasm_jobs.run({"kind": "glb"}, _Store({}))
    assert res["status"] == "error" and "does not run 'glb'" in res["error"] and res["outputs"] == {}


def test_clash_check_over_a_file(frame_files):
    claim = {
        "kind": "clash_check",
        "source_key": "models/frame.ifc",
        "derived_key": "_derived/clash/a/b/result.json",
        "conversion_options": {"source_key": "models/frame.ifc", "options": {}},
    }
    res = wasm_jobs.run(claim, _Store(frame_files))
    assert res["status"] == "done", res
    doc = json.loads(res["outputs"]["result"])
    assert doc["source_key"] == "models/frame.ifc"
    assert doc["counts"]["members"] == 2 and len(doc["joints"]) == 1
    assert doc["provenance"]["executed_in"] == "browser"
    # The document the API checks it against before storing it.
    browser_jobs.validate_output(claim, "result", res["outputs"]["result"])


def test_a_convex_contact_run_with_its_specs(frame_files):
    pytest.importorskip("adacpp.clash")
    target = {"kind": "file", "source_key": "models/frame.ifc"}
    claim = {
        "kind": "clash_contacts",
        "source_key": "models/frame.glb",
        "derived_key": "",
        "conversion_options": {
            "mode": "check",
            "target": target,
            "glb_key": "models/frame.glb",
            "up_axis": "z",
            "options": {},
            "run_id": "r1",
            "annotate": True,
        },
    }
    from ada.clash.sidecar import run_key

    claim["derived_key"] = run_key(target, "r1")
    res = wasm_jobs.run(claim, _Store(frame_files))
    assert res["status"] == "done", res
    assert set(res["outputs"]) >= {"run"}
    browser_jobs.validate_output(claim, "run", res["outputs"]["run"])
    assert browser_jobs.output_target(claim, "run") == (claim["derived_key"], None, "run")


def test_equipment_bbox_of_a_mesh():
    box = ada.Assembly("Pump") / (ada.Part("P") / ada.PrimBox("body", (0, 0, 0), (1.2, 0.8, 1.5)))
    buf = io.BytesIO()
    box.to_gltf(buf)
    claim = {
        "kind": "equipment_bbox",
        "derived_key": "_equipment/t1/preview.glb",
        "conversion_options": {"type_id": "t1", "cad_key": "_equipment/t1/source.glb", "cad_z_up": True},
    }
    res = wasm_jobs.run(claim, _Store({"_equipment/t1/source.glb": buf.getvalue()}))
    assert res["status"] == "done", res
    bbox = json.loads(res["outputs"]["bbox"])
    assert bbox == pytest.approx({"lx": 1.2, "ly": 0.8, "lz": 1.5})
    assert res["outputs"]["preview"][:4] == b"glTF"


def test_a_selection_the_source_does_not_hold_fails_with_its_reason(frame_files):
    pytest.importorskip("ifcopenshell")
    claim = {
        "kind": "export_selection",
        "source_key": "models/frame.ifc",
        "derived_key": "_derived/exports/x.ifc",
        "conversion_options": {"source_key": "models/frame.ifc", "format": "ifc", "element": "nope", "path": []},
    }
    res = wasm_jobs.run(claim, _Store(frame_files))
    assert res["status"] == "error" and "nope" in res["error"]


def test_a_utility_overlay_comes_back_as_an_output(monkeypatch, frame_files):
    from ada.comms.rest.utility import UtilityRegistry

    def _fake(scene, *, storage, scope, on_progress, **kwargs):
        storage.put_bytes("_overlays/m.fake.glb", b"glTF....")
        return {"version": 1, "ops": [{"op": "add_overlay_geometry", "blob_key": "_overlays/m.fake.glb"}]}

    monkeypatch.setitem(UtilityRegistry._entries, "fake", _fake)
    claim = {
        "kind": "utility",
        "source_key": "models/frame.glb",
        "derived_key": "_derived/models/frame.glb.fake.viewops.json",
        "conversion_options": {"utility_name": "fake", "kwargs": {}},
    }
    res = wasm_jobs.run(claim, _Store(frame_files))
    assert res["status"] == "done", res
    assert set(res["outputs"]) == {"payload", "overlay:_overlays/m.fake.glb"}
    assert browser_jobs.output_target(claim, "overlay:_overlays/m.fake.glb") == ("_overlays/m.fake.glb", None, "blob")


def test_a_detail_reads_its_source_the_way_its_check_did(frame_files, monkeypatch):
    """A joint id hashes its members' names, so the detail must read the members the check read:
    both go through ``job_work.read_members_model`` (the worker's handlers too)."""
    from ada.comms.rest import job_work

    read = []
    real = job_work.read_members_model

    def spy(path):
        read.append(pathlib.Path(path).suffix)
        return real(path)

    monkeypatch.setattr(job_work, "read_members_model", spy)
    store = _Store(frame_files)
    check = wasm_jobs.run(
        {
            "kind": "clash_check",
            "source_key": "models/frame.ifc",
            "conversion_options": {"source_key": "models/frame.ifc", "options": {"include_plate_joints": False}},
        },
        store,
    )
    assert check["status"] == "done", check
    joint = json.loads(check["outputs"]["result"])["joints"][0]["id"]
    store.files["_derived/clash/result.json"] = check["outputs"]["result"]

    detail = wasm_jobs.run(
        {
            "kind": "clash_detail",
            "source_key": "models/frame.ifc",
            "conversion_options": {
                "result_key": "_derived/clash/result.json",
                "joint_ids": [joint],
                "spec": "builtin.girder_gusset",
                "options": {},
            },
        },
        store,
    )
    assert detail["status"] == "done", detail
    assert json.loads(detail["outputs"]["stats"])
    assert read == [".ifc", ".ifc"]


def _bays_ifc(tmp_path, *xs):
    """Parts that name their two girders alike, one at each of ``xs``."""
    model = ada.Assembly("model")
    for i, x in enumerate(xs):
        part = model.add_part(ada.Part(f"p{i}"))
        part.add_beam(ada.Beam("g1", (x, 0, 0), (x + 2, 0, 0), "IPE200"))
        part.add_beam(ada.Beam("g2", (x + 1, 0, 0), (x + 1, 2, 0), "IPE200"))
    path = tmp_path / "bays.ifc"
    model.to_ifc(path)
    return path.read_bytes()


def _check_doc(store):
    res = wasm_jobs.run(
        {
            "kind": "clash_check",
            "source_key": "models/bays.ifc",
            "conversion_options": {"source_key": "models/bays.ifc", "options": {"include_plate_joints": False}},
        },
        store,
    )
    assert res["status"] == "done", res
    return json.loads(res["outputs"]["result"])


def _detail(store, doc, joint_id):
    store.files["_derived/clash/result.json"] = json.dumps(doc).encode("utf-8")
    return wasm_jobs.run(
        {
            "kind": "clash_detail",
            "source_key": "models/bays.ifc",
            "conversion_options": {
                "result_key": "_derived/clash/result.json",
                "joint_ids": [joint_id],
                "spec": "builtin.girder_gusset",
                "options": {},
            },
        },
        store,
    )


def test_a_detail_builds_the_chosen_one_of_two_joints_with_the_same_names(tmp_path):
    pytest.importorskip("ifcopenshell")
    store = _Store({"models/bays.ifc": _bays_ifc(tmp_path, 0.0, 20.0)})
    doc = _check_doc(store)
    assert len({j["id"] for j in doc["joints"]}) == 2
    for joint in doc["joints"]:
        res = _detail(store, doc, joint["id"])
        assert res["status"] == "done", res
        (built,) = json.loads(res["outputs"]["stats"])["connections"]
        assert built["centre"] == pytest.approx(joint["centre"])


@pytest.mark.parametrize("found_then, found_now", [(2, 2), (1, 2), (2, 1)])
def test_an_older_id_that_stands_for_several_joints_is_refused(tmp_path, found_then, found_now):
    """Several in the stored result, in the model as it is read now, or in both: none of them is built."""
    import hashlib

    pytest.importorskip("ifcopenshell")
    store = _Store({"models/bays.ifc": _bays_ifc(tmp_path, *(20.0 * i for i in range(found_now)))})
    doc = _check_doc(store)
    shared = hashlib.sha256(b"beam-beam|g1|g2").hexdigest()[:12]
    doc["joints"] = [{**doc["joints"][0], "id": shared} for _ in range(found_then)]
    res = _detail(store, doc, shared)
    assert res["status"] == "error"
    assert shared in res["error"] and "Run the clash check again" in res["error"]
