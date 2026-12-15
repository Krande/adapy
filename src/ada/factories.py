"""Top-level ``from_*`` factory functions (kept out of ``ada/__init__.py`` for readability).

Re-exported from ``ada`` so the public API is unchanged: ``ada.from_step(...)`` still works.

Each Assembly-returning factory accepts an optional ``cad_config`` (``ada.cad.CadConfig``) that is
attached to the returned assembly, so a downstream conversion (e.g.
``stream_step_to_glb(..., cad_config=asm.cad_config)``) uses the chosen tessellation path.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
from typing import TYPE_CHECKING, Literal

from ada.api.primitives import Shape
from ada.api.spatial import Assembly, Part
from ada.base.units import Units
from ada.config import logger

if TYPE_CHECKING:
    from collections.abc import Iterator

    import ifcopenshell

    from ada.cad import CadConfig
    from ada.fem.formats.sesam.results.read_cc import CCData
    from ada.fem.results.common import FEAResult
    from ada.geom import Geometry


def from_pickle(pickle_file: str | os.PathLike) -> Assembly:
    """Load an Assembly previously written with :meth:`Assembly.to_pickle`.

    Round-trips the parametric model so a source parsed once can be reused for many exports
    without re-reading/re-parsing it. Each call returns a fresh deep copy (downstream mutation
    of one export can't leak into another)."""
    import pickle

    with open(pathlib.Path(pickle_file), "rb") as f:
        obj = pickle.load(f)
    if not isinstance(obj, Assembly):
        raise TypeError(f"from_pickle: expected an Assembly, got {type(obj).__name__}")
    return obj


def from_ifc(
    ifc_file: os.PathLike | ifcopenshell.file,
    units=Units.M,
    name="Ada",
    cad_config: "CadConfig | None" = None,
    reader: Literal["ifcopenshell", "native"] | None = None,
) -> Assembly:
    """Create an Assembly object from an IFC file.

    ``reader="native"`` uses adacpp's pure-C++ IFC reader (no ifcopenshell/OCC) to build a
    geometry-shapes tree — pairs with ``Assembly.to_ifc(writer="native")`` for a fully native
    round-trip. Default (``ifcopenshell``) is the full typed reader (Beam/Plate/Pipe/...).
    """
    if isinstance(ifc_file, (os.PathLike, str)):
        ifc_file = pathlib.Path(ifc_file).resolve().absolute()
        logger.info(f'Reading "{ifc_file.name}"')
    else:
        logger.info("Reading IFC file object")

    a = Assembly(units=units, name=name, cad_config=cad_config)
    a.read_ifc(ifc_file, reader=reader)
    return a


def from_step(
    step_file: str | pathlib.Path,
    source_units: Units | Literal["m", "mm"] | None = None,
    cad_config: "CadConfig | None" = None,
    name: str | None = None,
    scale: float | None = None,
    transform=None,
    rotate=None,
    colour=None,
    opacity: float = 1.0,
    include_shells: bool = False,
    reader: Literal["occ", "stream", "auto", "tolerant", "native", "kernel_free"] | None = None,
    product_tree: bool = False,
) -> Assembly:
    """Create an Assembly object from a STEP file.

    The read path defaults to ``cad_config.step_reader`` (``StepReader.AUTO`` out of the box:
    constant-memory streaming with an OCC fallback for out-of-scope files — the most
    memory-efficient + robust choice). Pass a ``cad_config`` with a different ``step_reader`` to
    override, or set ``reader=`` to force one for this call. ``product_tree=True`` reconstructs the
    STEP assembly tree as nested Parts (default: a flat list of Shapes).

    Lengths come out in the Assembly's units (metres): ``source_units=None`` (default) reads the
    file's declared ``LENGTH_UNIT`` (metre, millimetre, inch, ...) on every ``reader`` path. An
    explicit ``source_units`` overrides the file -- its coordinates are taken to be in that unit
    whatever the file declares.
    """
    a = Assembly(cad_config=cad_config)
    a.read_step_file(
        step_file,
        name=name,
        scale=scale,
        transform=transform,
        rotate=rotate,
        colour=colour,
        opacity=opacity,
        source_units=source_units,
        include_shells=include_shells,
        reader=reader,
        product_tree=product_tree,
    )
    return a


def iter_from_step(
    step_file: str | pathlib.Path,
    *,
    reader: Literal["auto", "native", "stream", "tolerant"] = "auto",
    to_metres: bool = False,
) -> Iterator[Geometry]:
    """Stream a STEP file solid-by-solid as ``ada.geom.Geometry`` — bounded memory,
    one solid resident at a time. The streaming counterpart to :func:`from_step`
    (which materialises the whole Assembly): the per-solid foundation the kernel-free
    exporters (STEP→IFC/STEP/OBJ/STL) and the cross-format validation pass build on,
    so a multi-GB assembly never has to fit in memory.

    Each yielded ``Geometry`` carries ``id``, ``geometry`` (analytic ``ada.geom``),
    ``color``, ``transforms`` (per-instance world matrices) and ``instance_paths``
    (the STEP product/assembly breadcrumb, root-first).

    ``reader`` selects the parse path:

    * ``"auto"`` (default) — the native adacpp C++ NGEOM parser when it decodes
      cleanly, else the pure-Python stream reader for that file (lossless fallback).
    * ``"native"`` — force the adacpp C++ parser (raises if it is unavailable).
    * ``"stream"`` — the pure-Python streaming parser (bottom-up, constant memory).
    * ``"tolerant"`` — pure-Python, skipping unsupported solids instead of raising.

    An unknown ``reader``, or ``"native"`` without the adacpp entry point, raises here, at the
    call, not on the first ``next()``.

    Units: by default each ``Geometry`` (body and ``transforms``) is in the file's OWN length unit,
    as written -- the streaming exporters scale it themselves (by
    ``ada.cadit.step.read.stream_reader.detect_step_length_unit_scale``, metres per file unit).
    ``to_metres=True`` yields every solid scaled to metres instead (costs a tree copy per solid).
    """
    solids = _iter_from_step(step_file, reader)
    if not to_metres:
        return solids
    from ada.cadit.step.read.stream_reader import detect_step_length_unit_scale

    scale = float(detect_step_length_unit_scale(step_file))
    if scale == 1.0:
        return solids
    from ada.geom.scaling import scale_geometry

    return (scale_geometry(g, scale) for g in solids)


def _iter_from_step(step_file, reader) -> Iterator[Geometry]:
    if reader == "auto":
        from ada.cadit.step.write._solid_source import read_solids

        return read_solids(step_file)
    if reader == "native":
        from ada.cadit.step.read.native_reader import (
            native_adacpp_step_available,
            native_stream_read_step,
        )

        if not native_adacpp_step_available():
            raise RuntimeError("reader='native' requires the adacpp stream_step_to_ngeom entry point")
        return native_stream_read_step(step_file)
    if reader in ("stream", "tolerant"):
        from ada.cadit.step.read.stream_reader import stream_read_step

        return stream_read_step(step_file, local_pool=(reader == "stream"), tolerant=(reader == "tolerant"))
    raise ValueError(f"unknown reader {reader!r}; expected auto|native|stream|tolerant")


def from_acis(
    sat_file: str | pathlib.Path,
    source_units=Units.M,
    split: bool = False,
    limit: int = None,
    cad_config: "CadConfig | None" = None,
) -> Assembly:
    """
    Create an Assembly object from an ACIS SAT file.

    Args:
        sat_file: Path to ACIS SAT file
        source_units: Units of the SAT file
        split: If True, split shells into individual AdvancedFace objects
        limit: Limit the number of geometries to export (useful for debugging)
        cad_config: Optional CAD/tessellation config attached to the returned assembly

    Returns:
        Assembly object with parsed geometry
    """
    from ada.cadit.sat.parser import AcisSatParser, AcisToAdaConverter
    from ada.geom import Geometry

    # Parse the SAT file
    parser = AcisSatParser(sat_file)
    parser.parse()

    # Convert to adapy geometry using body-based organization
    converter = AcisToAdaConverter(parser)
    bodies = converter.convert_all_bodies()

    # Create assembly
    a = Assembly(units=source_units, name="ACIS_Import", cad_config=cad_config)

    # Create a part for each body
    for body_idx, (body_name, geometries) in enumerate(bodies):
        if not geometries:
            logger.debug(f"Skipping body {body_name} - no geometries")
            continue

        # Apply limit if specified
        if limit is not None and limit > 0:
            geometries = geometries[:limit]
            logger.info(f"Limiting body {body_name} to {len(geometries)} geometries (limit={limit})")

        # Suffix part name in split mode to indicate faces
        part = Part(body_name if not split else f"{body_name}_faces")

        # When split is False: add each shell/face geometry as-is (one shape per geometry)
        # When split is True: decompose shells into individual AdvancedFace shapes
        shape_count = 0
        if not split:
            for i, geom in enumerate(geometries):
                logger.debug(f"Body {body_name}: geometry {i} type={type(geom).__name__}")
                shape = Shape(f"shape{i}", Geometry(i, geom))
                part.add_shape(shape)
                shape_count += 1
        else:
            import ada.geom.surfaces as geo_su

            for i, geom in enumerate(geometries):
                logger.debug(f"[split] Body {body_name}: geometry {i} type={type(geom).__name__}")
                # If geometry is a ClosedShell/OpenShell, split into faces
                if isinstance(geom, (geo_su.ClosedShell, geo_su.OpenShell)):
                    faces = getattr(geom, "cfs_faces", [])

                    # Apply limit to faces if specified
                    if limit is not None and limit > 0:
                        remaining_limit = limit - shape_count
                        if remaining_limit <= 0:
                            break
                        faces = faces[:remaining_limit]

                    for j, face in enumerate(faces):
                        # face is expected to be geo_su.AdvancedFace
                        shape = Shape(f"face_{i}_{j}", Geometry(j, face))
                        part.add_shape(shape)
                        shape_count += 1

                        # Check if we hit the limit
                        if limit is not None and shape_count >= limit:
                            break
                elif isinstance(geom, geo_su.AdvancedFace):
                    shape = Shape(f"face_{i}", Geometry(i, geom))
                    part.add_shape(shape)
                    shape_count += 1
                else:
                    # Fallback: keep as one shape
                    shape = Shape(f"shape_{i}", Geometry(i, geom))
                    part.add_shape(shape)
                    shape_count += 1

                # Check if we hit the limit
                if limit is not None and shape_count >= limit:
                    break

        logger.info(f"Added part '{part.name}' with {shape_count} shape(s) ({'split' if split else 'grouped'} mode)")

        a.add_part(part)

    # Wire (sectionless) bodies — beam centerlines / construction wireframes ACIS stores with no
    # bounding face. The face-based body loop above drops them (empty geometries → skipped), which
    # left wire-only SAT files (e.g. a single Sesam beam) rendering as an empty scene. A wire has
    # no surface and no section, so it is NOT a Beam — it is a Shape carrying a curve Geometry, which
    # glTF renders as line geometry. No geometry left behind, nothing fabricated.
    from ada.visit.colors import Color

    n_wire = 0
    for body_name, wire_geoms in converter.convert_all_wire_bodies():
        part = a.parts.get(body_name)
        if part is None:
            part = Part(body_name)
            a.add_part(part)
        for i, geom in enumerate(wire_geoms):
            # A colour is required for the glTF line material (the line store has no default); it
            # must live on the Geometry — that's what the tessellator reads for the line material.
            gray = Color.from_str("gray")
            part.add_shape(Shape(f"wire{i}", Geometry(i, geom, color=gray), color=gray))
            n_wire += 1
    if n_wire:
        logger.info(f"Imported {n_wire} wire/line shape(s) from sectionless bodies in ACIS SAT file")

    logger.info(f"Imported {len(bodies)} bodies from ACIS SAT file")

    return a


def from_fem(
    fem_file: str | list | pathlib.Path,
    fem_format: str | list = None,
    name: str | list = None,
    source_units=Units.M,
    fem_converter="default",
    create_concept_objects=False,
    convert_skip_plates=False,
    convert_skip_beams=False,
    cad_config: "CadConfig | None" = None,
    report_file: str | pathlib.Path | None = None,
) -> Assembly:
    """Create an Assembly object from a FEM file.

    :param report_file: Write what the reader could not carry into the model -- keywords it has
        no reader for, references it could not resolve, constructs it left out -- to this path
        as a JSON conversion report (``ada.fem.formats.conversion_report``). Always written,
        also when nothing was lost.
    """
    from ada.fem.formats import conversion_report

    files = fem_file if isinstance(fem_file, list) else [fem_file]
    with conversion_report.to_file(
        report_file, input=[str(pathlib.Path(f).resolve()) for f in files], from_format=fem_format
    ):
        return _from_fem(
            fem_file,
            fem_format,
            name,
            source_units,
            fem_converter,
            create_concept_objects,
            convert_skip_plates,
            convert_skip_beams,
            cad_config,
        )


def _from_fem(
    fem_file,
    fem_format,
    name,
    source_units,
    fem_converter,
    create_concept_objects,
    convert_skip_plates,
    convert_skip_beams,
    cad_config,
) -> Assembly:
    a = Assembly(units=source_units, cad_config=cad_config)
    if isinstance(fem_file, (str, os.PathLike)):
        a.read_fem(fem_file, fem_format, name, fem_converter=fem_converter)
    elif isinstance(fem_file, list):
        for i, f in enumerate(fem_file):
            fem_format_in = fem_format if fem_format is None else fem_format[i]
            name_in = name if name is None else name[i]
            a.read_fem(f, fem_format_in, name_in, fem_converter=fem_converter)
    else:
        raise ValueError(f'fem_file must be a path or a list of paths. Passed type was "{type(fem_file)}"')

    if create_concept_objects:
        a.create_objects_from_fem(skip_beams=convert_skip_beams, skip_plates=convert_skip_plates)

    return a


def from_fem_res(
    fem_file: str | pathlib.Path,
    fem_format: str = None,
    super_element=None,
    field_cache: bool | str | pathlib.Path | None = None,
    lazy: bool = False,
) -> FEAResult:
    """Read an FEA result file.

    ``lazy``: read the cases one at a time instead of every one up front, the same way from every format it
    knows (a Sesam ``.SIN``, a Code_Aster ``.rmed`` of a run adapy wrote): the result has the mesh, the model data
    a structural check reads beside it (``Mesh.thickness``, ``element_frames``, ``result_points``,
    ``section_kinds``, ``concept_names``, ``restrained_nodes``, ``eccentricities``) and ``FEAResult.cases``, whose
    ``iter_steps`` reads the stored cases as the role fields of ``ada.fem.results.field_data.FieldRole``, in one
    layout and convention whichever solver wrote them. ``results`` is empty.

    ``super_element`` (Sesam ``.SIN``): a superelement assembly reads whole by default, every
    superelement placed and merged. Limit it with one superelement (``"SEL12.IND1"``, ``12``,
    ``(12, 1)``), read on its own with its own numbering, or a list of them, e.g.
    ``["SEL10.IND1", "SEL12.IND1"]``, merged like the whole assembly.

    ``field_cache``: keep the field values in a memory-mapped temporary file rather than in
    memory, for results larger than you want resident; a directory puts the file there.
    None reads ``ADA_FEM_RES_CACHE`` (``1`` turns it on). The values are the same bytes.
    """
    if lazy:
        from ada.fem.results.open_result import open_result

        options = {"super_element": super_element} if super_element is not None else {}
        return open_result(fem_file, **options)

    from ada.fem.formats.postprocess import postprocess

    return postprocess(fem_file, fem_format, super_element=super_element, field_cache=field_cache)


def from_sesam_cc(fem_file: str | pathlib.Path) -> dict[str, CCData]:
    from ada.fem.formats.sesam.results.read_cc import read_cc_file

    return read_cc_file(fem_file)


def from_genie_xml(
    xml_path,
    ifc_schema="IFC4",
    name: str = None,
    extract_joints=False,
    cad_config: "CadConfig | None" = None,
    build_topology_store: bool = False,
) -> Assembly:
    """Create an Assembly object from a Genie XML file.

    A ``.gnx`` workspace is accepted too, and handed to :func:`from_gnx`.

    With ``build_topology_store`` the source ACIS body is also read into a neutral
    :class:`~ada.geom.brep.BRepStore` and attached, so a subsequent
    ``to_genie_xml(embed_sat=True)`` re-exports the exact source topology (1 lump,
    every shared edge) instead of re-welding the plate outlines — which keeps every
    beam referenced and avoids Genie re-imprinting on import. Off by default (it
    reads the SAT a second time).
    """
    from ada.cadit.gxml.store import GxmlStore

    if str(xml_path).lower().endswith(".gnx"):
        # A path can reach here from the CLI or the REST registry without anyone having
        # looked at it, so a workspace is still accepted by extension. from_gnx is the
        # name to use when you know what you have.
        return from_gnx(
            xml_path,
            ifc_schema=ifc_schema,
            name=name,
            extract_joints=extract_joints,
            cad_config=cad_config,
            build_topology_store=build_topology_store,
        )

    return _genie_assembly(
        GxmlStore(xml_path),
        ifc_schema=ifc_schema,
        name=name,
        extract_joints=extract_joints,
        cad_config=cad_config,
        build_topology_store=build_topology_store,
    )


def from_gnx(
    gnx_path,
    ifc_schema="IFC4",
    name: str = None,
    extract_joints=False,
    cad_config: "CadConfig | None" = None,
    build_topology_store: bool = False,
) -> Assembly:
    """Create an Assembly object from a Genie workspace file (``.gnx``).

    The mirror of :meth:`ada.Assembly.to_gnx`, and the arguments are
    :func:`from_genie_xml`'s because a workspace *is* a concept XML: the same
    ``DNV_structure_concept_protocol`` document zipped together with its ACIS body as a
    separate member. It is unpacked into a self-contained XML (the body embedded back
    in) in a temporary directory and read from there.

    That temporary directory is the reason this is a function rather than two lines at
    the call site: the SAT the reader writes beside the unpacked XML — the one
    ``build_topology_store`` reads a second time — exists only while the directory does.
    Everything that touches it happens inside the ``with``.
    """
    import tempfile

    from ada.cadit.gxml.store import GxmlStore
    from ada.cadit.gxml.write.write_gnx import genie_xml_from_gnx

    gnx_path = pathlib.Path(gnx_path)
    with tempfile.TemporaryDirectory() as td:
        unpacked = genie_xml_from_gnx(gnx_path, pathlib.Path(td) / (gnx_path.stem + ".xml"))
        return _genie_assembly(
            GxmlStore(unpacked),
            ifc_schema=ifc_schema,
            name=name,
            extract_joints=extract_joints,
            cad_config=cad_config,
            build_topology_store=build_topology_store,
        )


def _genie_assembly(
    gxml,
    ifc_schema: str,
    name: str | None,
    extract_joints: bool,
    cad_config: "CadConfig | None",
    build_topology_store: bool,
) -> Assembly:
    """Turn a read :class:`~ada.cadit.gxml.store.GxmlStore` into an Assembly.

    Shared by :func:`from_genie_xml` and :func:`from_gnx`, and the reason it exists is the
    second one: every read of the store's SAT file must happen while that file is still
    there, so the whole tail lives in one place a caller can put inside a ``with``.
    """
    p = gxml.to_part(extract_joints=extract_joints)
    name = name if name is not None else p.name
    a = Assembly(name=name, schema=ifc_schema, cad_config=cad_config) / p
    if build_topology_store:
        from ada.cadit.sat.read.to_brep import sat_store_to_brep

        if len(gxml.sat_factory.sat_store.sat_records) == 0:
            gxml.sat_factory.load_sat_data_from_file()
        store = sat_store_to_brep(gxml.sat_factory.sat_store)
        a._topology_store = store
        p._topology_store = store
    return a


def dexpi_to_procedural(
    path: str | pathlib.Path,
    *,
    flavour: str | None = None,
    definitions=None,
    layout=None,
    base_doc: dict | None = None,
    inline_components: Literal["metadata", "equipment"] = "metadata",
) -> tuple[dict, dict]:
    """Read a DEXPI P&ID and return ``(procedural document, equipment catalog)``.

    The useful seam under :func:`from_dexpi`: the document is the compiler's own commit format, so
    it feeds ``ProceduralBuilder.from_dict`` or ``to_excel`` for inspection and hand-editing before
    anything is built, and the catalog's ``.get`` is already a valid ``equipment_resolver``. See
    :func:`ada.cadit.dexpi.read.to_procedural.dexpi_to_procedural_doc` for the arguments.
    """
    from ada.cadit.dexpi.read.to_procedural import dexpi_to_procedural_doc
    from ada.cadit.dexpi.store import read_dexpi

    return dexpi_to_procedural_doc(
        read_dexpi(path, flavour=flavour),
        definitions=definitions,
        layout=layout,
        base_doc=base_doc,
        inline_components=inline_components,
    )


def from_dexpi(
    path: str | pathlib.Path,
    *,
    spec=None,
    name: str | None = None,
    flavour: str | None = None,
    definitions=None,
    inline_components: Literal["metadata", "equipment"] = "metadata",
    strict: bool = False,
    cad_config: "CadConfig | None" = None,
) -> Assembly:
    """Build a 3D model from a DEXPI P&ID -- either flavour, sniffed from the root tag.

    The one-call path, and a composition of two steps you can take separately:
    :meth:`ada.SystemModel.from_dexpi` reads the P&ID into the adapy-native model of the plant, and
    :meth:`~ada.api.systems.model.SystemModel.to_assembly` builds it. Reach for the two-step form to
    look at what the P&ID resolved to before committing to a build, to vary the build rules without
    re-reading, or to write the model back out:

    .. code-block:: python

        model = ada.SystemModel.from_dexpi("unit.xml")
        print(sorted(eq.name for eq in model.equipment))
        assembly = model.to_assembly(ProceduralBuildSpec(layout=LayoutRules(deck_height=5.0)))
        model.to_dexpi("out.xml")

    ``spec`` is the :class:`~ada.topo_model.build_spec.ProceduralBuildSpec` -- deck bounds, design
    ruleset, whether to route, whether to feed routing failures back into the layout.
    ``definitions`` and ``inline_components`` are *read* arguments: they decide what the P&ID
    resolves to and what exists, not where any of it stands.

    **The layout is generated, not designed.** Shelf packing on physical size has no process sense
    whatsoever: a pump can land at the far end of a deck from the vessel it feeds. Expect to move
    things, and note that DEXPI's own 2D coordinates are drawing millimetres, never plant
    coordinates.

    ``cad_config`` is attached to the returned assembly, as for every other factory.
    """
    from ada.api.systems.model import SystemModel

    model = SystemModel.from_dexpi(
        path,
        name=name,
        flavour=flavour,
        definitions=definitions,
        inline_components=inline_components,
        strict=strict,
    )
    assembly = model.to_assembly(spec)
    if cad_config is not None:
        assembly.cad_config = cad_config
    return assembly


@contextlib.contextmanager
def _dexpi_build_warnings():
    """Collect the warnings the procedural compiler drops systems with.

    ``_wire_systems`` and ``run_design(skip_failed=True)`` both report a lost run with nothing but
    ``logger.warning``, which is right for a compiler and useless to someone who asked for their
    P&ID. adapy's logger does not propagate to the root, so this attaches to it directly rather
    than going through ``logging.capture``.
    """
    import logging

    records: list[logging.LogRecord] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    ada_logger = logging.getLogger("ada")
    handler = _Collector(level=logging.WARNING)
    previous = ada_logger.level
    ada_logger.addHandler(handler)
    if previous > logging.WARNING or previous == logging.NOTSET:
        ada_logger.setLevel(logging.WARNING)
    try:
        yield records
    finally:
        ada_logger.removeHandler(handler)
        ada_logger.setLevel(previous)


def _collect_build_issues(assembly: Assembly, doc: dict, records, report) -> None:
    """Record every system that asked for geometry and did not get it.

    Presence of geometry is the check, not the log line: a run is in the model or it is not, and
    that survives any rewording of the compiler's warnings. The captured warnings only supply the
    *reason*, and a system with no matching warning still gets an entry.
    """
    routed: set[str] = set()
    for part in assembly.get_all_parts_in_assembly(include_self=True):
        if part.name != "Systems":
            continue
        for obj in part.get_all_physical_objects():
            routed.add(str(obj.name).rsplit("_route", 1)[0])

    reasons: dict[str, str] = {}
    for record in records:
        message = str(record.msg)
        if "skipping system" not in message and "skipping geometry for system" not in message:
            continue
        args = record.args if isinstance(record.args, tuple) else (record.args,)
        if not args:
            continue
        reasons.setdefault(str(args[0]), str(args[-1]) if len(args) > 1 else "no route found")

    for spec in doc.get("systems") or []:
        system_name = spec.get("NAME")
        if system_name in routed:
            continue
        stage = "wiring" if system_name in reasons and "unknown" in reasons[system_name] else "routing"
        report.add("system", system_name, stage, reasons.get(system_name, "no routed geometry was produced"))


def _dexpi_schematic_assembly(name: str, doc: dict, catalog: dict) -> Assembly:
    """The schematic-only assembly: placed equipment with their ports, and unrouted systems.

    No structure, no grid, no routing -- the model a write-back path needs, and the fastest way to
    look at what a P&ID resolved to before committing to a 3D build.
    """
    from ada.api.spatial.equipment import Equipment
    from ada.topo_model.compile import (
        _equipment_to_object,
        _wire_systems,
        equipment_space_offset,
    )
    from ada.topology.entities import TopoEquipment, TopoSpace

    spaces = {row["NAME"]: TopoSpace(**_strip_none(row)) for row in doc.get("spaces") or []}
    objects = []
    for row in doc.get("equipments") or []:
        entity = TopoEquipment(**_strip_none(row))
        offset = equipment_space_offset(entity, spaces.get(entity.SPACE_NAME))
        objects.append(_equipment_to_object(entity, catalog.get, offset))

    a = Assembly(name=name) / (Part("Equipment") / objects)
    equipment_map = {obj.name: obj for obj in objects if isinstance(obj, Equipment)}
    a.systems.extend(_wire_systems(doc.get("systems") or [], equipment_map))
    return a


def _strip_none(row: dict) -> dict:
    """Drop explicit nulls before ``Topo*(**row)`` -- a field typed ``float`` with a ``None``
    default accepts the default but rejects ``None`` as an argument (mirrors
    ``ada.topo_model.builder._strip_none``)."""
    return {k: v for k, v in row.items() if v is not None}
