from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Optional, OrderedDict

import numpy as np

from ada.config import logger
from ada.core.guid import create_guid
from ada.visit.gltf.graph import GraphNode, GraphStore
from ada.visit.scene_handling.scene_from_fea_results import scene_from_fem_results
from ada.visit.scene_handling.scene_from_fem import scene_from_fem
from ada.visit.scene_handling.scene_from_object import scene_from_object
from ada.visit.scene_handling.scene_from_part import scene_from_part_or_assembly
from ada.visit.scene_handling.scene_from_step_stream import (
    StepStreamSource,
    scene_from_step_stream,
)
from ada.visit.scene_handling.scene_utils import from_z_to_y_is_up

if TYPE_CHECKING:
    import trimesh

    from ada import FEM, Assembly, Part
    from ada.api.animations import Animation
    from ada.base.physical_objects import BackendGeom
    from ada.extension.design_and_analysis_extension_schema import (
        AdaDesignAndAnalysisExtension,
    )
    from ada.fem.results import FEAResult
    from ada.visit.render_params import RenderParams


@dataclass
class SceneConverter:
    """
    Handles conversion of various object types to trimesh scenes and manages
    GLTF processing, extensions, and postprocessing in a unified pipeline.
    """

    source: BackendGeom | Part | Assembly | FEAResult | FEM | trimesh.Scene
    params: RenderParams | None = None

    # GLTF processing components
    animations: list[Animation] = field(default_factory=list)
    extensions: dict = field(default_factory=dict)

    # Cached results

    _scene: trimesh.Scene | None = field(default=None, init=False)
    _processed_scene: trimesh.Scene | None = field(default=None, init=False)

    # Ada extension
    ada_ext: AdaDesignAndAnalysisExtension = field(init=False)
    graph: GraphStore = field(init=False)

    # Staged uint32 bufferViews for SimGroup.members_buffer_view. Each
    # tuple holds (placeholder_index_set_on_simgroup, raw bytes). The
    # placeholder is rewritten to a real bufferView index in
    # ``buffer_postprocessor`` once trimesh has assigned real indices.
    _lineage_buffer_queue: list = field(default_factory=list, init=False, repr=False)
    # Sentinel base for placeholder values: members_buffer_view fields
    # carry ``_LINEAGE_PLACEHOLDER_BASE + queue_index`` before resolution.
    # Picked well above any plausible real bufferView count so the
    # postprocessor can detect them unambiguously.
    _LINEAGE_PLACEHOLDER_BASE = 2_000_000_000

    # Memoised quantity take-off (``asset.extras["model_stats"]``). The
    # ``_done`` flag rather than a None check, so a source that legitimately has
    # no take-off is not recomputed on every export.
    _model_stats: dict | None = field(default=None, init=False, repr=False)
    _model_stats_done: bool = field(default=False, init=False, repr=False)

    # A postprocessor the CALLER set on ``params`` before ``build_scene``
    # replaced it with this converter's own. Held so it can still be run --
    # see :meth:`tree_postprocessor`.
    _caller_buffer_postprocessor: Optional[Callable[[OrderedDict, dict], None]] = field(
        default=None, init=False, repr=False
    )
    _caller_tree_postprocessor: Optional[Callable[[OrderedDict], None]] = field(default=None, init=False, repr=False)

    # Memoised procedural document (``asset.extras["procedural_doc"]``), same
    # ``_done`` reasoning as the take-off above.
    _procedural_doc: dict | None = field(default=None, init=False, repr=False)
    _procedural_doc_done: bool = field(default=False, init=False, repr=False)

    # The scene is built, and its metadata doesn't have the hierarchy of ``graph`` yet.
    _hierarchy_pending: bool = field(default=False, init=False, repr=False)

    # Line sets written from their segment arrays by the export under way (see build_glb).
    _pending_line_segments: dict = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self):
        from ada.extension.design_and_analysis_extension_schema import (
            AdaDesignAndAnalysisExtension,
        )

        if self.params is None:
            from ada.visit.render_params import RenderParams

            self.params = RenderParams()

        self.ada_ext = AdaDesignAndAnalysisExtension()

    def build_scene(self) -> trimesh.Scene:
        """Build the trimesh scene from the source object, with the object hierarchy and the draw
        ranges in its metadata."""
        scene = self._build_scene()
        if self._hierarchy_pending:
            self._hierarchy_pending = False
            scene.metadata.update(self.graph.to_json_hierarchy())
        return scene

    def _build_scene(self) -> trimesh.Scene:
        """:meth:`build_scene`, but the hierarchy of a new scene is left in ``graph``
        (``_hierarchy_pending``): :meth:`build_glb` writes it from there."""
        import trimesh

        from ada import FEM, Assembly, Part
        from ada.base.physical_objects import BackendGeom
        from ada.fem.results import FEAResult

        if self._scene is not None:
            return self._scene

        if self.source is None:
            raise ValueError("No source object set")

        is_part = isinstance(self.source, (Part, Assembly))

        root_id = 0
        if is_part:
            root = GraphNode(self.source.name, root_id, hash=self.source.guid)
        else:
            root = GraphNode("root", root_id, hash=create_guid())

        self.graph = GraphStore(root, {root_id: root})

        has_meta = False
        if is_part:
            self._scene = scene_from_part_or_assembly(self.source, self)
            for subp in self.source.get_all_subparts(include_self=True):
                if not subp.fem.is_empty():
                    scene_from_fem(subp.fem, self)
        elif isinstance(self.source, StepStreamSource):
            self._scene = scene_from_step_stream(self.source, self)
        elif isinstance(self.source, BackendGeom):
            self._scene = scene_from_object(self.source, self)
        elif isinstance(self.source, FEM):
            self._scene = scene_from_fem(self.source, self)
        elif isinstance(self.source, FEAResult):
            self._scene = scene_from_fem_results(self.source, self)
        elif isinstance(self.source, trimesh.Scene):
            self._scene = self.source.copy()
            if "id_hierarchy" in self.source.metadata.keys():
                has_meta = True
        else:
            raise ValueError(f"Unsupported object type: {type(self.source)}")

        # This converter publishes its own postprocessors into the params so
        # the export paths that read them get the animation/extension work.
        # But the same two slots are the ONLY public way for a caller to
        # supply a postprocessor (RenderParams.set_gltf_*_postprocessor), and
        # those setters refuse to overwrite -- so a caller who set one and
        # then rendered got `ValueError: gltf_tree_postprocessor is already
        # set.` raised from in here. Take over the slots, but keep whatever
        # the caller put there and run it too (see tree_postprocessor).
        #
        # Anything bound to a SceneConverter is not the caller's: it is either
        # this converter's own method left by an earlier build_scene() (the
        # chain would call itself) or a previous converter's, left behind when
        # one RenderParams is reused across renders (the first converter's
        # animations and extension would be written into the second tree).
        caller_buffer = self.params.gltf_buffer_postprocessor
        if caller_buffer is not None and not _is_converter_method(caller_buffer):
            self._caller_buffer_postprocessor = caller_buffer
        caller_tree = self.params.gltf_tree_postprocessor
        if caller_tree is not None and not _is_converter_method(caller_tree):
            self._caller_tree_postprocessor = caller_tree

        self.params.set_gltf_buffer_postprocessor(self.buffer_postprocessor, overwrite=True)
        self.params.set_gltf_tree_postprocessor(self.tree_postprocessor, overwrite=True)

        self._hierarchy_pending = not has_meta

        # Stamp the source Assembly's guid on the extension so derived
        # files (CAD GLB + FEA GLBs) carry a stable lineage anchor. The
        # frontend matches them by this value instead of by name.
        if is_part:
            self.ada_ext.assembly_guid = self.source.get_assembly().guid

        # Connection-component lineage (spec_name, spec_inputs,
        # member roles) is intentionally NOT written into the GLB
        # extension here — the bake's manifest.json (sibling to the
        # GLB) is the source of truth for those fields, and the
        # extension would just duplicate them per-GLB with no link
        # to mesh content. The viewer fetches manifest.json once and
        # joins by spec name. For real-model connection grouping
        # (which mesh nodes belong to which Connection part), the
        # design extension's per-part DesignDataExtension already
        # carries that — Connection's Part subtree gets the same
        # treatment as any other Part.

        # The extension is dumped from ``self.ada_ext`` inside
        # ``tree_postprocessor`` (after ``buffer_postprocessor`` has
        # resolved any SimGroup.members_buffer_view placeholders). That
        # keeps the dump and the bufferView indices in sync for the
        # large-FEA hybrid encoding.

        return self._scene

    def build_processed_scene(self) -> trimesh.Scene:
        """Build and apply post-processing to the scene"""
        if self._processed_scene is not None:
            return self._processed_scene

        scene = self.build_scene()

        # Apply scene post-processor if available
        if self.params and self.params.scene_post_processor:
            scene = self.params.scene_post_processor(scene)

        self._processed_scene = scene
        return self._processed_scene

    def build_glb(self) -> bytes:
        """Build scene as GLB"""
        from ada.visit.gltf.json_text import export_scene_glb

        scene = self._scene_to_write()
        if len(scene.geometry) == 0:
            # nothing to draw: trimesh refuses an empty scene, and the model is still a valid (empty) glTF
            from ada.visit.glb_export import empty_scene_glb

            return empty_scene_glb(getattr(self.source, "name", None))
        if self.params.force_y_is_up:
            from_z_to_y_is_up(scene)

        # Line sets held as segment arrays are written from the arrays (see _write_line_segments):
        # trimesh would make, and then discretise, a Line object per segment.
        swapped = self._stand_in_line_segments(scene)
        try:
            data = export_scene_glb(
                scene,
                self.graph.to_json_texts() if self._hierarchy_pending else {},
                buffer_postprocessor=self.buffer_postprocessor,
                tree_postprocessor=self.tree_postprocessor,
            )
        finally:
            for name, geometry in swapped.items():
                scene.geometry[name] = geometry
            self._pending_line_segments = {}
        return data

    def _scene_to_write(self) -> trimesh.Scene:
        """The scene :meth:`build_glb` exports. Its metadata has the hierarchy only if a function
        of the caller, who may read or change it, is run on the scene or on the glTF tree."""
        scene = self._build_scene()
        callers = (
            self.params.scene_post_processor,
            self._caller_buffer_postprocessor,
            self._caller_tree_postprocessor,
        )
        if self._processed_scene is None and all(f is None for f in callers):
            return scene
        return self.build_processed_scene()

    def _stand_in_line_segments(self, scene: trimesh.Scene) -> dict:
        """Put a one-segment path in place of every unread :class:`LineSegmentsPath3D` of
        ``scene`` and keep the real one to be written by :meth:`_write_line_segments`; return
        the replaced geometries by name (put back after the export)."""
        from trimesh.path import Path3D
        from trimesh.path.entities import Line

        from ada.visit.gltf.store import line_segments_path_class

        cls = line_segments_path_class()
        swapped = {}
        self._pending_line_segments = {}
        for name, geometry in list(scene.geometry.items()):
            if not isinstance(geometry, cls) or geometry.segments is None or len(geometry.segments) == 0:
                continue
            first = np.asarray(geometry.vertices)[geometry.segments[0]]
            stand_in = Path3D(entities=[Line([0, 1])], vertices=first, metadata=dict(geometry.metadata), process=False)
            swapped[name] = geometry
            self._pending_line_segments[name] = geometry
            scene.geometry[name] = stand_in
        return swapped

    def _write_line_segments(self, buffer_items, tree) -> None:
        """Give each stood-in line set's POSITION accessor its real positions: the bytes, count
        and bounds trimesh writes for a path of these segments (see build_glb)."""
        pending = getattr(self, "_pending_line_segments", None)
        if not pending:
            return
        # Here (before trimesh lists them) accessors and buffers are IndexedDicts: keyed by
        # content hash, indexed by position.
        accessors = tree["accessors"]
        acc_keys = list(accessors.keys())
        uses: dict[int, int] = {}
        for mesh in tree.get("meshes", []):
            for prim in mesh.get("primitives", []):
                for acc in prim.get("attributes", {}).values():
                    uses[acc] = uses.get(acc, 0) + 1
        view_uses: dict[int, int] = {}
        for acc in accessors.values():
            if "bufferView" in acc:
                view_uses[acc["bufferView"]] = view_uses.get(acc["bufferView"], 0) + 1
        buffer_keys = list(buffer_items.keys())
        for mesh in tree.get("meshes", []):
            geometry = pending.get(mesh.get("name"))
            if geometry is None:
                continue
            prim = mesh["primitives"][0]
            positions = geometry.line_positions()
            data = positions.tobytes()
            acc_idx = prim["attributes"]["POSITION"]
            view = accessors[acc_keys[acc_idx]].get("bufferView")
            blob = {"componentType": 5126, "type": "VEC3", "byteOffset": 0}
            if uses.get(acc_idx, 0) == 1 and view is not None and view_uses.get(view, 0) == 1:
                # The stand-in's own accessor and bytes: replace them where they are.
                buffer_items[buffer_keys[view]] = data
                acc_key = acc_keys[acc_idx]
            else:
                # Shared with another primitive (the same stand-in bytes): new bytes, new accessor.
                buf_key = acc_key = f"_line_segments_{mesh.get('name')}"
                while buf_key in buffer_items:
                    buf_key += "_"
                while acc_key in accessors:
                    acc_key += "_"
                buffer_items[buf_key] = data
                view = len(buffer_items) - 1
                prim["attributes"]["POSITION"] = len(accessors)
            blob["bufferView"] = view
            blob["count"] = int(len(positions))
            blob["max"] = positions.max(axis=0).astype(np.float32).tolist()
            blob["min"] = positions.min(axis=0).astype(np.float32).tolist()
            accessors[acc_key] = blob
        self._pending_line_segments = {}

    def build_encoded_glb(self) -> str:
        """Build and encode scene as base64 GLB"""
        data = self.build_glb()

        import base64

        return base64.b64encode(data).decode("utf-8")

    def add_animation(self, animation: Animation):
        self.animations.append(animation)

    def add_extension(self, name: str, extension: dict):
        self.extensions[name] = extension

    def _update_buffer_view(self, tree, accessor_idx, target_num):
        buffer_view_idx = tree["accessors"][accessor_idx]["bufferView"]
        buffer_view = tree["bufferViews"][buffer_view_idx]
        if buffer_view.get("target") is None:
            buffer_view["target"] = target_num

    def _update_animations(self, tree: OrderedDict):
        animations = tree.get("animations", [])
        for anim in animations:
            node_idx = anim["channels"][0]["target"]["node"]
            mesh_idx = tree["nodes"][node_idx].get("mesh")
            if mesh_idx is None:
                # glTF allows an animation channel to target any node, and a
                # node is not required to have a mesh. The buffer-view fixups
                # below are all mesh/morph-target work, so a channel driving a
                # meshless node (translation/rotation/scale only) has nothing
                # to do here -- and indexing "mesh" would raise KeyError.
                continue
            mesh = tree["meshes"][mesh_idx]
            for primitive in mesh["primitives"]:
                # Set ARRAY_BUFFER target for common attributes if present
                for attr in ("POSITION", "NORMAL", "TEXCOORD_0", "COLOR_0", "JOINTS_0", "WEIGHTS_0"):
                    if attr in primitive.get("attributes", {}):
                        self._update_buffer_view(tree, primitive["attributes"][attr], 34962)
                # ELEMENT_ARRAY_BUFFER for indices if present
                if "indices" in primitive:
                    self._update_buffer_view(tree, primitive["indices"], 34963)
                # Morph target POSITIONs
                for target in primitive.get("targets", []):
                    if "POSITION" in target:
                        self._update_buffer_view(tree, target["POSITION"], 34962)

    def _update_extensions(self, tree: OrderedDict):
        if tree.get("extensionsUsed") is None:
            tree["extensionsUsed"] = []
        if tree.get("extensions") is None:
            tree["extensions"] = {}

        for extension_name, extension in self.extensions.items():
            if extension_name not in tree["extensionsUsed"]:
                tree["extensionsUsed"].append(extension_name)
            if extension_name not in tree["extensions"].keys():
                tree["extensions"][extension_name] = extension

    def queue_lineage_buffer(self, raw_bytes: bytes) -> int:
        """Stage a binary payload for emission as a glTF bufferView.

        Returns a placeholder integer to store on the SimGroup's
        ``members_buffer_view`` field; the placeholder is rewritten to
        the real bufferView index in ``buffer_postprocessor`` once
        trimesh has assigned indices to all buffer items."""
        self._lineage_buffer_queue.append(raw_bytes)
        return self._LINEAGE_PLACEHOLDER_BASE + len(self._lineage_buffer_queue) - 1

    def buffer_postprocessor(self, buffer_items, tree):
        # First: what comes after (animation morph targets) sizes itself on these positions.
        self._write_line_segments(buffer_items, tree)
        for idx, animation in enumerate(self.animations):
            animation.process(buffer_items, tree, morph_target_index=idx, num_morph_targets=len(self.animations))
        self._consume_lineage_buffers(buffer_items)
        # The caller's own postprocessor, displaced in build_scene. Last, so
        # it sees the finished buffer.
        if self._caller_buffer_postprocessor is not None:
            self._caller_buffer_postprocessor(buffer_items, tree)

    def _consume_lineage_buffers(self, buffer_items) -> None:
        """Append queued lineage payloads to the GLB binary and rewrite
        the corresponding SimGroup placeholders to real bufferView
        indices.

        Trimesh creates one bufferView per ``buffer_items`` entry in
        insertion order (see ``_build_views`` in trimesh.exchange.gltf),
        so the new bufferView's index equals the new key's position in
        the dict. Adding a unique string key avoids collisions with
        mesh-derived items."""
        if not self._lineage_buffer_queue:
            return
        base_idx = len(buffer_items)
        placeholder_to_real: dict[int, int] = {}
        for i, payload in enumerate(self._lineage_buffer_queue):
            key = f"_lineage_members_{i}"
            # Defensive: in the unlikely case of a name collision, pick
            # the next free suffix. Trimesh keys are mesh-derived so
            # collisions shouldn't happen, but the dict insertion order
            # is load-bearing here.
            suffix = 0
            while key in buffer_items:
                suffix += 1
                key = f"_lineage_members_{i}_{suffix}"
            buffer_items[key] = payload
            placeholder = self._LINEAGE_PLACEHOLDER_BASE + i
            placeholder_to_real[placeholder] = base_idx + i
        self._rewrite_lineage_placeholders(placeholder_to_real)
        # Drop the queue so a subsequent re-export of the same converter
        # doesn't double-write.
        self._lineage_buffer_queue.clear()

    def _rewrite_lineage_placeholders(self, mapping: dict[int, int]) -> None:
        """Walk every SimGroup in the staged extension and replace
        ``members_buffer_view`` placeholder values with the real bufferView
        indices."""
        for sim in self.ada_ext.simulation_objects or []:
            for grp in sim.groups or []:
                pv = grp.members_buffer_view
                if pv is None:
                    continue
                if pv in mapping:
                    grp.members_buffer_view = mapping[pv]

    def tree_postprocessor(self, tree: OrderedDict):
        # A material-less scene (e.g. line-only, or a re-tessellated import that
        # carries no materials) has no "materials" key at all — don't KeyError.
        for material in tree.get("materials") or []:
            material["doubleSided"] = True

        self._update_animations(tree)
        if self.params.embed_ada_extension:
            # Dump the extension now (post-buffer-postprocessor) so the
            # JSON contains the resolved bufferView indices for any
            # SimGroup that took the large-element binary path.
            self.add_extension("ADA_EXT_data", self.ada_ext.model_dump(mode="json"))
            self._update_extensions(tree)

        extras_updates: dict = {}
        if self.params.embed_model_stats:
            model_stats = self.build_model_stats()
            if model_stats is not None:
                extras_updates["model_stats"] = model_stats
        if self.params.embed_procedural_doc:
            procedural_doc = self.build_procedural_doc()
            if procedural_doc is not None:
                extras_updates["procedural_doc"] = procedural_doc
        explicit_extras = self.params.gltf_asset_extras_dict
        if explicit_extras is not None:
            # An explicit extras dict wins over the computed take-off, so a
            # caller can override or blank out ``model_stats`` if it needs to.
            extras_updates.update(explicit_extras)
        # Which axis is up, said where a reader looks first: this writer keeps adapy's Z up unless
        # ``force_y_is_up`` turned the scene, and the record writer's GLB is Z up too. trimesh names
        # itself the generator, so without this a GLB of this writer (a model with a tapered beam,
        # say) could not be told from a plain Y-up glTF, and a reader turned it on its side.
        extras_updates.setdefault("up_axis", "Y" if self.params.force_y_is_up else "Z")
        asset = tree.setdefault("asset", {})
        asset["generator"] = "ada-py scene writer (trimesh)"
        if explicit_extras is not None or extras_updates:
            extras = asset.get("extras") or {}
            extras.update(extras_updates)
            asset["extras"] = extras

        # Visual effects into the scene extras, beside the object hierarchy they target.
        # Emissive targets given as objects (their guids) become the ids the hierarchy names them by.
        if self.params.effects is not None and not self.params.effects.is_empty():
            by_guid = self.graph.hash_map or {}

            def node_id(target: str) -> str | None:
                node = by_guid.get(target)
                return str(node.node_id) if node is not None else None

            self.params.effects.write_to_gltf_tree(tree, resolve=node_id)

        # The caller's own postprocessor, displaced in build_scene (see there).
        # Runs last, after the extras above, so it can inspect or override what
        # this converter produced -- consistent with gltf_asset_extras_dict
        # already winning over the computed take-off.
        if self._caller_tree_postprocessor is not None:
            self._caller_tree_postprocessor(tree)

    def build_procedural_doc(self) -> dict | None:
        """The procedural document this assembly was compiled from, JSON-safe.

        The GLB carries triangles and object names. Which equipment a clicked body belongs to, what
        space it stands in, its masses and rotation, and which systems touch which of its ports are
        only in the document the compiler was given -- and those are exactly the rows the viewer's
        procedural panels display. Carrying it in the GLB is what makes those panels work on a
        transport with no backend to ask.

        Returns ``None`` for an assembly that was not compiled from a procedural document (an IFC
        import, a hand-built model), and for one whose document will not serialise -- panels are a
        nicety and never a reason for a render to fail.
        """
        if self._procedural_doc_done:
            return self._procedural_doc

        self._procedural_doc_done = True

        doc = getattr(self.source, "metadata", None)
        doc = (doc or {}).get("procedural_doc") if isinstance(doc, dict) else None
        if not isinstance(doc, dict):
            return None

        try:
            safe = _json_safe(doc)
            # Actually encode it. ``_json_safe`` handles the shapes this document is known to carry
            # (pydantic entities, numpy scalars) and passes anything else through untouched, so a
            # value it does not recognise would otherwise raise later -- while trimesh serialises
            # the whole glTF tree, where the render dies and the cause is unrecognisable.
            json.dumps(safe)
        except Exception as exc:  # noqa: BLE001 - never break a render over a panel
            logger.warning("could not carry the procedural document into the GLB: %s", exc)
            self._procedural_doc = None
        else:
            self._procedural_doc = safe
        return self._procedural_doc

    def build_model_stats(self, *, mass_cache=None) -> dict | None:
        """Discipline-organised quantity take-off for a Part/Assembly source.

        The GLB carries only triangles, so per-discipline mass / centre-of-
        gravity / beam-and-plate quantities can only come from the structured
        model. The hosted (REST) viewer gets these from a ``.stats.json``
        sidecar written by the compile worker; on the local ``.show()`` path
        there is no server, so we embed the same document in the GLB itself
        (``asset.extras["model_stats"]``) and the viewer reads it from there.

        Returns ``None`` for non-Part sources (FEA results, raw scenes) and for
        a take-off that raised — statistics are a nicety, never a reason for a
        render to fail.

        ``mass_cache``: an :class:`ada.api.mass_cache.MassCache` the caller shares with the other
        readers of the model's beam and plate masses (see :func:`model_takeoff`)."""
        if self._model_stats_done:
            return self._model_stats

        self._model_stats_done = True

        from ada import Assembly, Part

        if not isinstance(self.source, (Part, Assembly)):
            return None

        try:
            from ada.topo_model.takeoff import model_takeoff

            self._model_stats = model_takeoff(self.source, source_name=self.source.name, mass_cache=mass_cache)
        except Exception as e:
            logger.warning(f"Unable to compute model take-off for {self.source!r}: {e}")
            self._model_stats = None

        return self._model_stats

    @property
    def scene(self) -> trimesh.Scene:
        """Cached scene object."""
        return self.build_scene() if self._hierarchy_pending else self._scene


def _is_converter_method(func: Callable) -> bool:
    """Whether ``func`` is a method bound to some :class:`SceneConverter`."""
    return isinstance(getattr(func, "__self__", None), SceneConverter)


def _json_safe(value):
    """``value`` reduced to something ``json.dumps`` accepts.

    The procedural document is mostly plain data but carries pydantic entities in places (a
    ``TopoSystem`` per system, for instance), and numpy scalars wherever a coordinate has been
    through the layout. Both serialise fine once asked; neither does implicitly.
    """
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return _json_safe(dump(mode="json"))
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, np.ndarray):
        # Before the scalar branch: ``ada.Point`` subclasses ndarray, and ``item()`` raises for
        # anything with more than one element -- which used to drop the whole document.
        return _json_safe(value.tolist())
    item = getattr(value, "item", None)
    if callable(item) and hasattr(value, "dtype"):
        return item()
    return value
