"""The object hierarchy and the draw ranges of a GLB, written as text straight from the arrays.

The file has to say what a dict of every entry, given to ``json.dumps``, says: the same names,
parents and ranges, in the same order. ``_reference_extras`` is that dict, made the plain way. And
an entry must not cost Python objects: a FE mesh has millions.
"""

from __future__ import annotations

import copy
import gc
import json
import struct
import sys
import tracemalloc

import numpy as np
import pytest

import ada
from ada.fem import Elem
from ada.fem.shapes.definitions import LineShapes, ShellShapes
from ada.visit.gltf.graph import GraphNode, GraphNodeBlock, GraphStore, GroupRanges
from ada.visit.gltf.meshes import GroupReference, MergedMesh, MeshType
from ada.visit.render_params import RenderParams
from ada.visit.scene_converter import SceneConverter

AWKWARD_NAMES = ['say "hi"', "back\\slash", "Bjelke-ærøå-梁-🙂", "", 'a":{"b":[1,2]},"c', "tab\tline\n", "</script>"]


# --- the content, made the plain way ----------------------------------------------------------


def _reference_extras(graph: GraphStore) -> dict:
    """The hierarchy extras with an object per entry."""
    entries = []
    for n in graph.nodes.values():
        entries.append((n.node_id, [n.name, "*" if n.parent is None else n.parent.node_id]))
    entries.reverse()
    for block in graph.node_blocks:
        for label, node_id in zip(block.labels, block.node_ids):
            entries.append((str(node_id), [f"{block.prefix}{label}", block.parent.node_id]))
    if graph.node_blocks:
        entries.sort(key=lambda entry: -int(entry[0]))
    extras = {"id_hierarchy": dict(entries)}
    for buffer_id, mesh in graph.merged_meshes.items():
        ranges = {}
        for group in mesh.groups if isinstance(mesh, MergedMesh) else []:
            if isinstance(group, GroupRanges):
                for node_id, start, length in zip(group.node_ids, group.starts, group.lengths):
                    ranges[str(node_id)] = [int(start), int(length)]
            else:
                ref = group.node_ref
                node = ref if isinstance(ref, GraphNode) else graph.nodes.get(ref) or graph.hash_map[ref]
                ranges[node.node_id] = [int(group.start), int(group.length)]
        extras[f"draw_ranges_node{buffer_id}"] = ranges
    return extras


def _read(glb: bytes) -> tuple[dict, bytes]:
    """The tree and the binary chunk, after a check of the GLB's own lengths."""
    magic, version, total, json_len, json_type = struct.unpack_from("<4sIII4s", glb, 0)
    assert (magic, version, total, json_type) == (b"glTF", 2, len(glb), b"JSON")
    assert json_len % 4 == 0
    bin_len, bin_type = struct.unpack_from("<I4s", glb, 20 + json_len)
    assert bin_type == b"BIN\0" and 28 + json_len + bin_len == total
    return json.loads(glb[20 : 20 + json_len]), glb[28 + json_len :]


def _hierarchy_extras(tree: dict) -> dict:
    extras = tree["scenes"][0]["extras"]
    return {k: v for k, v in extras.items() if k == "id_hierarchy" or k.startswith("draw_ranges_node")}


def _in_order(value) -> str:
    return json.dumps(value)  # equal only if the order of the entries is, too


# --- models -----------------------------------------------------------------------------------


def _fem_part(name: str, first_label: int = 1, z: float = 0.0) -> ada.Part:
    """A part with a 3 x 2 mesh of shells and a row of line elements, its labels not consecutive."""
    part = ada.Part(name)
    fem = part.fem
    nodes = {}
    for i in range(4):
        for j in range(3):
            label = first_label + 7 * (3 * i + j)
            nodes[i, j] = fem.nodes.add(ada.Node((i * 1.0, j * 1.0, z), label))
    label = first_label
    for i in range(3):
        for j in range(2):
            corners = [nodes[i, j], nodes[i + 1, j], nodes[i + 1, j + 1], nodes[i, j + 1]]
            fem.add_elem(Elem(label, corners, ShellShapes.QUAD))
            label += 5
    for i in range(3):
        fem.add_elem(Elem(label, [nodes[i, 0], nodes[i + 1, 0]], LineShapes.LINE))
        label += 5
    return part


def _beams(names) -> list[ada.Beam]:
    return [ada.Beam(name, (k, 0, 5), (k, 1, 5), "IPE100") for k, name in enumerate(names)]


def _one_fem_part() -> ada.Assembly:
    return ada.Assembly("model") / _fem_part("plate")


def _several_parts() -> ada.Assembly:
    parts = [_fem_part("plate"), ada.Part("no members"), _fem_part("plate two", first_label=4, z=2.0)]
    return ada.Assembly("model") / parts


def _awkward_names() -> ada.Assembly:
    parts = [_fem_part('FEM "ø"')] + [ada.Part(name) for name in AWKWARD_NAMES[:3]]
    parts[1].add_beam(ada.Beam('a "quoted" beam', (0, 0, 5), (0, 1, 5), "IPE100"))
    return ada.Assembly("mödel\\") / parts


def _no_fem() -> ada.Assembly:
    return ada.Assembly("model") / (ada.Part("part") / _beams(["bm1", "bm2", "bm3"]))


def _objects_and_fem() -> ada.Assembly:
    part = _fem_part("plate")
    for beam in _beams(["bm1", "bm2"]):
        part.add_beam(beam)
    return ada.Assembly("model") / part


MODELS = [_one_fem_part, _several_parts, _awkward_names, _no_fem, _objects_and_fem]


def _convert(model, merge_meshes=True) -> tuple[bytes, GraphStore]:
    converter = SceneConverter(model, RenderParams(stream_from_ifc_store=False, merge_meshes=merge_meshes))
    return converter.build_glb(), converter.graph


# --- the same content, in the same order --------------------------------------------------------


@pytest.mark.parametrize("merge_meshes", [True, False], ids=["merged", "unmerged"])
@pytest.mark.parametrize("model", MODELS, ids=lambda f: f.__name__.strip("_"))
def test_glb_has_the_names_and_ranges_in_the_same_order(model, merge_meshes):
    glb, graph = _convert(model(), merge_meshes)
    written = _hierarchy_extras(_read(glb)[0])
    assert _in_order(written) == _in_order(_reference_extras(graph))


def test_every_element_and_node_is_named_under_its_part():
    tree, _ = _read(_convert(_several_parts())[0])
    hierarchy = tree["scenes"][0]["extras"]["id_hierarchy"]
    assert list(map(int, hierarchy)) == list(reversed(range(len(hierarchy))))

    def path(node_id):
        name, parent = hierarchy[node_id]
        return [name] if parent == "*" else path(parent) + [name]

    paths = [path(node_id) for node_id in hierarchy]
    for part, first in (("plate", 1), ("plate two", 4)):
        leaves = {p[-1] for p in paths if part in p}
        elements = [first + 5 * k for k in range(9)]
        assert {f"EL{e}" for e in elements[:6]} | {f"Li{e}" for e in elements} <= leaves
        assert {f"P{first + 7 * k}" for k in range(12)} <= leaves
    assert ["model", "no members"] in paths


def test_awkward_names_are_written_as_json_writes_them():
    """Names of objects and of a block's labels, in the graph and through the packed GLB's reader."""
    root = GraphNode("root", 0)
    graph = GraphStore(root, {0: root})
    for name in AWKWARD_NAMES:
        graph.add_node(GraphNode(name, graph.next_node_id(), parent=root))
    first = graph.reserve_node_ids(len(AWKWARD_NAMES))
    ids = first + np.arange(len(AWKWARD_NAMES))
    graph.add_node_block(GraphNodeBlock('"p"', np.array(AWKWARD_NAMES), ids, root))
    ranges = GroupRanges(ids, np.arange(ids.size) * 3, np.full(ids.size, 3))
    no_data = np.empty(0)
    graph.add_merged_mesh(0, MergedMesh(no_data, no_data, None, None, MeshType.TRIANGLES, [ranges]))
    # A node drawn twice: the last range counts, at the place of the first.
    twice = [GroupReference(ref, start, 3) for ref, start in (("1", 0), ("2", 3), ("1", 6))]
    graph.add_merged_mesh(1, MergedMesh(no_data, no_data, None, None, MeshType.TRIANGLES, twice))
    graph.add_merged_mesh(2, MergedMesh(no_data, no_data, None, None, MeshType.TRIANGLES, []))

    reference = _reference_extras(graph)
    texts = graph.to_json_texts()
    assert list(texts) == list(reference)
    for key, text in texts.items():
        assert bytes(text) == json.dumps(reference[key], separators=(",", ":")).encode()
    assert _in_order(graph.to_json_hierarchy()) == _in_order(reference)


def test_rows_split_into_pieces_give_the_same_content(monkeypatch):
    from ada.visit.gltf import graph as graph_module
    from ada.visit.gltf import store

    whole, _ = _convert(_several_parts())
    monkeypatch.setattr(graph_module, "ROWS_AT_A_TIME", 7)
    monkeypatch.setattr(store, "ROWS_AT_A_TIME", 7)
    pieces, _ = _convert(_several_parts())
    assert _in_order(_hierarchy_extras(_read(pieces)[0])) == _in_order(_hierarchy_extras(_read(whole)[0]))


def test_a_function_of_the_caller_still_reads_and_changes_the_hierarchy():
    seen = {}

    def rename(tree):
        hierarchy = tree["scenes"][0]["extras"]["id_hierarchy"]
        seen.update(copy.deepcopy(hierarchy))
        hierarchy["0"][0] = "renamed"

    params = RenderParams(stream_from_ifc_store=False)
    params.set_gltf_tree_postprocessor(rename)
    converter = SceneConverter(_one_fem_part(), params)
    written = _hierarchy_extras(_read(converter.build_glb())[0])
    reference = _reference_extras(converter.graph)
    assert _in_order(seen) == _in_order(reference["id_hierarchy"])
    reference["id_hierarchy"]["0"][0] = "renamed"
    assert _in_order(written) == _in_order(reference)


def test_scene_has_the_hierarchy_in_its_metadata_before_and_after_a_glb():
    converter = SceneConverter(_one_fem_part(), RenderParams(stream_from_ifc_store=False))
    first = converter.build_glb()
    reference = _in_order(_reference_extras(converter.graph))
    metadata = converter.build_scene().metadata
    assert _in_order(_hierarchy_extras({"scenes": [{"extras": metadata}]})) == reference
    second = converter.build_glb()
    for glb in (first, second):
        assert _in_order(_hierarchy_extras(_read(glb)[0])) == reference


def test_export_leaves_the_metadata_of_the_scene_as_it_was():
    import trimesh

    from ada.visit.gltf.json_text import JsonText, export_scene_glb

    scene = trimesh.Scene(trimesh.creation.box(), metadata={"id_hierarchy": "own", "note": 1})
    glb = export_scene_glb(scene, {"id_hierarchy": JsonText([b'{"0":["a","*"]}'])})
    assert _read(glb)[0]["scenes"][0]["extras"] == {"id_hierarchy": {"0": ["a", "*"]}, "note": 1}
    assert scene.metadata == {"id_hierarchy": "own", "note": 1}


# --- picking ------------------------------------------------------------------------------------


def _drawn(tree: dict, data: bytes, mesh_name: str) -> np.ndarray:
    """The positions a mesh draws, one per index (or per vertex without indices)."""
    mesh = next(m for m in tree["meshes"] if m["name"] == mesh_name)
    primitive = mesh["primitives"][0]

    def values(index, dtype, width):
        accessor = tree["accessors"][index]
        start = tree["bufferViews"][accessor["bufferView"]].get("byteOffset", 0) + accessor.get("byteOffset", 0)
        return np.frombuffer(data, dtype, accessor["count"] * width, start).reshape(-1, width)

    positions = values(primitive["attributes"]["POSITION"], "<f4", 3)
    if "indices" not in primitive:
        return positions
    dtype = {5121: "<u1", 5123: "<u2", 5125: "<u4"}[tree["accessors"][primitive["indices"]]["componentType"]]
    return positions[values(primitive["indices"], dtype, 1)[:, 0]]


def _picked(extras: dict, mesh_name: str, at: int) -> list[str]:
    """The names of the nodes that draw index ``at`` of a mesh, as the viewer looks a pick up."""
    ranges = extras[f"draw_ranges_{mesh_name}"]
    return [extras["id_hierarchy"][i][0] for i, (start, length) in ranges.items() if start <= at < start + length]


def test_a_picked_shell_triangle_or_node_gives_its_own_label():
    model = _several_parts()
    tree, data = _read(_convert(model)[0])
    extras = tree["scenes"][0]["extras"]
    fems = [p.fem for p in model.get_all_subparts() if len(p.fem.elements) > 0]
    shells = {f"EL{e.id}": np.array([n.p for n in e.nodes]) for fem in fems for e in fem.elements.shell}
    points = {f"P{n.id}": np.array(n.p) for fem in fems for n in fem.nodes}
    assert len(shells) == 12 and len(points) == 24
    picked = {"EL": set(), "P": set()}
    for mesh in tree["meshes"]:
        mode = mesh["primitives"][0].get("mode", 4)
        drawn = _drawn(tree, data, mesh["name"])
        if mode == 4:
            for at in range(0, len(drawn), 3):
                (name,) = _picked(extras, mesh["name"], at)
                distance = np.abs(drawn[at : at + 3, None] - shells[name][None]).max(axis=2)
                assert (distance.min(axis=1) < 1e-6).all(), name
                picked["EL"].add(name)
        elif mode == 0:
            for at in range(len(drawn)):
                (name,) = _picked(extras, mesh["name"], at)
                assert np.allclose(drawn[at], points[name]), name
                picked["P"].add(name)
    assert picked == {"EL": set(shells), "P": set(points)}


def test_a_picked_triangle_of_an_object_gives_its_name():
    tree, data = _read(_convert(_no_fem())[0])
    extras = tree["scenes"][0]["extras"]
    found = set()
    for mesh in tree["meshes"]:
        drawn = _drawn(tree, data, mesh["name"])
        for at in range(0, len(drawn), 3):
            (name,) = _picked(extras, mesh["name"], at)
            assert abs(drawn[at][0] - (int(name[2:]) - 1)) < 0.2, name  # bm<k> stands at x = k - 1
            found.add(name)
    assert found == {"bm1", "bm2", "bm3"}


# --- the packed file ----------------------------------------------------------------------------


def test_packed_glb_keeps_the_hierarchy_and_unpacks_to_it(tmp_path):
    pytest.importorskip("adacpp.cad")
    from ada.visit.gltf.meshopt import meshopt_compress_glb, meshopt_decompress_glb

    glb, graph = _convert(_awkward_names())
    source, packed, unpacked = (tmp_path / f"{name}.glb" for name in ("source", "packed", "unpacked"))
    source.write_bytes(glb)
    assert meshopt_compress_glb(source, packed, min_bytes=0) == packed
    meshopt_decompress_glb(packed, unpacked)
    reference = _in_order(_reference_extras(graph))
    trees = [_read(path.read_bytes())[0] for path in (source, packed, unpacked)]
    assert "EXT_meshopt_compression" in trees[1]["extensionsRequired"]
    for tree in trees:
        assert _in_order(_hierarchy_extras(tree)) == reference
        assert tree["nodes"] == trees[0]["nodes"] and tree["extensions"] == trees[0]["extensions"]


@pytest.mark.parametrize(
    "extras",
    [
        {"id_hierarchy": {str(k): [name, "*"] for k, name in enumerate(AWKWARD_NAMES)}, "draw_ranges_node0": {}},
        {"id_hierarchy": {}, "note": '"id_hierarchy":{"1":["x","*"]}'},
        {"id_hierarchy": {"1": {"name": "not flat"}}, "draw_ranges_node12": {"1": [0, 3]}},
        {"id_hierarchy": None, "nested": {"id_hierarchy": {"1": ["x", "*"]}}},
        {},
    ],
)
@pytest.mark.parametrize("indent", [None, 1])
@pytest.mark.parametrize("ensure_ascii", [True, False])
def test_large_maps_are_carried_over_as_they_are(extras, indent, ensure_ascii):
    from ada.visit.gltf.json_text import HeldTexts

    tree = {"asset": {"version": "2.0"}, "scenes": [{"extras": extras}], "nodes": [{"name": 'a "b"'}]}
    encoded = json.dumps(tree, indent=indent, ensure_ascii=ensure_ascii).encode("utf-8")
    texts = HeldTexts()
    written = b"".join(texts.dump(texts.load(encoded)))
    assert len(written) % 4 == 0
    assert _in_order(json.loads(written)) == _in_order(tree)


# --- what an entry costs --------------------------------------------------------------------------


def _strip(n: int) -> tuple[SceneConverter, int]:
    """A converter of a mesh of ``n`` shells in one row, and the entries of its hierarchy."""
    from ada.fem.formats.general import FEATypes
    from ada.fem.results.common import ElementBlock, ElementInfo, FemNodes, Mesh

    k = np.arange(n + 1)
    coords = np.zeros((2 * n + 2, 3))
    coords[: n + 1, 0] = coords[n + 1 :, 0] = k
    coords[n + 1 :, 1] = 1
    quads = np.c_[k[:-1], k[1:], k[1:] + n + 1, k[:-1] + n + 1] + 1
    block = ElementBlock(ElementInfo(ShellShapes.QUAD, FEATypes.ABAQUS, "S4"), quads, k[1:])
    mesh = Mesh(elements=[block], nodes=FemNodes(coords=coords, identifiers=np.arange(1, 2 * n + 3)))

    class Source(ada.FEM):
        def to_mesh(self):
            return mesh

    converter = SceneConverter(Source("strip"), RenderParams())
    return converter, 4 * n + 2


def _cost(step) -> tuple[int, int]:
    """The Python objects ``step`` leaves, and its peak of memory in bytes."""
    gc.collect()
    before = sys.getallocatedblocks()
    tracemalloc.start()
    try:
        kept = step()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    gc.collect()
    left = sys.getallocatedblocks() - before
    del kept
    return left, peak


def test_an_entry_leaves_no_python_object_and_takes_little_memory():
    """From one size to the next, so what does not grow with the mesh doesn't count. A dict entry
    leaves its key, its tuple and its name, and made the peak 950 bytes an entry; this is 71."""
    costs = []
    for n in (20_000, 60_000):
        converter, entries = _strip(n)
        left, peak = _cost(lambda: (converter, converter.build_glb()))
        costs.append((entries, left, peak))
    (entries_a, left_a, peak_a), (entries_b, left_b, peak_b) = costs
    added = entries_b - entries_a
    assert (left_b - left_a) / added < 0.1
    assert (peak_b - peak_a) / added < 250


def test_packing_and_unpacking_read_an_entry_as_text(tmp_path):
    """Both take 470 bytes an entry with the hierarchy parsed; as text 100 to pack and 79 to unpack."""
    pytest.importorskip("adacpp.cad")
    from ada.visit.gltf.meshopt import meshopt_compress_glb, meshopt_decompress_glb

    costs = []
    for n in (20_000, 60_000):
        converter, entries = _strip(n)
        source, packed, unpacked = (tmp_path / f"{n}.{name}.glb" for name in ("source", "packed", "unpacked"))
        source.write_bytes(converter.build_glb())
        _, packing = _cost(lambda: meshopt_compress_glb(source, packed, min_bytes=0))
        _, unpacking = _cost(lambda: meshopt_decompress_glb(packed, unpacked))
        costs.append((entries, packing, unpacking))
    (entries_a, *peaks_a), (entries_b, *peaks_b) = costs
    per_entry = [(b - a) / (entries_b - entries_a) for a, b in zip(peaks_a, peaks_b)]
    assert max(per_entry) < 250, per_entry
