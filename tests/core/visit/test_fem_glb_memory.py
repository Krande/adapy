"""A FE mesh becomes a GLB without an object per element.

The mesh, the element and node names of the scene hierarchy and the line segments are built
from the node and element arrays: the memory of the conversion is a few arrays per element,
not a graph node, a guid, a draw-range object and a line entity each.
"""

from __future__ import annotations

import gc
import tracemalloc

import numpy as np

from ada.fem.formats.general import FEATypes
from ada.fem.results.common import ElementBlock, ElementInfo, FemNodes, Mesh
from ada.fem.shapes.definitions import LineShapes, ShellShapes
from ada.visit.gltf.graph import GraphNode, GraphStore


def _plate(nx: int, ny: int) -> Mesh:
    """A plate of ``nx`` x ``ny`` four-node shells with a row of beams along one edge."""
    n_nodes = (nx + 1) * (ny + 1)
    i, j = np.divmod(np.arange(n_nodes), ny + 1)
    coords = np.c_[i * 0.5, j * 0.5, np.zeros(n_nodes)]
    node_ids = np.arange(1, n_nodes + 1)
    e = np.arange(nx * ny)
    ei, ej = np.divmod(e, ny)
    a = 1 + ei * (ny + 1) + ej
    quads = np.c_[a, a + ny + 1, a + ny + 2, a + 1]
    edge = 1 + np.arange(nx) * (ny + 1)
    lines = np.c_[edge, edge + ny + 1]
    blocks = [
        ElementBlock(ElementInfo(ShellShapes.QUAD, FEATypes.ABAQUS, "S4"), quads, e + 1),
        ElementBlock(ElementInfo(LineShapes.LINE, FEATypes.ABAQUS, "B31"), lines, nx * ny + 1 + np.arange(nx)),
    ]
    return Mesh(elements=blocks, nodes=FemNodes(coords=coords, identifiers=node_ids))


def _scene(mesh: Mesh):
    import trimesh

    root = GraphNode("root", 0)
    graph = GraphStore(root, {0: root})
    ms = mesh.create_mesh_stores("plate", graph, root)
    scene = trimesh.Scene(base_frame=root.name)
    ms.add_to_scene(scene, graph)
    scene.metadata.update(graph.to_json_hierarchy())
    return scene, graph


def _glb(scene, graph) -> bytes:
    from ada.visit.render_params import RenderParams
    from ada.visit.scene_converter import SceneConverter

    conv = SceneConverter(scene, RenderParams())
    conv._scene, conv.graph = scene, graph
    return conv.build_glb()


def test_mesh_to_glb_memory_is_bounded():
    mesh = _plate(200, 250)  # 50 000 shells
    n_elems = 200 * 250 + 200
    gc.collect()
    tracemalloc.start()
    try:
        scene, graph = _scene(mesh)
        data = _glb(scene, graph)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert data[:4] == b"glTF"
    # Every element named once in the hierarchy (shell: EL + Li, beam: Li) and every node (P).
    hierarchy = scene.metadata["id_hierarchy"]
    assert sum(1 for name, _ in hierarchy.values() if name.startswith("EL")) == 200 * 250
    assert sum(1 for name, _ in hierarchy.values() if name.startswith("P")) == 201 * 251
    # Measured 3.3 kB an element (the GLB and its JSON hierarchy included); a GraphNode, guid,
    # draw-range object and line entities per element made it 8.1 kB.
    per_elem = peak / n_elems
    assert per_elem < 4500, f"{per_elem:.0f} B per element (peak {peak / 1e6:.0f} MB)"


def test_line_segments_written_as_trimesh_writes_them():
    """The GLB's lines, written from the segment array, are the bytes trimesh's own path
    export gives (the line entities made, as any other reader of the path makes them)."""
    mesh = _plate(12, 7)
    lean = _glb(*_scene(mesh))
    scene, graph = _scene(mesh)
    for geometry in scene.geometry.values():
        getattr(geometry, "entities", None)  # makes the Line entities: trimesh's path export
    reference = _glb(scene, graph)

    def without_dates(glb: bytes) -> tuple:
        import json
        import struct

        n = struct.unpack_from("<I", glb, 12)[0]
        tree = json.loads(glb[20 : 20 + n])
        for sim in tree.get("extensions", {}).get("ADA_EXT_data", {}).get("simulation_objects", []):
            sim.pop("date", None)
        return tree, glb[20 + n :]

    assert without_dates(lean) == without_dates(reference)
