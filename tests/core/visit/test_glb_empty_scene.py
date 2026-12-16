"""A model with no drawable geometry becomes a valid GLB with an empty scene, and a warning, instead of trimesh's
"can't export an empty scene"."""

import json
import struct

import pytest
import trimesh

import ada
from ada.visit import glb_export


def _empty_part() -> ada.Assembly:
    return ada.Assembly("a") / ada.Part("empty")


def _only_non_drawable() -> ada.Assembly:
    """A material, a section, a node and a shape with no geometry: nothing to draw."""
    p = ada.Part("p")
    p.add_material(ada.Material("m"))
    p.add_section(ada.Section("s", from_str="IPE300"))
    p.nodes.add(ada.Node((0, 0, 0)))
    p.add_shape(ada.Shape("no_geom", None))
    return ada.Assembly("a") / p


@pytest.mark.parametrize("build", [_empty_part, _only_non_drawable])
def test_a_model_with_nothing_to_draw_gives_an_empty_glb(tmp_path, monkeypatch, build):
    warned = []
    monkeypatch.setattr(glb_export.logger, "warning", lambda msg, *a: warned.append(msg % a if a else msg))

    dest = tmp_path / "model.glb"
    build().to_gltf(dest)

    scene = trimesh.load(dest, force="scene")
    assert isinstance(scene, trimesh.Scene) and len(scene.geometry) == 0
    assert any("has no drawable geometry" in w for w in warned)
    assert glb_export.last_report().stats.get("empty_scene") is True


def test_the_empty_glb_is_valid_gltf():
    data = glb_export.EMPTY_GLB
    magic, version, length = struct.unpack_from("<4sII", data)
    assert (magic, version, length) == (b"glTF", 2, len(data))
    chunk_len, chunk_type = struct.unpack_from("<I4s", data, 12)
    assert chunk_type == b"JSON" and chunk_len % 4 == 0
    doc = json.loads(data[20 : 20 + chunk_len])
    assert doc["asset"]["version"] == "2.0"
    assert doc["scenes"] == [{}] and doc["scene"] == 0


def test_export_glb_of_an_empty_assembly_returns_the_empty_glb():
    data = glb_export.export_glb(_empty_part(), None)
    assert data == glb_export.EMPTY_GLB and glb_export.is_empty_glb(data)
    box = glb_export.export_glb(ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("b", (0, 0, 0), (1, 1, 1))), None)
    assert not glb_export.is_empty_glb(box)


def test_a_file_conversion_of_a_source_with_nothing_to_draw_is_refused(tmp_path):
    """A model export gives an empty GLB; converting a FILE with nothing renderable refuses, by name, rather than
    hand back an empty file."""
    from ada.cadit import wasm_convert

    src = tmp_path / "empty.xml"
    _empty_part().to_genie_xml(src)
    with pytest.raises(RuntimeError, match="source contains no renderable geometry"):
        wasm_convert.run("genie", "xml", "glb", str(src))
