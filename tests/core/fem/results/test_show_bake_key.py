"""Which results share a stored bake when they are shown: those of one file with the same fields and steps."""

from __future__ import annotations

import json

import numpy as np
import pytest

from ada.fem.results import show_streaming
from ada.fem.results.artefacts.formats import BLOB_HEADER_BYTES

from .comparing import make_result, node_field


@pytest.fixture
def select(tmp_path, monkeypatch):
    """``select({step: value, ...})``: a result that holds these steps of one and the same file."""
    monkeypatch.setenv(show_streaming.ENV_FEA_BAKE_DIR, str(tmp_path / "bakes"))
    source = tmp_path / "run.res"
    source.write_text("one file")

    def _select(steps):
        result = make_result("run", [node_field(step, value) for step, value in steps.items()])
        result.results_file_path = source
        return result

    return _select


def _baked(result):
    """The steps of field U in the bake that showing ``result`` uses, and its values."""
    bake_dir, _ = show_streaming.bake_for_show(result)
    (field,) = json.loads((bake_dir / show_streaming.MANIFEST_NAME).read_text())["fields"]
    blob = (bake_dir / "fea.U.bin").read_bytes()
    return [step["value"] for step in field["steps"]], np.frombuffer(blob[BLOB_HEADER_BYTES:], dtype="<f4").tolist()


def test_two_times_between_the_same_whole_numbers_have_a_bake_each(select):
    assert _baked(select({0.25: 1.0})) == ([0.25], [0, 1, 2])
    assert _baked(select({0.5: 10.0})) == ([0.5], [0, 10, 20])
    assert _baked(select({0: 100.0})) == ([0.0], [0, 100, 200])


def test_the_same_steps_share_a_bake_however_they_are_typed(select):
    def key(*steps):
        return show_streaming.bake_id_for(select(dict.fromkeys(steps, 1.0)))

    assert key(1, 2) == key(1.0, 2.0) == key(np.int64(1), np.float32(2))
    assert key(0.25, 1) == key(np.float32(0.25), 1.0)
    assert len({key(0.25), key(0.5), key(0), key(0.25, 0.5), key(1)}) == 5
