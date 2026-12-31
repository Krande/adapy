"""Guard: only the adapters import a CAD kernel.

CAD work goes through ``ada.cad``, so that a kernel can be replaced by writing an adapter. Every
import of a kernel outside the adapters, inside a function or under ``TYPE_CHECKING`` too, ties a
module to that kernel. So does importing the OCC adapter package (``ada.occ``) past ``ada.cad``, and
``to_occ_shape``, which hands out the kernel's own shape.

The places that do so today are counted below, by file. The counts only go down: a new import fails,
and so does an entry whose file has fewer than it says. A number that has to go up is named, with its
reason, in the pull request. ``CALCULATION_IMPORTS`` lists the few that may stay, and why. The test
can't see a module name held in a variable, nor one import swapped for another in the same file.
"""

from __future__ import annotations

import ast
import functools
import pathlib

import pytest

import ada

pytestmark = pytest.mark.source_check

KERNELS = ("OCC", "OCP", "adacpp")
TO_OCC_SHAPE = "ada.cad.to_occ_shape"

#: The adapters: the files that may import a kernel.
ADAPTERS = ("cad/adacpp_backend.py", "occ/")

#: Loads the adapters, so it may import ``ada.occ``.
ADAPTER_LOADERS = ("cad/", "occ/")

#: Imports that stay: these files use adacpp to compare finished triangles, or lines and numbers. No
#: geometry is built or meshed, so ``ada.cad`` has no part in it.
CALCULATION_IMPORTS = {
    # Contacts between members: the bytes of a GLB, or vertices and triangles, in; measurements, patch
    # polygons, member names and vertices out.
    "clash/contacts.py": 3,
    "clash/mesh_contacts.py": 2,
    # Joints between beams: names, axis lines and section sizes in; member indices, centres and angles
    # out.
    "clash/native_joints.py": 2,
}

#: Other imports of a kernel, by file. Most belong in an adapter behind ``ada.cad``, those that turn beam
#: sections into triangles (``beam_compact.py``, ``beam_extrude.py``) too: that is geometry. The reader of
#: SIN files, the mesh compression, the offscreen renderer and the comparison of GLB files do no CAD work
#: and need not move there.
KERNEL_IMPORTS = {
    "cad/doc.py": 1,
    "cad/registry.py": 2,
    "cad/shape_cache.py": 1,
    "cadit/ifc/backend.py": 1,
    "cadit/ifc/native_caps.py": 1,
    "cadit/ifc/native_ifc_to_glb.py": 3,
    "cadit/ifc/read/native_members.py": 2,
    "cadit/ifc/read/native_reader.py": 2,
    "cadit/ifc/read/read_shapes.py": 1,
    "cadit/ifc/write/native_ifc_writer.py": 2,
    "cadit/ifc/write/stream_ifc.py": 1,
    "cadit/ngeom/export.py": 6,
    "cadit/ngeom/serialize.py": 1,
    "cadit/step/_native_audit.py": 4,
    "cadit/step/native_ifc_to_step.py": 2,
    "cadit/step/native_step_to_glb.py": 3,
    "cadit/step/native_step_to_ifc.py": 2,
    "cadit/step/native_step_to_mesh.py": 2,
    "cadit/step/native_step_to_step.py": 2,
    "cadit/step/read/native_reader.py": 2,
    "cadit/step/write/stream_step_to_ifc.py": 1,
    "cadit/step/write/stream_step_to_xml.py": 1,
    "cadit/visual_parity.py": 3,
    "comms/rest/converters/pipelines.py": 1,
    "comms/rest/partition_export.py": 2,
    "comms/rest/utilities/diff.py": 1,
    "fem/results/artefacts/beam_compact.py": 1,
    "fem/results/artefacts/beam_extrude.py": 2,
    "fem/results/sin_native.py": 1,
    "visit/glb_export.py": 2,
    "visit/gltf/meshopt.py": 2,
    "visit/rendering/adacpp_offscreen.py": 2,
    "visit/scene_handling/scene_from_step_stream.py": 1,
    "visit/tessellate.py": 8,
}

#: Imports of the OCC adapter package that go past ``ada.cad``, by file.
OCC_ADAPTER_IMPORTS = {
    "api/spatial/part.py": 1,
    "cadit/ifc/utils.py": 1,
    "cadit/step/read/geom/curves.py": 2,
    "cadit/step/read/geom/geom_reader.py": 2,
    "cadit/step/read/geom/helpers.py": 2,
    "cadit/step/read/geom/surfaces.py": 2,
    "cadit/step/read/reader_utils.py": 2,
    "cadit/step/store.py": 2,
    "cadit/step/write/writer.py": 2,
    "fem/results/artefacts/beam_solids.py": 1,
    "geom_compare/surfaces.py": 1,
    "visit/scene_handling/scene_from_step_stream.py": 1,
}

#: Ends the message of every failure.
RULE = "The counts only go down. A number that has to go up is named, with its reason, in the pull request."

#: Functions that import, or look up, the module their string argument names.
_IMPORT_FUNCTIONS = {"import_module", "__import__", "find_spec", "lazy_reexport"}


def _references(source: str, package: str) -> list[tuple[int, list[str]]]:
    """``(line, dotted names)`` of each import in ``source``, a module of ``package``, and of each
    ``to_occ_shape`` taken from a module."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [(node.lineno, [alias.name]) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parents = package.split(".")
                base = ".".join(parents[: len(parents) - node.level + 1] + ([base] if base else []))
            found.append((node.lineno, [base] + [f"{base}.{alias.name}" for alias in node.names]))
        elif isinstance(node, ast.Call):
            called = getattr(node.func, "attr", getattr(node.func, "id", None))
            if called in _IMPORT_FUNCTIONS:
                names = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                found.append((node.lineno, names))
        elif isinstance(node, ast.Attribute) and node.attr == "to_occ_shape":
            found.append((node.lineno, [TO_OCC_SHAPE]))
    return found


def _lines(references: list[tuple[int, list[str]]], *modules: str) -> list[int]:
    """The lines that import one of ``modules``, or something in it."""

    def inside(name: str) -> bool:
        return any(name == m or name.startswith(m + ".") for m in modules)

    return sorted(line for line, names in references if any(map(inside, names)))


@functools.cache
def _package_references() -> dict[str, list[tuple[int, list[str]]]]:
    """The references of every file of ``ada``, by its path in the package."""
    root = pathlib.Path(ada.__file__).parent
    out = {}
    for path in sorted(root.rglob("*.py")):
        name = path.relative_to(root)
        out[name.as_posix()] = _references(path.read_text(encoding="utf-8"), ".".join(("ada", *name.parent.parts)))
    return out


def _found(skip: tuple[str, ...], *modules: str) -> dict[str, list[int]]:
    """The lines that import one of ``modules``, by file, without the files under ``skip``."""
    files = _package_references().items()
    return {name: _lines(references, *modules) for name, references in files if not name.startswith(skip)}


def _differences(found: dict[str, list[int]], listed: dict[str, int]) -> list[str]:
    out = []
    for name in sorted(found.keys() | listed.keys()):
        lines, allowed = found.get(name, []), listed.get(name, 0)
        if len(lines) > allowed:
            out.append(f"{name}: {len(lines)} uses, {allowed} allowed (lines {lines}): go through ada.cad instead")
        elif len(lines) < allowed:
            out.append(f"{name}: {len(lines)} uses, {allowed} listed: lower the number, or drop the entry at 0")
    return out


def _check(found: dict[str, list[int]], listed: dict[str, int]) -> None:
    differences = _differences(found, listed)
    assert not differences, "\n".join([*differences, RULE])


def test_only_the_adapters_import_a_kernel():
    _check(_found(ADAPTERS, *KERNELS), CALCULATION_IMPORTS | KERNEL_IMPORTS)


def test_the_occ_adapter_is_reached_through_the_cad_layer():
    _check(_found(ADAPTER_LOADERS, "ada.occ"), OCC_ADAPTER_IMPORTS)


def test_the_adapters_do_not_import_the_visualisation():
    """They mesh for it. ``occ/tessellating.py`` is no adapter code: it is the old name of the module."""
    files = _package_references().items()
    adapters = {name: refs for name, refs in files if name.startswith(ADAPTERS) and name != "occ/tessellating.py"}
    found = {name: _lines(refs, "ada.visit.tessellate") for name, refs in adapters.items()}
    assert len(found) > 2 and not any(found.values()), found


def test_nothing_takes_the_kernels_own_shape():
    _check(_found(ADAPTER_LOADERS, TO_OCC_SHAPE), {})


@pytest.mark.parametrize(
    "source",
    [
        "import OCC.Core.gp",
        "import numpy, adacpp.cad as c",
        "from OCC.Core.gp import gp_Pnt, gp_Vec",
        "def f():\n    from adacpp import cad",
        "if TYPE_CHECKING:\n    from OCC.Core.TopoDS import TopoDS_Shape",
        "importlib.import_module('adacpp')",
        "importlib.util.find_spec('OCC.Core')",
    ],
)
def test_every_way_to_import_a_kernel_counts_once(source):
    assert len(_lines(_references(source, "ada.visit"), *KERNELS)) == 1


@pytest.mark.parametrize("source", ["from ada.cad import to_occ_shape", "from ada import cad\ncad.to_occ_shape(s)"])
def test_every_way_to_take_the_kernels_own_shape_counts_once(source):
    assert len(_lines(_references(source, "ada.visit"), TO_OCC_SHAPE)) == 1


@pytest.mark.parametrize(
    "source",
    [
        "from ada.occ.utils import make_wire",
        "from ada import occ",
        "from ..occ import utils",
        "from .. import occ",
        "__getattr__ = lazy_reexport(__name__, 'ada.occ.step.store', __all__)",
    ],
)
def test_every_way_to_import_the_occ_adapter_counts_once(source):
    assert len(_lines(_references(source, "ada.visit"), "ada.occ")) == 1


def test_text_that_only_names_a_kernel_does_not_count():
    source = '"""import OCC"""\n# import adacpp\nfrom ada.base.adacpp_interface import x\nfrom .occ import y\nname = "adacpp"'
    assert _lines(_references(source, "ada.visit"), *KERNELS, "ada.occ") == []


def test_a_count_that_is_too_high_or_too_low_is_reported():
    found = {"new.py": [3], "more.py": [1, 2], "fewer.py": [1], "same.py": [1]}
    listed = {"more.py": 1, "fewer.py": 2, "same.py": 1, "gone.py": 1}
    assert [line.split(":")[0] for line in _differences(found, listed)] == ["fewer.py", "gone.py", "more.py", "new.py"]


def test_a_failure_says_that_the_counts_only_go_down():
    with pytest.raises(AssertionError, match="only go down.* with its reason, in the pull request"):
        _check({"new.py": [3]}, {})
