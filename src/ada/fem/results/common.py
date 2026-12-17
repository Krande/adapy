from __future__ import annotations

import os
import pathlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Iterable, Literal

import numpy as np

from ada.config import logger
from ada.core.guid import create_guid
from ada.fem.formats.general import FEATypes
from ada.fem.results.field_data import ElementFieldData, NodalFieldData, NodalFieldType
from ada.fem.shapes.definitions import LineShapes, ShellShapes, SolidShapes
from ada.visit.gltf.graph import GraphNode, GraphNodeBlock, GraphStore, GroupRanges
from ada.visit.gltf.meshes import MergedMesh, MeshType

if TYPE_CHECKING:
    import trimesh

    from ada import Material, Node, Section
    from ada.api.spatial.assembly import FemJob
    from ada.comms.fb_wrap_model_gen import FilePurposeDC
    from ada.fem import Elem, FemSet
    from ada.fem.results.cases import ResultCases
    from ada.fem.results.compare import FEAResultComparison
    from ada.fem.results.concepts import EigenDataSummary
    from ada.fem.results.field_data import FieldRole
    from ada.visit.colors import Color
    from ada.visit.render_params import RenderParams
    from ada.visit.rendering.renderer_react import RenderBackend


@dataclass
class CellBlockData:
    """A block of cells (elements) of one type. Native equivalent of meshio.CellBlock.

    ``cell_type`` carries the canonical meshio-style type name
    ('hexahedron', 'tetra10', 'triangle', etc.) so existing
    consumers of cell-type strings keep working.

    ``identifiers`` is the per-element label array as it appears in
    the source FEA file (RMED ``MAI/<type>/NUM``, SIF/FRD element
    ids, etc.). ``None`` means the source didn't carry labels —
    consumers fall back to a 0-based positional index. Length must
    equal ``data.shape[0]`` when not ``None``.
    """

    cell_type: str
    data: np.ndarray  # (n_cells, n_nodes_per_cell), node indices
    identifiers: np.ndarray | None = None  # (n_cells,) source-file element labels

    # Match meshio.CellBlock's older positional-attr name so that
    # sites using `cell_block.type` keep reading without churn.
    @property
    def type(self) -> str:
        return self.cell_type


@dataclass
class MeshData:
    """A FEA result mesh in canonical form. Native equivalent of meshio.Mesh.

    Holds vertex coords, cell connectivity in per-type blocks, and
    per-step result fields keyed by name. Per meshio convention,
    ``cell_data`` values are lists with one entry per cell block.
    """

    points: np.ndarray  # (n_points, 3)
    cells: list[CellBlockData] = field(default_factory=list)
    point_data: dict[str, np.ndarray] = field(default_factory=dict)
    cell_data: dict[str, list[np.ndarray]] = field(default_factory=dict)


@dataclass
class ElementInfo:
    type: LineShapes | SolidShapes | ShellShapes
    source_software: FEATypes
    source_type: str | int


@dataclass
class ElementBlock:
    elem_info: ElementInfo
    node_refs: np.ndarray
    identifiers: np.ndarray
    # When True, ``node_refs`` are already 0-based row indices into ``FemNodes.coords``
    # (the array-substrate convention), so consumers skip the id->index remap. Default
    # False keeps the historical id-based convention (object/SIF producers).
    node_refs_are_indices: bool = False
    # The element numbers a person reads, when they are not ``identifiers``. A Sesam
    # deck numbers every element twice: the internal number (``identifiers``), which
    # every other record of the file refers to, and the external one the user gave it,
    # which GeniE and Xtract show. ``None`` when the two are the same.
    labels: np.ndarray | None = None

    def shown_ids(self) -> np.ndarray:
        """The element numbers to show people: ``labels`` when set, else ``identifiers``."""
        return self.identifiers if self.labels is None else self.labels


@dataclass
class FemNodes:
    coords: np.ndarray
    identifiers: np.ndarray
    # The node numbers a person reads, when they are not ``identifiers`` (see
    # ``ElementBlock.labels``). ``None`` when the two are the same.
    labels: np.ndarray | None = None

    def shown_ids(self) -> np.ndarray:
        """The node numbers to show people: ``labels`` when set, else ``identifiers``."""
        return self.identifiers if self.labels is None else self.labels

    def get_node_by_id(self, node_id: int | list[int]) -> list[Node]:
        from typing import Iterable

        from ada import Node

        if isinstance(node_id, Iterable) is False:
            node_id = [node_id]

        # A row lookup built once per identifiers array: a search of the whole array per
        # node made resolving every beam of a large model (tens of thousands of line
        # elements over a hundred thousand nodes) most of a browser bake's time.
        key = (id(self.identifiers), len(self.identifiers))
        rows = getattr(self, "_row_of_id", None)
        if rows is None or rows[0] != key:
            first: dict[int, int] = {}
            for i, x in enumerate(np.asarray(self.identifiers).tolist()):
                first.setdefault(int(x), i)
            rows = (key, first)
            self._row_of_id = rows
        try:
            node_indices = [rows[1][int(x)] for x in node_id]
        except (KeyError, TypeError, ValueError):
            node_indices = [np.where(self.identifiers == x)[0][0] for x in node_id]
        return [Node(x, int(node_id[i])) for i, x in enumerate(self.coords[node_indices])]

    def get_node_by_index(self, row_indices) -> list[Node]:
        """Resolve nodes from 0-based row indices into ``coords`` (the array-substrate
        ``node_refs_are_indices`` convention), carrying the real node id from ``identifiers``."""
        from typing import Iterable

        from ada import Node

        if isinstance(row_indices, Iterable) is False:
            row_indices = [row_indices]
        return [Node(self.coords[int(r)], int(self.identifiers[int(r)])) for r in row_indices]


def _ids_to_rows(node_refs: np.ndarray, identifiers: np.ndarray) -> np.ndarray:
    """``node_refs`` with every node id that is in ``identifiers`` replaced by its row there
    (the last row, when an id repeats), ids not found left as they are -- a copy."""
    out = np.array(node_refs, copy=True)
    ids = np.asarray(identifiers)
    if out.size == 0 or ids.size == 0:
        return out
    order = np.argsort(ids, kind="stable")
    ids_sorted = ids[order]
    pos = np.searchsorted(ids_sorted, out, side="right") - 1
    pos_safe = np.clip(pos, 0, ids_sorted.size - 1)
    found = (pos >= 0) & (ids_sorted[pos_safe] == out)
    out[found] = order[pos_safe[found]]
    return out


def _block_edges_and_faces(el_type, nodes: np.ndarray, has_faces: bool):
    """``(edges, edge counts, faces, face counts)`` of a block of elements of one type: the
    flat node rows of every element's edges (pairs) and faces (triangles), in element order,
    and how many of them each element has. ``faces`` is None without ``has_faces``."""
    from ada.fem.shapes import ElemShape

    nodes = np.asarray(nodes)
    if nodes.ndim == 2 and nodes.dtype != object:
        # One element type, so one set of positions for all: index the whole block at once.
        ElemShape(el_type, nodes[0])  # refuses a node count the type does not have
        template = ElemShape(el_type, np.arange(nodes.shape[1]))
        edge_pos = np.asarray(template.edges, dtype=np.intp)
        edges = nodes[:, edge_pos].ravel()
        edge_counts = np.full(len(nodes), edge_pos.size, dtype=np.int64)
        if not has_faces:
            return edges, edge_counts, None, None
        face_pos = np.asarray(template.get_faces(), dtype=np.intp)
        faces = nodes[:, face_pos].ravel()
        return edges, edge_counts, faces, np.full(len(nodes), face_pos.size, dtype=np.int64)
    # Ragged node lists: element by element.
    edges_l, faces_l, edge_counts, face_counts = [], [], [], []
    for elem in nodes:
        shape = ElemShape(el_type, elem)
        new_edges = shape.edges
        edges_l += new_edges
        edge_counts.append(len(new_edges))
        if has_faces:
            new_faces = shape.get_faces()
            faces_l += new_faces
            face_counts.append(len(new_faces))
    edges = np.array(edges_l)
    faces = np.array(faces_l) if has_faces else None
    return edges, np.asarray(edge_counts, dtype=np.int64), faces, np.asarray(face_counts, dtype=np.int64)


@dataclass
class MeshStore:
    points: MergedMesh
    lines: MergedMesh
    faces: MergedMesh
    solid_beams: MergedMesh | None

    edges_node_name: str | None = None
    faces_node_name: str | None = None
    points_node_name: str | None = None
    bm_solid_node_name: str | None = None

    def add_to_scene(self, scene: trimesh.Scene, graph: GraphStore):
        from ada.visit.gltf.store import merged_mesh_to_trimesh_scene

        if len(self.lines.indices) > 0:
            self.edges_node_name = merged_mesh_to_trimesh_scene(
                scene=scene,
                merged_mesh=self.lines,
                pbr_mat=self.lines.material,
                buffer_id=graph.next_buffer_id(),
                graph_store=graph,
            )

        if len(self.faces.indices) > 0:
            self.faces_node_name = merged_mesh_to_trimesh_scene(
                scene=scene,
                merged_mesh=self.faces,
                pbr_mat=self.faces.material,
                buffer_id=graph.next_buffer_id(),
                graph_store=graph,
            )

        if len(self.points.position) > 0:
            self.points_node_name = merged_mesh_to_trimesh_scene(
                scene=scene,
                merged_mesh=self.points,
                pbr_mat=self.points.material,
                buffer_id=graph.next_buffer_id(),
                graph_store=graph,
            )
        if self.solid_beams is not None and len(self.solid_beams.indices) > 0:
            self.bm_solid_node_name = merged_mesh_to_trimesh_scene(
                scene=scene,
                merged_mesh=self.solid_beams,
                pbr_mat=self.solid_beams.material,
                buffer_id=graph.next_buffer_id(),
                graph_store=graph,
            )


def report_unrenderable(unrenderable: dict[str, int]) -> None:
    """One WARNING naming what the scene is missing, and why it is not an error.

    A model that renders minus its springs is worth far more than an exception, but
    only if the user can find out the springs are gone — otherwise the model just
    looks subtly wrong. The conversion hands back GLB bytes with no slot for
    diagnostics, so this log line is where that lands.
    """
    if not unrenderable:
        return

    logger.warning(
        "Left %d element(s) out of the visualisation: %s. These element types carry no "
        "renderable edges or faces; the rest of the model is unaffected.",
        sum(unrenderable.values()),
        ", ".join(f"{k}={v}" for k, v in sorted(unrenderable.items())),
    )


#: ``Mesh.section_kinds``' values: the beam profiles a section's dimensions describe.
#:
#: * ``"i"``: an I or T girder: ``h``, ``t_w``, top flange ``w_top``/``t_ftop``, bottom ``w_btn``/``t_fbtn``
#: * ``"angle"``: an L section (a bulb flat idealised as one too): ``h``, ``t_w``, flange ``w_btn``/``t_fbtn``
#: * ``"bar"``: a solid (flat) bar: height ``h``, width ``w_top`` at the top and ``w_btn`` at the bottom
#: * ``"box"``, ``"pipe"``, ``"channel"``: closed and other open profiles a plate check does not model
#: * ``"general"``: section properties only, no profile
SECTION_KINDS = ("i", "angle", "bar", "box", "pipe", "channel", "general")


@dataclass
class Mesh:
    elements: list[ElementBlock]
    nodes: FemNodes

    sections: dict[int, Section] = None
    materials: dict[int, Material] = None
    vectors: dict[int, list] = None
    elem_data: np.ndarray = None  # el_id, mat_id, sec_id, vec_id
    sets: dict[str, FemSet] = None
    # {elem_id: [per-node global offset vector | None]}. Sesam models a stiffener on
    # the plate's own nodes and pushes it onto the plate with this; without it the
    # profile is drawn centred on the element axis, floating beside the plate it is
    # welded to. None for readers that carry no eccentricity concept.
    eccentricities: dict[int, list] = None

    # The model data a structural check reads beside the results, the same in every format
    # (``ada.fem.results.field_data.FieldRole``). None where the reader has none of it.
    #: ``{shell element: thickness}``.
    thickness: dict[int, float] = None
    #: ``{element: 3x3}``, rows the element's local x, y, z in global axes: the axes its role fields
    #: (``SHELL_STRESS``, ``BEAM_FORCES``) are in.
    element_frames: dict[int, np.ndarray] = None
    #: ``{element: {point: xyz}}``: where an element's ``SHELL_STRESS`` / ``BEAM_FORCES`` rows are.
    result_points: dict[int, dict[int, np.ndarray]] = None
    #: ``{section id (elem_data's): kind}``, the profile a beam section is by
    #: :data:`SECTION_KINDS`: what a section's dimensions in ``sections`` mean.
    section_kinds: dict[int, str] = None
    #: ``{element: the name of the structural member it meshes}`` (a stiffener, a girder, a plate).
    concept_names: dict[int, str] = None
    #: Nodes held by the analysis: a support (fixed or prescribed) on any DOF, or either end of a
    #: rigid link.
    restrained_nodes: frozenset[int] = None

    def _elem_counts(self) -> dict[str, int]:
        el_counts: dict[str, int] = {}
        for block in self.elements or []:
            key = str(getattr(block.elem_info.type, "value", block.elem_info.type))
            el_counts[key] = el_counts.get(key, 0) + len(block.identifiers)
        return el_counts

    def __repr__(self):
        num_nodes = len(self.nodes.identifiers) if self.nodes is not None else 0
        el_counts = self._elem_counts()
        el_str = ", ".join(f"{k}={v}" for k, v in el_counts.items())
        return (
            f"Mesh(nodes={num_nodes}, elements={sum(el_counts.values())} [{el_str}], "
            f"sections={len(self.sections or {})}, materials={len(self.materials or {})}, "
            f"sets={len(self.sets or {})})"
        )

    def stats(self) -> str:
        """A multi-line overview of the mesh: node/element counts, sections, materials and sets."""
        num_nodes = len(self.nodes.identifiers) if self.nodes is not None else 0
        el_counts = self._elem_counts()
        lines = ["Mesh", f"  nodes:     {num_nodes}", f"  elements:  {sum(el_counts.values())}"]
        lines += [f"    {k}: {v}" for k, v in el_counts.items()]
        max_listed = 10
        sections = list((self.sections or {}).values())
        lines.append(f"  sections:  {len(sections)}")
        for sec in sections[:max_listed]:
            sec_type = getattr(sec, "type", "")
            lines.append(f"    {sec.name} ({getattr(sec_type, 'value', sec_type)})")
        if len(sections) > max_listed:
            lines.append(f"    ... {len(sections) - max_listed} more")
        materials = list((self.materials or {}).values())
        lines.append(f"  materials: {len(materials)}")
        for mat in materials[:max_listed]:
            lines.append(f"    {mat.name}")
        if len(materials) > max_listed:
            lines.append(f"    ... {len(materials) - max_listed} more")
        sets = self.sets or {}
        set_types: dict[str, int] = {}
        for fs in sets.values():
            set_types[fs.type] = set_types.get(fs.type, 0) + 1
        type_str = ", ".join(f"{k}={v}" for k, v in set_types.items())
        lines.append(f"  sets:      {len(sets)}" + (f" ({type_str})" if type_str else ""))
        if self.eccentricities:
            lines.append(f"  eccentric elements: {len(self.eccentricities)}")
        return "\n".join(lines)

    def node_label_map(self) -> dict[int, int] | None:
        """``{node id: number shown to people}``, or ``None`` when every node shows its id.

        Node ids (``nodes.identifiers``) are what elements, sets and results refer to; a
        Sesam deck whose external node numbers differ from its internal ones shows the
        external numbers instead. See ``ElementBlock.labels``.
        """
        if self.nodes.labels is None:
            return None
        return {int(i): int(x) for i, x in zip(self.nodes.identifiers, self.nodes.labels)}

    def element_label_map(self) -> dict[int, int] | None:
        """``{element id: number shown to people}``, or ``None`` when every element shows its id."""
        if all(block.labels is None for block in self.elements):
            return None
        out: dict[int, int] = {}
        for block in self.elements:
            out.update(
                zip(
                    np.asarray(block.identifiers, dtype=int).tolist(), np.asarray(block.shown_ids(), dtype=int).tolist()
                )
            )
        return out

    def get_elem_by_id(self, elem_id: int) -> Elem:
        from ada.base.types import GeomRepr
        from ada.fem import Elem, FemSection, FemSet

        el_id, mat_id, sec_id, vec_id = self.elem_data[np.where(self.elem_data[:, 0] == elem_id)[0], :][0]
        mat = self.materials.get(int(mat_id))
        sec = self.sections.get(int(sec_id))
        vec = self.vectors.get(int(vec_id))

        elem = None
        for block in self.elements:
            res = np.where(block.identifiers == elem_id)
            for node_ids in block.node_refs[res]:
                nodes = self.nodes.get_node_by_id(node_ids)
                elem = Elem(elem_id, nodes, block.elem_info.type)
                break

        if vec is None:
            vec = _default_local_z(elem)
        fs = FemSection(f"FS{sec_id}", GeomRepr.LINE, FemSet(f"El{el_id}", [elem]), mat, sec, local_z=vec)
        elem.fem_sec = fs
        return elem

    def get_edges_and_faces_from_mesh(self) -> tuple[np.ndarray, np.ndarray]:
        from ada.fem.shapes import ElemShape
        from ada.fem.shapes import definitions as shape_def

        nmap = {x: i for i, x in enumerate(self.nodes.identifiers)}
        keys = np.array(list(nmap.keys()))

        edges = []
        faces = []
        unrenderable: dict[str, int] = {}
        for cell_block in self.elements:
            el_type = cell_block.elem_info.type
            # A cell block is a single element type, so an unrenderable type makes the
            # whole block unrenderable — point masses (whose node-ref arrays an elset
            # such as *Nonstructural Mass bundles, and which would fail ElemShape's
            # node-count check) and grounded SPRING1s alike. Deciding here also keeps
            # ElemShape out of a construction it would only refuse.
            if not shape_def.is_renderable(el_type):
                unrenderable[str(el_type)] = unrenderable.get(str(el_type), 0) + len(cell_block.node_refs)
                continue

            if cell_block.node_refs_are_indices:
                nodes_copy = cell_block.node_refs
            else:
                nodes_copy = cell_block.node_refs.copy()
                nodes_copy[np.isin(nodes_copy, keys)] = np.vectorize(nmap.get)(nodes_copy[np.isin(nodes_copy, keys)])

            block_has_faces = shape_def.has_faces(el_type)
            for elem in nodes_copy:
                elem_shape = ElemShape(el_type, elem)
                try:
                    edges += elem_shape.edges
                except IndexError as e:
                    logger.error(e)
                    continue
                if block_has_faces:
                    faces += elem_shape.get_faces()

        report_unrenderable(unrenderable)

        faces = np.array(faces).reshape(int(len(faces) / 3), 3)
        edges = np.array(edges).reshape(int(len(edges) / 2), 2)
        return edges, faces

    def create_mesh_stores(
        self,
        parent_name: str,
        graph: GraphStore,
        parent_node: GraphNode,
        use_solid_beams=False,
        shell_color: Color | None = None,
        line_color: Color | None = None,
        points_color: Color | None = None,
        solid_bm_color: Color | None = None,
    ) -> MeshStore:
        from ada.fem.shapes import definitions as shape_def
        from ada.visit.colors import Color

        if shell_color is None:
            shell_color = Color.from_str("white")
        if line_color is None:
            line_color = Color.from_str("gray")
        if points_color is None:
            points_color = Color.from_str("black")
        if solid_bm_color is None:
            solid_bm_color = Color.from_str("light-gray")

        face_node = graph.add_node(
            GraphNode(parent_name + "_sh", graph.next_node_id(), hash=create_guid(), parent=parent_node)
        )
        line_node = None
        if use_solid_beams is False:
            line_node = graph.add_node(
                GraphNode(parent_name + "_li", graph.next_node_id(), hash=create_guid(), parent=parent_node)
            )

        points_node = graph.add_node(
            GraphNode(parent_name + "_po", graph.next_node_id(), hash=create_guid(), parent=parent_node)
        )

        # The mesh straight from the node and element arrays, a block at a time: an element type's
        # edges and faces are the same node positions of every element, so they are one indexing of
        # the block's node array. Elements and nodes are named in the hierarchy as arrays (a
        # GraphNodeBlock: no GraphNode, no guid each) with their draw ranges (GroupRanges), the ids
        # handed out in the order a node each would have had them.
        coords = self.nodes.coords.flatten()
        edge_parts: list[np.ndarray] = []
        face_parts: list[np.ndarray] = []
        n_edge_idx = 0
        n_face_idx = 0

        sh_groups: list[GroupRanges] = []
        li_groups: list[GroupRanges] = []

        unrenderable: dict[str, int] = {}
        for cell_block in self.elements:
            el_type = cell_block.elem_info.type
            # Types the renderer has no tables for — see the note in
            # get_edges_and_faces_from_mesh.
            if not shape_def.is_renderable(el_type):
                unrenderable[str(el_type)] = unrenderable.get(str(el_type), 0) + len(cell_block.node_refs)
                continue
            if use_solid_beams and isinstance(el_type, (shape_def.LineShapes, shape_def.ConnectorTypes)):
                continue
            if len(cell_block.node_refs) == 0:
                continue

            if cell_block.node_refs_are_indices:
                nodes_copy = cell_block.node_refs
            else:
                nodes_copy = _ids_to_rows(cell_block.node_refs, self.nodes.identifiers)

            has_faces = shape_def.has_faces(el_type)
            edges, edge_counts, faces, face_counts = _block_edges_and_faces(el_type, nodes_copy, has_faces)
            edge_parts.append(edges)
            n_el = len(edge_counts)

            # Named by the number people read (see ElementBlock.labels).
            labels = np.asarray(cell_block.shown_ids())
            per_elem = int(line_node is not None) + int(has_faces)
            first_id = graph.reserve_node_ids(per_elem * n_el)
            elem_ids = first_id + np.arange(n_el, dtype=np.int64) * per_elem
            if line_node is not None:
                graph.add_node_block(GraphNodeBlock("Li", labels, elem_ids, line_node))
                # As drawn before: the range starts where the element's edges end.
                li_groups.append(GroupRanges(elem_ids, n_edge_idx + np.cumsum(edge_counts), edge_counts))
                elem_ids = elem_ids + 1
            n_edge_idx += int(edges.size)
            if has_faces:
                graph.add_node_block(GraphNodeBlock("EL", labels, elem_ids, face_node))
                sh_groups.append(GroupRanges(elem_ids, n_face_idx + np.cumsum(face_counts) - face_counts, face_counts))
                face_parts.append(faces)
                n_face_idx += int(faces.size)

        report_unrenderable(unrenderable)

        node_ids = np.sort(np.asarray(self.nodes.identifiers))
        node_shown = self.node_label_map()
        if node_shown:
            node_labels = np.asarray([node_shown.get(int(n), int(n)) for n in node_ids.tolist()], dtype=np.int64)
        else:
            node_labels = node_ids.astype(np.int64)
        first_id = graph.reserve_node_ids(node_ids.size)
        point_ids = first_id + np.arange(node_ids.size, dtype=np.int64)
        graph.add_node_block(GraphNodeBlock("P", node_labels, point_ids, points_node))
        po_groups = [GroupRanges(point_ids, np.arange(node_ids.size), np.ones(node_ids.size, dtype=np.int64))]

        edges_all = np.concatenate(edge_parts) if edge_parts else np.array([])
        faces_all = np.concatenate(face_parts) if face_parts else np.array([])
        del edge_parts, face_parts
        edges_mesh = MergedMesh(edges_all, coords, None, line_color, MeshType.LINES, groups=li_groups)
        points_mesh = MergedMesh(None, coords, None, points_color, MeshType.POINTS, groups=po_groups)
        face_mesh = MergedMesh(faces_all, coords, None, shell_color, MeshType.TRIANGLES, groups=sh_groups)

        bm_solid_mesh = None
        line_elems = self.get_line_elems() if self.elem_data is not None else []
        # Only line elements with a resolved profile + material can be swept into a solid beam;
        # skip the rest (sectionless centerlines) so line_elem_to_beam doesn't crash.
        line_elems = [
            e
            for e in line_elems
            if e.fem_sec is not None and e.fem_sec.section is not None and e.fem_sec.material is not None
        ]
        if use_solid_beams and len(line_elems) > 0:
            from ada import Part
            from ada.fem.formats.utils import line_elem_to_beam
            from ada.visit.gltf.optimize import concatenate_stores
            from ada.visit.tessellate import BatchTessellator

            dummy_part = Part(parent_name)

            so_bm_node = graph.add_node(
                GraphNode(parent_name + "_liSO", graph.next_node_id(), hash=create_guid(), parent=parent_node)
            )
            # A zero-length element (both ends on one point) has no axis to draw a profile along.
            beams = [
                line_elem_to_beam(elem, dummy_part, "BM")
                for elem in line_elems
                if np.any(np.asarray(elem.nodes[-1].p, dtype=float) != np.asarray(elem.nodes[0].p, dtype=float))
            ]
            for bm in beams:
                graph.add_node(GraphNode(bm.name, graph.next_node_id(), hash=bm.guid, parent=so_bm_node))

            bt = BatchTessellator()
            meshes = bt.batch_tessellate(beams, graph_store=graph)
            bm_solid_mesh = concatenate_stores(meshes)
            bm_solid_mesh.material = solid_bm_color

        return MeshStore(points_mesh, edges_mesh, face_mesh, bm_solid_mesh)

    def get_line_elems(self) -> list[Elem]:
        from ada.base.types import GeomRepr
        from ada.core.heartbeat import tick
        from ada.fem import Elem, FemSection, FemSet
        from ada.fem.shapes.definitions import LineShapes

        # Build a quick lookup: el_id -> (mat_id, sec_id, vec_id)
        # Using dict for O(1) access per element instead of repeated array filtering
        el_props = {int(row[0]): (int(row[1]), int(row[2]), int(row[3])) for row in self.elem_data}

        line_elems: list[Elem] = []
        num_defaulted = 0
        for block in self.elements:
            # Only create elements for line-type blocks
            if not isinstance(block.elem_info.type, LineShapes):
                continue

            # Iterate elements in this block
            for idx_in_block, node_ids in enumerate(block.node_refs):
                if idx_in_block % 2000 == 0:
                    tick(f"beams {idx_in_block}/{len(block.node_refs)}")
                elem_id = int(block.identifiers[idx_in_block])

                # Resolve nodes — array-substrate blocks carry row indices, id-based producers
                # (SIF/object) carry node ids.
                if block.node_refs_are_indices:
                    nodes = self.nodes.get_node_by_index(node_ids)
                else:
                    nodes = self.nodes.get_node_by_id(node_ids)

                # Create element
                el = Elem(elem_id, nodes, block.elem_info.type)

                # Resolve material/section/vector using precomputed map
                mat_id, sec_id, vec_id = el_props.get(elem_id, (None, None, None))
                mat = self.materials.get(mat_id) if self.materials is not None else None
                sec = self.sections.get(sec_id) if self.sections is not None else None
                vec = self.vectors.get(vec_id) if self.vectors is not None else None
                if mat is None:
                    # Not in the tables (a graft covers only the elements it matched, an ODB export
                    # only those with a drawable profile): a FemSection needs a material, so this
                    # one stays a line without one.
                    line_elems.append(el)
                    continue
                if vec is None:
                    vec = _default_local_z(el)
                    num_defaulted += 1

                # Assign FemSection similarly to get_elem_by_id
                fs = FemSection(f"FS{sec_id}", GeomRepr.LINE, FemSet(f"El{elem_id}", [el]), mat, sec, local_z=vec)
                el.fem_sec = fs

                # Deliberately NOT attaching el.eccentricity here. The raw GECCEN
                # vector is not a shift that can be applied on its own: it positions
                # the section's CENTROID, and adapy's profile builders put the local
                # origin somewhere else, differently per section type. Handing it to
                # line_elem_to_beam moved L sections off plates they were already
                # flush against. The bake corrects for the origin before using it —
                # see fem/results/beam_placement.py.

                line_elems.append(el)

        if num_defaulted:
            logger.warning(
                "%d line element(s) reference no orientation vector in the result file; "
                "drawing them with a default local z (global Z, or global Y for vertical elements).",
                num_defaulted,
            )
        return line_elems


def _default_local_z(elem: Elem) -> np.ndarray:
    """A local z for a line element whose orientation vector the file does not carry."""
    from ada.core.vector_utils import calc_zvec

    # A 3-node line is (end, mid, end) natively, so the far end is the last node.
    x_vec = np.asarray(elem.nodes[-1].p, dtype=float) - np.asarray(elem.nodes[0].p, dtype=float)
    if not np.any(x_vec):
        return np.array([0.0, 0.0, 1.0])  # zero length: no axis to be perpendicular to
    return np.asarray(calc_zvec(x_vec), dtype=float)


@dataclass
class FEAResult:
    name: str
    software: str | FEATypes
    results: list[ElementFieldData | NodalFieldData]
    mesh: Mesh
    results_file_path: pathlib.Path = None
    step_name_map: dict[int | float, str] = None
    description: str = None
    software_version: str = None
    # Per-mode modal parameters (participation factors + effective modal
    # mass, in the global axes) that don't live in the field-result stream.
    # Populated by solver readers when available (e.g. Calculix .dat,
    # Code_Aster NORM_MODE table); surfaced through get_eig_summary.
    eigen_mode_data: EigenDataSummary | None = None
    #: A buckling step's critical load factors, smallest magnitude first: the factors its reference load is
    #: multiplied by to buckle the structure (Code_Aster's CHAR_CRIT, read from ``<name>.buckling.csv``).
    buckling_factors: list[float] | None = None
    # What the steps ARE, when the reader knows: "transient" for a time history (explicit
    # dynamics frames -- the viewer opens on the last state and plays through time),
    # "static" / "eigen" otherwise. None leaves the bake's step-value heuristic to decide.
    analysis_kind: Literal["static", "eigen", "transient"] | None = None
    #: The result cases and how to read them one at a time, in the role layouts
    #: (``ada.fem.results.cases.ResultCases``): set by ``ada.from_fem_res(path, lazy=True)``; None from the
    #: readers that load every step at once.
    cases: "ResultCases | None" = None
    #: Whether the analysis this result is of has run. ``Assembly.to_fem`` always returns a result: one written
    #: but not run (``execute=False``, ``write_input_files_only``) has ``executed`` False and no fields, and
    #: :meth:`execute` runs it. A result read from a file is of a run.
    executed: bool = True
    #: How ``Assembly.to_fem`` wrote it (``ada.api.spatial.assembly.FemJob``), for :meth:`execute`; None for a
    #: result read from a file.
    job: "FemJob | None" = field(default=None, repr=False, compare=False)

    def execute(self, overwrite: bool = False, **options) -> "FEAResult":
        """Run the analysis this result is of, and read its results into this object (returned too).

        For the result ``Assembly.to_fem`` returned, which knows the model and the deck. Not run yet: the deck
        ``to_fem`` wrote is run. Run already: nothing is done, unless ``overwrite`` -- then the model is written
        again and run again, as it is now. ``options`` replace ``to_fem``'s execution options for this run
        (``cpus``, ``gpus``, ``run_ext``, ``exit_on_complete``, ``run_in_shell``, ``timeout``).
        """
        if self.job is None:
            raise ValueError(f"{self.name}: no analysis to execute; this result was read from a file")
        if self.executed and not overwrite:
            logger.info(f"{self.name}: the analysis has run; execute(overwrite=True) writes and runs it again")
            return self
        fresh = self.job.run(overwrite=overwrite, **options)
        self._take(fresh)
        return self

    def case_fields(
        self,
        *roles: "FieldRole | str",
        cases: "Iterable[int] | None" = None,
        elements: "Iterable[int] | None" = None,
    ) -> "dict[int, list[ElementFieldData | NodalFieldData]]":
        """The fields of ``roles`` (``FieldRole`` or its name, e.g. ``"shell_stress"``; all roles when none are
        given) of each stored case, ``{case: [fields]}``, read one case at a time.

        ``cases``: these stored cases only (all by default). ``elements``: the beams whose ``BEAM_FORCES`` are
        needed (all by default). For a result read case by case (``Assembly.to_fem(..., lazy=True)``,
        ``ada.from_fem_res(path, lazy=True)``); every format gives the same layout (``FieldRole``).
        """
        from .field_data import FieldRole

        if self.cases is None:
            raise ValueError(
                f"{self.name}: no cases to read one at a time; read the result with to_fem(..., lazy=True) or "
                "ada.from_fem_res(path, lazy=True)"
            )
        wanted = [FieldRole(r) for r in roles] or None
        steps = self.cases.stored if cases is None else list(cases)
        return {
            int(case): [f for f in step.results if f.role is not None and (wanted is None or f.role in wanted)]
            for case, step in self.cases.iter_steps(steps, roles=wanted, elements=elements)
        }

    def derived_field(
        self, name: str, cases: "Iterable[int] | None" = None, **options
    ) -> "dict[int, dict[int, float]]":
        """``{case: {node: value}}`` of a quantity worked out from the role fields, the same for every solver
        (``ada.fem.results.derived``): ``"von_mises"``, the plating's nodal von Mises stress as the reference
        postprocessor averages it, or ``"von_mises_corners"``, von Mises taken at every corner first.

        ``options``: the quantity's own, e.g. ``von_mises``'s averaging limits ``same_thickness`` (default 0.1, a
        fraction) and ``same_normal_deg`` (default 5.0). For a result read case by case (``to_fem(...,
        lazy=True)``, ``ada.from_fem_res(path, lazy=True)``)."""
        from .derived import derived_nodal

        return derived_nodal(self, name, cases, **options)

    def _take(self, other: "FEAResult") -> None:
        """Become ``other`` (a result of the same job), keeping this object's identity."""
        import dataclasses

        for f in dataclasses.fields(self):
            setattr(self, f.name, getattr(other, f.name))
        for res in self.results or []:
            res._mesh = self.mesh

    def __post_init__(self):
        if self.results is None:
            self.results = []

        for res in self.results:
            res._mesh = self.mesh

    def __repr__(self):
        software = getattr(self.software, "value", self.software)
        names = list(self.get_results_grouped_by_field_value().keys())
        field_str = ", ".join(names[:3]) + (", ..." if len(names) > 3 else "")
        return (
            f"FEAResult(name={self.name!r}, software={software!r}, steps={len(self.get_steps())}, "
            f"fields={len(names)} [{field_str}], mesh={self.mesh!r})"
        )

    def stats(self) -> str:
        """A multi-line overview of the result: metadata, steps, mesh contents and one row per field."""
        software = getattr(self.software, "value", self.software)
        steps = self.get_steps()
        lines = [f"FEAResult {self.name!r}"]
        version = self.software_version if self.software_version not in (None, "", "N/A") else None
        lines.append(f"  software:    {software}" + (f" {version}" if version else ""))
        if self.results_file_path is not None:
            lines.append(f"  file:        {self.results_file_path}")
        if self.description:
            lines.append(f"  description: {self.description}")
        if self.analysis_kind:
            lines.append(f"  analysis:    {self.analysis_kind}")
        lines.append(f"  steps:       {len(steps)}")
        for step in steps:
            step_name = (self.step_name_map or {}).get(step)
            if step_name:
                lines.append(f"    {step}: {step_name}")
        if self.eigen_mode_data is not None:
            lines.append("  eigen mode data: yes")

        lines.append("")
        lines.append(self.mesh.stats() if self.mesh is not None else "Mesh: None")

        grouped = self.get_results_grouped_by_field_value()
        lines.append("")
        lines.append(f"Fields ({len(grouped)})")
        rows = [("name", "kind", "entries", "steps", "components", "values shape")]
        for name, values in grouped.items():
            first = values[0]
            if isinstance(first, NodalFieldData):
                kind = "nodal"
            elif isinstance(first, ElementFieldData):
                kind = f"element/{first.field_pos.name.lower()}"
            else:
                kind = type(first).__name__
            num_steps = len({v.step for v in values})
            comps = ",".join(first.components or [])
            shape = "x".join(str(s) for s in np.shape(first.values))
            rows.append((name, kind, str(len(values)), str(num_steps), comps, shape))
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        for row in rows:
            lines.append("  " + "  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip())
        return "\n".join(lines)

    def compare(
        self,
        other: FEAResult,
        step_map: dict[int, int] | None = None,
        fields: list[str] | None = None,
        check_mesh: bool = True,
    ) -> FEAResultComparison:
        """Compare ``other`` against this result, both computed on the same mesh.

        Meant for the same model run with different loads and/or boundary conditions.

        :param other: The result to compare against this one (differences are ``other - self``).
        :param step_map: ``{step in self: step in other}``. Default pairs steps with the same number.
        :param fields: Only compare these field names. Default compares every field both have.
        :param check_mesh: Raise ValueError unless node ids/coordinates and element ids/connectivity match.
        :return: A comparison with a summary repr, ``stats()`` for a table of the differences and
            ``to_fea_result()`` for the difference as an FEAResult (e.g. to ``.show()`` it).
        """
        from ada.fem.results.compare import compare_results

        return compare_results(self, other, step_map=step_map, fields=fields, check_mesh=check_mesh)

    def get_steps(self):
        steps = []
        for x in self.results:
            if x.step not in steps:
                steps.append(x.step)
        return steps

    def get_results_grouped_by_field_value(self) -> dict[str, list[ElementFieldData | NodalFieldData]]:
        results = dict()
        for x in self.results:
            if x.name not in results.keys():
                results[x.name] = []
            results[x.name].append(x)
        return results

    def get_data_by_field_and_elem_ids(
        self, field: str, elem_ids: list[int], int_points: list[int] = None
    ) -> list[ElementFieldData]:
        data = self.get_results_grouped_by_field_value()
        values = data.get(field)
        output_res = []
        for sdata in values:
            output_res.append(sdata.get_by_element_id(elem_ids, int_points))

        return output_res

    def get_data_by_field_name_and_set_name(self, field, set_name, int_points=None) -> list[ElementFieldData]:
        fs = self.mesh.sets.get(set_name)
        return self.get_data_by_field_and_elem_ids(field, fs.members, int_points)

    def get_field_value_by_name(
        self, name: str, step: int = None
    ) -> ElementFieldData | NodalFieldData | list[ElementFieldData | NodalFieldData]:
        data = self.get_results_grouped_by_field_value()
        values = data.get(name)
        if values is None:
            raise ValueError(f"Unable to find field data '{name}'. Available are {list(data.keys())}")

        if len(values) == 1:
            return values[0]

        if step is not None:
            val_selected = [val for val in values if val.step == step]
            if val_selected == 0:
                raise ValueError(f"Unable to find step=={step}. Available steps are {[x.step for x in values]}")

            return val_selected[0]

        return values

    def iter_results_by_field_value(self) -> Iterable[ElementFieldData | NodalFieldData]:
        for x in self.results:
            yield x

    def get_data(self, field: str, step: int):
        steps = self.get_results_grouped_by_field_value().get(field)
        if step == -1:
            field_data = list(sorted(steps, key=lambda x: x.step))[-1]
        else:
            all_field_data = [x for x in steps if x.step == step]
            if len(all_field_data) != 1:
                raise ValueError(
                    f"Found {len(all_field_data)} results of field data based on step {step}.\n"
                    f"Available steps are {[x.step for x in steps]}"
                )

            field_data = all_field_data[0]

        return field_data.get_all_values()

    def _get_point_and_cell_data(self) -> tuple[dict, dict]:
        from .field_data import ElementFieldData, NodalFieldData

        cell_data = dict()
        point_data = dict()
        for values in self.get_results_grouped_by_field_value().values():
            for x in values:
                res = x.get_all_values()
                name = f"{x.name} - {x.step}" if len(values) > 1 else x.name
                if isinstance(x, NodalFieldData):
                    point_data[name] = res
                elif isinstance(x, ElementFieldData) and x.field_pos == x.field_pos.NODAL:
                    point_data[name] = res
                elif isinstance(x, ElementFieldData) and x.field_pos == x.field_pos.INT:
                    if isinstance(res, dict):
                        for key, value in res.items():
                            cell_data[key] = value
                    else:
                        cell_data[name] = res
                else:
                    raise ValueError()

        return cell_data, point_data

    def _colorize_data(self, field: str, step: int, colorize_function: Callable = None):
        from ada.visit.colors import DataColorizer

        data = self.get_data(field, step)
        vertex_colors = DataColorizer.colorize_data(data, func=colorize_function)
        # Append alpha = 255 (fully opaque). The earlier `+ [1]` looked
        # like "opaque" in float space but lands as 1/255 ≈ 0 once GLB
        # readers normalise uint8 VEC4 colours — which is what made
        # the (since removed) pygfx posters render every FEA beam's middle white
        # while Three.js' opaque material happened to ignore the
        # bogus alpha and got away with it.
        return np.array([[i * 255 for i in x] + [255] for x in vertex_colors], dtype=np.int32)

    def _warp_data(self, vertices: np.ndarray, field: str, step, scale: float = 1.0):
        data = self.get_data(field, step)

        result = vertices + data[:, :3] * scale
        return result

    def to_vtu(self, filepath, make_3xn_dofs=True):
        from ada.fem.formats.vtu.write import write_to_vtu_file

        cell_data, point_data = self._get_point_and_cell_data()

        write_to_vtu_file(self.mesh.nodes, self.mesh.elements, point_data, cell_data, filepath)

    def to_trimesh(
        self, step: int, field: str, warp_field: str = None, warp_step: int = None, warp_scale: float = None, cfunc=None
    ):
        import trimesh
        from trimesh.path.entities import Line
        from trimesh.visual.material import PBRMaterial

        vertices = self.mesh.nodes.coords
        edges, faces = self.mesh.get_edges_and_faces_from_mesh()

        # Colorize data
        vertex_color = self._colorize_data(field, step, cfunc)

        # Warp data
        if warp_field is not None:
            warped_vertices = self._warp_data(vertices, warp_field, warp_step, warp_scale)
            vertices = warped_vertices

        new_mesh = trimesh.Trimesh(vertices=vertices, faces=faces, vertex_colors=vertex_color)
        new_mesh.visual.material = PBRMaterial(doubleSided=True)

        entities = [Line(x) for x in edges]
        edge_mesh = trimesh.path.Path3D(entities=entities, vertices=vertices)

        scene = trimesh.Scene()
        scene.add_geometry(new_mesh, node_name=self.name, geom_name="faces")
        scene.add_geometry(edge_mesh, node_name=f"{self.name}_edges", geom_name="edges", parent_node_name=self.name)
        return scene

    def to_gltf(
        self,
        dest_file,
        step: int,
        field: str,
        warp_field=None,
        warp_step=None,
        warp_scale=None,
        cfunc=None,
        apply_transform=False,
    ):
        from ...core.vector_transforms import rot_matrix

        dest_file = pathlib.Path(dest_file).resolve().absolute()
        scene = self.to_trimesh(step, field, warp_field, warp_step, warp_scale, cfunc)

        if apply_transform:
            # If you want Y up. This will counteract that transform
            m3x3 = rot_matrix((0, -1, 0))
            m3x3_with_col = np.append(m3x3, np.array([[0], [0], [0]]), axis=1)
            m4x4 = np.r_[m3x3_with_col, [np.array([0, 0, 0, 1])]]
            scene.apply_transform(m4x4)

        os.makedirs(dest_file.parent, exist_ok=True)
        logger.info(f'Writing Visual Mesh to "{dest_file}"')
        with open(dest_file, "wb") as f:
            scene.export(file_obj=f, file_type=dest_file.suffix[1:])

    def show(
        self,
        step: int = None,
        field: str = None,
        warp_field: str = None,
        warp_step: int = None,
        warp_scale: float = 1.0,
        cfunc=None,
        renderer: Literal["react"] = "react",
        host="localhost",
        port=8765,
        server_exe: pathlib.Path = None,
        server_args: list[str] = None,
        run_ws_in_thread=False,
        unique_id=None,
        purpose: FilePurposeDC | None = None,
        params_override: RenderParams = None,
        ping_timeout=1,
        force_embed_glb=False,
        apply_transform=False,
        stream: bool | None = None,
        render_backend: RenderBackend | None = None,
        derived: "Iterable[str] | dict[str, dict] | None" = None,
        runtime: str | None = None,
    ):
        """Show the result in the viewer.

        ``derived``: quantities worked out from the role fields to show beside the file's own fields, one step
        per load case, e.g. ``["von_mises"]`` (``ada.fem.results.derived.DERIVED``), or with options as in
        :meth:`derived_field`, ``{"von_mises": {"same_normal_deg": 10.0}}``. For a result read case by case
        (``to_fem(..., lazy=True)``, ``ada.from_fem_res(path, lazy=True)``), streamed.

        ``stream`` (default: on for the react viewer outside a notebook): bake the result
        and let the viewer read it the way the REST viewer does -- the mesh first, then
        one step of one field at a time, every field (nodal and element) selectable in
        the viewer. Off, the result is sent as one GLB with its nodal steps baked in as
        animations (the notebook path always does this); ``step``, ``field``,
        ``warp_field``, ``warp_step`` and ``cfunc`` only apply there.

        ``render_backend`` picks what draws in a viewer this opens: ``"three"`` (three.js) or
        ``"webgpu"`` (the adacpp WebGPU renderer, which falls back to three.js where the browser has
        no WebGPU). None keeps the viewer's own choice, as does a viewer already open.

        ``runtime``: the viewer, as for ``Part.show()`` (``ada.visit.local_runtime``): ``"local"`` (the
        default, the local viewer), ``"static"`` (the page with the result inlined, not streamed) or
        ``"wsock"`` (the websocket viewer, deprecated); None reads ``$ADA_VIEWER_RUNTIME``. ``host``,
        ``port``, ``server_exe``, ``server_args``, ``run_ws_in_thread`` and ``ping_timeout`` only apply to
        ``"wsock"``.
        """
        from ada.visit.renderer_manager import RendererManager, resolve_renderer

        renderer = resolve_renderer(renderer)
        if stream is None:
            from ada.visit.utils import in_notebook

            stream = renderer == "react" and not force_embed_glb and params_override is None and not in_notebook()
        if stream:
            from ada.visit.local_runtime import resolve_runtime

            runtime = resolve_runtime(runtime)
            if runtime == "static":
                # The inlined page cannot stream: the result goes in as one GLB.
                stream, force_embed_glb = False, True
        if stream:
            from ada.fem.results.show_streaming import show_streaming

            return show_streaming(
                self,
                host=host,
                port=port,
                server_exe=server_exe,
                server_args=server_args,
                run_ws_in_thread=run_ws_in_thread,
                render_backend=render_backend,
                derived=derived,
                runtime=runtime,
            )
        if derived:
            raise ValueError("derived fields are shown by the streaming viewer (stream=True)")

        # Use RendererManager to handle renderer setup and WebSocket connection
        renderer_manager = RendererManager(
            renderer=renderer,
            host=host,
            ws_port=port,
            server_exe=server_exe,
            server_args=server_args,
            run_ws_in_thread=run_ws_in_thread,
            ping_timeout=ping_timeout,
            render_backend=render_backend,
            runtime=runtime,
        )

        from ada.visit.render_params import FEARenderParams, RenderParams

        fea_params = FEARenderParams(
            step=step,
            field=field,
            warp_field=warp_field,
            warp_step=warp_step,
            warp_scale=warp_scale,
        )
        if purpose is None:
            from ada.comms.fb_wrap_model_gen import FilePurposeDC

            purpose = FilePurposeDC.ANALYSIS
        if params_override is None:
            params_override = RenderParams(
                unique_id=unique_id,
                auto_sync_ifc_store=False,
                stream_from_ifc_store=False,
                add_ifc_backend=False,
                purpose=purpose,
                fea_params=fea_params,
                apply_transform=apply_transform,
            )

        # Set up the renderer and WebSocket server
        renderer_instance = renderer_manager.render(self, params_override, force_embed_glb=force_embed_glb)
        return renderer_instance

    def get_eig_summary(self) -> EigenDataSummary:
        """If the results are eigenvalue results, this method will return a summary of the eigenvalues and modes.

        When the solver reader captured the per-mode modal parameters
        (participation factors + effective modal mass in the global axes)
        into ``eigen_mode_data``, that richer summary is returned as-is.
        Otherwise we fall back to a frequency-only summary built from the
        displacement field results.
        """
        if self.eigen_mode_data is not None:
            return self.eigen_mode_data

        from ada.fem.results.eigenvalue import EigenDataSummary, EigenMode

        modes = []
        seen_steps = set()
        for x in self.results:
            # One mode per step, taken from its displacement field. Element fields
            # (forces/stresses per mode) carry no eigen frequency and would otherwise
            # land as f_hz=None; Sesam also carries a derived displacement field next
            # to RVNODDIS, which would list every mode twice.
            if not isinstance(x, NodalFieldData) or x.field_type != NodalFieldType.DISP:
                continue
            if x.step in seen_steps:
                continue
            seen_steps.add(x.step)
            m = EigenMode(x.step, f_hz=x.eigen_freq, eigenvalue=x.eigen_value)
            modes.append(m)
        return EigenDataSummary(modes)
