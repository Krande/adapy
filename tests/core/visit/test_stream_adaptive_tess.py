"""The streaming STEP->GLB libtess2 path honours adaptive tessellation coarsening
(ADA_STREAM_TESS_MODEL_SCALE) — small features in a large model tessellate coarser, so a big
assembly (e.g. the boiler) doesn't over-tessellate every small pipe/torus into a slivery crows-nest.

Regression for scene_from_step_stream, which previously tessellated at a fixed angular ceiling with
no model_scale (unlike native_step_to_glb, which already coarsens by default).
"""

from __future__ import annotations

import json
import struct

import pytest


def _glb_tris(path: str) -> int:
    d = open(path, "rb").read()
    jlen = struct.unpack("<I", d[12:16])[0]
    g = json.loads(d[20 : 20 + jlen])
    return sum(g["accessors"][p["indices"]]["count"] // 3 for m in g["meshes"] for p in m["primitives"])


@pytest.mark.adacpp  # needs the adacpp kernel; deselected where it is absent
def test_stream_model_scale_coarsens(tmp_path, monkeypatch):
    pytest.importorskip("adacpp")
    import ada
    from ada.cad import active_backend

    if not hasattr(active_backend(), "tessellate_stream"):
        pytest.skip("adacpp build has no tessellate_stream")
    from ada.visit.scene_handling.scene_from_step_stream import (
        StepStreamSource,
        convert_step_stream_to_glb,
    )

    # small cylinders (r=15) spread across a large extent -> features << model scale
    objs = [ada.PrimCyl(f"c{i}", (i * 2000, 0, 0), (i * 2000, 0, 200), 15) for i in range(5)]
    step = tmp_path / "cyls.stp"
    (ada.Assembly("t") / (ada.Part("p") / objs)).to_stp(str(step))

    monkeypatch.setenv("ADA_STREAM_TESS_PIPELINE", "libtess2")

    monkeypatch.setenv("ADA_STREAM_TESS_MODEL_SCALE", "0")  # adaptive off
    convert_step_stream_to_glb(StepStreamSource(str(step)), str(tmp_path / "off.glb"))
    fine = _glb_tris(str(tmp_path / "off.glb"))

    monkeypatch.setenv("ADA_STREAM_TESS_MODEL_SCALE", "20000")  # features << 1% => coarsened
    convert_step_stream_to_glb(StepStreamSource(str(step)), str(tmp_path / "on.glb"))
    coarse = _glb_tris(str(tmp_path / "on.glb"))

    assert fine > 0 and coarse > 0
    assert coarse < fine * 0.5, f"adaptive coarsening had no effect: {coarse} vs {fine}"


@pytest.mark.adacpp  # needs the adacpp kernel; deselected where it is absent
def test_each_conversion_uses_its_own_model_scale(tmp_path, monkeypatch):
    """The adaptive model scale is estimated per conversion and handed to the tessellator in its
    settings. It used to be written to the process environment by the first conversion and then
    reused by every later one, so a large model converted after a small one was meshed at the small
    model's scale."""
    pytest.importorskip("adacpp")
    import os
    import shutil

    import ada
    import ada.cadit.step.model_scale as model_scale_mod
    from ada.cad import active_backend

    if not hasattr(active_backend(), "tessellate_stream"):
        pytest.skip("adacpp build has no tessellate_stream")
    from ada.visit.scene_handling.scene_from_step_stream import (
        StepStreamSource,
        convert_step_stream_to_glb,
    )

    objs = [ada.PrimCyl(f"c{i}", (i * 2000, 0, 0), (i * 2000, 0, 200), 15) for i in range(5)]
    small = tmp_path / "small.stp"
    (ada.Assembly("t") / (ada.Part("p") / objs)).to_stp(str(small))
    large = tmp_path / "large.stp"
    shutil.copy(small, large)
    # Same geometry, two model extents: the estimate is what differs between the conversions.
    scales = {small.name: 300.0, large.name: 20_000.0}
    monkeypatch.setattr(model_scale_mod, "estimate_step_model_scale", lambda p, **_: scales[os.path.basename(p)])

    monkeypatch.setenv("ADA_STREAM_TESS_PIPELINE", "libtess2")
    monkeypatch.delenv("ADA_STREAM_TESS_MODEL_SCALE", raising=False)
    monkeypatch.delenv("ADA_STREAM_TESS_ADAPTIVE", raising=False)

    convert_step_stream_to_glb(StepStreamSource(str(small)), str(tmp_path / "small.glb"))
    convert_step_stream_to_glb(StepStreamSource(str(large)), str(tmp_path / "large.glb"))
    n_small = _glb_tris(str(tmp_path / "small.glb"))
    n_large = _glb_tris(str(tmp_path / "large.glb"))

    assert "ADA_STREAM_TESS_MODEL_SCALE" not in os.environ, "a conversion leaked its model scale"
    assert n_small > 0 and n_large > 0
    assert n_large < n_small * 0.8, f"the large model was meshed at the small model's scale: {n_large} vs {n_small}"
