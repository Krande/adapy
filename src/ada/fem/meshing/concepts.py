from __future__ import annotations

import pathlib
import time
from dataclasses import dataclass, field
from typing import List, Union

import gmsh
import numpy as np

from ada import FEM, Beam, Pipe, Plate, Shape
from ada.api.containers import Nodes
from ada.base.physical_objects import BackendGeom
from ada.base.types import GeomRepr
from ada.config import Config, logger
from ada.core.guid import create_guid
from ada.fem.containers import FemElements
from ada.fem.meshing.exceptions import BadJacobians
from ada.fem.shapes import ElemType


@dataclass
class GmshOptions:
    # https://gmsh.info/doc/texinfo/gmsh.html#Gmsh-options
    # search for Mesh.Algorithm3D
    Mesh_Algorithm: int = 6  #
    Mesh_ElementOrder: int = 1
    Mesh_Algorithm3D: int = 1
    Mesh_MeshSizeMin: float = None
    Mesh_MeshSizeMax: float = 0.1
    Mesh_SecondOrderIncomplete: int = 1
    Mesh_Smoothing: int = 3
    Mesh_RecombinationAlgorithm: int = None
    Mesh_SubdivisionAlgorithm: int = None
    # Curvature Options
    Mesh_MeshSizeFromCurvature: bool = False
    Mesh_MinimumElementsPerTwoPi: int = 12
    # Geometry
    Geometry_Tolerance: float = 1e-5
    Geometry_OCCImportLabels: int = 1
    Geometry_OCCMakeSolids: int = None
    # General (UI)
    General_ColorScheme: int = 3
    General_Orthographic: int = 0  # 0 Means perspective projection
    General_Terminal: int = 1

    def get_as_dict(self):
        return {key.replace("_", "."): value for key, value in vars(self).items() if value is not None}


@dataclass
class GmshTask:
    ada_obj: List[Union[Shape, Beam, Plate]]
    geom_repr: str
    mesh_size: float
    options: GmshOptions = field(default_factory=GmshOptions)


@dataclass
class CutPlane:
    origin: tuple
    dx: float = 10
    dy: float = 10
    plane: str = "XY"
    normal: tuple = None
    cut_objects: List[GmshData] = None
    gmsh_id: int = None


@dataclass
class GmshData:
    entities: list[tuple]
    geom_repr: str | GeomRepr
    order: int
    obj: Shape | Beam | Plate | Pipe
    mesh_size: float = None


class GmshSession:
    def __init__(self, silent=False, persist=True, options: GmshOptions = GmshOptions(), debug_mode=False):
        logger.debug("init method called")
        self._gmsh = None
        self.options = options
        self.cutting_planes: List[CutPlane] = []
        self.silent = silent
        self.debug_mode = debug_mode
        if silent is True:
            self.options.General_Terminal = 0
        self.persist = persist
        self.model_map: dict[Union[Shape, Beam, Plate, Pipe], GmshData] = dict()
        #: Size fields registered by mesh overrides; `mesh` combines them (gmsh `Min`) into the background size.
        self._size_fields: list[int] = []
        #: The smallest element size any registered field asks for.
        self._min_local_size: float | None = None
        #: Objects whose override asked to be left out of the default quad/hex treatment.
        self._skip_default: set[int] = set()

    def add_size_field(self, field_tag: int, min_size: float) -> None:
        """Register a gmsh size field (e.g. a ``Threshold``) for this mesh; ``min_size`` is the smallest size it asks
        for.

        Every registered field is combined with gmsh's ``Min`` field, so several overrides each refining their own
        object compose instead of the last one replacing the others, and ``mesh(size)`` then lets sizes go down to the
        smallest ``min_size`` instead of pinning them all to ``size``. Use this rather than
        ``gmsh.model.mesh.field.setAsBackgroundMesh``.
        """
        self._size_fields.append(field_tag)
        if self._min_local_size is None or min_size < self._min_local_size:
            self._min_local_size = min_size

    def skip_default_meshing(self, obj) -> None:
        """Leave ``obj`` out of the default quad/hex treatment (``make_quads`` / ``make_hex``): its override sets
        transfinite and recombine on its own entities instead."""
        self._skip_default.add(id(obj))

    def apply_mesh_overrides(self, mesh_size: float | None = None) -> None:
        """Run each added object's ``mesh_override`` against this session: once, after partitioning, before meshing.

        An override is a rule for its own entities (``gs.model_map[obj].entities``, as they are after partitioning):
        sizes (``add_size_field``), transfinite/recombine, element options. It does not mesh -- the session meshes
        everything at once, so an overridden object conforms to its neighbours. ``mesh_size`` is the size the session
        will mesh at; it is set as ``options.Mesh_MeshSizeMax`` first, so an override can size relative to it.
        """
        if mesh_size is not None:
            self.options.Mesh_MeshSizeMax = mesh_size
        for obj, data in list(self.model_map.items()):
            override = getattr(obj, "mesh_override", None)
            if override is None:
                continue
            result = override(self, obj, data.geom_repr)
            if result is not None:
                raise TypeError(
                    f"mesh_override of {obj.name!r} returned {type(result).__name__}; an override applies rules to "
                    "the session it is given and returns None -- the session meshes"
                )
        self.model.occ.synchronize()
        self.model.geo.synchronize()

    def add_obj(
        self,
        obj: BackendGeom | Shape | Beam | Plate | Pipe,
        geom_repr: GeomRepr | str = ElemType.SOLID,
        el_order=1,
        silent=True,
        mesh_size=None,
        build_native_lines=False,
        point_tol=Config().general_point_tol,
        use_native_pointer=True,
        synchronize=True,
    ):
        """Import ``obj`` into the session's gmsh model as ``geom_repr`` entities and register it in ``model_map``.

        ``synchronize=False`` leaves gmsh's model synchronisation to the caller: a caller adding many objects adds
        them all and then calls :meth:`synchronize` once. Each synchronisation walks the whole OCC model, so one per
        object makes adding a large model quadratic. Objects built from native lines (``build_native_lines``) look
        up the points already in the model and are synchronised regardless.
        """
        from ada.core.utils import Counter

        from .utils import build_bm_lines

        if isinstance(geom_repr, str):
            geom_repr = GeomRepr.from_str(geom_repr)

        self.apply_settings()
        temp_dir = Config().general_temp_dir

        if build_native_lines is True and geom_repr == ElemType.LINE and type(obj) is Beam:
            entities = build_bm_lines(self.model, obj, point_tol)
        else:
            if use_native_pointer and hasattr(self.model.occ, "importShapesNativePointer"):
                # Use hasattr to ensure that it works for gmsh < 4.9.*
                if isinstance(obj, Pipe):
                    entities = []
                    for seg in obj.segments:
                        entities += import_into_gmsh_use_nativepointer(seg, geom_repr, self.model)
                else:
                    entities = import_into_gmsh_use_nativepointer(obj, geom_repr, self.model)
            else:
                entities = import_into_gmsh_using_step(obj, geom_repr, self.model, temp_dir, silent)

        obj_name = Counter(1, f"{obj.name}_")
        for dim, ent in entities:
            ent_name = next(obj_name)
            self.model.set_physical_name(dim, ent, ent_name)
            self.model.set_entity_name(dim, ent, ent_name)

        if synchronize or build_native_lines:
            self.synchronize()

        gmsh_data = GmshData(entities, geom_repr, el_order, obj, mesh_size=mesh_size)
        self.model_map[obj] = gmsh_data
        return gmsh_data

    def synchronize(self) -> None:
        """Synchronise gmsh's model with its OCC and built-in geometry kernels."""
        self.model.occ.synchronize()
        self.model.geo.synchronize()

    def add_cutting_plane(self, cut_plane: CutPlane, cut_objects: List[GmshData] = None):
        if cut_objects is not None:
            if cut_plane.cut_objects is None:
                cut_plane.cut_objects = []
            cut_plane.cut_objects += cut_objects
        self.cutting_planes.append(cut_plane)

    def make_cuts(self, keep_cutting_planes=True):
        remove_tool = not keep_cutting_planes

        geom_repr_map = {ElemType.SOLID: 3, ElemType.SHELL: 2, ElemType.LINE: 1}
        for i, cut in enumerate(self.cutting_planes):
            x, y, z = cut.origin
            rect = self.model.occ.addRectangle(x, y, z, cut.dx, cut.dy)
            self.model.set_physical_name(2, rect, f"CuttingPlane{i}")

            logger.info(f"Cutting plane {cut.plane} at {cut.origin}")
            if cut.plane == "XZ":
                self.model.occ.synchronize()
                self.model.geo.synchronize()
                self.model.occ.rotate([(2, rect)], x, y, z, 1, 0, 0, np.deg2rad(90))
                self.model.occ.synchronize()
                self.model.geo.synchronize()

            cut.gmsh_id = rect
            for obj in cut.cut_objects:
                res, _ = self.model.occ.fragment(obj.entities, [(2, rect)], removeTool=remove_tool)
                cut_geom_dim = geom_repr_map[obj.geom_repr]
                replaced_entities = [(dim, r) for dim, r in res if r != rect and dim == cut_geom_dim]
                obj.entities = replaced_entities

            self.model.occ.remove([(2, rect)], True)

        if self.debug_mode:
            self.open_gui()
        self.model.occ.synchronize()
        self.model.geo.synchronize()

    def partition_beams(self):
        from ada.fem.meshing.partitioning.partition_beams import (
            split_crossing_beams,
            split_intersecting_beams,
        )

        plates = [obj for obj in self.model_map.keys() if type(obj) is Plate]

        if len(plates) == 0:  # For some reason this breaks the model whenever plates are in the model
            split_crossing_beams(self)
        else:
            split_intersecting_beams(self)

    def partition_plates(self, pairwise: bool = False):
        """Make the plates and beams conformal: split each plate where another plate or a beam meets it.

        By default this is one OCC fragment (General Fuse) of every plate and beam entity in the model
        (:meth:`fragment_plates_and_beams`): every place where they meet is imprinted on all of them at once, and the
        entities each object had are replaced by the pieces they were split into.

        ``pairwise=True`` runs the earlier pass instead: it pairs the plates (edge- and mid-span-connected, by an
        exact distance per candidate pair) and the plates with the in-plane beams inside them, and fragments one pair
        at a time. Each of those fragments keeps its inputs, so the model is left with a superseded copy of every
        entity it split; they belong to no object and are hidden from the mesher
        (:meth:`hide_entities_of_no_object`).
        """
        if not pairwise:
            self.fragment_plates_and_beams()
            return
        self._partition_plates_pairwise()
        self.hide_entities_of_no_object()

    def fragment_plates_and_beams(self) -> None:
        """Fragment every plate and beam entity against all the others in one OCC boolean, and give each object the
        pieces of its own entities.

        A piece two objects share (the curve a beam and a plate edge now have in common, the edge between two plates)
        is listed under both, so they share its mesh nodes. The inputs are replaced, not kept: after this, every
        surface and curve in the model belongs to an object or bounds one.

        Shapes (solids) are not fragmented with them, as before.
        """
        plate_beam = [d for o, d in self.model_map.items() if type(o) in (Plate, Beam)]
        if not any(type(d.obj) is Plate for d in plate_beam):
            # No plate to split. Beams alone are split by ``partition_beams``.
            return

        seen: set[tuple[int, int]] = set()
        entities: list[tuple[int, int]] = []
        for d in plate_beam:
            for e in d.entities:
                if e not in seen:
                    seen.add(e)
                    entities.append(e)
        if len(entities) < 2:
            return

        occ = self.model.occ
        _, res_map = occ.fragment(entities, [])
        pieces_of = dict(zip(entities, res_map))
        owned: set[tuple[int, int]] = set()
        for d in plate_beam:
            pieces: list[tuple[int, int]] = []
            got: set[tuple[int, int]] = set()
            for e in d.entities:
                for piece in pieces_of[e]:
                    if piece in got:
                        continue
                    got.add(piece)
                    if piece in owned:
                        # Two objects overlap here (a doubler plate on a plate, two beams along one line): each keeps
                        # a piece of its own, as the pairwise pass left them, so neither loses its elements (and its
                        # section and mass) to the other.
                        piece = occ.copy([piece])[0]
                    owned.add(piece)
                    pieces.append(piece)
            d.entities = pieces

        self.model.occ.synchronize()
        self.check_model_entities()

    def hide_entities_of_no_object(self) -> list[tuple[int, int]]:
        """Hide every entity that belongs to no object in ``model_map`` and bounds none, and mesh only the visible ones
        (``Mesh.MeshOnlyVisible``). Returns the hidden entities.

        gmsh meshes every entity in the model. Left visible, such entities (e.g. copies a fragment kept of its inputs)
        are meshed and then dropped by :meth:`get_fem`, which takes the elements of the objects' own entities only.
        """
        model = self.model
        model.occ.synchronize()
        keep = {e for d in self.model_map.values() for e in d.entities}
        for dim in (3, 2, 1):
            level = [e for e in keep if e[0] == dim]
            if level:
                keep |= {(d, abs(t)) for d, t in model.getBoundary(level, combined=False, oriented=False)}
        hidden = [e for e in model.getEntities() if e not in keep]
        if hidden:
            model.setVisibility(hidden, 0)
            self.gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
        return hidden

    def _partition_plates_pairwise(self):
        from ada.core.clash_check import find_edge_connected_perpendicular_plates
        from ada.fem.meshing.partitioning.partition_plates import (
            fragment_plates,
            partition_intersected_plates,
            split_plates_by_beams,
        )

        split_plates_by_beams(self)

        self.check_model_entities()

        plates = [obj for obj in self.model_map.keys() if type(obj) is Plate]

        if len(plates) < 2:
            return

        plate_con = find_edge_connected_perpendicular_plates(plates)

        if len(plate_con.edge_connected) > 0:
            fragment_plates(plate_con, self)
            self.check_model_entities()

        partition_intersected_plates(plate_con, self)

        self.check_model_entities()

    def mesh(self, size: float = None, use_quads=False, use_hex=False, perform_quality_check=False):
        if self.silent is True:
            self.options.General_Terminal = 0

        if use_quads:
            self.make_quads()

        if use_hex:
            self.make_hex()

        if size is not None:
            self.options.Mesh_MeshSizeMax = size
            if self.options.Mesh_MeshSizeFromCurvature is False:
                # Pinned to `size`, unless an override registered local sizes: then down to the smallest of them.
                local = self._min_local_size
                self.options.Mesh_MeshSizeMin = size if local is None else min(size, local)

        self.apply_settings()
        self._apply_size_fields()
        self.model.geo.synchronize()
        self.model.mesh.setRecombine(3, -1)

        br_names = Config().meshing_open_viewer_breakpoint_names
        if br_names is not None and "before_meshing" in br_names:
            self.open_gui()

        self.model.mesh.generate(3)

        self.model.mesh.removeDuplicateNodes()
        self.model.mesh.remove_duplicate_elements()

        if perform_quality_check:
            quality_check_mesh(self.model)

        if use_quads is True or use_hex is True:
            self.model.mesh.recombine()
            self.model.mesh.removeDuplicateNodes()
            self.model.mesh.remove_duplicate_elements()

    def _apply_size_fields(self) -> None:
        if not self._size_fields:
            return
        field = self.model.mesh.field
        if len(self._size_fields) == 1:
            background = self._size_fields[0]
        else:
            background = field.add("Min")
            field.setNumbers(background, "FieldsList", self._size_fields)
        field.setAsBackgroundMesh(background)

    def make_quads(self):
        from ada.fem.meshing.partitioning.strategies import partition_objects_with_holes

        br_names = Config().meshing_open_viewer_breakpoint_names
        if br_names is not None and "pre_make_quads" in br_names:
            self.open_gui()

        ents = []
        for obj, model in self.model_map.items():
            if model.geom_repr != ElemType.SHELL or id(obj) in self._skip_default:
                continue
            if len(obj.booleans) > 0:
                partition_objects_with_holes(model, self)
            else:
                for dim, tag in model.entities:
                    # Transfinite only on a four-sided surface: gmsh accepts the setting on any surface and then
                    # fails the whole mesh in generate() ("Surface 2858 is transfinite but has 6 corners"), so a
                    # single L-shaped plate cost the model its mesh. Any other surface is recombined, which gives a
                    # quad-dominant mesh: four-noded shells, with a triangle where the outline needs one.
                    if dim == 2 and len(self.model.getBoundary([(dim, tag)], oriented=False)) == 4:
                        try:
                            self.model.mesh.set_transfinite_surface(tag)
                        except Exception as e:
                            logger.error(f"Error while setting transfinite surface: {e}")
                    ents.append(tag)
                    self.model.mesh.setRecombine(dim, tag)

        if br_names is not None and "post_make_quads" in br_names:
            self.open_gui()

    def make_hex(self):
        from ada.fem.meshing.partitioning.strategies import partition_solid_beams

        # Surfaces of objects whose override opted out keep whatever their override set.
        skipped_surfaces: set[int] = set()
        for obj, model in self.model_map.items():
            if id(obj) not in self._skip_default:
                continue
            skipped_surfaces |= {tag for dim, tag in model.entities if dim == 2}
            volumes = [(dim, tag) for dim, tag in model.entities if dim == 3]
            if volumes:
                skipped_surfaces |= {abs(t) for _, t in self.model.getBoundary(volumes, combined=False)}

        for dim, tag in self.model.get_entities():
            if dim == 2 and tag not in skipped_surfaces:
                self.model.mesh.set_transfinite_surface(tag)
                self.model.mesh.setRecombine(dim, tag)

        for obj, model in self.model_map.items():
            if model.geom_repr != GeomRepr.SOLID or id(obj) in self._skip_default:
                continue
            if isinstance(obj, Beam):
                partition_solid_beams(model, self)
            else:
                for dim, tag in model.entities:
                    self.model.mesh.set_transfinite_volume(tag)
                    self.model.mesh.setRecombine(dim, tag)

        self.model.mesh.recombine()

    def get_fem(self, name="AdaFEM") -> FEM:
        from ada.fem import Elem

        from .utils import (
            add_fem_sections,
            get_elements_from_entities,
            get_nodes_from_gmsh,
        )

        start = time.time()

        fem = FEM(name)

        gmsh_nodes = get_nodes_from_gmsh(self.model, fem)
        fem.nodes = Nodes(gmsh_nodes, parent=fem)
        end = time.time()
        logger.info(f"Time to get nodes: {end - start:.2f}s")

        def add_obj_to_elem_ref(el: Elem, obj: Shape | Beam | Plate | Pipe):
            el.refs.append(obj)

        # Get Elements
        start = time.time()
        elements = dict()

        for gmsh_data in self.model_map.values():
            entity_elements = get_elements_from_entities(self.model, gmsh_data.entities, fem)
            gmsh_data.obj.elem_refs = entity_elements
            [add_obj_to_elem_ref(el, gmsh_data.obj) for el in entity_elements]

            # Element ids this object shares with the objects before it -- looked up, not copied: copying every id
            # so far for every object made this quadratic in the size of the model.
            overlapping_el_ids = {el.id for el in entity_elements if el.id in elements}
            if overlapping_el_ids:
                logger.warning(f"Overlapping element ids found for {gmsh_data.obj.name}: {overlapping_el_ids}")

            elements.update({el.id: el for el in entity_elements})

        fem.elements = FemElements(elements.values(), fem_obj=fem)
        end = time.time()
        logger.info(f"Time to get elements: {end - start:.2f}s")

        # Add FEM sections
        for model_obj, gmsh_data in self.model_map.items():
            add_fem_sections(self.model, fem, model_obj, gmsh_data)

        fem.nodes.renumber()
        fem.elements.renumber()
        return fem

    def apply_settings(self):
        if self.options is not None:
            for setting, value in self.options.get_as_dict().items():
                self.gmsh.option.setNumber(setting, value)
        self.model.geo.synchronize()

    def open_gui(self):
        self.gmsh.fltk.run()

    def check_model_entities(self):
        from ada.fem.meshing.utils import check_entities_exist, occ_entity_set

        # The model's entities are listed once for all objects, not once per object.
        model_entities = occ_entity_set(self.model)
        for map_obj in self.model_map.values():
            existing, nonexisting = check_entities_exist(map_obj.entities, self.model, model_entities)
            if len(nonexisting) > 0:
                self.open_gui()
                raise ValueError(f"Entities not found in model for {map_obj}: {nonexisting}")

    def __enter__(self):
        logger.debug("Starting GMSH session")
        self._gmsh = gmsh
        self.gmsh.initialize()
        # self.model.add("ada")
        self.apply_settings()
        return self

    def __exit__(self, exc_type, exc_value, exc_traceback):
        logger.debug("Closing GMSH")
        self.gmsh.finalize()

    @property
    def gmsh(self) -> "gmsh":
        return self._gmsh

    @property
    def model(self) -> "gmsh.model":
        return self.gmsh.model


def import_into_gmsh_using_step(
    obj, geom_repr: GeomRepr, model: gmsh.model, temp_dir: pathlib.Path, silent: bool
) -> List[tuple]:
    name = f"{obj.name}_{create_guid()}"
    obj.to_stp(temp_dir / name, geom_repr=geom_repr, silent=silent, fuse_piping=True)
    ents = model.occ.importShapes(str(temp_dir / f"{name}.stp"))
    return ents


def import_into_gmsh_use_nativepointer(obj: BackendGeom | Shape, geom_repr: GeomRepr, model: gmsh.model) -> List[tuple]:
    # gmsh consumes raw OCCT shapes via native pointers. We go through the
    # active CAD backend (sub-shape iteration + the to_topods_pointer bridge)
    # so this works on either backend without kernel mixing: under adacpp the
    # pointer is to its OCCT 7.9.x TopoDS_Shape, ABI-valid for gmsh's OCCT.
    from ada import PrimBox
    from ada.cad import active_backend

    backend = active_backend()

    # The bodies are built in the local system of the object, the mesh is global
    if geom_repr == GeomRepr.SOLID:
        geom = obj.shape_global(GeomRepr.SOLID)
        sub_shapes = backend.solids(geom)
    elif geom_repr == GeomRepr.SHELL:
        geom = obj.shape_global(GeomRepr.SHELL if type(obj) not in (PrimBox,) else GeomRepr.SOLID)
        sub_shapes = backend.faces(geom)
    else:
        geom = obj.shape_global(GeomRepr.LINE)
        sub_shapes = backend.edges(geom)

    ents = []
    for shp in sub_shapes:
        ents += model.occ.importShapesNativePointer(backend.to_topods_pointer(shp))

    if len(ents) == 0:
        raise ValueError("No entities found")

    return ents


def quality_check_mesh(model: gmsh.model):
    element_types, element_tags, _ = model.mesh.getElements()

    for elementType, tags in zip(element_types, element_tags):
        if elementType == 15:
            continue
        qualities = gmsh.model.mesh.getElementQualities(tags, "minSJ")
        bad_indices = [i for i, q in enumerate(qualities) if q <= 0]
        if len(bad_indices) > 0:
            bad_elements = tags[bad_indices]
            bad_jacobis = qualities[bad_indices]
            raise BadJacobians(f"Bad elements (Jacobi<=0) found in mesh: {bad_elements}->{bad_jacobis}")

    logger.info("Mesh quality check passed")
