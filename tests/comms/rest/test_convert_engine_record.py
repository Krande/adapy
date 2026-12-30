"""The conversion audit names the engine that made the output, not the one predicted.

The worker predicts the tessellator from the requested pipeline; the fallbacks happen in the
convert child and used to be only logged there. The child now reports them on its marker channel
(``converters.engine_record``) and the audit takes them over the prediction."""

from __future__ import annotations

import pathlib

import pytest

from ada.comms.rest.converters import engine_record
from ada.comms.rest.worker.audit import _attach_cpp_profiles


def test_parse_reads_the_last_engine_and_every_fallback(capsys):
    engine_record.fell_back("adacpp:native", "libtess2", RuntimeError("no entry point"))
    engine_record.ran("adacpp:libtess2", {"skipped": 2, "total": 9, "reasons": {"bspline": 2}})
    err = capsys.readouterr().err
    record = engine_record.parse(("other output\n" + err + "[CONVERTENGINE-JSON] {torn").encode())
    assert record == {
        "fallbacks": [{"from": "adacpp:native", "to": "libtess2", "reason": "RuntimeError: no entry point"}],
        "engine": "adacpp:libtess2",
        "skipped": 2,
        "total": 9,
        "reasons": {"bspline": 2},
    }
    assert engine_record.parse(b"nothing to see") is None


def test_the_audit_takes_the_engine_the_child_reports(capsys):
    engine_record.fell_back("adacpp:native", "libtess2", "unavailable")
    engine_record.ran("adacpp:libtess2", {"skipped": 1, "total": 4})
    meta = {"tessellator": "adacpp:native", "step_glb_pipeline": "adacpp-native"}
    _attach_cpp_profiles(meta, capsys.readouterr().err.encode())
    assert meta["tessellator"] == "adacpp:libtess2"
    assert meta["tessellator_requested"] == "adacpp:native"
    assert meta["engine_fallbacks"][0]["from"] == "adacpp:native"
    assert meta["solids_skipped"] == {"skipped": 1, "total": 4}


def test_a_run_as_predicted_changes_nothing_but_the_engine_field(capsys):
    engine_record.ran("adacpp:native", {"solids": 3, "total": 3, "skipped": 0})
    meta = {"tessellator": "adacpp:native"}
    _attach_cpp_profiles(meta, capsys.readouterr().err.encode())
    assert meta == {"tessellator": "adacpp:native", "engine": "adacpp:native"}


def test_the_audit_counts_the_bodies_a_kept_native_result_lacks(capsys):
    stats = {"solids_in": 1, "solids_out": 1, "skipped": 2, "total": 3, "reasons": {"MAPPED_ITEM": 1, "ELLIPSOID": 1}}
    engine_record.ran("adacpp:native STEP writer", stats)
    meta: dict = {}
    _attach_cpp_profiles(meta, capsys.readouterr().err.encode())
    skipped = {"skipped": 2, "total": 3, "reasons": {"MAPPED_ITEM": 1, "ELLIPSOID": 1}}
    assert meta == {"engine": "adacpp:native STEP writer", "solids_skipped": skipped}


def test_the_step_glb_child_reports_a_native_failure_and_the_skips_it_kept(tmp_path, monkeypatch, capsys):
    """The real dispatch: native raises, the libtess2 stream run skips a solid (non-strict keeps it)."""
    from ada.cad.registry import tess_track_by_name
    from ada.cadit.step import native_step_to_glb as native_mod
    from ada.cadit.step import stream_to_glb as stream_mod
    from ada.comms.rest.converters import ada_export
    from ada.comms.rest.converters.pipelines import _pipeline_to_track_name

    if tess_track_by_name(_pipeline_to_track_name("libtess2") or "") is None:
        pytest.skip("no libtess2 track in this environment")

    def native_fails(*a, **k):
        raise RuntimeError("native reader gave up")

    def stream_skips(src, out, **k):
        pathlib.Path(out).write_bytes(b"glTF")
        return {"total": 5, "skipped": 1, "reasons": {"unsupported": 1}}

    monkeypatch.setattr(native_mod, "native_adacpp_available", lambda: True)
    monkeypatch.setattr(native_mod, "native_step_to_glb", native_fails)
    monkeypatch.setattr(stream_mod, "stream_step_to_glb", stream_skips)
    src = tmp_path / "m.step"
    src.write_text("ISO-10303-21;")
    out = ada_export._via_ada(src, ".step", "glb", lambda *a: None, step_glb_pipeline="adacpp-native")
    assert pathlib.Path(out).read_bytes() == b"glTF"

    record = engine_record.parse(capsys.readouterr().err)
    assert record["fallbacks"][0]["from"] == "adacpp:native"
    assert "native reader gave up" in record["fallbacks"][0]["reason"]
    assert record["engine"].startswith("adacpp:")
    assert record["skipped"] == 1 and record["total"] == 5


def test_what_the_user_has_to_know_reaches_the_job(capsys):
    """From the child's marker to the answer the page polls, by the queue's record and by an own worker's."""
    from ada.comms.rest.local_jobs import LocalJob, _apply_update
    from ada.comms.rest.queue import Job

    engine_record.warn("1 shapes: left out: cover")
    engine_record.warn("1 shapes: left out: cover")
    engine_record.ran("occ STEP writer")
    log = capsys.readouterr().err.encode()

    lines = engine_record.warnings_in(log)
    assert lines == ["1 shapes: left out: cover"]
    assert engine_record.warnings_in(None) == engine_record.warnings_in(b"nothing") == []
    meta: dict = {}
    _attach_cpp_profiles(meta, log)
    assert meta["warnings"] == lines

    queued = Job(job_id="j", source_key="a.ifc", derived_key="d", status="done", warnings=lines)
    assert Job.from_json(queued.to_json()).warnings == lines
    local = LocalJob(job_id="j", plugin_id="p", scope_kind="shared", scope_id=None, derived_key="d")
    assert "warnings" not in local.as_json()
    _apply_update(local, {"status": "done", "warnings": lines})
    assert local.as_json()["warnings"] == lines


@pytest.mark.parametrize("text", [None, "1 shapes: left out: cover"])
def test_the_worker_puts_it_on_the_finished_job(tmp_path, monkeypatch, capsys, text):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from ada.comms.rest.formats import convert as handler
    from ada.comms.rest.queue import Job
    from ada.comms.rest.scope import Scope

    if text:
        engine_record.warn(text)
    log = capsys.readouterr().err.encode()
    out = tmp_path / "out.step"
    out.write_text("ISO-10303-21;")

    async def converted(*_, **__):
        return SimpleNamespace(
            exit_code=0,
            signal_name=None,
            out_path=out,
            log_bytes=log,
            profile_bytes=None,
            final_metrics={},
            cleanup_output=lambda: None,
        )

    monkeypatch.setattr(handler, "run_isolated_convert", converted)
    monkeypatch.setattr(handler, "_audit_done", AsyncMock())
    queue, storage = AsyncMock(), AsyncMock()
    ctx = SimpleNamespace(
        scope=Scope.shared(),
        storage=storage,
        queue=queue,
        db_pool=None,
        started_at=0.0,
        src_path=tmp_path / "a.ifc",
        made_from=None,
        on_progress=lambda *a: None,
        fetch=SimpleNamespace(
            src_suffix=".ifc",
            sif_reduced=False,
            sin_source_uri=None,
            source_fetch_mode=None,
            fetch_ms=0,
            fetch_bytes=None,
        ),
        settings=SimpleNamespace(profile_enabled=False, env_overrides={}, timeout_s=None),
    )
    job = Job(job_id="j", source_key="a.ifc", derived_key="d.step", status="running", target_format="step")
    asyncio.run(handler._run_convert(job=job, ctx=ctx))

    last = queue.update.await_args_list[-1].kwargs
    assert (last["status"], last.get("warnings")) == ("done", [text] if text else None)
