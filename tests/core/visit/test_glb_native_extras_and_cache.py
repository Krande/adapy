"""Native GLB record writer honours gltf_asset_extras_dict, caches NGEOM blobs, and matches Python writer."""

from __future__ import annotations

import io
import json
import os
import struct

import numpy as np
import pytest

pytest.importorskip("adacpp")

import ada  # noqa: E402
from ada import Beam, Part, Plate  # noqa: E402
from ada.cadit.ngeom.export import clear_ngeom_blob_cache  # noqa: E402
from ada.visit.glb_export import last_report  # noqa: E402
from ada.visit.render_params import FEARenderParams, RenderParams  # noqa: E402


def _parse_glb_json(data: bytes) -> dict:
    assert data[:4] == b"glTF"
    json_len = struct.unpack("<I", data[12:16])[0]
    return json.loads(data[20 : 20 + json_len])


def _sample_assembly(offset_x: float = 0.0) -> ada.Assembly:
    b1 = Beam("bm_1", (0, 0, 0), (4, 0, 0), "IPE300")
    b2 = Beam("bm_2", (0, 2, 0), (4, 2, 0), "HP220x10")
    pl = Plate("pl_1", [(0, 0), (4, 0), (4, 2), (0, 2)], 0.012, origin=(0, 0, 0), normal=(0, 0, 1), xdir=(1, 0, 0))
    p = Part("deck", placement=ada.Placement(origin=(offset_x, 0, 0))) / [b1, b2, pl]
    return ada.Assembly("Model") / [p]


def test_native_writer_honours_gltf_asset_extras_dict():
    asm = _sample_assembly(offset_x=10.0)
    extras = {"generated_grid": {"deck": {"faces": {"x": [0.0, 4.0], "y": [0.0, 2.0], "z": [0.0]}}}}
    params = RenderParams(
        stream_from_ifc_store=False,
        gltf_asset_extras_dict=extras,
        fea_params=FEARenderParams(solid_beams=False),
    )

    buf_native = io.BytesIO()
    asm.to_gltf(buf_native, params=params)
    assert last_report().writer == "native"

    buf_python = io.BytesIO()
    asm.to_gltf(buf_python, params=params, writer="python")
    assert last_report().writer == "python"

    jn = _parse_glb_json(buf_native.getvalue())
    jp = _parse_glb_json(buf_python.getvalue())

    assert jn["asset"]["extras"]["generated_grid"] == extras["generated_grid"]
    assert jn["asset"]["extras"]["model_stats"] == jp["asset"]["extras"]["model_stats"]

    dn = jn["extensions"]["ADA_EXT_data"]["design_objects"][0]
    dp = jp["extensions"]["ADA_EXT_data"]["design_objects"][0]

    def _strip_none(obj):
        if isinstance(obj, dict):
            return {k: _strip_none(v) for k, v in obj.items() if v is not None}
        if isinstance(obj, list):
            return [_strip_none(v) for v in obj]
        return obj

    assert dn["object_metadata"] == dp["object_metadata"]
    assert _strip_none(dn["stats"]) == _strip_none(dp["stats"])


def test_ngeom_blob_cache_matches_uncached_across_edits():
    clear_ngeom_blob_cache()
    params = RenderParams(stream_from_ifc_store=False, gltf_asset_extras_dict={"tag": 1})

    # First export populates NGEOM blob cache
    asm1 = _sample_assembly()
    buf1 = io.BytesIO()
    asm1.to_gltf(buf1, params=params, meshopt=False)
    assert last_report().writer == "native"

    # Second export with a modified beam section + unchanged plate must match uncached exactly
    asm2 = _sample_assembly()
    asm2.parts["deck"].beams.from_name("bm_1").section = ada.Section.from_str("IPE400")
    buf_cached = io.BytesIO()
    asm2.to_gltf(buf_cached, params=params, meshopt=False)

    os.environ["ADA_NGEOM_CACHE"] = "0"
    try:
        buf_uncached = io.BytesIO()
        asm2.to_gltf(buf_uncached, params=params, meshopt=False)
    finally:
        os.environ.pop("ADA_NGEOM_CACHE", None)

    assert _parse_glb_json(buf_cached.getvalue()) == _parse_glb_json(buf_uncached.getvalue())


def test_beam_offset_helper_fast_path_matches_rotated_and_translated():
    # Identity, pure translation, and 90-deg rotation around Z
    for placement in (
        ada.Placement(),
        ada.Placement(origin=(12.5, -3.2, 4.0)),
        ada.Placement(origin=(1.0, 2.0, 3.0), xdir=(0, 1, 0), zdir=(0, 0, 1)),
    ):
        bm = Beam("b", (0, 0, 0), (5, 0, 0), "TG500x200x10x20", justification="flush top")
        p = Part("p", placement=placement) / [bm]
        cog1, mass1 = bm.get_cog_and_mass()
        cog2 = bm.get_cog()
        mass2 = bm.get_mass()
        assert np.allclose(cog1, cog2, atol=1e-9)
        assert abs(mass1 - mass2) < 1e-9
        # Verify assembly-level calculate_cog agrees
        res = p.calculate_cog()
        assert np.allclose(res.p.get_3d(), cog1, atol=1e-9)
        assert abs(res.tot_mass - mass1) < 1e-9
