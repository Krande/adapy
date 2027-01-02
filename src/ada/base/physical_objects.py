from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Iterable, Literal

from ada.api.transforms import Placement
from ada.base.root import Root
from ada.base.types import GeomRepr
from ada.base.units import Units
from ada.geom import Geometry
from ada.geom.booleans import BoolOpEnum
from ada.visit.colors import Color, color_dict
from ada.visit.config import ExportConfig

if TYPE_CHECKING:
    import numpy as np
    import trimesh

    from ada import FEM, Boolean, Point
    from ada.api.bounding_box import BoundingBox
    from ada.cad import ShapeHandle
    from ada.cadit.ifc.store import IfcStore
    from ada.fem import Elem
    from ada.fem.meshing import GmshOptions, GmshSession
    from ada.visit.render_params import RenderParams


class BackendGeom(Root):
    """The backend of all physical components (Beam, Plate, etc.) or aggregate of components (Part, Assembly)"""

    #: Meshing rules for this one object: ``mesh_override(gs, obj, geom_repr) -> None``. Whichever session meshes the
    #: object (``to_fem_obj``, ``Part.to_fem_obj``) calls it after partitioning and before meshing, with the object's
    #: entities in ``gs.model_map[obj].entities``; it sets sizes, transfinite/recombine or element options on them and
    #: the session then meshes everything at once, so the object conforms to its neighbours. See
    #: ``ada.fem.meshing.overrides``. ``None`` (the default) keeps the default meshing.
    mesh_override: Callable[[GmshSession, BackendGeom, GeomRepr], None] | None = None

    #: The bounding box of the objects that keep one; built by ``bbox()``
    _bbox: BoundingBox | None = None

    def __init__(
        self,
        name,
        guid=None,
        metadata=None,
        units=Units.M,
        parent=None,
        color: Color | Iterable[float, float, float] | str | None = None,
        placement: Placement = None,
        ifc_store: IfcStore = None,
        opacity=1.0,
    ):
        super().__init__(name, guid, metadata, units, parent, ifc_store=ifc_store)
        self._booleans = []

        self._placement = placement if placement is not None else Placement()
        self._placement.parent = self

        if isinstance(color, str):
            color = Color.from_str(color, opacity=opacity)
        elif isinstance(color, Iterable):
            color = list(color)
            if len(color) == 3:
                color = Color(*color, opacity=opacity)
            else:
                color = Color(*color)
        elif color is None:
            color = Color(*color_dict["light-gray"], opacity=opacity)
        self.color = color
        self._elem_refs = []

    def _geometry_changed(self) -> None:
        """Called by every setter that changes the geometry of this object, after the change: drops what was built
        from the old one -- its bounding box, its CAD bodies and the distances measured from them."""
        from ada.cad.shape_cache import invalidate

        self._bbox = None
        invalidate(self.guid)

    def _shared_inputs(self) -> tuple:
        """What the bodies of this object are built from but can change without a setter of this object being called
        (compare :meth:`_geometry_changed`). The body cache compares it on each look-up, so it holds plain values.

        Here: a cut placed in the world stays there when the object, or a part it is in, moves."""
        if not self._booleans:
            return ()
        operands = [b.primitive.world_matrix() for b in self._booleans]
        if all(m is None for m in operands):
            return (None,) * len(operands)
        return tuple(None if m is None else m.tobytes() for m in (self.world_matrix(), *operands))

    def add_boolean(
        self,
        boolean: BackendGeom,
        bool_op: str | BoolOpEnum = BoolOpEnum.DIFFERENCE,
        add_to_layer: str = None,
    ):
        from ada import Boolean, Shape
        from ada.base.changes import ChangeAction

        # Checked before anything is touched: an unsupported argument leaves both objects as they were.
        # A BoolHalfSpace is a Shape, so it is wrapped in a Boolean like any other primitive.
        if not isinstance(boolean, (Shape, Boolean)):
            raise ValueError(f"Cannot add {type(boolean)} to {type(self)}")

        boolean.parent = self
        if isinstance(bool_op, str):
            bool_op = BoolOpEnum.from_str(bool_op)
        if isinstance(boolean, Shape):
            # Will automatically wrap the shape in a Boolean using the given operation (difference by default)
            boolean = Boolean(boolean, bool_op, parent=self)
        self._booleans.append(boolean)

        if self.change_type in (ChangeAction.NOCHANGE, ChangeAction.NOTDEFINED):
            self.change_type = ChangeAction.MODIFIED
        # A body built before this cut (for a bbox, cut surfaces, a clash) must not be served after it.
        self._geometry_changed()

        if add_to_layer is not None:
            a = self.get_assembly()
            a.presentation_layers.add_object(boolean, add_to_layer)

        return boolean

    def to_fem_obj(
        self,
        mesh_size,
        geom_repr: str | GeomRepr,
        options: GmshOptions = None,
        silent=True,
        use_quads=False,
        use_hex=False,
        name="AdaFEM",
        interactive=False,
        perform_quality_check=False,
        use_mesh_override=True,
    ) -> FEM:
        """Mesh this object. Its ``mesh_override``, if set, adds its rules before meshing;
        ``use_mesh_override=False`` meshes without them."""
        from ada.fem.meshing import GmshOptions, GmshSession

        if isinstance(geom_repr, str):
            geom_repr = GeomRepr.from_str(geom_repr)

        options = GmshOptions(Mesh_Algorithm=8) if options is None else options
        with GmshSession(silent=silent, options=options) as gs:
            gs.add_obj(self, geom_repr=geom_repr)
            if use_mesh_override:
                gs.apply_mesh_overrides(mesh_size)
            gs.mesh(mesh_size, use_quads=use_quads, use_hex=use_hex, perform_quality_check=perform_quality_check)
            if interactive:
                gs.open_gui()
            fem = gs.get_fem(name)
            fem.keep_units(self.units)
            return fem

    def to_fem(
        self,
        mesh_size,
        geom_repr,
        name: str,
        fem_format: str,
        options: GmshOptions = None,
        silent=True,
        use_quads=False,
        use_hex=False,
        return_assembly=False,
        **kwargs,
    ):
        from ada import Assembly, Part

        p = Part(name, units=self.units)
        p.fem = self.to_fem_obj(
            mesh_size=mesh_size,
            geom_repr=geom_repr,
            options=options,
            silent=silent,
            use_quads=use_quads,
            use_hex=use_hex,
            name=name,
        )
        a = Assembly(units=self.units) / (p / self)
        if return_assembly:
            return a
        a.to_fem(name, fem_format, **kwargs)

    def to_stp(self, destination_file, geom_repr: GeomRepr = GeomRepr.SOLID, progress_callback: Callable = None):
        from ada.cad.doc import active_doc_backend

        step_writer = active_doc_backend().step_writer()
        step_writer.add_shape(self.shape_global(geom_repr), self.name, rgb_color=self.color.rgb)
        step_writer.export(destination_file)

    def to_obj_mesh(self, geom_repr: str | GeomRepr = GeomRepr.SOLID, export_config: ExportConfig = ExportConfig()):
        from ada.visit.mesh_utils import occ_geom_to_poly_mesh

        if isinstance(geom_repr, str):
            geom_repr = GeomRepr.from_str(geom_repr)

        return occ_geom_to_poly_mesh(self, geom_repr=geom_repr, export_config=export_config)

    def to_trimesh(self) -> trimesh.Trimesh:
        from ada.visit.tessellate import shape_to_tri_mesh

        return shape_to_tri_mesh(self.shape_global(GeomRepr.SOLID))

    def show(
        self,
        renderer: Literal["react", "trimesh"] = "react",
        stream_from_ifc_store=False,
        append_to_scene=False,
        auto_sync_ifc_store=True,
        params_override: RenderParams = None,
        apply_transform=False,
        embed_glb: bool = False,
        auto_embed_glb_in_notebook=True,
        always_use_external_viewer=False,
        runtime: str | None = None,
        **deprecated_kwargs,
    ):
        """
        Show the model in the viewer (``renderer="react"``) or in trimesh's window.

        The react viewer is the local viewer by default (``ada.visit.local_runtime``): the per-user
        local REST server, started if it is not running, with the model put into its personal scope
        and opened in a viewer tab (one already open loads it). A notebook shows the viewer page with
        the model inlined in its output instead.

        :param renderer: The renderer to use, 'react' or 'trimesh' ('pygfx' is removed and shows with 'react').
        :param stream_from_ifc_store: Whether to stream the geometry from the IFC store.
        :param append_to_scene: Whether to append this geometry to the existing scene.
        :param auto_sync_ifc_store: Whether to automatically synchronize the IFC store.
        :param params_override: Override parameters for rendering.
        :param apply_transform: Whether to apply the placement transform to the geometry.
        :param embed_glb: Whether to serve the viewer page with the GLB inlined.
        :param auto_embed_glb_in_notebook: Whether to automatically embed the GLB in Jupyter Notebook.
        :param always_use_external_viewer: Whether to always use an external viewer for rendering.
        :param runtime: ``"local"`` (the local viewer, the default), ``"static"`` (the viewer page with
            the model inlined, served from this process). None reads ``$ADA_VIEWER_RUNTIME``.
        :param deprecated_kwargs: ``host``, ``ws_port``, ``server_exe``, ``server_args``, ``run_ws_in_thread``,
            ``unique_viewer_id``, ``liveness_timeout``, ``force_ws`` and ``add_ifc_backend`` belonged to the
            removed websocket viewer: accepted, ignored, with a DeprecationWarning.
        """
        from ada.comms.fb_wrap_model_gen import SceneDC, SceneOperationsDC
        from ada.visit.renderer_manager import (
            RendererManager,
            RenderParams,
            ignore_removed_websocket_arguments,
        )

        ignore_removed_websocket_arguments("show", deprecated_kwargs)
        renderer_manager = RendererManager(renderer=renderer, embed_glb=embed_glb, runtime=runtime)

        if params_override is None:
            params_override = RenderParams(
                auto_sync_ifc_store=auto_sync_ifc_store,
                scene=SceneDC(operation=SceneOperationsDC.REPLACE if not append_to_scene else SceneOperationsDC.ADD),
                apply_transform=apply_transform,
            )
        params_override.stream_from_ifc_store = stream_from_ifc_store
        renderer_instance = renderer_manager.render(
            self,
            params_override,
            auto_embed_glb_in_notebook=auto_embed_glb_in_notebook,
            always_use_external_viewer=always_use_external_viewer,
        )
        return renderer_instance

    @property
    def booleans(self) -> list[Boolean]:
        return self._booleans

    @property
    def elem_refs(self) -> list[Elem]:
        return self._elem_refs

    @elem_refs.setter
    def elem_refs(self, value):
        self._elem_refs = value

    @property
    def placement(self) -> Placement:
        return self._placement

    @placement.setter
    def placement(self, value: Placement):
        self._placement = value
        self._geometry_changed()

    def _repr_html_(self):
        from ada.visit.config import JUPYTER_GEOM_RENDERER

        if JUPYTER_GEOM_RENDERER is None:
            return

        return JUPYTER_GEOM_RENDERER(self)

    def solid_occ(self) -> ShapeHandle:
        """Solid body for this object as an opaque CAD :class:`ShapeHandle`.

        The handle is the cross-subsystem lingua franca (tessellation, IFC,
        clash, bbox, FEM all consume it). Treat it as opaque — its concrete
        type is backend-private (a ``TopoDS_Solid``/``TopoDS_Compound`` under
        the default OCC backend). Operate on it via the CAD backend verbs,
        not by importing kernel types. See the internal design notes
        the internal design notes (Phase 2)."""
        raise NotImplementedError()

    def shell_occ(self) -> ShapeHandle:
        """Shell/face body as an opaque CAD :class:`ShapeHandle` (see
        :meth:`solid_occ` for the handle contract)."""
        raise NotImplementedError()

    def line_occ(self) -> ShapeHandle:
        """Wire/edge body as an opaque CAD :class:`ShapeHandle` (see
        :meth:`solid_occ` for the handle contract)."""
        raise NotImplementedError()

    def shape(self, geom_repr: GeomRepr | str = GeomRepr.SOLID) -> ShapeHandle:
        """Backend-neutral accessor for this object's CAD body in the given
        representation — dispatches to :meth:`solid_occ` / :meth:`shell_occ`
        / :meth:`line_occ`. Prefer this over the ``*_occ`` names in new code:
        it carries no kernel-specific spelling and returns an opaque
        :class:`ShapeHandle`."""
        geom_repr = GeomRepr.from_str(geom_repr) if isinstance(geom_repr, str) else geom_repr
        if geom_repr == GeomRepr.SOLID:
            return self.solid_occ()
        elif geom_repr == GeomRepr.SHELL:
            return self.shell_occ()
        elif geom_repr == GeomRepr.LINE:
            return self.line_occ()
        raise ValueError(f"Unrecognized geom representation {geom_repr!r}")

    def world_matrix(self) -> np.ndarray | None:
        """The 4x4 transform from the local system of this object to the world, or None when it is the identity.

        The geometry builders (``solid_geom``/``shell_geom``/``line_geom`` and the ``*_occ`` bodies) work in the
        local system of the object. Anything that needs world coordinates applies this transform, once.
        """
        from ada.core.vector_transforms import nearest_rigid_transform

        place_abs = self.placement.get_absolute_placement(include_rotations=True)
        if place_abs.is_identity(use_absolute_placement=False):
            return None
        # The placement axes are rounded (``roundoff``), which leaves a frame at a skewed angle a little off a true
        # rotation, and a CAD kernel refuses a transform that is not rigid. Snapped back to the nearest rotation.
        return nearest_rigid_transform(place_abs.get_matrix4x4())

    def shape_global(self, geom_repr: GeomRepr | str = GeomRepr.SOLID) -> ShapeHandle:
        """The CAD body of this object (see :meth:`shape`) in world coordinates"""
        from ada.cad import active_backend

        shape = self.shape(geom_repr)
        matrix = self.world_matrix()
        if matrix is None:
            return shape
        return active_backend().transform(shape, matrix, copy=True)

    def solid_geom(self) -> Geometry:
        raise NotImplementedError(f"solid_geom not implemented for {self.__class__.__name__}")

    def shell_geom(self) -> Geometry:
        raise NotImplementedError(f"shell_geom not implemented for {self.__class__.__name__}")

    def line_geom(self) -> Geometry:
        raise NotImplementedError(f"line_geom not implemented for {self.__class__.__name__}")

    def copy_to(
        self,
        name: str,
        position: list[float] | Point = None,
        rotation_axis: Iterable[float] = None,
        rotation_angle: float = None,
    ) -> BackendGeom:
        raise NotImplementedError(f"copy_to not implemented for {self.__class__.__name__}")

    @property
    def welds(self):
        """Welds at or below the topmost ancestor that include this object as a member.

        Walks to the root of the parent chain (Assembly, Part, or standalone
        Connection) rather than insisting on an Assembly specifically — a
        standalone Connection used for previews has no Assembly parent but
        still owns welds in its `_welds` list.
        """
        root = self
        while root.parent is not None:
            root = root.parent
        welds_for = getattr(root, "welds_for", None)
        if welds_for is None:
            return []
        return welds_for(self)

    def connected_members(self, weld_type=None) -> list[BackendGeom]:
        """Deduplicated set of other objects welded to this one, optionally filtered by weld type."""
        seen: set[int] = set()
        result: list[BackendGeom] = []
        for weld in self.welds:
            if weld_type is not None and weld.type != weld_type:
                continue
            for other in weld.other_members(of=self):
                if id(other) not in seen:
                    seen.add(id(other))
                    result.append(other)
        return result
