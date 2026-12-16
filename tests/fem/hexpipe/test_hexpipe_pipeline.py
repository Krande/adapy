"""End-to-end hexpipe pipeline, report publishing, STEP validity, and CLI tests (all synthetic)."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from ada.cad import available_backends
from ada.fem.hexpipe import HexPipeConfig, RunResult, run
from ada.fem.hexpipe.cli import main as cli_main
from ada.fem.hexpipe.fixtures import GATE_CASES, gate_case, stiffened_panel
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.pipeline import filter_excludes
from ada.fem.hexpipe.report.glb import MESH_VOL_SCHEMA
from ada.fem.hexpipe.report.publish import REPORT_SCHEMA, publish_run
from ada.fem.hexpipe.report.step import export_bodies_step, name_products, product_bases
from ada.fem.hexpipe.report.validity import VALIDITY_SCHEMA, validate_step_file
from ada.fem.hexpipe.store import DirFeedStore

BACKENDS = [b.value for b in available_backends()]


@pytest.fixture(params=BACKENDS)
def kernel(request):
    k = Kernel(request.param)
    try:
        bk = k.backend
        bk.edge_infos(bk.make_box(1, 1, 1))
    except NotImplementedError as exc:
        pytest.skip(str(exc))
    return k


@pytest.mark.parametrize("case_name", GATE_CASES)
def test_pipeline_gate_cases_end_to_end(kernel, case_name):
    plates = gate_case(case_name, kernel=kernel)
    cfg = HexPipeConfig().replace(
        kernel={"backend": kernel.name},
        partition={"procs": 1},
        refine={"rounds": 1},
    )
    out = run(plates, cfg=cfg, kernel=kernel, procs=1)

    assert len(out.result.cells) == len(plates)
    total_cells = sum(len(pc.cells) for pc in out.result.cells)
    assert total_cells >= len(plates)
    assert all(iface.matched for iface in out.result.interfaces), out.result.interfaces
    assert out.mesh is not None
    assert out.result.mesh is not None
    assert out.result.mesh.meshed_fraction >= 0.99
    assert all(r["status"] == "ok" for r in out.body_records)
    assert out.result.kept_round is not None
    # Typed RunResult round-trips cleanly through JSON
    reloaded = RunResult.from_json(out.result.to_json())
    assert reloaded.kept_round == out.result.kept_round
    assert len(reloaded.cells) == len(out.result.cells)


def test_pipeline_asgiven_mode(kernel):
    plates = stiffened_panel()
    cfg = HexPipeConfig().replace(
        kernel={"backend": kernel.name},
        reconstruct={"input": "asgiven"},
        partition={"procs": 1},
        refine={"rounds": 0},
    )
    out = run(plates, cfg=cfg, kernel=kernel, procs=1)
    assert out.reconstruct is None
    assert out.mesh is not None
    assert out.result.mesh is not None
    assert out.result.mesh.meshed_fraction >= 0.99
    assert all(iface.matched for iface in out.result.interfaces)


def test_pipeline_excludes_and_subset(kernel):
    plates = stiffened_panel()
    excludes_doc = {
        "schema": "ada.hexpipe/excludes@1",
        "entries": [{"match": "name", "value": "bracket", "reason": "test exclude"}],
    }
    excl, echo = filter_excludes(plates, (), excludes_doc)
    assert excl == {"bracket": "test exclude"}
    assert echo[0]["matched"] is True and echo[0]["resolved"] == ["bracket"]

    cfg = HexPipeConfig().replace(
        kernel={"backend": kernel.name},
        partition={"procs": 1},
        refine={"rounds": 0},
    )
    out = run(plates, cfg=cfg, kernel=kernel, excludes=excludes_doc, mesh=False, procs=1)
    assert set(out.bodies) == {"deck", "web", "flange"}
    status_by_name = {r["name"]: r["status"] for r in out.body_records}
    assert status_by_name["bracket"] == "excluded"
    assert status_by_name["deck"] == "ok"

    out_sub = run(plates, cfg=cfg, kernel=kernel, subset=["deck", "web"], mesh=False, procs=1)
    assert set(out_sub.bodies) == {"deck", "web"}
    assert len(out_sub.body_records) == 2


def test_pipeline_refine_loop_best_of_and_patience(monkeypatch):
    import ada.fem.hexpipe.pipeline as pl

    k = Kernel(BACKENDS[0])
    plates = stiffened_panel()[:2]
    cfg = HexPipeConfig().replace(
        kernel={"backend": k.name},
        partition={"procs": 1},
        refine={"rounds": 4, "patience": 1},
    )

    # Sequence of synthetic meshed fractions across round 0, 1, 2, 3, 4:
    # r0=0.80 -> r1=0.75 (not adopted, non_improving=1 <= patience=1)
    # -> r2=0.92 (adopted!, non_improving=0)
    # -> r3=0.90 (not adopted, non_improving=1)
    # -> r4=0.88 (not adopted, non_improving=2 > patience=1 -> stop)
    fractions = iter([0.80, 0.75, 0.92, 0.90, 0.88])
    real_mesh_cells = pl.mesh_cells

    def fake_mesh_cells(bodies, kernel=None, cfg=None, **kwargs):
        hm = real_mesh_cells(bodies, kernel=kernel, cfg=cfg, **kwargs)
        f = next(fractions)
        hm.stats["meshed_volume_fraction"] = f
        hm.stats["refine_cuts"] = [
            {
                "plate": "deck",
                "locator": [0.5, 0.4, -0.01],
                "point": [0.5, 0.4, -0.01],
                "normal": [1.0, 0.0, 0.0],
                "source": "mesh_quality",
                "priority": 1,
                "confidence": "high",
                "why": "synthetic refine test",
            }
        ]
        return hm

    monkeypatch.setattr(pl, "mesh_cells", fake_mesh_cells)
    out = pl.run(plates, cfg=cfg, kernel=k, procs=1)
    assert out.result.kept_round == 2
    assert out.result.mesh is not None
    assert out.result.mesh.meshed_fraction == pytest.approx(0.92)
    assert [r.adopted for r in out.result.rounds] == [True, False, True, False, False]


def test_step_export_and_validity(kernel, tmp_path: Path):
    bases = product_bases(["grp_a", "grp_b", "other_a"], mode="short")
    assert bases["grp_b"] == "b"
    assert bases["grp_a"] == "grp_a" and bases["other_a"] == "other_a"
    pnames, full = name_products(["grp_a", "grp_b", "grp_b"], mode="short", bases=bases)
    assert pnames == ["grp_a", "b", "b_2"]
    assert "grp_a" in full

    bk = kernel.backend
    b1 = bk.serialize(bk.make_box(1.0, 0.5, 0.02))
    b2 = bk.serialize(bk.make_box(0.5, 0.5, 0.02))
    step_path = tmp_path / "bodies.step"
    rec = export_bodies_step(kernel, {"part_one": b1, "part_two": b2}, step_path, unit="m")
    assert rec["ok"] is True
    assert rec["products"] >= 2
    assert step_path.is_file()

    frec, rows = validate_step_file(kernel, step_path, repair=False)
    assert frec["solids"] == 2
    assert not frec["invalid"]
    assert not frec["open"]
    assert not frec["faceted"]
    assert len(rows) == 2


def test_publish_run_to_dir_feed_store(kernel, tmp_path: Path):
    plates = stiffened_panel()
    cfg = HexPipeConfig().replace(
        kernel={"backend": kernel.name},
        partition={"procs": 1},
        refine={"rounds": 0},
    )
    out = run(plates, cfg=cfg, kernel=kernel, procs=1)
    store = DirFeedStore(tmp_path)
    pub = publish_run(
        out,
        store,
        tag="panel",
        kernel=kernel,
        write_step=True,
        write_glb=True,
        validate_step=True,
    )

    rid = pub["run_id"]
    runs = store.list_runs()
    assert len(runs) == 1 and runs[0]["run_id"] == rid

    expected_files = {
        "partition.json",
        "topo.glb",
        "input.glb",
        "input.step",
        "input_regularised.step",
        "input_regularised.json",
        "partition.step",
        "input_all.step",
        "input_all.json",
        "mesh.npz",
        "mesh.glb",
        "mesh.vol.bin",
        "report.json",
    }
    assert expected_files.issubset(set(pub["files"]))

    # Validate report.json schema, trace annotations, and input_validity@2
    rep = json.loads(store.read_run_file(rid, "report.json").decode("utf-8"))
    assert rep["schema"] == REPORT_SCHEMA
    assert rep["coverage"] >= 0.99
    assert rep["input_validity"]["schema"] == VALIDITY_SCHEMA
    assert "input.step" in rep["input_validity"]["files"]
    assert "algorithm_trace" in rep

    # Validate partition.json unified IDs and classify_cell annotations
    part_doc = json.loads(store.read_run_file(rid, "partition.json").decode("utf-8"))
    assert len(part_doc["cells"]) == len(part_doc["topology"]["cells"])
    assert all("class" in tc for tc in part_doc["topology"]["cells"])

    # Validate mesh.vol.bin ADAMVOL1 header
    vol_bytes = store.read_run_file(rid, "mesh.vol.bin")
    assert vol_bytes[:8] == b"ADAMVOL1"
    hdr_len = struct.unpack("<I", vol_bytes[8:12])[0]
    hdr = json.loads(vol_bytes[12 : 12 + hdr_len].decode("utf-8"))
    assert hdr["schema"] == MESH_VOL_SCHEMA
    assert hdr["nodes"]["count"] > 0
    assert len(hdr["blocks"]) > 0


def test_cli_fixture_publish(tmp_path: Path, capsys):
    feed_dir = tmp_path / "feed"
    out_dir = tmp_path / "out"
    rc = cli_main(
        [
            "--fixture",
            "stiffened_panel",
            "--backend",
            BACKENDS[0],
            "--procs",
            "1",
            "--rounds",
            "0",
            "--feed-dir",
            str(feed_dir),
            "--publish",
            "--validate-step",
            "--tag",
            "cli_panel",
            "--out",
            str(out_dir),
        ]
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["tag"] == "cli_panel"
    assert summary["interfaces_mismatched"] == 0
    assert summary["meshed_fraction"] >= 0.99
    assert (out_dir / "cli_panel.run_result.json").is_file()
    assert (out_dir / "cli_panel.inp").is_file()
    store = DirFeedStore(feed_dir)
    runs = store.list_runs()
    assert len(runs) == 1
    assert runs[0]["run_id"] == summary["published"]["run_id"]
