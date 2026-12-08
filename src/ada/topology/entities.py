"""Base spatial-topology entities: spaces, openings and equipment.

These are plain pydantic value objects describing axis-aligned regions and the
features placed on/in them. They carry geometry (origin + extents), an optional
side-exclude set, a priority for overlap resolution, and helpers to derive the
corner points of a box side. They hold no CAD-kernel dependency.

``TopoSpace`` doubles as cell metadata for :mod:`ada.topology.graph`: it exposes
the same ``name``/``get`` duck-typed surface as
:class:`~ada.topology.metadata.TopologyMetadata`, so a cell can carry either.

The shared base keeps an opaque ``parent_config`` back-reference (any object that
provides ``get_space(name, structure_name)``); domain layers attach their own
config there. Nothing here imports that config type, so the entities stay
domain-neutral.
"""

from __future__ import annotations

from functools import cached_property
from typing import Annotated, Any, ClassVar, Literal, Optional, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

import ada
from ada.api.spatial.eq_types import EquipRepr
from ada.config import logger
from ada.sections.categories import BaseTypes

__all__ = [
    "EquipRepr",
    "TopoSpace",
    "TopoOpening",
    "TopoEquipment",
    "SystemConnection",
    "TopoSystem",
    "TopoStructure",
    "LoftStation",
    "TopoLoftMember",
    "beam_section_description_with_examples",
    "entity_field_help",
    "from_ada_obj",
    "from_ada_meta",
]


def beam_section_description_with_examples(desc: str, example_map: dict[BaseTypes, str]) -> str:
    examples = "\n".join(f"{t.name}: {ex}" for t, ex in example_map.items())
    return f"{desc}\nValid syntax examples:\n{examples}"


class _TopoConfigBoundModel(BaseModel):
    """Base for topology value objects bound to an (opaque) parent config.

    ``parent_config`` is duck-typed: any object exposing ``get_space(name,
    structure_name)`` (and, for the config subclasses that live in the domain
    layer, the richer lookups). Typed ``Any`` here so this base names no
    domain config type.
    """

    _PARENT_CONFIG: Optional[Any] = PrivateAttr(default=None)
    HIDE_IN_EXCEL: ClassVar[list[str]] = []
    ORIENTATION: ClassVar[str] = "HORIZONTAL"
    # A human-readable name for a column whose own name is cryptic (an abbreviation, a bare index),
    # keyed by the column as the doc/Excel row names it. One compact block per class rather than a
    # per-field alias: a subclass can extend it (``{**Base.UI_LABELS, ...}``), and a test can check
    # every key is still a field (see entity_field_help, which is where it reaches the viewer). A
    # column with no entry here just shows its own name, as before this existed. Never a pydantic
    # ``alias=`` — the Excel header, the `Model(**{header: value})` reader, `model_dump` and an
    # engine's own Excel-sync step all key on the column name itself, so an alias would rename it
    # everywhere at once.
    UI_LABELS: ClassVar[dict[str, str]] = {}

    METADATA: Annotated[
        dict[str, Any],
        Field(
            default_factory=dict,
            description=(
                "Open, user-defined extended metadata for this topology instance — an "
                "arbitrary JSON object. Round-trips through the procedural document (and "
                "thus the DB) untouched by the compiler; it is not part of the geometry, "
                "so viewers/integrations can attach their own config to any cell, "
                "equipment, opening or loft member. Serialised as one JSON cell in Excel."
            ),
        ),
    ]

    @property
    def parent_config(self) -> Optional[Any]:
        return self._PARENT_CONFIG

    @parent_config.setter
    def parent_config(self, value: Any) -> None:
        self._PARENT_CONFIG = value

    @classmethod
    def get_function_options(cls) -> list[str]:
        """
        If the subclass defines a field named "FUNCTION" whose annotation is
        Literal[...], return the list of allowed string values.
        Otherwise, return an empty list.
        """
        # Pydantic v2 stores fields in `model_fields`
        if "FUNCTION" not in cls.model_fields:
            return []

        literal_type = cls.model_fields["FUNCTION"].annotation
        return list(get_args(literal_type))


class TopoSpace(_TopoConfigBoundModel):
    SHEET_NAME: ClassVar[str] = "Spaces"
    # Read alias: sibling procedural-modelling workbooks name this sheet "Rooms";
    # accept it so their xlsx imports directly. Writing always uses "Spaces".
    ALT_SHEET_NAMES: ClassVar[list[str]] = ["Rooms"]
    TAB_COLOR: ClassVar[str] = "92D050"  # HEX string without '#'
    HIDE_IN_EXCEL: ClassVar[list[str]] = ["IS_COMPLEX_SHAPE", "SE"]
    UI_LABELS: ClassVar[dict[str, str]] = {
        "FUNCTION": "Function",
        "AREA": "Area",
        "FLIP_FLOOR": "Flip floor",
        "GRID_X_CREATE": "Create X grid",
        "GRID_Y_CREATE": "Create Y grid",
        "GRID_Z_CREATE": "Create Z grid",
        "SWITCH_BM_DIR_VERTICAL": "Switch vertical beam direction",
        "SWITCH_BM_DIR_HORIZONTAL": "Switch horizontal beam direction",
        # SE0..SE5 exclude a side; the side names follow ada.topology.graph.SIDE_TO_INDEX
        # (SE0=-Z, SE1=Z, SE2=-Y, SE3=Y, SE4=-X, SE5=X), not the field order above.
        "SE0": "Exclude -Z",
        "SE1": "Exclude Z",
        "SE2": "Exclude -Y",
        "SE3": "Exclude Y",
        "SE4": "Exclude -X",
        "SE5": "Exclude X",
        "GIRDER_AS_PLATE": "Girder as plate",
        "DESCRIPTION": "Description",
        "PRIORITY": "Priority",
    }

    STRUCTURE_NAME: Annotated[str | None, Field(description="Name of Structure the space belongs to")] = None
    INCLUDE: Annotated[bool | None, Field(description="Should Include space in structure")] = False
    NAME: Annotated[str, Field(description="Name of space")]
    FUNCTION: Annotated[Literal["space", "cantilevered_deck"], Field(description="Function of the Topology")] = "space"
    AREA: Annotated[str | None, Field(description="Name of area in which the space is located in")] = "NoArea"
    X: Annotated[float, Field(description="X-coordinate of origin")] = None
    Y: Annotated[float, Field(description="Y-coordinate of origin")] = None
    Z: Annotated[float, Field(description="Z-coordinate of origin")] = None
    DX: Annotated[float, Field(description="Length of spaces in X direction")] = None
    DY: Annotated[float, Field(description="Length of spaces in Y direction")] = None
    DZ: Annotated[float, Field(description="Length of spaces in Z direction")] = None
    FLIP_FLOOR: Annotated[bool, Field(description="Flip floor")] = False
    GRID_X_CREATE: Annotated[bool, Field(description="Use in building X grid")] = True
    GRID_Y_CREATE: Annotated[bool, Field(description="Use in building Y grid")] = True
    GRID_Z_CREATE: Annotated[bool, Field(description="Use in building Z grid")] = True
    SWITCH_BM_DIR_VERTICAL: Annotated[bool, Field(description="Switch the vertical beam direction")] = False
    SWITCH_BM_DIR_HORIZONTAL: Annotated[bool, Field(description="Switch the horizontal beam direction")] = False

    SE: Annotated[
        list[int] | None,
        Field(
            description="List of 1–6 integers (0–5), from a comma-separated string that defines which side of the space to exclude"
        ),
    ] = None

    SE0: Annotated[bool | None, Field(description="Exclude side 0 (BOTTOM -Z) of the space")] = None
    SE1: Annotated[bool | None, Field(description="Exclude side 1 (TOP +Z) of the space")] = None
    SE2: Annotated[bool | None, Field(description="Exclude side 2 (FRONT -Y) of the space")] = None
    SE3: Annotated[bool | None, Field(description="Exclude side 3 (BACK +Y) of the space")] = None
    SE4: Annotated[bool | None, Field(description="Exclude side 4 (LEFT -X) of the space")] = None
    SE5: Annotated[bool | None, Field(description="Exclude side 5 (RIGHT +X) of the space")] = None

    GIRDER_AS_PLATE: Annotated[Literal["x", "y", "z", "false"] | None, Field(description="Girder as Plate")] = None
    DESCRIPTION: Annotated[str | None, Field(description="Description of the space")] = None
    PRIORITY: Annotated[
        int | None, Field(description="Priority of the space in case it is overlapping with another space")
    ] = 0
    IS_COMPLEX_SHAPE: Annotated[bool, Field(description="The shape is not a box, but a complex shape")] = False

    # --- cell-metadata duck-typing (parity with TopologyMetadata) ----------
    @property
    def name(self) -> str:
        return self.NAME

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def __contains__(self, key: str) -> bool:
        return key in type(self).model_fields

    @staticmethod
    def _comma_separated_validator(v):
        if v is None:
            return v

        # Handle comma-separated string
        if isinstance(v, str):
            v = [s.strip() for s in v.split(",") if s.strip()]
            try:
                v = [int(x) for x in v]
            except ValueError:
                raise ValueError("All values must be integers.")

        if not isinstance(v, list):
            raise ValueError("Value must be a list or comma-separated string.")

        if not (1 <= len(v) <= 6):
            raise ValueError("Must contain 1 to 6 integers.")

        if any(not (0 <= x <= 5) for x in v):
            raise ValueError("Each integer must be between 0 and 5.")

        if len(set(v)) != len(v):
            raise ValueError("Integers must be unique.")

        return v

    @field_validator("SE", mode="before")
    def parse_and_validate_exclude(cls, v):
        return cls._comma_separated_validator(v)

    def get_exclude_indices(self) -> list[int]:
        """Returns the list of indices to skip."""
        skip_indices = []
        if self.SE is not None:
            skip_indices.extend(self.SE)

        for index in [0, 1, 2, 3, 4, 5]:
            if getattr(self, "SE{}".format(index), None) is True:
                skip_indices.append(index)

        return skip_indices

    def get_p1(self) -> ada.Point:
        """Returns the start point of the space."""
        return ada.Point(self.X, self.Y, self.Z)

    def get_p2(self) -> ada.Point:
        """Returns the end point of the space."""
        return ada.Point(self.X + self.DX, self.Y + self.DY, self.Z + self.DZ)

    @cached_property
    def is_cantilevered_deck(self) -> bool:
        """Check if the space represents a cantilevered deck."""
        if self.FUNCTION == "cantilevered_deck":
            return True

        # automatic set True if based on SE (side exclude) options
        # include_idx = self.get_include_indices()
        exclude_idx = set(self.get_exclude_indices())
        all_indices = {0, 1, 2, 3, 4, 5}
        all_minus_excluded = all_indices - exclude_idx

        # if len(include_idx) == 1 and (include_idx[0] == 1 or include_idx[0] == 0):
        #    return True

        if len(all_minus_excluded) == 1:
            remain = all_minus_excluded.pop()
            if remain == 1 or remain == 0:
                return True

        return False

    def get_side_points(
        self,
        side: Annotated[
            Literal["-X", "X", "-Y", "Y", "-Z", "Z"], Field(description="Space side in the global coordinate system")
        ],
    ) -> list[ada.Point]:
        """Return the 4 corner points of the given side of the box."""

        p1 = self.get_p1()
        p2 = self.get_p2()

        x1, y1, z1 = p1.x, p1.y, p1.z
        x2, y2, z2 = p2.x, p2.y, p2.z

        if side == "-X":
            return [ada.Point(x1, y1, z1), ada.Point(x1, y2, z1), ada.Point(x1, y2, z2), ada.Point(x1, y1, z2)]
        elif side == "X":
            return [ada.Point(x2, y1, z1), ada.Point(x2, y2, z1), ada.Point(x2, y2, z2), ada.Point(x2, y1, z2)]
        elif side == "-Y":
            return [ada.Point(x1, y1, z1), ada.Point(x2, y1, z1), ada.Point(x2, y1, z2), ada.Point(x1, y1, z2)]
        elif side == "Y":
            return [ada.Point(x1, y2, z1), ada.Point(x2, y2, z1), ada.Point(x2, y2, z2), ada.Point(x1, y2, z2)]
        elif side == "-Z":
            return [ada.Point(x1, y1, z1), ada.Point(x2, y1, z1), ada.Point(x2, y2, z1), ada.Point(x1, y2, z1)]
        elif side == "Z":
            return [ada.Point(x1, y1, z2), ada.Point(x2, y1, z2), ada.Point(x2, y2, z2), ada.Point(x1, y2, z2)]
        else:
            raise ValueError(f"Invalid side: {side}")


def _parse_condition_names_value(v):
    """Shared ``CONDITION_NAMES`` parsing for every topology entity that carries it
    (:class:`TopoEquipment`, :class:`TopoOpening`): a comma-separated string (the workbook's own
    column form), a list (the doc/REST form), or ``None``. An engine reads this to decide whether
    the item is excluded when every condition it names is unticked -- adapy itself never reads or
    acts on the names, only carries them."""
    if v is None:
        return None

    if isinstance(v, str):
        items = [s.strip() for s in v.split(",") if s.strip()]
        return items or None

    if isinstance(v, list):
        return v or None

    raise TypeError("CONDITION_NAMES must be str, list[str], or None")


class TopoEquipment(_TopoConfigBoundModel):
    SHEET_NAME: ClassVar[str] = "Equipments"
    TAB_COLOR: ClassVar[str] = "836e8f"  # HEX string without '#'
    HIDE_IN_EXCEL: ClassVar[list[str]] = ["DESCRIPTION"]
    UI_LABELS: ClassVar[dict[str, str]] = {
        "SPACE_LOC": "Location",
        "GLOBAL_COORDS": "Use global coordinates",
        "ROT_X": "Rotation X",
        "ROT_Y": "Rotation Y",
        "ROT_Z": "Rotation Z",
        "COGx": "COG X",
        "COGy": "COG Y",
        "COGz": "COG Z",
        "massDry": "Dry mass",
        "massCont": "Content mass",
        "REINFORCEMENT_SECTION": "Reinforcement section",
        "EQ_DUMMY_SEC": "Dummy section",
        "DESCRIPTION": "Description",
        "EQ_REPR": "Representation",
        "LOADCASE_NAME": "Load case",
        "CONDITION_NAMES": "Condition names",
    }

    STRUCTURE_NAME: Annotated[str | None, Field(description="Name of Structure")] = None

    CONDITION_NAMES: Annotated[
        list[str] | None, Field(description="Condition names (multiple comma separated names allowed)")
    ] = None

    INCLUDE: Annotated[bool, Field(description="Include Equipment in build")] = False
    NAME: Annotated[str, Field(description="Name of equipment")]
    SPACE_NAME: Annotated[str, Field(description="Name of space the equipment is located in")]
    SPACE_LOC: Annotated[Literal["FLOOR", "ROOF"], Field(description="Location of the equipment in the space")]
    X: Annotated[float | None, Field(description="X-coordinate of origin")] = None
    Y: Annotated[float | None, Field(description="Y-coordinate of origin")] = None
    Z: Annotated[float | None, Field(description="Z-coordinate of origin")] = None
    LX: Annotated[float | None, Field(description="Length of equipment in X direction")] = None
    LY: Annotated[float | None, Field(description="Length of equipment in Y direction")] = None
    LZ: Annotated[float | None, Field(description="Length of equipment in Z direction")] = None
    GLOBAL_COORDS: Annotated[bool | None, Field(description="Use global coordinate system")] = False
    ROT_X: Annotated[
        float | None,
        Field(description="Rotation about the X axis in degrees, pivoting on the equipment footprint centre"),
    ] = 0.0
    ROT_Y: Annotated[
        float | None,
        Field(description="Rotation about the Y axis in degrees, pivoting on the equipment footprint centre"),
    ] = 0.0
    ROT_Z: Annotated[
        float | None,
        Field(
            description="Rotation about the Z (vertical) axis in degrees, pivoting on the equipment footprint centre"
        ),
    ] = 0.0
    COGx: Annotated[float, Field(description="X-coordinate of COG offset from equipment X-centroid")]
    COGy: Annotated[float, Field(description="Y-coordinate of COG offset from equipment Y-centroid")]
    COGz: Annotated[float, Field(description="Z-coordinate of COG offset from equipment base")]
    massDry: Annotated[float, Field(description="Mass of equipment (dry weight)")]
    massCont: Annotated[float, Field(description="Mass of equipment (content weight)")]
    REINFORCEMENT_SECTION: Annotated[
        str | None,
        Field(
            description=beam_section_description_with_examples(
                "Reinforcement Section", BaseTypes.get_valid_example_map()
            )
        ),
    ] = None

    FUNCTION: Literal["equipment"] = Field("equipment", frozen=True)
    EQ_DUMMY_SEC: Annotated[
        str | None,
        Field(description=beam_section_description_with_examples("Dummy Section", BaseTypes.get_valid_example_map())),
    ] = "SHS200x10"

    DESCRIPTION: Annotated[str | None, Field(description="Description of the equipment")] = None

    EQ_REPR: Annotated[
        EquipRepr | None,
        Field(
            description="Equipment representation: AS_IS, LINE_LOAD, BEAM_MASS, ECCENTRIC_MASS, FOOTPRINT_MASS, VERTICAL_BEAM_MASS"
        ),
    ] = EquipRepr.AS_IS

    LOADCASE_NAME: Annotated[str | None, Field(description="Loadcase to place Equipment")] = ""

    # Ports of THIS equipment, on top of whatever its type (DESCRIPTION: a catalog slug or an
    # archetype) gives it -- the nozzles a P&ID import binds to the unit (see
    # ``ada.cadit.dexpi.bind``). Each entry has the catalog port shape (``name``, ``position`` local
    # to the base centre, ``direction_vector``, ``direction``, ``category``, ``nominal_diameter``,
    # ...); an entry named like a type port replaces it. None (the default) leaves a document that
    # never used it byte-identical.
    PORTS: Annotated[
        list[dict[str, Any]] | None,
        Field(
            description=(
                "Ports of this equipment in addition to its type's (an entry with a type port's name "
                "replaces it): name, position (local to the base centre), direction_vector, direction, "
                "category, nominal_diameter. Written by a P&ID (DEXPI) import."
            ),
            json_schema_extra={"excel": {"codec": "jsonlist"}},
        ),
    ] = None

    _origin: ada.Point = PrivateAttr(default=None)
    _geom_resolved: bool = PrivateAttr(default=False)

    @field_validator("CONDITION_NAMES", mode="before")
    @classmethod
    def parse_condition_names(cls, v):
        return _parse_condition_names_value(v)

    def _resolve_geometry_from_space_if_needed(self) -> None:
        """
        If any of X,Y,Z,LX,LY,LZ is None, populate ALL of them from the parent space (except LZ which is set to COGz*2).
        Runs once (lazy) so it works even if parent_config is attached after model creation.
        """
        if self._geom_resolved:
            return

        fields = ("X", "Y", "Z", "LX", "LY", "LZ")
        if not any(getattr(self, f) is None for f in fields):
            self._geom_resolved = True
            return

        space = self.get_space()
        if space is None:
            raise ValueError(
                f"Equipment '{self.NAME}' references SPACE_NAME='{self.SPACE_NAME}', "
                f"STRUCTURE_NAME='{self.STRUCTURE_NAME}', but no matching space was found."
            )

        # Lengths map from space.D* -> equipment.L*
        self.LX = space.DX
        self.LY = space.DY

        # Normal case: COGz defines height
        if self.COGz > 0:
            self.LZ = self.COGz * 2
        else:
            self.LZ = 0.001
            logger.warning(f"Topo Equipment {self.NAME} specified with COGz=0, to avoid crash, value set to 0.001")

        # Coordinates:
        # - If equipment uses local coords (GLOBAL_COORDS=False), origin is space.get_p1() so offsets should be 0.
        # - If equipment uses global coords, origin is (0,0,0) so use the space's absolute position.
        if self.GLOBAL_COORDS:
            self.X = space.X
            self.Y = space.Y
            self.Z = space.Z
        else:
            self.X = 0.0
            self.Y = 0.0
            self.Z = 0.0

        self._geom_resolved = True

    def get_space(self) -> TopoSpace | None:
        """Returns the space where the equipment is located."""
        return self.parent_config.get_space(self.SPACE_NAME, self.STRUCTURE_NAME)

    def get_origin(self) -> ada.Point:
        """Returns the origin point of the equipment."""
        # Ensure we can safely compute origin/roof offsets and later geometry.
        # (Even though origin itself doesn't require X/Y/Z/L*, it DOES require space when GLOBAL_COORDS=False.)
        if self._origin is None:
            space = self.get_space()

            if self.GLOBAL_COORDS is False:
                if space is None:
                    # Degrade gracefully instead of crashing the whole compile: a
                    # missing host space means we can't localise this unit, so fall
                    # back to world coordinates (its X/Y/Z land it at the model
                    # origin). This keeps the shared entity usable by any external
                    # procedural engine that resolves placement through get_origin()
                    # — a robustness contract, not a silent success (hence the warn).
                    logger.warning(
                        "Topo Equipment %s: space %r not found (GLOBAL_COORDS=False); " "placing at world origin.",
                        self.NAME,
                        self.SPACE_NAME,
                    )
                    origin = ada.Point(0, 0, 0)
                else:
                    origin = space.get_p1()
            else:
                origin = ada.Point(0, 0, 0)

            # The roof offset seats a space-LOCAL unit on top of its cell. Global X/Y/Z already
            # say where the unit is, so it gets no offset at all -- the rule
            # ada.topo_model.compile.equipment_space_offset and the cellbuilder follow. Adding
            # the cell height here too lifted every roof unit the cellbuilder saves (it writes
            # GLOBAL_COORDS with the roof height already in Z) one cell height above its roof.
            if self.SPACE_LOC == "ROOF" and not self.GLOBAL_COORDS:
                if space is None:
                    logger.warning(
                        "Topo Equipment %s: space %r not found for ROOF placement; "
                        "skipping the roof (top-of-cell) offset.",
                        self.NAME,
                        self.SPACE_NAME,
                    )
                else:
                    origin += ada.Point(0, 0, space.DZ)

            self._origin = origin

        return self._origin

    def get_p1(self) -> ada.Point:
        """Returns the start point of the equipment."""
        self._resolve_geometry_from_space_if_needed()
        return self.get_origin() + ada.Point(self.X, self.Y, self.Z)

    def get_p2(self) -> ada.Point:
        """Returns the end point of the equipment."""
        self._resolve_geometry_from_space_if_needed()
        return self.get_origin() + ada.Point(self.X + self.LX, self.Y + self.LY, self.Z + self.LZ)

    def get_footing(self) -> tuple[ada.Point, ada.Point, ada.Point, ada.Point]:
        self._resolve_geometry_from_space_if_needed()
        fp1 = self.get_p1()
        fp2 = fp1 + ada.Point(self.LX, 0, 0)
        fp3 = fp1 + ada.Point(self.LX, self.LY, 0)
        fp4 = fp1 + ada.Point(0, self.LY, 0)
        return fp1, fp2, fp3, fp4

    def get_cog(self):
        self._resolve_geometry_from_space_if_needed()
        return self.get_p1() + ada.Point(self.LX / 2, self.LY / 2, 0) + ada.Point(self.COGx, self.COGy, self.COGz)

    def rotation_deg(self) -> tuple[float, float, float]:
        """Per-axis rotation (X, Y, Z) in degrees, pivoting on the footprint
        centre. All-zero means the equipment is placed axis-aligned."""
        return (float(self.ROT_X or 0.0), float(self.ROT_Y or 0.0), float(self.ROT_Z or 0.0))


class TopoOpening(_TopoConfigBoundModel):
    SHEET_NAME: ClassVar[str] = "Openings"
    TAB_COLOR: ClassVar[str] = "836e8f"  # HEX string without '#'
    UI_LABELS: ClassVar[dict[str, str]] = {
        "SPACE_SIDE": "Space side",
        "POS_X": "Position X",
        "POS_Y": "Position Y",
        "SIZE_X": "Size X",
        "SIZE_Y": "Size Y",
        "DEPTH": "Depth",
        "DESCRIPTION": "Description",
        "REINFORCEMENT_SECTION": "Reinforcement section",
        "USE_GLOBAL_COORDS": "Use global coordinates",
        "CONDITION_NAMES": "Condition names",
    }

    STRUCTURE_NAME: Annotated[str | None, Field(description="Name of Structure")] = None

    CONDITION_NAMES: Annotated[
        list[str] | None, Field(description="Condition names (multiple comma separated names allowed)")
    ] = None

    INCLUDE: Annotated[bool, Field(description="Include Opening in build")] = False
    NAME: Annotated[str, Field(description="Name of opening")]
    FUNCTION: Annotated[Literal["opening", "door"], Field(description="Function of the opening")] = "opening"
    SUBTYPE: Annotated[
        Literal["door", "window", "opening"],
        Field(
            description=(
                "Opening subtype driving the reinforcement framing: 'door' cuts a full-height opening to "
                "the floor (jamb studs + head/lintel + threshold sill at floor level); 'window' cuts a "
                "punched rectangle at the placed Z (jamb studs + head + sill); 'opening' is a generic "
                "punched rectangle framed the same as a window (jamb studs + head + sill)."
            )
        ),
    ] = "door"
    SPACE_NAME: Annotated[str, Field(description="Name of space the opening is located in")] = None
    SPACE_SIDE: Annotated[
        Literal["-X", "X", "-Y", "Y", "-Z", "Z"], Field(description="Space side in the global coordinate system")
    ] = None
    POS_X: Annotated[float, Field(description="X-Position in local XY plane. Space side is the origin")] = None
    POS_Y: Annotated[float, Field(description="Y-Position in local XY plane. Space side is the origin")] = None
    SIZE_X: Annotated[float, Field(description="Size in x-direction in local XY plane")] = None
    SIZE_Y: Annotated[float, Field(description="Size in y-direction in local XY plane")] = None
    DEPTH: Annotated[float, Field(description="Depth of opening")] = None
    DESCRIPTION: Annotated[str | None, Field(description="Description of the opening")] = None
    REINFORCEMENT_SECTION: Annotated[
        str | None,
        Field(
            description=beam_section_description_with_examples(
                "Reinforcement Section", BaseTypes.get_valid_example_map()
            )
        ),
    ] = None

    USE_GLOBAL_COORDS: Annotated[bool, Field(description="Use global coordinates")] = False
    X: Annotated[float, Field(description="X-coordinate of origin (if using USE_GLOBAL_COORDS=True)")] = None
    Y: Annotated[float, Field(description="Y-coordinate of origin (if using USE_GLOBAL_COORDS=True)")] = None
    Z: Annotated[float, Field(description="Z-coordinate of origin (if using USE_GLOBAL_COORDS=True)")] = None
    DX: Annotated[float, Field(description="Length of opening in X direction (if using USE_GLOBAL_COORDS=True)")] = None
    DY: Annotated[float, Field(description="Length of opening in Y direction (if using USE_GLOBAL_COORDS=True)")] = None
    DZ: Annotated[float, Field(description="Length of opening in Z direction (if using USE_GLOBAL_COORDS=True)")] = None

    _p1: ada.Point = PrivateAttr(default=None)
    _p2: ada.Point = PrivateAttr(default=None)

    @field_validator("CONDITION_NAMES", mode="before")
    @classmethod
    def parse_condition_names(cls, v):
        return _parse_condition_names_value(v)

    def get_space(self) -> TopoSpace | None:
        return self.parent_config.get_space(self.SPACE_NAME, self.STRUCTURE_NAME)

    def _calculate_p1_p2_from_local(self) -> tuple[ada.Point, ada.Point]:
        space = self.get_space()
        if self.SPACE_SIDE == "Z":
            p1 = ada.Point(self.POS_X, self.POS_Y, -self.DEPTH / 2 + space.DZ)
            p2 = ada.Point(self.POS_X + self.SIZE_X, self.POS_Y + self.SIZE_Y, self.DEPTH / 2 + space.DZ)
        elif self.SPACE_SIDE == "-Z":
            p1 = ada.Point(self.POS_X, self.POS_Y, -self.DEPTH / 2)
            p2 = ada.Point(self.POS_X + self.SIZE_X, self.POS_Y + self.SIZE_Y, self.DEPTH / 2)
        elif self.SPACE_SIDE == "-Y":
            p1 = ada.Point(self.POS_X, -self.DEPTH / 2, self.POS_Y)
            p2 = ada.Point(self.POS_X + self.SIZE_X, self.DEPTH / 2, self.POS_Y + self.SIZE_Y)
        elif self.SPACE_SIDE == "Y":
            p1 = ada.Point(self.POS_X, -self.DEPTH / 2 + space.DY, self.POS_Y)
            p2 = ada.Point(self.POS_X + self.SIZE_X, self.DEPTH / 2 + space.DY, self.POS_Y + self.SIZE_Y)
        elif self.SPACE_SIDE == "-X":
            p1 = ada.Point(-self.DEPTH / 2, self.POS_X, self.POS_Y)
            p2 = ada.Point(self.DEPTH / 2, self.POS_X + self.SIZE_X, self.POS_Y + self.SIZE_Y)
        elif self.SPACE_SIDE == "X":
            p1 = ada.Point(-self.DEPTH / 2 + space.DX, self.POS_X, self.POS_Y)
            p2 = ada.Point(self.DEPTH / 2 + space.DX, self.POS_X + self.SIZE_X, self.POS_Y + self.SIZE_Y)
        else:
            raise NotImplementedError(f"SPACE side {self.SPACE_SIDE} is not implemented")

        if space is None:
            space_origin = ada.Point(0, 0, 0)
        else:
            space_origin = space.get_p1()

        p1_global = space_origin + p1
        p2_global = space_origin + p2

        return p1_global, p2_global

    def get_p1(self) -> ada.Point:
        if self._p1 is not None:
            return self._p1

        if self.USE_GLOBAL_COORDS:
            self._p1 = ada.Point(self.X, self.Y, self.Z)
        else:
            self._p1, _ = self._calculate_p1_p2_from_local()

        return self._p1

    def get_p2(self) -> ada.Point:
        if self._p2 is not None:
            return self._p2

        if self.USE_GLOBAL_COORDS:
            self._p2 = ada.Point(self.X + self.DX, self.Y + self.DY, self.Z + self.DZ)
        else:
            _, self._p2 = self._calculate_p1_p2_from_local()

        return self._p2


class SystemConnection(BaseModel):
    """One endpoint of a routed system.

    Either an equipment-port endpoint (``EQUIPMENT`` + ``PORT``) or a site
    terminal — a model-boundary input/output given by a ``SITE`` name, a world
    ``POSITION``, an ``IN``/``OUT`` ``DIRECTION`` and an optional
    ``DIRECTION_VECTOR`` (the terminal's outward orientation, default +Z)."""

    EQUIPMENT: Annotated[str | None, Field(description="Name of the connected equipment (port endpoint)")] = None
    PORT: Annotated[str | None, Field(description="Name of the equipment port to connect to")] = None
    SITE: Annotated[str | None, Field(description="Name of the site terminal (model-boundary endpoint)")] = None
    POSITION: Annotated[list[float] | None, Field(description="World position of a site terminal")] = None
    DIRECTION: Annotated[Literal["IN", "OUT"] | None, Field(description="Flow direction of a site terminal")] = None
    DIRECTION_VECTOR: Annotated[
        list[float] | None, Field(description="Outward orientation vector of a site terminal (default +Z)")
    ] = None


class TopoSystem(_TopoConfigBoundModel):
    """A routed service system (piping/duct/cable/electrical) whose ordered
    :class:`SystemConnection` endpoints the procedural engine wires, routes over
    the model grid, and renders as pipe/duct/tray runs.

    The nested ``CONNECTIONS`` list serializes to a single JSON cell in Excel
    (via the ``jsonlist`` codec), so a system is one row on the ``Systems``
    sheet."""

    SHEET_NAME: ClassVar[str] = "Systems"
    TAB_COLOR: ClassVar[str] = "4472C4"  # HEX string without '#'

    STRUCTURE_NAME: Annotated[str | None, Field(description="Name of the structure the system belongs to")] = None
    NAME: Annotated[str, Field(description="Name of the system")]
    TYPE: Annotated[
        Literal["piping", "duct", "cable", "electrical"], Field(description="Service type of the system")
    ] = "piping"
    MEDIUM: Annotated[str | None, Field(description="Conveyed medium, e.g. 'water' or 'air'")] = None
    NOMINAL_DIAMETER: Annotated[
        float | None,
        Field(
            description=(
                "Nominal diameter of a piping run in metres (DN 100 = 0.1); the routed pipe takes the "
                "matching outside diameter. Unset keeps the default pipe size."
            )
        ),
    ] = None
    CONNECTIONS: Annotated[
        list[SystemConnection],
        Field(
            default_factory=list,
            description="Ordered endpoints (equipment ports and/or site terminals) the run connects",
            json_schema_extra={"excel": {"codec": "jsonlist"}},
        ),
    ]


class TopoStructure(_TopoConfigBoundModel):
    """One topology model ("structure") in a multi-structure procedural model — a
    named group of spaces/equipment/systems/openings (tagged by ``STRUCTURE_NAME``)
    placed at an origin. A workbook's ``Structures`` sheet lists them; the
    builder maps ``groups[]`` onto them
    (:func:`~ada.topo_model.structures.structures_from_doc`) and
    :meth:`~ada.topo_model.builder.ProceduralBuilder.build_structure` compiles each
    in its own frame at ``(X, Y, Z)``.

    The columns mirror the ``Structures`` sheet of the sibling procedural-modelling
    tool, so a workbook round-trips between the two. adapy uses ``NAME`` +
    ``X``/``Y``/``Z`` + ``INCLUDE``; ``MODEL_INPUT``/``BLUEPRINT``/``CONDITION_NAME``
    are carried for that tool's compatibility (typed permissively here)."""

    SHEET_NAME: ClassVar[str] = "Structures"
    TAB_COLOR: ClassVar[str] = "C00000"  # HEX string without '#'

    INCLUDE: Annotated[bool, Field(description="Include this structure in the build")] = True
    NAME: Annotated[str, Field(description="Name of the structure")]
    X: Annotated[float, Field(description="X-coordinate of the structure origin")] = 0.0
    Y: Annotated[float, Field(description="Y-coordinate of the structure origin")] = 0.0
    Z: Annotated[float, Field(description="Z-coordinate of the structure origin")] = 0.0
    # Carried for the sibling tool's Structures sheet (adapy does not act on these).
    MODEL_INPUT: Annotated[str | None, Field(description="External model input (e.g. SPACES/SECTION_LOFT)")] = "SPACES"
    BLUEPRINT: Annotated[str | None, Field(description="External blueprint name")] = "Framework with deck"
    CONDITION_NAME: Annotated[str | None, Field(description="External condition name")] = None

    def origin(self) -> tuple[float, float, float]:
        return (float(self.X or 0.0), float(self.Y or 0.0), float(self.Z or 0.0))


class LoftStation(BaseModel):
    """One closed section profile at a point on a loft member's spine.

    A station is authored as a simple analytic outline centred at ``(X, Y)`` and
    lying in the plane ``z == Z`` (the profile plane), so a stack of stations
    describes a member swept along +Z (or any spine implied by the station
    centres). Three ``TYPE``\\ s are supported:

    * ``"rectangle"`` — an axis-aligned box from ``WIDTH``/``HEIGHT`` (the full
      side lengths), i.e. corners at ``(X ± WIDTH/2, Y ± HEIGHT/2, Z)``. With
      ``CORNER_RADIUS > 0`` the corners are rounded (a 3-point-per-corner,
      12-point outline), byte-identical to the sibling loft tool's
      ``RectangleSection``.
    * ``"circle"`` — a regular polygon sampling of a ``RADIUS`` circle, using
      ``SEGMENTS`` points.
    * ``"intersection"`` — not a profile family of its own: a position marker
      with no ``WIDTH``/``HEIGHT``/``RADIUS`` of its own. Its outline is linearly
      interpolated (vertex-by-vertex) from the nearest included explicit
      (non-``"intersection"``) stations above and below it, by its ``Z`` — see
      :meth:`TopoLoftMember._station_poly_loops`. :meth:`to_poly_loop` has no
      outline for it and raises; it must be resolved by the member first.

    ``NAME`` is an optional per-station label (addressing/editing only — nothing
    here reads it). ``INCLUDE`` (default ``True``) drops the station from the
    build when ``False`` — :meth:`TopoLoftMember._station_poly_loops` skips it
    entirely, same as it was never authored.

    :meth:`to_poly_loop` turns an explicit station into the closed
    :class:`~ada.geom.curves.PolyLoop` that Phase 1's ``from_section_loft`` and
    ``ada.api.loft`` consume (winding is CCW seen from +Z). It mirrors the loft
    tool's ``SectionFactory``: a rounded rectangle emits the 12-point rounded
    outline; a sharp rectangle emits 4 points, unless ``force_12pt`` (set by
    :class:`TopoLoftMember` when the member mixes sharp and rounded rectangles)
    upgrades it to a 12-point sharp outline so ``BRepOffsetAPI_ThruSections``
    pairs wire edges 1:1 with the rounded sister profile."""

    # extra="allow": a station is a per-row entity like TopoSpace/TopoEquipment, and
    # an engine or a sibling tool's Excel round trip may hang its own per-station
    # columns here (mirrors the doc-only extra="allow" subclasses in
    # ada.comms.rest.procedural, but set directly here so it also holds for a plain
    # TopoLoftMember built outside the REST round trip, e.g. from a template or a
    # test). Unknown keys survive model_dump unchanged.
    model_config = ConfigDict(extra="allow")

    # 5% × min(w,h) inset used only when ``force_12pt`` upgrades a sharp
    # rectangle to 12 points (mirrors RectangleSection._SHARP_LAYOUT_OFFSET_FRACTION).
    # The corner vertex stays at the literal corner (sharp stays sharp); only the two
    # flanking vertices are inset along the adjacent edges by this fraction.
    _SHARP_LAYOUT_OFFSET_FRACTION: ClassVar[float] = 0.05

    TYPE: Annotated[Literal["rectangle", "circle", "intersection"], Field(description="Section profile family")] = (
        "rectangle"
    )
    NAME: Annotated[str | None, Field(description="Optional station label (addressing/editing only)")] = None
    INCLUDE: Annotated[
        bool, Field(description="Include this station in the build (default True); False skips it entirely")
    ] = True
    X: Annotated[float, Field(description="X-coordinate of the station (profile centre)")] = 0.0
    Y: Annotated[float, Field(description="Y-coordinate of the station (profile centre)")] = 0.0
    Z: Annotated[float, Field(description="Z-coordinate of the station (profile plane height)")] = 0.0
    WIDTH: Annotated[float | None, Field(description="Full width (X) of a rectangle section")] = None
    HEIGHT: Annotated[float | None, Field(description="Full height (Y) of a rectangle section")] = None
    CORNER_RADIUS: Annotated[
        float,
        Field(description="Corner-rounding radius of a rectangle section (0 = sharp; must be < min(WIDTH, HEIGHT)/2)"),
    ] = 0.0
    RADIUS: Annotated[float | None, Field(description="Radius of a circle section")] = None
    # Number of polygon samples for a circle section. Matches the loft tool's
    # CircleSection default (36) so a segments-omitted circle station is byte-identical.
    SEGMENTS: Annotated[int, Field(description="Number of polygon samples for a circle section", ge=3)] = 36

    @model_validator(mode="after")
    def _validate_corner_radius(self) -> "LoftStation":
        if self.TYPE == "rectangle" and self.CORNER_RADIUS and self.WIDTH is not None and self.HEIGHT is not None:
            limit = min(self.WIDTH, self.HEIGHT) / 2
            if self.CORNER_RADIUS >= limit:
                raise ValueError(
                    f"CORNER_RADIUS {self.CORNER_RADIUS} is too large for rectangle {self.WIDTH}x{self.HEIGHT}. "
                    f"It must be smaller than {limit}."
                )
        return self

    def to_poly_loop(self, force_12pt: bool = False):
        """Build the closed :class:`~ada.geom.curves.PolyLoop` for this station
        in world coordinates (centred at ``X``/``Y``, in the plane ``z == Z``).

        ``force_12pt`` (set by :class:`TopoLoftMember` when the member's
        rectangle stack mixes sharp and rounded sections) upgrades a *sharp*
        rectangle to the 12-point sharp outline so its wire pairs 1:1 with the
        rounded sister profile. A rounded rectangle always emits 12 points; a
        circle is unaffected by ``force_12pt``.

        An ``"intersection"`` station has no outline of its own — it must be
        resolved by :meth:`TopoLoftMember._station_poly_loops` (interpolated
        from its neighbouring explicit stations) before a poly loop exists for
        it; calling this directly on one is a programming error."""
        import math

        from ada.geom.curves import PolyLoop
        from ada.geom.points import Point

        if self.TYPE == "intersection":
            raise ValueError(
                "an 'intersection' LoftStation has no outline of its own; resolve it via "
                "TopoLoftMember._station_poly_loops before calling to_poly_loop"
            )

        if self.TYPE == "rectangle":
            if self.WIDTH is None or self.HEIGHT is None:
                raise ValueError(f"rectangle LoftStation needs WIDTH and HEIGHT (got {self.WIDTH}, {self.HEIGHT})")
            local_xy = self._rectangle_local_xy(force_12pt=force_12pt)
            polygon = [Point(self.X + dx, self.Y + dy, self.Z) for dx, dy in local_xy]
            return PolyLoop(polygon=polygon)

        # circle
        if self.RADIUS is None:
            raise ValueError("circle LoftStation needs RADIUS")
        n = int(self.SEGMENTS) if int(self.SEGMENTS) >= 3 else 36
        polygon = [
            Point(
                self.X + self.RADIUS * math.cos(2.0 * math.pi * i / n),
                self.Y + self.RADIUS * math.sin(2.0 * math.pi * i / n),
                self.Z,
            )
            for i in range(n)
        ]
        return PolyLoop(polygon=polygon)

    def _rectangle_local_xy(self, force_12pt: bool) -> list[tuple[float, float]]:
        """The rectangle's 2D outline (centred on origin) — byte-identical to the
        loft tool's ``RectangleSection.create``. Rounded => 12 pt; sharp+force_12pt
        => 12 pt (corner vertex at the literal corner); sharp => 4 pt."""
        import math

        w, h = self.WIDTH / 2.0, self.HEIGHT / 2.0
        sqrt2_2 = math.sqrt(2) / 2
        if self.CORNER_RADIUS and self.CORNER_RADIUS > 0:
            r = self.CORNER_RADIUS
            return [
                # Bottom-left arc: edge-tangent -> arc midpoint -> edge-tangent
                (-w + r, -h),
                (-w + r - r * sqrt2_2, -h + r - r * sqrt2_2),
                (-w, -h + r),
                # Top-left
                (-w, h - r),
                (-w + r - r * sqrt2_2, h - r + r * sqrt2_2),
                (-w + r, h),
                # Top-right
                (w - r, h),
                (w - r + r * sqrt2_2, h - r + r * sqrt2_2),
                (w, h - r),
                # Bottom-right
                (w, -h + r),
                (w - r + r * sqrt2_2, -h + r - r * sqrt2_2),
                (w - r, -h),
            ]
        if force_12pt:
            # Sharp corners, 12-point layout. The middle of each corner triplet sits
            # at the actual corner so the 90 deg angle is preserved; the flanking
            # points are inset by ``r`` along the adjacent edges.
            r = self._SHARP_LAYOUT_OFFSET_FRACTION * min(self.WIDTH, self.HEIGHT)
            return [
                (-w + r, -h),  # bottom edge, r from bottom-left
                (-w, -h),  # bottom-left corner (sharp)
                (-w, -h + r),  # left edge, r from bottom-left
                (-w, h - r),  # left edge, r from top-left
                (-w, h),  # top-left corner (sharp)
                (-w + r, h),  # top edge, r from top-left
                (w - r, h),  # top edge, r from top-right
                (w, h),  # top-right corner (sharp)
                (w, h - r),  # right edge, r from top-right
                (w, -h + r),  # right edge, r from bottom-right
                (w, -h),  # bottom-right corner (sharp)
                (w - r, -h),  # bottom edge, r from bottom-right
            ]
        return [(-w, -h), (w, -h), (w, h), (-w, h)]


class TopoLoftMember(_TopoConfigBoundModel):
    """A swept ("lofted") member authored as an ordered stack of
    :class:`LoftStation` section profiles — the loft-tool sibling of
    :class:`TopoSpace`.

    Additive to the box world: a procedural model may carry both ``spaces``
    (axis-aligned boxes) and ``loft_members`` (swept members) and they compile
    into one model. Each member decomposes into ``len(included stations) - 1``
    inter-station swept BAND cells via :func:`ada.topology.io.from_section_loft`
    (see :meth:`to_loft_member`), and renders as plates via
    :func:`ada.api.loft.loft_to_part` — see :meth:`_station_poly_loops` for how
    ``INCLUDE`` and ``"intersection"`` stations resolve to that count.

    ``PLACEMENT`` is an optional 4x4 affine (row-major nested list) applied to the
    member — its band solids and its plate profiles — after they are built in the
    member's own frame (mirrored/rotated/translated members, e.g. a floater's
    legs). ``None`` (the default) means identity / world coordinates. ``THICKNESS``
    is the plate thickness; ``SURFACE_ONLY`` marks a member whose plates are the
    only intended geometry (no interior structure) — carried for the viewer/blueprint.

    ``LOFT_AXIS`` (default ``"Z"``) is the spine axis the stations are stacked
    along, applied BEFORE ``PLACEMENT``: stations are always authored with their
    profile-plane offset in their own ``Z`` field, and ``LOFT_AXIS="X"``/``"Y"``
    rotates the whole stack (a rigid rotation, about the member's local origin) so
    it runs along that axis in the member's own frame instead — e.g. a horizontal
    pontoon or brace, so it need not be expressed as PLACEMENT-only geometry.
    A station's own ``TYPE``/``INCLUDE`` and :meth:`_station_poly_loops`'s
    intersection resolution happen in the stations' authored (``LOFT_AXIS="Z"``)
    frame; the axis rotation is the last step before ``PLACEMENT``."""

    SHEET_NAME: ClassVar[str] = "LoftMembers"
    TAB_COLOR: ClassVar[str] = "00B0F0"  # HEX string without '#'

    STRUCTURE_NAME: Annotated[str | None, Field(description="Name of Structure the member belongs to")] = None
    INCLUDE: Annotated[bool, Field(description="Include member in the build")] = True
    NAME: Annotated[str, Field(description="Name of the loft member")]
    STATIONS: Annotated[
        list[LoftStation], Field(min_length=2, description="Ordered section profiles along the spine (>= 2)")
    ]
    PLACEMENT: Annotated[
        list[list[float]] | None,
        Field(description="Optional 4x4 affine (row-major) applied to the member; identity when omitted"),
    ] = None
    LOFT_AXIS: Annotated[
        Literal["X", "Y", "Z"],
        Field(
            description=(
                "Spine axis the authored stations are stacked along, applied before PLACEMENT "
                "(default Z, the stations' own Z field; X/Y rotates the stack to run along that "
                "axis instead, e.g. a horizontal pontoon or brace)"
            )
        ),
    ] = "Z"
    THICKNESS: Annotated[float, Field(description="Plate thickness of the lofted skin")] = 0.01
    SURFACE_ONLY: Annotated[bool, Field(description="Member is a surface skin only (no interior structure)")] = False
    REPRESENTATION: Annotated[
        Literal["SKIN", "FRAME", "JACKET"],
        Field(
            description=(
                "How a structural loft member is built by the ProceduralBuilder: SKIN = plate "
                "skin, FRAME = SteelStru framework (decked/floored), JACKET = open tubular truss "
                "(legs + ring + diagonal braces). SURFACE_ONLY=True forces SKIN regardless."
            )
        ),
    ] = "FRAME"
    EXCLUDE_FACES: Annotated[
        list[str],
        Field(
            default_factory=list,
            description=(
                "Member-relative loft face ids to drop (Phase 3b), e.g. 'bay0:edge2' or "
                "'bay0:cap_lo' — the matching plate is omitted at build. Empty by default."
            ),
            json_schema_extra={"excel": {"codec": "jsonlist"}},
        ),
    ]

    # --- cell-metadata duck-typing (parity with TopoSpace) -----------------
    @property
    def name(self) -> str:
        return self.NAME

    @field_validator("PLACEMENT")
    @classmethod
    def _validate_placement(cls, v):
        if v is None:
            return v
        if len(v) != 4 or any(len(row) != 4 for row in v):
            raise ValueError("PLACEMENT must be a 4x4 matrix (list of 4 rows of 4 floats)")
        return v

    def _placement_matrix(self):
        """The member's placement as a 4x4 numpy array, or ``None`` for identity."""
        if self.PLACEMENT is None:
            return None
        import numpy as np

        return np.asarray(self.PLACEMENT, dtype=float)

    def _included_stations(self) -> list["LoftStation"]:
        """``STATIONS`` with ``INCLUDE=False`` entries dropped, authored order
        preserved — an excluded station is skipped entirely, as if it had never
        been authored."""
        return [st for st in self.STATIONS if st.INCLUDE]

    def _explicit_included_stations(self) -> list["LoftStation"]:
        """:meth:`_included_stations` minus ``"intersection"`` markers — the
        stations that carry their own outline."""
        return [st for st in self._included_stations() if st.TYPE != "intersection"]

    def _force_12pt(self) -> bool:
        """True iff the member's rectangle stack MIXES sharp (CORNER_RADIUS == 0)
        and rounded (CORNER_RADIUS > 0) sections — the loft tool's
        ``LoftCreator._force_12pt_flag`` rule.

        ``BRepOffsetAPI_ThruSections`` needs matching wire vertex counts to
        produce clean ruled faces between profiles; when a member mixes sharp and
        rounded rectangles every rectangle emits 12 points so the edges pair 1:1.
        An all-sharp or all-rounded member is left as-is (4-pt or 12-pt). Excluded
        and intersection stations take no part: they are not themselves built."""
        rects = [
            st
            for st in self._explicit_included_stations()
            if st.TYPE == "rectangle" and st.WIDTH is not None and st.HEIGHT is not None
        ]
        if len(rects) < 2:
            return False
        has_rounded = any((st.CORNER_RADIUS or 0) > 0 for st in rects)
        has_sharp = any((st.CORNER_RADIUS or 0) == 0 for st in rects)
        return has_rounded and has_sharp

    def _interpolated_intersection_loop(
        self,
        station: "LoftStation",
        lo: "LoftStation",
        lo_loop,
        hi: "LoftStation",
        hi_loop,
    ):
        """The closed :class:`~ada.geom.curves.PolyLoop` for an ``"intersection"``
        station, linearly interpolated vertex-by-vertex between its bracketing
        explicit stations' own loops, by its ``Z`` fraction between theirs (so the
        interpolated loop's own ``z`` reproduces ``station.Z`` exactly, for a
        monotone spine)."""
        from ada.geom.curves import PolyLoop
        from ada.geom.points import Point

        if len(lo_loop.polygon) != len(hi_loop.polygon):
            raise ValueError(
                f"TopoLoftMember {self.NAME!r}: intersection station at Z={station.Z} needs its bracketing "
                f"explicit stations ({lo.NAME or lo.Z!r}, {hi.NAME or hi.Z!r}) to produce the same outline "
                f"point count ({len(lo_loop.polygon)} vs {len(hi_loop.polygon)})"
            )
        if hi.Z == lo.Z:
            raise ValueError(
                f"TopoLoftMember {self.NAME!r}: stations bracketing the intersection at Z={station.Z} "
                f"share the same Z ({lo.Z}); cannot interpolate"
            )
        t = (station.Z - lo.Z) / (hi.Z - lo.Z)
        polygon = [
            Point(
                lp.x + t * (hp.x - lp.x),
                lp.y + t * (hp.y - lp.y),
                lp.z + t * (hp.z - lp.z),
            )
            for lp, hp in zip(lo_loop.polygon, hi_loop.polygon)
        ]
        return PolyLoop(polygon=polygon)

    def _rotate_loop_for_axis(self, loop):
        """``loop`` rotated from the stations' authored (``LOFT_AXIS="Z"``) frame
        to the member's ``LOFT_AXIS``, a rigid rotation about the local origin
        applied before ``PLACEMENT``. Identity for the default ``"Z"``."""
        if self.LOFT_AXIS == "Z":
            return loop
        from ada.geom.curves import PolyLoop
        from ada.geom.points import Point

        if self.LOFT_AXIS == "Y":
            # Rotate -90 deg about X: the authored spine (Z) maps onto +Y.
            rotate = lambda x, y, z: (x, z, -y)  # noqa: E731
        else:
            # LOFT_AXIS == "X": rotate +90 deg about Y: the authored spine (Z) maps onto +X.
            rotate = lambda x, y, z: (z, y, -x)  # noqa: E731
        polygon = [Point(*rotate(float(p.x), float(p.y), float(p.z))) for p in loop.polygon]
        return PolyLoop(polygon=polygon)

    def _station_poly_loops(self) -> list:
        """The station profiles as local-frame closed
        :class:`~ada.geom.curves.PolyLoop`\\ s: ``INCLUDE=False`` stations
        skipped, ``"intersection"`` stations resolved by linear interpolation
        between their bracketing explicit stations, the member-level 12-point
        mixing rule applied to the rectangle stations, and finally rotated onto
        ``LOFT_AXIS``. Authored order is preserved; raises if fewer than 2
        included explicit stations remain (nothing to loft, or an intersection
        with no explicit station on one side)."""
        included = self._included_stations()
        explicit_idx = [i for i, st in enumerate(included) if st.TYPE != "intersection"]
        if len(explicit_idx) < 2:
            raise ValueError(
                f"TopoLoftMember {self.NAME!r} needs >= 2 included explicit (non-intersection) "
                f"stations, got {len(explicit_idx)}"
            )

        force_12pt = self._force_12pt()
        loops: list = [None] * len(included)
        for i in explicit_idx:
            loops[i] = included[i].to_poly_loop(force_12pt=force_12pt)

        # Bracket each "intersection" station by Z (as this method's own docstring says), not by
        # its AUTHORED position among `included` -- a station list is not guaranteed sorted by Z
        # (an out-of-order edit, or a doc assembled by another tool), and position alone can pick
        # the wrong neighbour once it diverges from spine order.
        explicit_idx_set = set(explicit_idx)
        explicit_by_z = sorted(explicit_idx, key=lambda j: included[j].Z)
        for i, st in enumerate(included):
            if i in explicit_idx_set:
                continue
            below = None
            above = None
            for j in explicit_by_z:
                if included[j].Z <= st.Z:
                    below = j
                if above is None and included[j].Z >= st.Z:
                    above = j
            if below is None or above is None:
                raise ValueError(
                    f"TopoLoftMember {self.NAME!r}: intersection station at Z={st.Z} needs an included "
                    f"explicit station on both sides to interpolate from"
                )
            if below == above:
                # st.Z lands exactly on an explicit station's own Z (the same station bracketed it
                # on both sides) -- its loop IS the answer, not a "same Z" interpolation failure.
                loops[i] = loops[below]
                continue
            loops[i] = self._interpolated_intersection_loop(
                st, included[below], loops[below], included[above], loops[above]
            )

        return [self._rotate_loop_for_axis(loop) for loop in loops]

    def world_profiles(self) -> list:
        """The station profiles as closed :class:`~ada.geom.curves.PolyLoop`\\ s
        with ``PLACEMENT`` applied — i.e. in the member's placed (world) frame.

        Used by the plate build path (``loft_to_part``), which — unlike the cell
        derivation — has no separate placement step, so the transform is baked
        into the points here."""
        from ada.geom.curves import PolyLoop
        from ada.geom.points import Point

        loops = self._station_poly_loops()
        mat = self._placement_matrix()
        if mat is None:
            return loops
        placed = []
        for loop in loops:
            pts = []
            for p in loop.polygon:
                v = mat @ [float(p.x), float(p.y), float(p.z), 1.0]
                pts.append(Point(float(v[0]), float(v[1]), float(v[2])))
            placed.append(PolyLoop(polygon=pts))
        return placed

    def to_loft_member(self):
        """Build the Phase 1 :class:`ada.topology.io.LoftMember` from the authored
        stations: ordered local-frame profiles + the placement matrix (which
        ``from_section_loft`` applies to the derived band solids)."""
        from ada.topology.io import LoftMember

        profiles = self._station_poly_loops()
        return LoftMember(name=self.NAME, profiles=profiles, placement=self._placement_matrix())


def from_ada_obj(obj: ada.PrimBox) -> TopoSpace | TopoOpening | TopoEquipment:
    topo_obj = obj.metadata.get("PM_TOPO_OBJ", None)
    if topo_obj is not None:
        if isinstance(topo_obj, (TopoSpace, TopoOpening, TopoEquipment)):
            return topo_obj
        else:
            logger.warning(f"Unknown topo object type: {topo_obj}")

    function = obj.metadata["FUNCTION"]
    origin = obj.placement.get_absolute_placement().origin
    p1 = origin + obj.p1.copy()
    p2 = origin + obj.p2.copy()
    size = p2 - p1

    space_options = TopoSpace.get_function_options()
    opening_options = TopoOpening.get_function_options()
    equipment_options = TopoEquipment.get_function_options()

    if function in space_options:
        extra_props = {}
        for key, value in obj.metadata.items():
            if key in ("FUNCTION", "NAME", "AREA"):  # This is a special case
                continue
            if key in TopoSpace.__annotations__:
                extra_props[key] = value

        return TopoSpace(
            NAME=obj.metadata.get("NAME", obj.name),
            FUNCTION=obj.metadata["FUNCTION"],
            AREA=obj.metadata.get("AREA", obj.parent.name),
            X=p1.x,
            Y=p1.y,
            Z=p1.z,
            DX=size.x,
            DY=size.y,
            DZ=size.z,
            **extra_props,
        )
    elif function in opening_options:
        extra_props = {}
        for key, value in obj.metadata.items():
            if key in ("FUNCTION", "NAME"):  # This is a special case
                continue
            if key in TopoOpening.__annotations__:
                extra_props[key] = value

        return TopoOpening(
            NAME=obj.metadata.get("NAME", obj.name),
            FUNCTION=obj.metadata["FUNCTION"],
            USE_GLOBAL_COORDS=True,
            X=p1.x,
            Y=p1.y,
            Z=p1.z,
            DX=size.x,
            DY=size.y,
            DZ=size.z,
            **extra_props,
        )
    elif function in equipment_options:
        extra_props = {}
        for key, value in obj.metadata.items():
            if key in ("FUNCTION", "NAME"):
                continue

            if key in TopoEquipment.__annotations__:
                extra_props[key] = value
        return TopoEquipment(
            NAME=obj.metadata.get("NAME", obj.name),
            FUNCTION=obj.metadata["FUNCTION"],
            X=p1.x,
            Y=p1.y,
            Z=p1.z,
            LX=size.x,
            LY=size.y,
            LZ=size.z,
            **extra_props,
        )
    else:
        raise ValueError(f"Unknown function: {function}")


_func_map: dict[str, TopoSpace | TopoOpening | TopoEquipment] = {}
for base_model in [TopoSpace, TopoOpening, TopoEquipment]:
    options = base_model.get_function_options()
    for option in options:
        _func_map[option] = base_model


def from_ada_meta(metadata: dict):
    """Imports spaces from ada metadata."""
    func = metadata.get("FUNCTION").lower()
    parent_config = metadata.get("_PARENT_CONFIG")

    if func not in _func_map:
        raise ValueError(f"Unknown function: {func}")

    func_obj = _func_map.get(func)
    opts = {}
    for key in func_obj.__annotations__:
        if key.startswith("__"):
            continue
        value = metadata.get(key)
        if value is not None:
            opts[key] = value

    try:
        output_meta_obj = func_obj(**opts)
    except ValidationError as exc:
        errors = exc.errors()
        raise ValueError(errors)

    if parent_config is not None:
        output_meta_obj.parent_config = parent_config

    return output_meta_obj


# The procedural doc's lists and the entity each one's rows are, for `entity_field_help`.
# Structures are not a doc list of their own (they are the doc's groups), but their help is
# keyed "structures" all the same, as an engine's `field_help` keys them.
_FIELD_HELP_ENTITIES: dict[str, type[BaseModel]] = {
    "spaces": TopoSpace,
    "equipments": TopoEquipment,
    "openings": TopoOpening,
    "structures": TopoStructure,
}

# Columns that are not one value a user types: carried, never shown as a field.
_FIELD_HELP_SKIP = {"METADATA", "PORTS"}


def entity_field_help() -> dict[str, dict[str, str]]:
    """Each doc list's columns and what they mean: ``{list: {COLUMN: text}}``, from the entities'
    field descriptions. The viewer shows them as the help of the builder's fields, where an
    engine gives no ``field_help`` of its own (see
    :func:`ada.topo_model.engine_catalog.register_procedural_engine_capabilities`), and under
    an engine's text for the columns it leaves out. Plain text; a column without a description
    is left out.

    Each entity's ``UI_LABELS`` rides along as a SIBLING key, ``"<list>.labels"`` (e.g.
    ``"spaces.labels"`` beside ``"spaces"``) rather than a new field on this dict's shape: an
    installed server's ``clean_field_help`` only keeps values that are ``{str: {str: str}}``, and
    ``.labels`` already is one, so it passes through unchanged. A column whose ``UI_LABELS`` entry
    is stale (renamed/removed since) is dropped rather than shipped as a label for a field that no
    longer exists."""
    out: dict[str, dict[str, str]] = {}
    for key, entity in _FIELD_HELP_ENTITIES.items():
        rows = {
            name: field.description.strip()
            for name, field in entity.model_fields.items()
            if name not in _FIELD_HELP_SKIP and field.description and field.description.strip()
        }
        if rows:
            out[key] = rows
        labels = {
            column: label
            for column, label in getattr(entity, "UI_LABELS", {}).items()
            if column in entity.model_fields and label and label.strip()
        }
        if labels:
            out[f"{key}.labels"] = labels
    return out
