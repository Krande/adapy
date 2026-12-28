from __future__ import annotations

from typing import TYPE_CHECKING, Iterator

import numpy as np

from ada.config import logger
from ada.visit.colors import Color, color_dict
from ada.visit.gltf.graph import ROWS_AT_A_TIME, GraphNode, GraphStore, GroupRanges
from ada.visit.gltf.json_text import JsonText, quoted
from ada.visit.gltf.meshes import GroupReference, MergedMesh, MeshStore, MeshType
from ada.visit.utils import m4x4_z_up_rot

if TYPE_CHECKING:
    import trimesh


def merged_mesh_to_trimesh_scene(
    scene: trimesh.Scene,
    merged_mesh: MergedMesh | MeshStore,
    pbr_mat: dict | Color,
    buffer_id: int,
    graph_store: GraphStore = None,
    apply_transform: bool = False,
):
    # trimesh is imported on use: this module sits on the native GLB writer's import path, which
    # never builds a trimesh scene.
    import trimesh
    import trimesh.visual

    vertices = merged_mesh.position.reshape(int(len(merged_mesh.position) / 3), 3)
    if merged_mesh.type == MeshType.TRIANGLES:
        indices = merged_mesh.indices.reshape(int(len(merged_mesh.indices) / 3), 3)
        # Setting process=True will automatically merge duplicated vertices
        mesh = trimesh.Trimesh(vertices=vertices, faces=indices, process=False)
        if isinstance(pbr_mat, Color):
            if pbr_mat.hex == "#000000":
                pbr_mat = Color(*color_dict["light-gray"], opacity=pbr_mat.opacity)
            pbr_mat = trimesh.visual.material.PBRMaterial(
                f"mat{buffer_id}",
                # glTF baseColorFactor is normalized 0..1, NOT 0..255. Passing rgb255 made
                # trimesh.to_rgba reinterpret the tuple: any alpha <= 1 flipped it to float
                # mode and clamped the 0..255 channels to 1.0 -> every solid rendered white.
                baseColorFactor=(pbr_mat.red, pbr_mat.green, pbr_mat.blue, pbr_mat.opacity),
                # Match step2glb's lightly-glossy dielectric look. The glTF default
                # metallicFactor=1.0 renders dark/dull without an environment map (the
                # "colours look dim" symptom); 0.1/0.7 gives bright, slightly-glossy surfaces.
                metallicFactor=0.1,
                roughnessFactor=0.7,
                alphaMode="BLEND" if pbr_mat.opacity < 1.0 else "OPAQUE",
                doubleSided=True,
            )
        mesh.visual = trimesh.visual.TextureVisuals(material=pbr_mat)
        mesh.visual.uv = np.zeros((len(mesh.vertices), 2))
        # Carry supplied normals (e.g. adacpp's geometric normals for a boolean CSG solid) instead
        # of letting trimesh recompute them from the mesh's (possibly inconsistent) winding — the
        # recomputed smooth normals smear across sharp cut edges and flip on inverted triangles,
        # which reads as shading artifacts. Only set when the buffer matches the vertex count.
        if merged_mesh.normal is not None:
            nrm = np.asarray(merged_mesh.normal, dtype=np.float64).reshape(-1, 3)
            # len > 0 guard: assigning empty normals to an empty Trimesh crashes in
            # trimesh's ptp validation (zero-size reduction).
            if len(nrm) > 0 and len(nrm) == len(mesh.vertices):
                mesh.vertex_normals = nrm
    elif merged_mesh.type == MeshType.LINES:
        segments = np.asarray(merged_mesh.indices).reshape(int(len(merged_mesh.indices) / 2), 2)
        # The segments as one index array: a Line entity each (what trimesh's Path3D holds) is
        # made only if something reads them -- see LineSegmentsPath3D.
        mesh = line_segments_path_class()(segments, vertices)
        # Convert the tuple to a numpy array and reshape it to have one row and X columns
        t_array = np.array(pbr_mat.rgb255).reshape(1, -1)
        result = np.tile(t_array, (len(vertices), 1))
        mesh.visual = trimesh.visual.ColorVisuals(mesh=mesh, vertex_colors=result)
        # Expanded edge vertex mapping (per GL_LINES vertex order): each segment's two
        # endpoints, stacked in order.
        if graph_store is not None and segments.size > 0:
            # Store mapping keyed by buffer_id so the animation builder can retrieve it
            graph_store.add_edge_mapping(buffer_id, segments.reshape(-1).astype(np.int64))
    elif merged_mesh.type == MeshType.POINTS:
        mesh = trimesh.points.PointCloud(vertices=vertices)
    else:
        raise NotImplementedError(f"Mesh type {merged_mesh.type} is not supported")

    # Rotate the mesh to set Z up
    if apply_transform:
        mesh.apply_transform(m4x4_z_up_rot)

    if isinstance(merged_mesh, MergedMesh):
        node_name = f"node{buffer_id}"
    else:
        node_name = f"node{buffer_id}_{merged_mesh.node_ref}"

    parent_node_name = graph_store.top_level.name if graph_store else None
    geom_name = f"node{buffer_id}"

    if graph_store:
        graph_store.add_merged_mesh(buffer_id, merged_mesh)

    return scene.add_geometry(
        mesh,
        node_name=node_name,
        geom_name=geom_name,
        parent_node_name=parent_node_name,
    )


_LINE_SEGMENTS_CLASS = None


def line_segments_path_class():
    """:class:`LineSegmentsPath3D` (made on first use: trimesh is imported on use here)."""
    global _LINE_SEGMENTS_CLASS, LineSegmentsPath3D
    if _LINE_SEGMENTS_CLASS is not None:
        return _LINE_SEGMENTS_CLASS

    from trimesh import caching
    from trimesh.path import Path3D
    from trimesh.path.entities import Line

    class LineSegmentsPath3D(Path3D):
        """A trimesh ``Path3D`` of straight segments ``vertices[segments[k]]``, held as the
        ``(n, 2)`` index array.

        trimesh holds a path as one ``Line`` entity per segment: for the edges of a FE mesh,
        millions of Python objects, more memory than the mesh. This makes them only when
        something reads ``entities`` (an OBJ export, a copy), and is then the Path3D it was.
        The GLB writer (:meth:`~ada.visit.scene_converter.SceneConverter.build_glb`) writes the
        segments straight from the array, never asking.
        """

        def __init__(self, segments=None, vertices=None, **kwargs):
            self._segments = None
            kwargs.setdefault("process", False)
            super().__init__(entities=None, vertices=vertices, **kwargs)
            if segments is not None:
                self._segments = np.asarray(segments).reshape(-1, 2)

        @property
        def segments(self) -> np.ndarray | None:
            """The ``(n, 2)`` vertex indices of the segments, None once ``entities`` was read."""
            return self._segments

        @property
        def entities(self):
            if self._segments is not None:
                segments, self._segments = self._segments, None
                Path3D.entities.fset(self, [Line(x) for x in segments])
            return Path3D.entities.fget(self)

        @entities.setter
        def entities(self, values):
            self._segments = None
            Path3D.entities.fset(self, values)

        def __hash__(self):
            if self._segments is None:
                return super().__hash__()
            vertices = hex(self.vertices.__hash__()).encode("utf-8")
            return caching.hash_fast(vertices + np.ascontiguousarray(self._segments).tobytes())

        def line_positions(self) -> np.ndarray:
            """The float32 ``(2n, 3)`` positions trimesh's GLB writer gives these segments: both
            ends of each, in order."""
            return np.asarray(self.vertices)[self._segments.reshape(-1)].astype(np.float32)

    LineSegmentsPath3D.__module__ = __name__
    LineSegmentsPath3D.__qualname__ = "LineSegmentsPath3D"
    _LINE_SEGMENTS_CLASS = LineSegmentsPath3D
    return LineSegmentsPath3D


def create_id_sequence(graph_store: GraphStore, merged_mesh: MergedMesh) -> dict[str, tuple[int, int]]:
    """``{node_id: (start, length)}``: what each node draws of the merged mesh."""
    id_sequence: dict[str, tuple[int, int]] = {}
    for ids, starts, lengths in _draw_range_rows(graph_store, merged_mesh):
        id_sequence.update(zip(ids, zip(starts, lengths)))
    return id_sequence


def draw_ranges_text(graph_store: GraphStore, merged_mesh: MergedMesh) -> JsonText:
    """:func:`create_id_sequence` as JSON text."""
    return JsonText.object_of(
        ",".join(map("%s:[%d,%d]".__mod__, zip(quoted(ids), starts, lengths)))
        for ids, starts, lengths in _draw_range_rows(graph_store, merged_mesh)
    )


def _draw_range_rows(
    graph_store: GraphStore, merged_mesh: MergedMesh
) -> Iterator[tuple[list[str], list[int], list[int]]]:
    """The node ids, starts and lengths of a merged mesh's draw ranges, some at a time."""
    if not isinstance(merged_mesh, MergedMesh):
        logger.warning(f"{type(merged_mesh)=} is not a MergedMesh")
        return

    # A node's last range counts, at the place of its first.
    ranges: dict[str, tuple[int, int]] = {}
    for group in merged_mesh.groups:
        if isinstance(group, GroupRanges):
            for k in range(0, len(group), ROWS_AT_A_TIME):
                part = slice(k, k + ROWS_AT_A_TIME)
                ids = list(map(str, group.node_ids[part].tolist()))
                yield ids, group.starts[part].tolist(), group.lengths[part].tolist()
        else:
            ranges[_group_node(graph_store, group).node_id] = (group.start, group.length)
    if ranges:
        yield list(ranges), [start for start, _ in ranges.values()], [length for _, length in ranges.values()]


def _group_node(graph_store: GraphStore, group: GroupReference) -> GraphNode:
    if isinstance(group.node_ref, GraphNode):
        return group.node_ref
    node = graph_store.nodes.get(group.node_ref)
    if node is None:
        node = graph_store.hash_map.get(group.node_ref)
    if node is None:
        raise ValueError(f"Node {group.node_ref} not found in graph store")
    return node
