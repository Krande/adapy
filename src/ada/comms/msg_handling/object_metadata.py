"""Per-object metadata registered in a viewer scene for the selected-object panel.

The frontend renders typed Properties for clicked beams and plates (section profile, material
elastics, thickness). This module fills ``SceneBackend.object_meta`` at file-load time and answers
``mesh_info_callback`` at click time. The dicts themselves are made by ``ada.api.object_metadata``
(re-exported here), which the model and FEM layers use without importing this package.
"""

from __future__ import annotations

import pathlib
from typing import TYPE_CHECKING

from ada.api.object_metadata import (  # noqa: F401 - re-exported, the dicts moved to the model layer
    beam_axis,
    beam_metadata,
    curved_plate_metadata,
    material_to_dict,
    outline_box_dims,
    outline_rectangle,
    plate_metadata,
    section_to_dict,
    shape_metadata,
)
from ada.config import logger

if TYPE_CHECKING:
    from ada.api.spatial import Assembly
    from ada.comms.fb_wrap_model_gen import FileObjectDC
    from ada.comms.wsock.scene_model import SceneBackend


def _register_beam(scene: SceneBackend, file_name: str, beam) -> None:
    name = getattr(beam, "name", None)
    if not name:
        return
    file_meta = scene.object_meta.setdefault(file_name, {})
    file_meta[name] = beam_metadata(
        name=name,
        section=getattr(beam, "section", None),
        material=getattr(beam, "material", None),
        beam=beam,
    )


def _register_plate(scene: SceneBackend, file_name: str, plate) -> None:
    name = getattr(plate, "name", None)
    if not name:
        return
    file_meta = scene.object_meta.setdefault(file_name, {})
    file_meta[name] = plate_metadata(
        name=name,
        thickness=getattr(plate, "t", None),
        material=getattr(plate, "material", None),
    )


def _register_curved_plate(scene: SceneBackend, file_name: str, plate) -> None:
    name = getattr(plate, "name", None)
    if not name:
        return
    file_meta = scene.object_meta.setdefault(file_name, {})
    file_meta[name] = curved_plate_metadata(
        name=name,
        thickness=getattr(plate, "t", None),
        material=getattr(plate, "material", None),
    )


def build_object_meta_from_assembly(
    scene: SceneBackend,
    file_name: str,
    assembly: Assembly,
    *,
    cad_side: bool,
) -> None:
    """Populate ``scene.object_meta[file_name]`` from an in-memory Assembly.

    ``cad_side=True`` for IFC / native CAD loads — walks
    ``assembly.get_all_physical_objects`` and registers Beam/Plate entries.
    ``cad_side=False`` for FEA loads — walks the FEM and registers one
    entry per element with the section / material data from its FemSection.

    The CAD↔FEA linkage that used to live here is now resolved on the
    frontend via the ``ADA_EXT_data`` extension's ``assembly_guid`` and
    ``parent_object_guid`` fields. This index only carries the
    per-object Properties payload."""
    # Reset this file's slice so reloads don't leave stale entries.
    scene.object_meta[file_name] = {}

    if cad_side:
        _build_cad_index(scene, file_name, assembly)
    else:
        _build_fea_index(scene, file_name, assembly)


def _build_cad_index(scene: SceneBackend, file_name: str, assembly: Assembly) -> None:
    from ada import Beam, Plate, PlateCurved

    # ``get_all_physical_objects`` already walks every subpart, so we
    # don't iterate ``parts`` ourselves — that would visit each Beam /
    # Plate N times for an N-part assembly. PlateCurved is a sibling of
    # Plate (not a subclass), so it needs its own branch or it'd get no
    # Info-panel metadata.
    for obj in assembly.get_all_physical_objects():
        if isinstance(obj, Beam):
            _register_beam(scene, file_name, obj)
        elif isinstance(obj, PlateCurved):
            _register_curved_plate(scene, file_name, obj)
        elif isinstance(obj, Plate):
            _register_plate(scene, file_name, obj)


def _build_fea_index(scene: SceneBackend, file_name: str, assembly: Assembly) -> None:
    """Walk every FemSection and register one entry per element.

    Element naming matches what the GLB exporter emits for FEA scenes
    (``Li{elem.id}`` for line elements, ``EL{elem.id}`` for shell/solid faces
    — see ``ada/fem/results/common.py:292-303`` and
    ``ada/visit/gltf/graph.py``). If the GLB pipeline ever changes these
    prefixes, mirror the change here."""
    fems = [assembly.fem] if assembly.fem is not None else []
    for part in assembly.get_all_parts_in_assembly(True):
        if part.fem is not None and part.fem is not assembly.fem:
            fems.append(part.fem)

    for fem in fems:
        for fem_sec in getattr(fem, "sections", []):
            elset = getattr(fem_sec, "elset", None)
            members = getattr(elset, "members", []) if elset is not None else []
            is_line = fem_sec.section is not None
            is_shell = getattr(fem_sec, "thickness", None) is not None
            for elem in members:
                node_name = _fem_elem_node_name(elem, is_line)
                if node_name is None:
                    continue
                file_meta = scene.object_meta.setdefault(file_name, {})
                if is_line:
                    file_meta[node_name] = beam_metadata(
                        name=node_name,
                        section=fem_sec.section,
                        material=fem_sec.material,
                    )
                elif is_shell:
                    file_meta[node_name] = plate_metadata(
                        name=node_name,
                        thickness=fem_sec.thickness,
                        material=fem_sec.material,
                    )
                # Solid / connector / unknown — skip silently.


def _fem_elem_node_name(elem, is_line: bool) -> str | None:
    elem_id = getattr(elem, "id", None)
    if elem_id is None:
        return None
    prefix = "Li" if is_line else "EL"
    return f"{prefix}{int(elem_id)}"


def populate_for_file_object(scene: SceneBackend, file_object: FileObjectDC) -> None:
    """Lazy-load entry point called after the viewer pulls a file into the
    scene. Reads the file, builds an in-memory Assembly, populates the index.

    Errors are logged and swallowed — a missing metadata index degrades to
    "No metadata available" in the panel; it must not break the click path.
    """
    if file_object is None or file_object.filepath is None:
        return
    file_name = file_object.name
    if file_name in scene.object_meta and scene.object_meta[file_name]:
        return  # already built
    fp = pathlib.Path(file_object.filepath)
    try:
        suffix = fp.suffix.lower()
        if suffix == ".ifc":
            _populate_ifc(scene, file_name, fp)
        elif suffix in {".sif", ".sin", ".fem", ".inp", ".bdf"}:
            _populate_fem(scene, file_name, fp, suffix)
        # GLB-only files have no source Assembly to walk; skip.
    except Exception as exc:  # noqa: BLE001 — metadata is non-critical
        logger.warning(f"object_metadata: failed to populate index for {file_name}: {exc}")


def _populate_ifc(scene: SceneBackend, file_name: str, fp: pathlib.Path) -> None:
    import ada

    assembly = ada.from_ifc(fp)
    build_object_meta_from_assembly(scene, file_name, assembly, cad_side=True)


def _populate_fem(scene: SceneBackend, file_name: str, fp: pathlib.Path, suffix: str) -> None:
    import ada

    assembly = ada.from_fem(fp)
    build_object_meta_from_assembly(scene, file_name, assembly, cad_side=False)


__all__ = [
    "section_to_dict",
    "material_to_dict",
    "beam_metadata",
    "curved_plate_metadata",
    "plate_metadata",
    "shape_metadata",
    "build_object_meta_from_assembly",
    "populate_for_file_object",
]
