"""Several nodes of one subject as one model (``ada.assets.parts``): the merge keeps every element's
triangles, name and pick range, shares the levels above the nodes, and says which row and which own
ids each node has; the wrapping builder reuses what is built and stores what is not."""

from __future__ import annotations

import dataclasses
import json
import struct

import pytest

from ada.assets.build import (
    BuildError,
    BuildProvenance,
    BuildSummary,
    NothingToBuild,
    parse_build_summary,
    read_glb_provenance,
)
from ada.assets.builders import BuildRequest, finish_build_summary
from ada.assets.parts import (
    PartsBuilder,
    _chunks,
    _write_glb,
    merge_part_glbs,
    parts_fingerprint,
    parts_node,
)

RED = {"pbrMetallicRoughness": {"baseColorFactor": [1.0, 0.0, 0.0, 1.0]}}
BLUE = {"pbrMetallicRoughness": {"baseColorFactor": [0.0, 0.0, 1.0, 1.0]}}


def glb(rows: dict, elements: dict[str, float], material=RED, up_axis="Z", **top) -> bytes:
    """One mesh named ``node0``; each element is one triangle at x = its value."""
    pos = b"".join(struct.pack("<9f", x, 0, 0, x, 1, 0, x, 0, 1) for x in elements.values())
    n = 3 * len(elements)
    idx = struct.pack(f"<{n}I", *range(n))
    doc = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [
            {
                "nodes": [0],
                "extras": {
                    "id_hierarchy": rows,
                    "draw_ranges_node0": {rid: [3 * i, 3] for i, rid in enumerate(elements)},
                    "face_ranges_node0": {rid: [[0, 3, 7, 0]] for rid in elements},
                    "up_axis": up_axis,
                },
            }
        ],
        "nodes": [{"mesh": 0, "name": "node0"}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": n, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5125, "count": n, "type": "SCALAR"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos)},
            {"buffer": 0, "byteOffset": len(pos), "byteLength": len(idx)},
        ],
        "buffers": [{"byteLength": len(pos) + len(idx)}],
        "materials": [material],
        **top,
    }
    return _write_glb(doc, pos + idx)


SITE = {"1": ["Site", "*"], "5": ["Frame", "1"]}
A = glb({**SITE, "8": ["A", "5"]}, {"8": 10.0})
B = glb({**SITE, "9": ["B", 5]}, {"9": 20.0}, BLUE)  # the native writer gives the parent as a number
LEVEL = glb({**SITE, "6": ["Panel", "5"], "10": ["P1", "6"], "11": ["P2", "6"]}, {"10": 30.0, "11": 40.0})


def drawn(data: bytes) -> dict[str, float]:
    """Element id -> the x its triangle is at, through the ranges and buffers as a viewer reads them."""
    doc, binary = _chunks(data)
    extras = doc["scenes"][0]["extras"]
    out = {}
    for node in doc["nodes"]:
        primitive = doc["meshes"][node["mesh"]]["primitives"][0]
        pos, idx = (doc["accessors"][primitive["attributes"]["POSITION"]], doc["accessors"][primitive["indices"]])
        at = [doc["bufferViews"][a["bufferView"]]["byteOffset"] for a in (pos, idx)]
        for rid, (start, count) in extras[f"draw_ranges_{node['name']}"].items():
            assert count == 3
            first = struct.unpack_from("<I", binary, at[1] + 4 * start)[0]
            out[rid] = struct.unpack_from("<f", binary, at[0] + 12 * first)[0]
    return out


def names(data: bytes) -> dict[str, list[str]]:
    rows = _chunks(data)[0]["scenes"][0]["extras"]["id_hierarchy"]

    def path(rid):
        name, parent = rows[rid]
        return [*(path(parent) if parent != "*" else []), name]

    return {rid: path(rid) for rid in rows}


def test_the_levels_are_shared_and_every_element_keeps_its_triangles():
    data, parts = merge_part_glbs([("a", A), ("b", B), ("panel", LEVEL)])
    path, at = names(data), drawn(data)
    assert {"/".join(path[r]): x for r, x in at.items()} == {
        "group/Site/Frame/A": 10.0,
        "group/Site/Frame/B": 20.0,
        "group/Site/Frame/Panel/P1": 30.0,
        "group/Site/Frame/Panel/P2": 40.0,
    }
    assert len(path) == 8, "one top, two shared levels, two elements, and the panel's three rows"
    assert [(p["node"], path[p["row"]][-1], sorted(p["ids"].values())) for p in parts] == [
        ("a", "A", ["8"]),
        ("b", "B", ["9"]),
        ("panel", "Panel", ["10", "11"]),
    ]
    doc = _chunks(data)[0]
    assert len(doc["materials"]) == 2, "equal materials are one"
    extras = doc["scenes"][0]["extras"]
    assert extras["up_axis"] == "Z"
    for k in [k for k in extras if k.startswith("draw_ranges_")]:
        assert set(extras[k]) == set(extras[k.replace("draw_", "face_")]), "faces follow their element's id"


def test_equal_names_in_two_parts_stay_two_rows():
    data, parts = merge_part_glbs([("a", A), ("a2", glb({**SITE, "8": ["A", "5"]}, {"8": 11.0}))])
    assert parts[0]["row"] != parts[1]["row"]
    assert sorted(drawn(data).values()) == [10.0, 11.0]


def test_a_part_inside_another_keeps_both():
    data, parts = merge_part_glbs(
        [("panel", LEVEL), ("p1", glb({**SITE, "6": ["Panel", "5"], "10": ["P1", "6"]}, {"10": 30.0}))]
    )
    assert len(drawn(data)) == 3
    assert not set(parts[0]["ids"]) & set(parts[1]["ids"])


def test_a_part_with_several_tops_gets_a_row_of_its_own():
    data, parts = merge_part_glbs([("n", glb({"1": ["X", "*"], "2": ["Y", "*"]}, {"1": 1.0, "2": 2.0})), ("a", A)])
    path = names(data)
    assert path[parts[0]["row"]] == ["group", "n"]
    assert sorted("/".join(path[r]) for r in parts[0]["ids"]) == ["group/n/X", "group/n/Y"]


@pytest.mark.parametrize(
    "other, says",
    [
        (glb({"1": ["X", "*"]}, {"1": 1.0}, up_axis="Y"), "up axis"),
        (glb({"1": ["X", "*"]}, {"1": 1.0}, textures=[{}]), "textures"),
        (glb({"1": ["X", "*"]}, {}), "names no elements"),
        (b"no glb", "not a GLB"),
    ],
)
def test_what_cannot_be_merged_is_refused_not_dropped(other, says):
    with pytest.raises(BuildError, match=says):
        merge_part_glbs([("a", A), ("x", other)])


def test_an_empty_document_extension_is_left_out_and_one_with_objects_refused():
    def ext(objects):
        block = {"ADA_EXT_data": {"design_objects": objects, "simulation_objects": []}}
        return glb({"1": ["X", "*"]}, {"1": 1.0}, extensions=block, extensionsUsed=["ADA_EXT_data"])

    data, _ = merge_part_glbs([("a", A), ("x", ext([]))])
    assert "extensionsUsed" not in _chunks(data)[0]
    with pytest.raises(BuildError, match="extensions"):
        merge_part_glbs([("a", A), ("x", ext([{"name": "o"}]))])


def test_the_key_is_the_set_of_nodes_and_their_builds():
    assert parts_node(["b", "a"]) == parts_node(["a", "b", "a"]) != parts_node(["a", "c"])
    assert parts_fingerprint([("a", "1"), ("b", "2")]) == parts_fingerprint([("b", "2"), ("a", "1")])
    assert parts_fingerprint([("a", "1"), ("b", "2")]) != parts_fingerprint([("a", "1"), ("b", "3")])


# --- the builder ---------------------------------------------------------------------------------


class Storage(dict):
    def get_bytes(self, key):
        return self[key]

    def put_bytes(self, key, data, content_encoding=None):
        self[key] = data


class Builder:
    """Builds ``options['glb']``; no GLB is a node with nothing to draw."""

    def __init__(self):
        self.built = []

    def build(self, options, *, request, storage, derived_prefix, **_):
        self.built.append(request.node)
        if options["glb"] is None:
            raise NothingToBuild(f"{request.node} is empty")
        storage.put_bytes(f"{derived_prefix}/model.glb", options["glb"])
        provenance = BuildProvenance(**dataclasses.asdict(request), built_at="now")
        return BuildSummary(
            ok=True, glb_key=f"{derived_prefix}/model.glb", provenance=provenance, counts={"drawn": 1}, warnings=("w",)
        )


def request(node: str) -> BuildRequest:
    return BuildRequest("p", "c", "S", "r1", node, f"fp-{node}", "r1")


def part(node: str, data) -> dict:
    return {**dataclasses.asdict(request(node)), "options": {"glb": data}, "derived_prefix": f"d/{node}"}


def run(builder, parts, storage):
    out = PartsBuilder(builder, parts).build(
        {}, request=request("group-x"), storage=storage, scope=None, derived_prefix="d/g"
    )
    return finish_build_summary(out, True, request("group-x"), derived_prefix="d/g")


def test_built_parts_are_reused_and_missing_ones_stored_as_their_own_builds():
    builder, storage = Builder(), Storage()
    first = run(builder, [part("a", A), part("b", B)], storage)
    assert builder.built == ["a", "b"]
    assert parse_build_summary(storage["d/a/summary.json"]).glb_key == "d/a/model.glb"
    assert read_glb_provenance(storage["d/g/model.glb"])["node"] == "group-x"
    named = _chunks(storage["d/g/model.glb"])[0]["scenes"][0]["extras"]["ada_parts"]
    assert (named["provider"], named["collection"], named["subject"], named["revision"]) == ("p", "c", "S", "r1")
    assert [(p["node"], p["row"], p["ids"]) for p in named["parts"]] == [
        (p["node"], p["row"], p["ids"]) for p in first.parts
    ]
    assert first.counts == {"drawn": 2} and first.warnings == ("w",)
    # The document survives the store, parts and all.
    assert parse_build_summary(json.dumps(first.to_dict())).parts == first.parts
    assert [p["glb_key"] for p in first.parts] == ["d/a/model.glb", "d/b/model.glb"]
    # Each part says what its own row is called, so a caller can tell it got the node it meant.
    rows = _chunks(storage["d/g/model.glb"])[0]["scenes"][0]["extras"]["id_hierarchy"]
    assert [p["name"] for p in first.parts] == [rows[p["row"]][0] for p in first.parts]

    run(builder, [part("a", A), part("b", B), part("panel", LEVEL)], storage)
    assert builder.built == ["a", "b", "panel"], "only the new one"
    del storage["d/a/model.glb"]
    run(builder, [part("a", A), part("b", B)], storage)
    assert builder.built[3:] == ["a"], "a part whose GLB is gone is built again"


def test_a_part_with_nothing_to_draw_is_listed_and_left_out():
    builder, storage = Builder(), Storage()
    out = run(builder, [part("a", A), part("void", None)], storage)
    assert out.parts[1] == {"node": "void", "empty": True, "error": "void is empty"}
    run(builder, [part("a", A), part("void", None)], storage)
    assert builder.built == ["a", "void"], "an empty answer is remembered too"
    with pytest.raises(NothingToBuild):
        run(builder, [part("void", None)], storage)
