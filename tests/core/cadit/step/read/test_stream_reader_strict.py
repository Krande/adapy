"""A strict STEP read never drops a solid silently.

* A root the pure-Python reader cannot resolve -- here a dangling reference -- raises
  ``StepStreamUnsupported`` (chained to the cause) unless the read is ``tolerant``. It used to be
  logged and dropped whatever the mode, so ``from_step(reader="auto")`` imported the file without
  that solid and never reached its OCC fallback.
* ``auto`` reads a file with curve-set roots with the strict reader too. It used to turn
  ``tolerant`` on for those files, so an unsupported solid in one was skipped instead of falling
  back to OCC.
"""

from __future__ import annotations

import pathlib
import re

import pytest

import ada
from ada import Beam, Plate, Section
from ada.cadit.step.read import native_reader, stream_reader
from ada.cadit.step.read.stream_reader import StepStreamUnsupported, stream_read_step

ROOT = pathlib.Path(__file__).resolve().parents[5]


def _model():
    a = ada.Assembly("A") / ada.Part("P")
    p = a.get_part("P")
    p.add_beam(
        Beam(
            "ipe",
            (0, 0, 0),
            (1, 0, 0),
            Section("ipe", "IPE", h=0.2, w_btn=0.1, w_top=0.1, t_w=0.01, t_fbtn=0.01, t_ftop=0.01),
        )
    )
    p.add_plate(Plate("pl", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01))
    return a


@pytest.fixture
def dangling(tmp_path):
    """A STEP file whose first CARTESIAN_POINT is gone: one solid references a missing entity."""
    out = tmp_path / "ok.stp"
    _model().to_stp(out, writer="stream")
    lines = out.read_text().splitlines()
    first_point = next(i for i, ln in enumerate(lines) if re.match(r"#\d+\s*=\s*CARTESIAN_POINT", ln))
    del lines[first_point]
    bad = tmp_path / "dangling.stp"
    bad.write_text("\n".join(lines) + "\n")
    return bad


@pytest.fixture
def wire(tmp_path):
    """A STEP file whose only root is a GEOMETRIC_CURVE_SET (a SAT wire body)."""
    out = tmp_path / "wire.step"
    ada.from_acis(ROOT / "files/sat_files/single_beam_sesam.sat").to_stp(out)
    return out


@pytest.fixture
def python_reader_only(monkeypatch):
    monkeypatch.setattr(native_reader, "native_adacpp_step_available", lambda: False)


@pytest.mark.parametrize("local_pool", [True, False])
def test_a_strict_read_raises_on_an_unresolvable_root(dangling, local_pool):
    with pytest.raises(StepStreamUnsupported, match="unresolved reference") as info:
        list(stream_read_step(dangling, local_pool=local_pool))
    assert isinstance(info.value.__cause__, KeyError)


@pytest.mark.parametrize("local_pool", [True, False])
def test_a_tolerant_read_skips_it_and_keeps_the_rest(dangling, local_pool):
    assert len(list(stream_read_step(dangling, local_pool=local_pool, tolerant=True))) == 1


def _count_doc_reads(monkeypatch):
    import ada.cad.doc as doc

    reached = []

    def _doc_backend():
        reached.append(True)
        raise RuntimeError("OCC reader reached")

    monkeypatch.setattr(doc, "active_doc_backend", _doc_backend)
    return reached


def test_auto_falls_back_to_occ_instead_of_dropping_the_solid(dangling, monkeypatch, python_reader_only):
    reached = _count_doc_reads(monkeypatch)
    with pytest.raises(RuntimeError, match="OCC reader reached"):
        ada.from_step(dangling, reader="auto")
    assert reached


@pytest.mark.parametrize("reader", ["stream", "kernel_free"])
def test_the_kernel_free_readers_raise(dangling, monkeypatch, python_reader_only, reader):
    reached = _count_doc_reads(monkeypatch)
    with pytest.raises(StepStreamUnsupported):
        ada.from_step(dangling, reader=reader)
    assert not reached


def test_tolerant_reads_what_it_can(dangling, python_reader_only):
    a = ada.from_step(dangling, reader="tolerant")
    assert sum(len(p.shapes) for p in a.get_all_parts_in_assembly(include_self=True)) == 1


@pytest.mark.parametrize("reader", ["auto", "kernel_free"])
def test_curve_set_files_are_read_strictly(wire, monkeypatch, reader):
    """Files with curve-set roots skip the (solid-only) native reader; the Python reader that reads
    them instead is strict, so an unsupported solid in one still reaches auto's OCC fallback."""
    seen = []
    real = stream_reader.stream_read_step

    def _spy(path, **kw):
        seen.append(kw)
        return real(path, **kw)

    monkeypatch.setattr(stream_reader, "stream_read_step", _spy)
    model = ada.from_step(wire, reader=reader)
    assert sum(len(p.shapes) for p in model.get_all_parts_in_assembly(include_self=True)) == 1
    assert seen and all(kw["tolerant"] is False for kw in seen)


def test_auto_falls_back_to_occ_for_an_unsupported_solid_in_a_curve_set_file(wire, monkeypatch):
    real = stream_reader.stream_read_step

    def _unsupported(path, **kw):  # a generator, as stream_read_step is
        # The file's curve set reads; a solid beside it is outside the reader's scope -- strict
        # raises, tolerant skips it and yields the rest (which then looks like a complete read).
        if not kw.get("tolerant"):
            raise StepStreamUnsupported("an entity outside the streaming reader's scope")
        yield from real(path, **kw)

    monkeypatch.setattr(stream_reader, "stream_read_step", _unsupported)
    reached = _count_doc_reads(monkeypatch)
    with pytest.raises(RuntimeError, match="OCC reader reached"):
        ada.from_step(wire, reader="auto")
    assert reached
