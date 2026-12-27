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
