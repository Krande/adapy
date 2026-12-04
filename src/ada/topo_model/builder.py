"""ProceduralBuilder: the root object of a procedural cell-model compile.

The Builder pattern: **one object owns the whole model** — the spaces, equipment,
systems, openings, structural blueprint, topology cell graph and design ruleset —
and every child reaches back to it through an injected ``.procedural`` reference:

    blueprint.procedural   -> ProceduralBuilder     (set when the structure is built)
    cell_graph.procedural  -> ProceduralBuilder
    face                   -> face.parent_cell.cell_graph.procedural

The topology engine (:class:`ada.topology.TopologyBuilder`) keeps its own
``.builder`` back-reference for the grid + cell graph; the ProceduralBuilder is
the *procedural* root layered on top and is reached as ``.procedural``. Their
mutual link is named after each side: the root drives the engine through
``self.topology``, the engine's children reach the root through ``.procedural``.

The builder is **object-first**: construct it from explicit
:mod:`ada.topology.entities` value objects (``TopoSpace``/``TopoEquipment``/
``TopoSystem``/``TopoOpening``) rather than a hand-written dict, so the input is
validated pydantic rather than a fragile mapping. The document, JSON and Excel
formats are supported through the :meth:`from_dict` / :meth:`from_json` /
:meth:`from_excel` constructors (each parses/validates into those objects), with
:meth:`to_doc` / :meth:`to_excel` for the inverse.

:meth:`compile` runs the phases in order and returns GLB bytes; the public
:func:`ada.topo_model.compile.compile_procedural_doc` is a thin functional
wrapper over :meth:`from_dict` + :meth:`compile`.
"""

from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass, field
from typing import Callable, Literal

import ada
from ada.config import logger
from ada.topology import TopologyBuilder
from ada.topology.entities import (
    TopoEquipment,
    TopoLoftMember,
    TopoOpening,
    TopoSpace,
    TopoStructure,
    TopoSystem,
)

from .blueprint import SteelStru
from .compile import (
    _BLUEPRINT_OPTION_KEYS,
    _apply_openings,
    _build_systems,
    _cad_mesh_to_shape,
    _cad_transform,
    _equipment_to_object,
    _require_coords,
    _space_to_box,
    _stream_tessellation,
)
from .engines import (
    DEFAULT_ENGINE_SLUG,
    PROCEDURAL_SCHEMA_VERSION,
    EngineBinding,
    honours_entity_include,
)
from .structures import (
    group_blueprints_from_doc,
    groups_from_structures,
    structure_of,
    structures_from_doc,
)

__all__ = ["ProceduralBuilder"]

BlueprintName = Literal["steel_stru", "none"]
Lod = Literal["sim", "detail"]


def _strip_none(d):
    """Drop None-valued keys from an entity dict before ``Topo*(**d)``.

    Defence-in-depth for docs stored BEFORE the ``validate_doc`` exclude_none fix
    (ada.comms.rest.procedural): those carry explicit nulls, and Topo* fields
    typed ``float`` with a None DEFAULT accept None as a default but REJECT an
    explicit None to the constructor — so unpacking a null-laden dict raises and
    the whole compile drops entities. Stripping lets field defaults reapply."""
    return {k: v for k, v in d.items() if v is not None} if isinstance(d, dict) else d


def _included(d) -> bool:
    """A doc entity is built unless it says ``INCLUDE: false`` (the workbook's INCLUDE column, or the
    viewer's Model panel checkbox): in a procedural doc a missing INCLUDE means included (the doc
    normalizer, ``validate_doc``, keeps it missing), though the entity classes default it to False."""
    return not (isinstance(d, dict) and d.get("INCLUDE") is False)


def _without_excluded(doc: dict) -> dict:
    """The doc without what the build leaves out: entities with ``INCLUDE: false`` (a doc of schema 1.1
    or later, :func:`~ada.topo_model.engines.honours_entity_include`), and the spaces of a group with
    ``include: false`` (the viewer's Model panel, a structure row unticked) plus the equipment and
    openings in the spaces left out (by ``STRUCTURE_NAME`` or ``SPACE_NAME``). A structure excluded
    through the LEGACY ``structures[]`` shape (``INCLUDE: false``) is honoured the same way, via
    :func:`~ada.topo_model.structures.structures_from_doc`'s merge of the two shapes."""
    flags = honours_entity_include(doc.get("schema_version"))

    def own(d) -> bool:
        return _included(d) if flags else True

    # A group/structure without a usable name names no structure: left out, it must not read as
    # "the spaces of no structure" (STRUCTURE_NAME None), which would take every unassigned space
    # with it.
    out_groups = {s.NAME for s in structures_from_doc(doc) if not s.INCLUDE} - {None, ""}
    spaces = [s for s in doc.get("spaces", []) if own(s) and s.get("STRUCTURE_NAME") not in out_groups]
    # A dropped space with no NAME must not read as "every free-placed item" (SPACE_NAME None).
    dropped = ({s.get("NAME") for s in doc.get("spaces", [])} - {s.get("NAME") for s in spaces}) - {None}

    def placed(d: dict) -> bool:
        return own(d) and d.get("STRUCTURE_NAME") not in out_groups and d.get("SPACE_NAME") not in dropped

    return {
        **doc,
        "spaces": spaces,
        "equipments": [e for e in doc.get("equipments", []) if placed(e)],
        "openings": [o for o in doc.get("openings", []) if placed(o)],
    }


@dataclass
class ProceduralBuilder:
    """Root of a procedural cell-model compile.

    Construct it from explicit entity objects and call :meth:`compile` for GLB
    bytes; or drive the phases individually (:meth:`build_structure`,
    :meth:`build_equipment`, :meth:`build_systems`, :meth:`to_glb`) and inspect
    the owned state (``blueprint``, ``cell_graph``, ``equipment_map``,
    ``systems_parts``, ``assembly``) between them.

    ``spaces`` are required (the model boxes); ``equipments``/``systems``/
    ``openings`` default empty. ``blueprint_name`` selects the structural
    blueprint (``"steel_stru"`` builds :class:`~ada.topo_model.blueprint.SteelStru`;
    ``"none"`` renders the raw space boxes). ``blueprint_options`` are the
    whitelisted structural options (reinforce walls, enclosed cells, plate
    thickness, …). ``lod`` selects the level of detail (surfaced to the blueprint
    as :attr:`detail`). ``design_rules`` is either a named ruleset slug, a
    :class:`~ada.topology.design_rules.DesignRules`, or ``None`` (defaults to the
    standard ruleset). ``equipment_resolver`` maps an equipment DESCRIPTION (a
    catalog slug) to a catalog doc; ``cad_scene_resolver`` maps a slug to a
    trimesh mesh for the *use CAD models* path.
    """

    spaces: list[TopoSpace]
    equipments: list[TopoEquipment] = field(default_factory=list)
    systems: list[TopoSystem] = field(default_factory=list)
    openings: list[TopoOpening] = field(default_factory=list)
    # Optional multi-structure grouping: 1..N topology models placed at their
    # origins. Empty = a single implicit structure (spaces build as-is, today's
    # behaviour). When present, spaces/openings are grouped by STRUCTURE_NAME (or,
    # lacking one, their SPACE_NAME's host space — see
    # ``ada.topo_model.structures.structure_of``) and each structure is built +
    # placed; equipment and systems stay a SINGLE shared layer (not duplicated per
    # structure), placed in WORLD coordinates (structure origin + the existing
    # space/cell offset).
    structures: list[TopoStructure] = field(default_factory=list)
    # Per-structure blueprint_name override, keyed by structure NAME — sourced
    # from the wire doc's ``groups[].blueprint`` (see
    # ``ada.topo_model.structures.group_blueprints_from_doc``); the legacy
    # ``structures[]`` shape carries no such setting. A name absent here, or
    # whose value is not a valid :data:`BlueprintName`, falls back to
    # ``blueprint_name``.
    group_blueprints: dict[str, str] = field(default_factory=dict)
    # Optional swept ("lofted") members: each is an ordered stack of section
    # profiles that decomposes into inter-station BAND cells + renders as plates.
    # Additive to ``spaces`` — a model may carry boxes, loft members, or both.
    loft_members: list[TopoLoftMember] = field(default_factory=list)
    name: str = "ProceduralModel"
    # Routing/identity header (see ada.topo_model.engines.EngineBinding): ``engine``
    # is the slug that compiles this model (default = the built-in adapy engine; a
    # registered engine's slug routes the compile to its capability worker), and
    # ``schema_version`` is the doc-schema this model was authored against.
    engine: str = DEFAULT_ENGINE_SLUG
    schema_version: str = PROCEDURAL_SCHEMA_VERSION
    blueprint_name: BlueprintName = "steel_stru"
    blueprint_options: dict = field(default_factory=dict)
    lod: Lod = "sim"
    # Selected detailing engine (fabrication-detail stage that adds connection
    # joints AFTER the structural build). ``None``/``"none"`` = no detailing —
    # byte-identical to today. ``"adapy-default"`` runs the built-in in-process
    # detailing engine (:func:`ada.topo_model.detailing.detail`). A compile-time
    # choice, NOT part of the document. See :meth:`_effective_detailing`.
    detailing: str | None = None
    detailing_options: dict = field(default_factory=dict)
    design_rules: object | None = None
    equipment_cad: bool = False
    no_go_walls: bool = False
    # Gap (metres) a routed run's body keeps from equipment; None = the default margin (see
    # ada.topo_model.compile._route_clearance). The document's ``route_clearance``.
    route_clearance: float | None = None
    # How far the clear walkway in front of and behind a door reaches (metres); no run enters a
    # door or its walkway. The document's ``door_walkway`` (default compile.DOOR_WALKWAY).
    door_walkway: float | None = None
    # The pipe penetration detail's overrides (PipePenetrationDetail fields), ``doc["penetration"]``.
    penetration: dict | None = None
    # Keep runs clear of the built beams (a run through a deck passes between the stiffeners).
    # ``doc["route_around_structure"]``; off by default on this engine, always on for a structure
    # handed to build_systems(structure=...).
    route_around_structure: bool = False
    equipment_resolver: Callable | None = None
    cad_scene_resolver: Callable | None = None
    # When True, splice resolved CAD equipment meshes into the assembly as real
    # ada.Shape objects (IfcTriangulatedFaceSet on IFC export) instead of recording
    # them for the GLB-only scene splice. Used by the IFC/Genie EXPORT path so the
    # equipment carries its real geometry in the serialized model, not just the GLB.
    cad_as_objects: bool = False

    # Retained slug for round-tripping a named ruleset back to doc/excel; None
    # when ``design_rules`` was passed as a concrete (unnamed) DesignRules.
    design_rules_slug: str | None = field(init=False, default=None)

    # Built up across the compile phases (None/empty until their phase runs).
    topology: TopologyBuilder | None = field(init=False, default=None)
    # Per-structure topology engines (multi-structure builds); the primary
    # (first) one is also exposed as ``topology`` for back-compat.
    topologies: dict[str, TopologyBuilder] = field(init=False, default_factory=dict)
    blueprint: SteelStru | None = field(init=False, default=None)
    # Cell graph of the inter-station band cells derived from ``loft_members``
    # (None until :meth:`build_lofts` runs, or when there are no loft members).
    loft_cell_graph: object | None = field(init=False, default=None)
    assembly: ada.Assembly | None = field(init=False, default=None)
    equipment_map: dict[str, ada.Equipment] = field(init=False, default_factory=dict)
    # Equipment that compiled to a plain box (no type, no ports): routing bodies only, so runs
    # keep clear of them (see ada.topo_model.compile.equipment_obstacle).
    obstacles: list = field(init=False, default_factory=list)
    systems_parts: list[ada.Part] = field(init=False, default_factory=list)
    _cad_placements: list[tuple] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        if not self.spaces and not self.loft_members:
            raise ValueError("document has no spaces or loft_members to compile")
        # Coerce plain dicts (a convenience for callers that mix objects + dicts)
        # into the typed value objects, so downstream is uniformly object-based.
        self.spaces = [s if isinstance(s, TopoSpace) else TopoSpace(**_strip_none(s)) for s in self.spaces]
        self.equipments = [
            e if isinstance(e, TopoEquipment) else TopoEquipment(**_strip_none(e)) for e in self.equipments
        ]
        self.systems = [s if isinstance(s, TopoSystem) else TopoSystem(**_strip_none(s)) for s in self.systems]
        self.openings = [o if isinstance(o, TopoOpening) else TopoOpening(**_strip_none(o)) for o in self.openings]
        self.structures = [
            s if isinstance(s, TopoStructure) else TopoStructure(**_strip_none(s)) for s in self.structures
        ]
        self.loft_members = [
            m if isinstance(m, TopoLoftMember) else TopoLoftMember(**_strip_none(m)) for m in self.loft_members
        ]
        # What a builder holds is built: from_dict has left out what the doc excludes, and an entity made in
        # code without INCLUDE (its class defaults it to False) is built all the same. Say so on the entity,
        # so to_doc / to_excel -> from_dict keeps it (copies: the caller's objects are left as they were).
        self.spaces = [s if s.INCLUDE else s.model_copy(update={"INCLUDE": True}) for s in self.spaces]
        self.equipments = [e if e.INCLUDE else e.model_copy(update={"INCLUDE": True}) for e in self.equipments]
        self.openings = [o if o.INCLUDE else o.model_copy(update={"INCLUDE": True}) for o in self.openings]
        # Whitelist the structural options so an unknown key can't reach SteelStru.
        self.blueprint_options = {k: v for k, v in dict(self.blueprint_options).items() if k in _BLUEPRINT_OPTION_KEYS}
        # Resolve a named/absent ruleset to a DesignRules; keep the slug for round-trip.
        rules = self.design_rules
        if rules is None or isinstance(rules, str):
            from .design_rulesets import resolve_design_rules

            self.design_rules_slug = rules
            self.design_rules = resolve_design_rules(rules)

    # --- alternate constructors --------------------------------------------
    @classmethod
    def from_dict(
        cls,
        doc: dict,
        *,
        name: str = "ProceduralModel",
        blueprint_name: BlueprintName = "steel_stru",
        lod: Lod = "sim",
        detailing: str | None = None,
        detailing_options: dict | None = None,
        equipment_resolver: Callable | None = None,
        cad_scene_resolver: Callable | None = None,
        cad_as_objects: bool = False,
        design_rules: object | None = None,
    ) -> "ProceduralBuilder":
        """Build from a procedural *document* (the viewer's commit format): a
        mapping of ``spaces``/``equipments``/``openings``/``systems`` entity
        dumps plus the ``blueprint``/``design_rules``/``equipment_cad`` scalars.
        All dict parsing (and its validation) happens here, once."""
        doc = _without_excluded(doc)
        return cls(
            spaces=[TopoSpace(**_strip_none(s)) for s in doc.get("spaces", [])],
            equipments=[TopoEquipment(**_strip_none(e)) for e in doc.get("equipments", [])],
            systems=[TopoSystem(**_strip_none(s)) for s in doc.get("systems", [])],
            openings=[TopoOpening(**_strip_none(o)) for o in doc.get("openings", [])],
            structures=structures_from_doc(doc),
            group_blueprints=group_blueprints_from_doc(doc),
            loft_members=[TopoLoftMember(**_strip_none(m)) for m in doc.get("loft_members", [])],
            name=name,
            # engine + schema_version are persisted in the doc (routing header).
            engine=doc.get("engine") or DEFAULT_ENGINE_SLUG,
            schema_version=doc.get("schema_version") or PROCEDURAL_SCHEMA_VERSION,
            blueprint_name=blueprint_name,
            blueprint_options=doc.get("blueprint") or {},
            lod=lod,
            # Detailing is a compile-time choice threaded from the worker/API, not
            # persisted on the document; a doc value is a tolerated fallback.
            detailing=detailing if detailing is not None else doc.get("detailing"),
            detailing_options=(
                detailing_options if detailing_options is not None else (doc.get("detailing_options") or {})
            ),
            # An explicit design_rules argument wins; else the doc's named slug.
            design_rules=design_rules if design_rules is not None else doc.get("design_rules"),
            equipment_cad=bool(doc.get("equipment_cad")),
            no_go_walls=bool(doc.get("no_go_walls")),
            route_clearance=doc.get("route_clearance"),
            door_walkway=doc.get("door_walkway"),
            penetration=doc.get("penetration") if isinstance(doc.get("penetration"), dict) else None,
            route_around_structure=bool(doc.get("route_around_structure")),
            equipment_resolver=equipment_resolver,
            cad_scene_resolver=cad_scene_resolver,
            cad_as_objects=cad_as_objects,
        )

    @classmethod
    def from_json(cls, source: str | pathlib.Path, **kwargs) -> "ProceduralBuilder":
        """Build from a JSON document — a path to a ``.json`` file or a JSON
        string. Extra keyword arguments forward to :meth:`from_dict`."""
        text = source
        p = pathlib.Path(source) if isinstance(source, (str, pathlib.Path)) else None
        if p is not None and p.suffix.lower() == ".json" and p.exists():
            text = p.read_text()
        return cls.from_dict(json.loads(text), **kwargs)

    @classmethod
    def from_excel(cls, path: str | pathlib.Path, **kwargs) -> "ProceduralBuilder":
        """Build from a multi-sheet Excel workbook (``Spaces``/``Equipments``/
        ``Openings``/``Systems`` + a vertical ``Model`` sheet carrying the name,
        blueprint, blueprint options, design ruleset and toggles). Keyword
        arguments override the workbook's ``Model`` sheet values."""
        from .excel import read_procedural_excel

        data = read_procedural_excel(path, multi=True)
        meta = data["meta"]
        # Warn (don't fail) if the workbook was authored against an incompatible
        # major doc-schema — the reader may silently miss/misread newer columns.
        if not EngineBinding(schema_version=meta.SCHEMA_VERSION).is_compatible():
            logger.warning(
                "procedural workbook schema_version %s is incompatible with this build's %s",
                meta.SCHEMA_VERSION,
                PROCEDURAL_SCHEMA_VERSION,
            )
        return cls(
            spaces=data["spaces"],
            equipments=data["equipments"],
            openings=data["openings"],
            systems=data["systems"],
            structures=data.get("structures", []),
            name=kwargs.get("name", meta.NAME),
            engine=kwargs.get("engine", meta.ENGINE),
            schema_version=kwargs.get("schema_version", meta.SCHEMA_VERSION),
            blueprint_name=kwargs.get("blueprint_name", meta.BLUEPRINT),
            blueprint_options=kwargs.get("blueprint_options", meta.blueprint_options()),
            lod=kwargs.get("lod", meta.LOD),
            design_rules=kwargs.get("design_rules", meta.DESIGN_RULES),
            equipment_cad=kwargs.get("equipment_cad", meta.EQUIPMENT_CAD),
            no_go_walls=kwargs.get("no_go_walls", meta.NO_GO_WALLS),
            equipment_resolver=kwargs.get("equipment_resolver"),
            cad_scene_resolver=kwargs.get("cad_scene_resolver"),
        )

    # --- serialization back out --------------------------------------------
    def to_doc(self) -> dict:
        """The procedural document (round-trips :meth:`from_dict`). Entity objects
        are dumped in JSON mode; only a *named* ruleset (``design_rules_slug``)
        round-trips — a concrete DesignRules object is dropped."""
        # exclude_none so a re-parse (from_dict) never passes an explicit None to
        # a non-optional entity field (e.g. an opening's SPACE_NAME / a space's
        # coords) — absent means "use the default", which is None anyway.
        doc: dict = {
            # Routing/identity header — always stamped so the document is
            # self-describing (which engine compiles it, at which schema version).
            "engine": self.engine,
            "schema_version": self.schema_version,
            "spaces": [s.model_dump(mode="json", exclude_none=True) for s in self.spaces],
            "equipments": [e.model_dump(mode="json", exclude_none=True) for e in self.equipments],
            "openings": [o.model_dump(mode="json", exclude_none=True) for o in self.openings],
            "systems": [s.model_dump(mode="json", exclude_none=True) for s in self.systems],
        }
        if self.structures:
            # The ONE wire shape is ``groups[]`` (see ada.topo_model.structures):
            # a committed document always round-trips through groups, never the
            # legacy ``structures[]`` shape, even when it was read in that way.
            doc["groups"] = groups_from_structures(self.structures, self.group_blueprints)
        # Only stamp loft_members when present, so box-only docs are byte-identical.
        if self.loft_members:
            doc["loft_members"] = [m.model_dump(mode="json", exclude_none=True) for m in self.loft_members]
        if self.blueprint_options:
            doc["blueprint"] = dict(self.blueprint_options)
        if self.design_rules_slug is not None:
            doc["design_rules"] = self.design_rules_slug
        if self.equipment_cad:
            doc["equipment_cad"] = True
        if self.no_go_walls:
            doc["no_go_walls"] = True
        if self.route_clearance is not None:
            doc["route_clearance"] = self.route_clearance
        if self.door_walkway is not None:
            doc["door_walkway"] = self.door_walkway
        if self.penetration:
            doc["penetration"] = dict(self.penetration)
        if self.route_around_structure:
            doc["route_around_structure"] = True
        return doc

    def to_json(self, path: str | pathlib.Path | None = None, *, indent: int = 2) -> str:
        """Serialize :meth:`to_doc` to a JSON string (and write it to ``path`` when
        given)."""
        text = json.dumps(self.to_doc(), indent=indent)
        if path is not None:
            pathlib.Path(path).write_text(text)
        return text

    def to_excel(self, path: str | pathlib.Path) -> None:
        """Write the whole model to a multi-sheet Excel workbook (round-trips
        :meth:`from_excel`)."""
        from .excel import write_procedural_excel

        write_procedural_excel(self, path)

    # --- convenience views onto the owned state ----------------------------
    @property
    def cell_graph(self):
        """The topology cell graph — ``None`` until :meth:`build_structure` runs,
        or when ``blueprint_name='none'`` (no structural blueprint is built)."""
        return self.topology.cell_graph if self.topology is not None else None

    @property
    def detail(self) -> bool:
        """Whether this is the detail-level build (``lod == "detail"``). The
        blueprint reads its own detail flag from here, so the LOD lives in one
        place on the root."""
        return self.lod == "detail"

    def _effective_detailing(self) -> str | None:
        """The detailing engine to run during the structural build. An explicit
        ``detailing`` selection wins; absent one, ``lod=="detail"`` keeps firing
        the built-in ``adapy-default`` detailing for backward-compat (the old
        detail-mode joint pass — see the detailing-engine proposal Migration note /
        OQ-4). ``None``/``"none"`` with a ``"sim"`` LOD means no detailing, so the
        output is byte-identical to today."""
        if self.detailing and self.detailing != "none":
            return self.detailing
        if self.lod == "detail":
            return "adapy-default"
        return None

    # --- phases -------------------------------------------------------------
    def compile(self) -> bytes:
        """Run every phase in order and return the model as GLB bytes."""
        self.build_structure()
        self.build_lofts()
        self.build_equipment()
        self.build_systems()
        return self.to_glb()

    def build_structure(self) -> None:
        """Spaces -> ``PrimBox`` es -> topology + structural blueprint -> assembly.

        Wires the ``.procedural`` root reference onto the blueprint and cell
        graph, cuts openings into the built plates and (in detail mode) models the
        I-girder joints. With ``blueprint_name='none'`` the raw space boxes are
        wrapped in a ``Spaces`` part and no topology is built.

        With no :attr:`structures` this builds a single model (the common case,
        unchanged). With structures present it builds one wrapper ``Part`` per
        structure, placed at its origin in a combined assembly — including a
        structure with no spaces of its own (e.g. one that only carries loft
        members, see :meth:`build_lofts`). Spaces/openings are scoped to a
        structure via :func:`~ada.topo_model.structures.structure_of` (its own
        ``STRUCTURE_NAME``, else its ``SPACE_NAME`` host's), each structure uses
        its own blueprint when :attr:`group_blueprints` names one, and equipment
        and systems are added once (a single shared layer, in WORLD coordinates —
        see :meth:`build_equipment`/:meth:`build_systems`) over the primary
        (first built) structure's topology. A space/opening naming NO known
        structure (unassigned: no ``STRUCTURE_NAME`` of its own and no
        ``SPACE_NAME`` host with one either) is not dropped: it builds into an
        implicit, unwrapped root group at the origin, using :attr:`blueprint_name`,
        the same as it would with no :attr:`structures` at all. One naming a
        known but excluded (``include: false``) structure is still dropped with
        it, unchanged."""
        # Loft-only model: there is no box structure to build; open an empty
        # assembly for :meth:`build_lofts` to add the swept plates into.
        if not self.spaces and not self.structures:
            self.assembly = ada.Assembly(self.name)
            return
        if not self.structures:
            self.assembly, topo, bp = self._build_structure_group(
                self.spaces, self.openings, self.name, self.blueprint_name
            )
            self.topology, self.blueprint = topo, bp
            if topo is not None:
                self.topologies[self.name] = topo
            return

        spaces_by_name = {s.NAME: s for s in self.spaces}
        # Every structure NAME this doc declares, included or not: a space naming
        # one of these (directly, or through its SPACE_NAME host) is deliberately
        # scoped there, so an excluded structure's content still drops with it
        # (unchanged) rather than being promoted to the root group below — only a
        # space naming NO known structure counts as unassigned.
        known_names = {st.NAME for st in self.structures}
        self.assembly = ada.Assembly(self.name)
        for st in self.structures:
            if not st.INCLUDE:
                continue
            st_spaces = [s for s in self.spaces if structure_of(s, spaces_by_name) == st.NAME]
            st_openings = [o for o in self.openings if structure_of(o, spaces_by_name) == st.NAME]
            bp_name = self.group_blueprints.get(st.NAME)
            if bp_name not in ("steel_stru", "none"):
                bp_name = self.blueprint_name
            # Place the structure's built parts (and, later, its lofts — see
            # build_lofts) at its origin, even with no spaces of its own: an
            # empty wrapper still gives a loft-only structure somewhere to live.
            origin = st.origin()
            wrapper = (
                ada.Part(st.NAME)
                if origin == (0.0, 0.0, 0.0)
                else ada.Part(st.NAME, placement=ada.Placement(origin=ada.Point(*origin)))
            )
            if st_spaces:
                sub, topo, bp = self._build_structure_group(st_spaces, st_openings, st.NAME, bp_name)
                if topo is not None:
                    self.topologies[st.NAME] = topo
                    if self.topology is None:  # primary = first built structure
                        self.topology, self.blueprint = topo, bp
                for part in list(sub.parts.values()):
                    wrapper.add_part(part)
            self.assembly.add_part(wrapper)

        # A space/opening whose structure_of(...) names NO known structure (no
        # STRUCTURE_NAME of its own, and no SPACE_NAME host that has one either)
        # still builds instead of silently vanishing from the compiled model: it
        # goes into an implicit root group, at the origin, exactly as it would
        # have built with no structures at all (no wrapper Part — equipment's
        # WORLD offset and the loft/system placement already treat an unmatched
        # item as origin (0,0,0), see _world_offset/build_lofts/_world_placed_spaces).
        free_spaces = [s for s in self.spaces if structure_of(s, spaces_by_name) not in known_names]
        free_openings = [o for o in self.openings if structure_of(o, spaces_by_name) not in known_names]
        if free_spaces:
            sub, topo, bp = self._build_structure_group(free_spaces, free_openings, self.name, self.blueprint_name)
            if topo is not None:
                self.topologies[self.name] = topo
                if self.topology is None:  # primary = first built structure
                    self.topology, self.blueprint = topo, bp
            for part in list(sub.parts.values()):
                self.assembly.add_part(part)

    def _build_structure_group(
        self,
        spaces: list[TopoSpace],
        openings: list[TopoOpening],
        name: str,
        blueprint_name: str | None = None,
    ) -> tuple[ada.Assembly, TopologyBuilder | None, SteelStru | None]:
        """Build one structure's topology + blueprint (+ openings + joints) from
        ``spaces``/``openings`` and return ``(assembly, topology, blueprint)``.
        ``blueprint_name`` (the structure's own, else :attr:`blueprint_name`)
        ``'none'`` renders the raw boxes (topology/blueprint None)."""
        bp_name = blueprint_name if blueprint_name is not None else self.blueprint_name
        boxes = [_space_to_box(s) for s in spaces]
        if bp_name != "steel_stru":
            return ada.Assembly(name) / (ada.Part("Spaces") / boxes), None, None

        bp = SteelStru(**self.blueprint_options)
        topo = TopologyBuilder.from_prim_boxes(boxes, blueprint=bp)
        # Root back-references: the blueprint (and any GraphFace, via
        # face.parent_cell.cell_graph.procedural) can now reach the whole model.
        bp.procedural = self
        topo.cell_graph.procedural = self
        topo.build()
        a = topo.get_output_assembly(name)

        # Negative-volume openings cut the built wall/floor plates and add their
        # door/window reinforcement framing (no-op when there are none). exclude_none
        # so a sparsely-specified opening is not re-validated with an explicit None
        # against a non-optional field — the fields default to None when absent.
        _apply_openings(bp, a, spaces, [o.model_dump(exclude_none=True) for o in openings])
        # DETAILING stage: the selected detailing engine adds connection joints
        # (gusset/end/base plates + welds) as a Part("Joints") on the assembly,
        # right where the old girder-joint pass ran, before to_glb(). Driven off
        # the ``detailing`` option; ``lod=="detail"`` keeps firing adapy-default
        # for backward-compat. ``none`` (default sim) adds nothing.
        detailing = self._effective_detailing()
        if detailing == "adapy-default":
            from .detailing import detail as _apply_detailing

            _apply_detailing(a, self.detailing_options)
        elif detailing is not None:
            # An external (Tier-B) detailing engine is not applied in-process here
            # (that is a chained capability job — Phase 2); the structural build
            # proceeds unchanged so its GLB is still produced.
            logger.info("procedural: detailing engine %r is external; in-process stage skipped", detailing)
        return a, topo, bp

    def build_lofts(self) -> None:
        """Swept ``loft_members`` -> band-cell topology + geometry in the assembly.

        Runs only when :attr:`loft_members` are present (byte-identical no-op for
        box-only models). For the included members it (a) derives the lossless
        inter-station BAND :class:`~ada.topology.CellGraph` via
        :func:`ada.topology.io.from_section_loft` — one cell per inter-station
        band, ``Sum(stations - 1)`` in total, stored on :attr:`loft_cell_graph` for
        selection/face-picking — and then emits geometry per member:

        * A **structural** member (``SURFACE_ONLY=False``) under the ``steel_stru``
          blueprint is *framed*: the :class:`~ada.topo_model.blueprint.SteelStru`
          blueprint runs over the member's loft-derived cell graph and emits beams
          (columns/girders/stringers + floor plates), exactly as it does for box
          ``spaces`` — a loft is just another topology source. ``TopologyBuilder``
          consumes the prebuilt cell graph directly.
        * A **skin** member (``SURFACE_ONLY=True``, or ``blueprint_name='none'``)
          lofts its placed station profiles into a part of plates
          (:func:`ada.topology.io.loft_member_to_part`); each plate is named by its
          ``loft_face_id`` so a picked plate maps back to the band-cell face, and
          ``EXCLUDE_FACES`` drops addressed plates.

        Both views share the same profiles, so the band cells sit inside the
        emitted geometry.

        With :attr:`structures` present, each member's ``Lofts`` part is grouped
        under its own structure's wrapper ``Part`` (scoped the same way as spaces
        — see :func:`~ada.topo_model.structures.structure_of`), so it inherits
        that structure's placement; a member naming no structure (or naming one
        :meth:`build_structure` did not place) goes straight on the assembly,
        unchanged from before structures existed. The picking topology
        (:attr:`loft_cell_graph`) stays ONE graph over the whole member set — the
        grouping only affects where the built geometry is parented."""
        members = [m for m in self.loft_members if m.INCLUDE]
        if not members:
            return

        from ada.topology.io import from_section_loft

        # (a) lossless cell decomposition (Sum(stations-1) band cells) over the WHOLE
        # member set — the selection/face-picking topology. Each band-cell face also
        # carries a loft-native ``loft_face_id`` (Phase 3b) for per-face addressing.
        self.loft_cell_graph = from_section_loft([m.to_loft_member() for m in members])

        if self.assembly is None:
            self.assembly = ada.Assembly(self.name)

        spaces_by_name = {s.NAME: s for s in self.spaces}
        grouped: dict[str | None, list] = {}
        for m in members:
            grouped.setdefault(structure_of(m, spaces_by_name), []).append(m)

        for structure_name, group_members in grouped.items():
            lofts_part = self._build_lofts_part(group_members)
            wrapper = self.assembly.parts.get(structure_name) if structure_name else None
            (wrapper if wrapper is not None else self.assembly).add_part(lofts_part)

    def _build_lofts_part(self, members: list[TopoLoftMember]) -> ada.Part:
        """Build the ``Lofts`` part for one group of loft members (route each by
        how it should be built — see :meth:`build_lofts`'s docstring); factored
        out so :meth:`build_lofts` can call it once per structure."""
        from ada.topology.io import from_section_loft, loft_member_to_part

        # Route each member: a SURFACE_ONLY member (or blueprint 'none') is a plate
        # SKIN; otherwise its REPRESENTATION selects the blueprint run over the
        # member's loft cell graph — FRAME -> SteelStru (decked framework),
        # JACKET -> JacketStru (open tubular truss). Both blueprints go through
        # TopologyBuilder, same pipeline as box spaces.
        if self.blueprint_name == "none":
            skinned, framed, jacketed = members, [], []
        else:
            skinned = [m for m in members if m.SURFACE_ONLY]
            structural = [m for m in members if not m.SURFACE_ONLY]
            framed = [m for m in structural if m.REPRESENTATION != "JACKET"]
            jacketed = [m for m in structural if m.REPRESENTATION == "JACKET"]

        lofts_part = ada.Part("Lofts")

        # Run a blueprint over a subset's loft cell graph (a separate graph from
        # ``loft_cell_graph`` so the blueprint's builder back-refs don't touch the
        # picking topology). Root back-refs mirror ``_build_structure_group``.
        def _framed(subset, blueprint) -> None:
            from ada.topology.builder import TopologyBuilder

            cg = from_section_loft([m.to_loft_member() for m in subset])
            blueprint.procedural = self
            cg.procedural = self
            lofts_part.add_part(TopologyBuilder(blueprint=blueprint, cell_graph=cg).build())

        if framed:
            _framed(framed, SteelStru(**self.blueprint_options))
        if jacketed:
            from .jacket import JacketStru

            _framed(jacketed, JacketStru())

        for m in skinned:
            lofts_part.add_part(
                loft_member_to_part(m.NAME, m.world_profiles(), thickness=m.THICKNESS, exclude_faces=m.EXCLUDE_FACES)
            )
        return lofts_part

    def build_equipment(self) -> None:
        """Place each equipment entity into the assembly under an ``Equipment``
        part, collecting the :class:`ada.Equipment` instances (the ones with
        ports) the systems will wire to.

        An equipment whose catalog slug resolves to a linked CAD asset (and
        ``equipment_cad`` is on) is built without its placeholder box body; the
        real CAD mesh is recorded for splicing in :meth:`to_glb`.

        Unlike spaces/lofts, the ``Equipment`` part is NOT nested under a
        structure's wrapper ``Part`` (it stays the single shared layer the class
        docstring describes) — so with :attr:`structures` present, each
        equipment's placement OFFSET additionally carries its structure's origin
        (resolved via :func:`~ada.topo_model.structures.structure_of`), on top of
        the existing cell offset (:func:`~ada.topo_model.compile.equipment_space_offset`).
        This also applies to a ``GLOBAL_COORDS`` equipment: "global" means global
        to its own structure's frame, not the world, when structures are placed."""
        if not self.equipments:
            return

        from .compile import equipment_obstacle, equipment_space_offset
        from .equipment import add_instance_ports, apply_equipment_rotation

        # Cell lookup so an equipment associated with a cell (SPACE_NAME, and not
        # GLOBAL_COORDS) is seated at that cell's origin — the default placement,
        # matching the entity's own get_origin() and the sibling engine. Keyed by
        # (STRUCTURE_NAME, NAME) with a bare-NAME fallback for single-structure docs.
        space_lookup: dict = {}
        spaces_by_name: dict = {}
        for s in self.spaces:
            space_lookup[(getattr(s, "STRUCTURE_NAME", None), s.NAME)] = s
            space_lookup.setdefault(s.NAME, s)
            spaces_by_name.setdefault(s.NAME, s)

        origin_by_structure = {st.NAME: st.origin() for st in self.structures if st.INCLUDE}

        def _space_for(e):
            st_name = structure_of(e, spaces_by_name)
            return space_lookup.get((st_name, e.SPACE_NAME)) or space_lookup.get(e.SPACE_NAME)

        def _world_offset(e, space) -> tuple[float, float, float]:
            ox, oy, oz = equipment_space_offset(e, space)
            sx, sy, sz = origin_by_structure.get(structure_of(e, spaces_by_name), (0.0, 0.0, 0.0))
            return (ox + sx, oy + sy, oz + sz)

        use_cad = self.equipment_cad and self.cad_scene_resolver is not None
        objects: list = []
        for e in self.equipments:
            offset = _world_offset(e, _space_for(e))
            slug = (e.DESCRIPTION or "").strip()
            cad_mesh = self.cad_scene_resolver(slug) if (use_cad and slug) else None
            if cad_mesh is not None:
                from .equipment import build_equipment_from_catalog

                _require_coords(e, ("X", "Y", "Z", "LX", "LY", "LZ"))
                origin = (e.X + offset[0] + e.LX / 2, e.Y + offset[1] + e.LY / 2, e.Z + offset[2])
                catalog_doc = self.equipment_resolver(slug) if self.equipment_resolver is not None else None
                obj = build_equipment_from_catalog(
                    e.NAME, origin, catalog_doc or {}, lx=e.LX, ly=e.LY, lz=e.LZ, add_body=False
                )
                add_instance_ports(obj, e.PORTS)
                # The box body is omitted (CAD splices in), but the ports still
                # rotate so routing meets the spun CAD geometry at the right face.
                apply_equipment_rotation(obj, *e.rotation_deg())
                obj._topo_rotation_deg = e.rotation_deg()  # rotated footprint for occupancy/clash
                transform = _cad_transform(e, cad_mesh, offset)
                if self.cad_as_objects:
                    # EXPORT path: bake the placement into the mesh and attach it as a
                    # real Shape on the equipment, so IFC/Genie serialize the geometry.
                    shape = _cad_mesh_to_shape(obj.name, cad_mesh, transform)
                    if shape is not None:
                        obj.add_object(shape)
                else:
                    self._cad_placements.append((cad_mesh, transform))
                objects.append(obj)
            else:
                obj = _equipment_to_object(e, self.equipment_resolver, offset)
                if not isinstance(obj, ada.Equipment):
                    # A plain box has nothing to connect to, but runs must still go round it.
                    self.obstacles.append(equipment_obstacle(e, offset))
                objects.append(obj)

        for obj in objects:
            if isinstance(obj, ada.Equipment):
                self.equipment_map[obj.name] = obj
        self.assembly.add_part(ada.Part("Equipment") / objects)

    def _world_placed_spaces(self) -> list[TopoSpace]:
        """:attr:`spaces` with each one's coordinates shifted by its structure's
        origin — what the routing grid needs, since :attr:`equipment_map` is
        already WORLD-placed (see :meth:`build_equipment`) but ``spaces`` itself
        stays structure-LOCAL (so box-building, which relies on the structure's
        wrapper ``Part`` placement, is unaffected). A no-op (returns ``spaces``
        itself) with no structures, so a single-structure doc pays nothing.

        KNOWN LIMITATION: the penetration/no-go-wall detection
        (:meth:`build_systems` -> ``cell_graph``) only sees the PRIMARY
        structure's topology, so a run crossing a wall of a non-primary
        structure gets no cutout/detail. Cross-structure routing in general is
        not attempted here; each system still routes over one shared (now
        world-placed) grid, but a run between two structures has no wall
        geometry from the other structure to avoid or penetrate correctly."""
        if not self.structures:
            return self.spaces
        origin_by_structure = {st.NAME: st.origin() for st in self.structures if st.INCLUDE}
        spaces_by_name = {s.NAME: s for s in self.spaces}
        out: list[TopoSpace] = []
        for s in self.spaces:
            sx, sy, sz = origin_by_structure.get(structure_of(s, spaces_by_name), (0.0, 0.0, 0.0))
            if (sx, sy, sz) == (0.0, 0.0, 0.0):
                out.append(s)
            else:
                out.append(
                    s.model_copy(
                        update={"X": float(s.X or 0.0) + sx, "Y": float(s.Y or 0.0) + sy, "Z": float(s.Z or 0.0) + sz}
                    )
                )
        return out

    def build_systems(
        self, structure: ada.Assembly | ada.Part | None = None, envelope_no_go: bool | None = None
    ) -> None:
        """Wire each system's ports, route the runs over the model grid and model
        the penetrations where a run crosses a built wall/deck; add the resulting
        ``Systems`` (and ``Penetrations``) parts to the assembly, and register the
        wired ``ada.api.systems.System`` objects on ``self.assembly.systems`` (the
        IFC writer's ``write_ifc_systems`` reads that list to name/group the
        ``IfcDistributionSystem`` and connect its endpoint ports — without it the
        systems the compiler routed are geometry only, invisible to IFC export).
        No-op when there are no systems.

        With :attr:`structures` present, routes over WORLD-placed space copies
        (:meth:`_world_placed_spaces`) — equipment is already world-placed (see
        :meth:`build_equipment`), and the grid needs both in the same frame. See
        that method's docstring for the cross-structure routing limitation this
        does NOT solve."""
        spec_doc = {
            "systems": [s.model_dump() for s in self.systems],
            "no_go_walls": self.no_go_walls,
            "route_clearance": self.route_clearance,
            "penetration": self.penetration,
        }
        from .compile import DOOR_WALKWAY, door_walkways
        from .penetration import PipePenetrationDetail, plate_penetrations

        spaces = self._world_placed_spaces()
        walkway = DOOR_WALKWAY if self.door_walkway is None else float(self.door_walkway)
        walkways = door_walkways(self.openings, spaces, walkway)

        # The structure runs keep clear of: the one handed in (an external engine's), else this
        # builder's own when the document asks for it.
        struct = structure if structure is not None else (self.assembly if self.route_around_structure else None)
        beams: list = []
        boxes = None
        if struct is not None:
            from ._grid import beam_boxes

            beams = list(struct.get_all_physical_objects(by_type=ada.Beam))
            boxes = beam_boxes(beams, exclude=self._equipment_boxes(0.5))

        built_systems: list = []
        self.systems_parts = _build_systems(
            spec_doc,
            self.equipment_map,
            spaces,
            self.cell_graph,
            self.design_rules,
            built_systems_out=built_systems,
            obstacles=self.obstacles,
            walkways=walkways,
            structure_boxes=boxes,
            envelope_no_go=bool(envelope_no_go) if envelope_no_go is not None else False,
        )
        if structure is not None and built_systems:
            # No cell graph knows the external structure's built faces: penetrate its plates
            # directly wherever a pipe passes through one.
            plates = list(structure.get_all_physical_objects(by_type=ada.Plate))
            parts, _crossings = plate_penetrations(
                built_systems, plates, beams, PipePenetrationDetail.from_options(self.penetration)
            )
            if parts:
                self.systems_parts.append(ada.Part("Penetrations") / parts)
        self.assembly.systems.extend(built_systems)
        for part in self.systems_parts:
            self.assembly.add_part(part)

    def _equipment_boxes(self, grow: float) -> list[tuple]:
        """``(lo, hi)`` world boxes of the equipment, grown by ``grow``: where a structure's beams
        are the equipment's own support frame, not structure a run must keep clear of."""
        import numpy as np

        out = []
        for eq in [*self.equipment_map.values(), *self.obstacles]:
            o = np.asarray([float(v) for v in eq.origin])
            half = np.array([float(eq.lx) / 2, float(eq.ly) / 2, 0.0])
            lo = o - half - grow
            hi = o + half + np.array([0.0, 0.0, float(eq.lz)]) + grow
            out.append((lo, hi))
        return out

    def to_glb(self) -> bytes:
        """Tessellate the assembled model to GLB bytes.

        Renders through the NGEOM stream so the analytic swept duct/cable-tray
        runs tessellate upright along their curve; splices any recorded CAD
        meshes into the scene at their footprint transform."""
        import numpy as np

        from ada.visit.glb_export import export_glb

        with _stream_tessellation():
            # adapy's one GLB path, as every other caller (the record writer first); the spliced CAD
            # meshes ride along as world-space meshes beside the model's objects.
            extra = []
            for k, (mesh, transform) in enumerate(self._cad_placements):
                verts = np.asarray(mesh.vertices, dtype=float)
                verts = verts @ np.asarray(transform, dtype=float)[:3, :3].T + np.asarray(transform, dtype=float)[:3, 3]
                rgba = None
                mat = getattr(getattr(mesh, "visual", None), "material", None)
                factor = getattr(mat, "baseColorFactor", None)
                if factor is not None and len(factor) == 4:
                    f = np.asarray(factor, dtype=float)
                    rgba = (f / 255.0 if f.max() > 1.0 else f).tolist()
                name = (getattr(mesh, "metadata", None) or {}).get("name") or f"cad_mesh_{k}"
                extra.append((name, verts, np.asarray(mesh.faces, dtype=np.int64), rgba))
            # Unpacked buffers: the compile's GLB is re-read downstream (node ids, take-off, tests).
            return export_glb(self.assembly, None, extra_meshes=extra or None, meshopt=False)
