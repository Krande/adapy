"""Parity validation runs in the memory-capped fork, not the worker process.

Re-deriving a source to ifc/xml/step and reloading each can spike RAM (or trip
a native CAD crash). The worker runs parity through ``run_isolated_convert`` so
an OOM / SIGABRT dies in the child — the cell fails — instead of taking the pod
down. This pins that the child wrapper produces a valid JSON parity result the
parent can read back.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time

import pytest

from ada.comms.rest.converter import ConverterRegistry
from ada.comms.rest.subprocess_convert import HAVE_POSIX_FORK, run_isolated_convert
from ada.comms.rest.worker import _parity_child

# Every test here runs the parity check through the forking child wrapper, so
# the whole module is POSIX-only. Gate on the capability flag, not sys.platform.
pytestmark = pytest.mark.skipif(
    not HAVE_POSIX_FORK,
    reason="run_isolated_convert needs os.fork + fcntl (POSIX only); the REST worker is Linux-only",
)


def test_parity_child_runs_in_isolated_fork(fem_files):
    src = fem_files / "sesam/single_beam.xml"
    formats = [t for t in ("ifc", "xml", "step") if t in ConverterRegistry.targets_for(".xml")]
    assert formats, "expected .xml to have structure-preserving targets for parity"

    result = asyncio.run(
        run_isolated_convert(
            _parity_child,
            src,
            str(src),
            "parity",
            # No ``produced`` blobs -> the child takes the offline re-derive path
            # (parity_for_source_file). For a Genie-XML source that is the count-based
            # cross_format_parity; the audit worker instead passes produced blobs.
            convert_kwargs={},
            timeout_s=300,
        )
    )

    # The whole check ran in the forked child and came back cleanly.
    assert result.exit_code == 0, f"signal={result.signal_name} error={result.error}"
    assert result.out_path is not None
    payload = json.loads(result.out_path.read_text())
    result.cleanup_output()

    assert payload["consistent"] is True
    assert payload["counts"]["source"] >= 1
    # Every derived format reloaded to the same element count as the source.
    for fmt in formats:
        assert payload["counts"].get(fmt) == payload["expected"]
    assert payload["summary"].startswith("[OK]")


@pytest.mark.parametrize("suffix", [".xml", ".gnx", ".GNX"])
def test_a_genie_source_counts_its_produced_files(monkeypatch, suffix):
    """A GeniE workspace (``.gnx``) takes the produced-files count path, as a concept XML does,
    not the geometry path for other CAD sources."""
    from ada.cadit import visual_parity
    from ada.cadit.visual_parity import ParityResult

    taken = []

    def counted(source_key, produced, source_path=None):
        taken.append("count")
        return ParityResult(counts={}, expected=0, consistent=True)

    def geometry(source_key, produced):
        taken.append("geometry")
        return ParityResult(counts={}, expected=0, consistent=True)

    monkeypatch.setattr(visual_parity, "parity_gxml_from_produced_files", counted)
    monkeypatch.setattr(visual_parity, "parity_from_produced_files", geometry)
    _parity_child(None, f"models/m{suffix}", "parity", lambda *a: None, produced={"xml": None})
    assert taken == ["count"]


@pytest.mark.parametrize("fault", [False, True])
def test_the_step_file_of_an_ifc_source_is_read_back(tmp_path, fault):
    """A solid that is not in the produced STEP file makes the cell a failure, which says which one it is."""
    import ada

    def model(*objects):
        return ada.Assembly("a") / (ada.Part("p") / list(objects))

    beam, tube = ada.Beam("beam", (0, 0, 0), (4, 0, 0), "IPE300"), ada.Beam("tube", (5, 0, 0), (5, 0, 2), "TUB300x20")
    ifc, step = tmp_path / "source.ifc", tmp_path / "produced.step"
    model(beam, tube).to_ifc(ifc)
    model(*([beam] if fault else [beam, tube])).to_stp(step, writer="stream")

    payload = json.loads(_parity_child(ifc, "models/source.ifc", "parity", lambda *a: None, produced={"step": step}))

    said = "failed (2 of 2 solids compared): 'tube': missing" if fault else "passed (2 of 2 solids compared)"
    assert payload["consistent"] is not fault
    assert payload["mismatches"] == ({"step_solids": said} if fault else {})
    assert payload["counts"]["step_solids"] == said and said in payload["summary"]


def test_an_ifc_source_without_a_step_file_is_not_checked(monkeypatch):
    from ada.cadit import visual_parity
    from ada.cadit.visual_parity import ParityResult

    monkeypatch.setattr(
        visual_parity,
        "parity_for_source_file",
        lambda path: ParityResult(counts={"source": 1}, expected=1, consistent=True),
    )
    payload = json.loads(_parity_child("a.ifc", "a.ifc", "parity", lambda *a: None, produced={"step": None}))
    assert payload["consistent"] is True and payload["mismatches"] == {}
    assert payload["counts"]["step_solids"] == payload["skipped"]["step_solids"]
    assert payload["skipped"]["step_solids"].startswith("not checked (0 of 0 solids compared): there is no STEP file")


def _counts(monkeypatch, before=lambda: None):
    from ada.cadit import visual_parity
    from ada.cadit.visual_parity import ParityResult

    def counted(path):
        before()
        return ParityResult(counts={"source": 1}, expected=1, consistent=True)

    monkeypatch.setattr(visual_parity, "parity_for_source_file", counted)


@pytest.mark.parametrize("cell_s, given", [(None, 120), (0, 120), (1000, 120), (60, 55)])
def test_the_read_back_gets_what_the_counts_leave_of_the_time_and_the_limit_of_the_cell(monkeypatch, cell_s, given):
    from ada.cadit.step import read_back

    order, limits = [], []

    def checked(ifc, step, time_limit_s, memory_limit):
        order.append("read back")
        limits.append((time_limit_s, memory_limit))
        return read_back.ReadBack(read_back.PASSED, 1, 1)

    _counts(monkeypatch, lambda: order.append("counts"))
    monkeypatch.setattr(read_back, "read_back_ifc_to_step", checked)
    monkeypatch.setenv("ADA_CONVERT_MEM_LIMIT_MB", "700")
    _parity_child("a.ifc", "a.ifc", "parity", lambda *a: None, produced={"step": "a.step"}, timeout_s=cell_s)
    assert order == ["counts", "read back"]
    assert limits == [(pytest.approx(given, abs=2), 700 * 1024 * 1024)]


def test_a_cell_without_time_for_the_read_back_keeps_its_counts(monkeypatch):
    _counts(monkeypatch)
    payload = json.loads(
        _parity_child("a.ifc", "a.ifc", "parity", lambda *a: None, produced={"step": "a.step"}, timeout_s=3)
    )
    assert payload["consistent"] is True and payload["counts"]["source"] == 1
    assert "the counts took the time of the cell" in payload["skipped"]["step_solids"]


@pytest.mark.parametrize("ended_by", ["TIMEOUT", "CANCELLED", "OOM"])
def test_the_end_of_a_cell_ends_the_process_that_reads_the_step_file(tmp_path, monkeypatch, ended_by):
    import fcntl

    from ada.cadit.step import read_back
    from ada.comms.rest import subprocess_convert

    held = tmp_path / "held"
    held.touch()
    # The system frees the lock when the process ends, also one that nobody has waited for yet.
    code = "import fcntl, sys, time; f = open(sys.argv[1]); fcntl.flock(f, fcntl.LOCK_EX); time.sleep(60)"

    def cell(*args, **kwargs):
        read_back._run_watched([sys.executable, "-c", code, str(held)], None, 60, 1 << 40)

    def runs():
        with open(held) as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    seen = []

    def over_the_limit(pid):
        seen.append(runs())
        return 1 << 40 if ended_by == "OOM" and seen[-1] else 0

    async def cancel():
        return ended_by == "CANCELLED"

    monkeypatch.setattr(subprocess_convert, "_read_rss_kb", over_the_limit)
    monkeypatch.setenv("ADA_CONVERT_MEM_LIMIT_MB", "100000")
    timeout_s = 2 if ended_by == "TIMEOUT" else 60
    result = asyncio.run(run_isolated_convert(cell, "a", "a", "parity", timeout_s=timeout_s, cancel_check=cancel))
    assert result.signal_name == ended_by and any(seen)
    end = time.monotonic() + 5
    while runs() and time.monotonic() < end:
        time.sleep(0.05)
    assert not runs()


def test_a_step_file_that_cannot_be_read_fails_the_cell(tmp_path, monkeypatch):
    import ada

    ifc, step = tmp_path / "source.ifc", tmp_path / "produced.step"
    (ada.Assembly("a") / (ada.Part("p") / [ada.PrimBox("box", (0, 0, 0), (1, 2, 3))])).to_ifc(ifc)
    step.touch()
    _counts(monkeypatch)
    payload = json.loads(_parity_child(ifc, "source.ifc", "parity", lambda *a: None, produced={"step": step}))
    assert payload["consistent"] is False
    assert "the CAD kernel cannot read the file" in payload["mismatches"]["step_solids"]
