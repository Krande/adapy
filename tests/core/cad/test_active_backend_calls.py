"""Guard: tests name the CAD kernel they use.

``ada.cad.active_backend()`` answers with whichever kernel the environment selects. A test that calls
it runs on one kernel only, and on which one depends on what is installed. The fixtures of
``tests/conftest.py`` pin a kernel by name and give each its own test, so tests take the backend from
them.

The calls there are today are counted below, by file. The counts only go down: a new call fails, and
so does an entry whose file has fewer than it says. ``SELECTION_TESTS`` lists the files that may keep
theirs, and why. Taking the function without calling it counts as a call, as it can be called from
there. The test can't see a function name held in a variable, nor one call swapped for another in the
same file.
"""

from __future__ import annotations

import ast
import functools
import pathlib

import pytest

pytestmark = pytest.mark.source_check

ACTIVE_BACKEND = "active_backend"

FIXTURES = (
    "take a backend from the fixtures of tests/conftest.py instead: `backend` (one run per kernel), "
    "`pinned_backend` (the same, and the library builds with it too), `occ_backend` (pythonocc only) "
    "or `both_backends` (to compare the two)"
)

#: Calls that stay: these tests are about which backend is the active one.
SELECTION_TESTS = {
    # The backend that is active inside a scope of tessellation settings.
    "core/cad/test_select_backend.py": 1,
}

#: Other calls, by file. Each belongs to a fixture.
ACTIVE_BACKEND_CALLS = {
    "comms/rest/test_fem_partition_selection.py": 1,
    "comms/rest/test_merge_preview_utility.py": 1,
    "core/api/plates/test_plate_arc_area.py": 1,
    "core/api/shapes/test_shape_store.py": 3,
    "core/api/shapes/test_shape_units.py": 1,
    "core/api/test_booleans_after_units_change.py": 1,
    "core/api/test_mirrored_boolean_operand.py": 5,
    "core/api/test_part_units_placement.py": 1,
    "core/api/test_placement_consistency.py": 1,
    "core/api/test_shape_placement_bake.py": 1,
    "core/api/test_stru_walls.py": 1,
    "core/cad/test_shape_cache_follows_changes.py": 5,
    "core/cadit/face_area.py": 1,
    "core/cadit/gxml/test_section_dimensions.py": 4,
    "core/cadit/ifc/read/beams/test_ifc_read_beams.py": 1,
    "core/cadit/ifc/read/test_ifc_read_shapes.py": 2,
    "core/cadit/ifc/read/test_read_alignment.py": 1,
    "core/cadit/ifc/read/test_read_brep_units.py": 3,
    "core/cadit/ifc/read/test_read_pipe_body.py": 1,
    "core/cadit/ifc/read/test_read_profiles.py": 6,
    "core/cadit/ifc/read/test_read_revolved_area_solid.py": 1,
    "core/cadit/ifc/read/test_read_section_units.py": 1,
    "core/cadit/ifc/read/test_read_swept_solids.py": 2,
    "core/cadit/ifc/read/test_rigid_placements.py": 2,
    "core/cadit/ifc/roundtripping/test_roundtrip_bead_weld.py": 1,
    "core/cadit/ifc/roundtripping/test_roundtrip_clipped_beams.py": 1,
    "core/cadit/ifc/roundtripping/test_roundtrip_pipe.py": 1,
    "core/cadit/ifc/roundtripping/test_roundtrip_revolved_beam.py": 3,
    "core/cadit/ifc/roundtripping/test_roundtrip_revolved_beam_placement.py": 9,
    "core/cadit/ifc/test_streaming_writer.py": 2,
    "core/cadit/ngeom/test_faceted_inferred_plane.py": 1,
    "core/cadit/ngeom/test_swept_disk_solid.py": 1,
    "core/cadit/sat/test_bspline_parser.py": 1,
    "core/cadit/sat/test_read_advanced_faces.py": 1,
    "core/cadit/step/read/test_stream_brep_voids.py": 1,
    "core/cadit/step/read/test_stream_implied_knots.py": 1,
    "core/cadit/step/read/test_stream_reader.py": 5,
    "core/cadit/step/test_ifc_to_step_curved_sweeps.py": 1,
    "core/cadit/step/test_ifc_to_step_result.py": 1,
    "core/cadit/step/test_implied_knots_native_routes.py": 1,
    "core/cadit/step/test_implied_knots_route.py": 1,
    "core/cadit/step/test_read_bspline.py": 1,
    "core/cadit/step/test_step_curved_plates.py": 6,
    "core/cadit/step/test_step_has_no_ifc_entities.py": 1,
    "core/cadit/step/test_step_import_to_stp.py": 4,
    "core/cadit/step/test_step_names.py": 1,
    "core/cadit/step/test_step_plates_with_slits.py": 2,
    "core/cadit/step/test_step_to_step_solids.py": 1,
    "core/cadit/step/test_step_written_in_parts.py": 4,
    "core/cadit/step/write/test_ifc_alignment_step.py": 2,
    "core/cadit/step/write/test_step_placed_members.py": 8,
    "core/cadit/step/write/test_step_revolution_seam.py": 9,
    "core/cadit/step/write/test_step_swept_solids.py": 7,
    "core/cadit/step/write/test_step_unbuilt_solids.py": 1,
    "core/cadit/step/write/test_stream_step_to_ifc.py": 3,
    "core/cadit/step/write/test_write_step_exact_booleans.py": 1,
    "core/cadit/step/write/test_write_step_stream.py": 1,
    "core/fem/meshing/test_part_placement.py": 1,
    "core/fem/test_surface_reconstruction.py": 2,
    "core/geom/solids/test_extruded_area_solid_tapered.py": 2,
    "core/geom/solids/test_extruded_area_solid_tapered_profiles.py": 5,
    "core/geom/solids/test_extruded_area_solids.py": 11,
    "core/geom/solids/test_faceted_brep.py": 4,
    "core/geom/solids/test_swept_disk_solid.py": 4,
    "core/geom/solids/test_torus.py": 6,
    "core/geom/test_advanced_face_seam.py": 2,
    "core/geom/test_composite_curve.py": 2,
    "core/geom/test_curve_bounded_plane.py": 2,
    "core/geom/test_mirror.py": 2,
    "core/geom/test_polygonal_face_set.py": 2,
    "core/geom/test_rigid.py": 1,
    "core/geom/test_shells.py": 2,
    "core/geom/test_trimmed_curve.py": 4,
    "core/geom_compare/test_surface_compare.py": 2,
    "core/helpers/test_curve_arcs.py": 1,
    "core/helpers/test_curve_revolve.py": 1,
    "core/topo_model/test_penetrations_and_doors.py": 1,
    "core/topology/test_cell_graph.py": 1,
    "core/topology/test_entities.py": 1,
    "core/topology/test_io.py": 1,
    "core/topology/test_kernel_spike.py": 7,
    "core/topology/test_loft_cells.py": 5,
    "core/topology/test_routing.py": 1,
    "core/visit/test_stream_adaptive_tess.py": 2,
    "core/visit/test_tessellating.py": 2,
}


def _calls(source: str | bytes) -> list[int]:
    """The lines of ``source`` that take ``active_backend``, under any name it was imported as."""
    tree = ast.parse(source)
    names = {ACTIVE_BACKEND}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names |= {alias.asname for alias in node.names if alias.name == ACTIVE_BACKEND and alias.asname}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            taken = node.id in names and isinstance(node.ctx, ast.Load)
        elif isinstance(node, ast.Attribute):
            taken = node.attr == ACTIVE_BACKEND and isinstance(node.ctx, ast.Load)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "getattr":
            taken = any(isinstance(arg, ast.Constant) and arg.value == ACTIVE_BACKEND for arg in node.args)
        else:
            taken = False
        if taken:
            found.append(node.lineno)
    return sorted(found)


@functools.cache
def _found() -> dict[str, list[int]]:
    """The lines that take ``active_backend``, by file under ``tests``, without the files that have none."""
    root = pathlib.Path(__file__).resolve().parents[2]
    calls = {path.relative_to(root).as_posix(): _calls(path.read_bytes()) for path in sorted(root.rglob("*.py"))}
    return {name: lines for name, lines in calls.items() if lines}


def _differences(found: dict[str, list[int]], listed: dict[str, int]) -> list[str]:
    out = []
    for name in sorted(found.keys() | listed.keys()):
        lines, allowed = found.get(name, []), listed.get(name, 0)
        if len(lines) > allowed:
            out.append(
                f"{name}: {len(lines)} call(s) of active_backend(), {allowed} allowed (lines {lines}): {FIXTURES}"
            )
        elif len(lines) < allowed:
            out.append(f"{name}: {len(lines)} call(s), {allowed} listed: lower the number, or drop the entry at 0")
    return out


def test_tests_take_the_backend_from_a_fixture():
    differences = _differences(_found(), SELECTION_TESTS | ACTIVE_BACKEND_CALLS)
    assert not differences, "\n".join(differences)


def test_no_file_is_listed_twice():
    assert not SELECTION_TESTS.keys() & ACTIVE_BACKEND_CALLS.keys()


@pytest.mark.parametrize(
    "source",
    [
        "from ada.cad import active_backend\nactive_backend()",
        "def f():\n    from ada.cad import active_backend\n    return active_backend().name",
        "from ada.cad import active_backend as current\ncurrent()",
        "from ada.cad import *\nactive_backend()",
        "import ada\nada.cad.active_backend()",
        "import ada.cad as cad\ncad.active_backend()",
        "from ada import cad\ncad.active_backend()",
        "from ada.cad import shape_cache\nshape_cache.active_backend()",
        "from ada.cad import active_backend\nget = active_backend\nget()",
        "from ada import cad\ngetattr(cad, 'active_backend')()",
    ],
)
def test_every_way_to_call_it_counts_once(source):
    assert len(_calls(source)) == 1


def test_an_import_a_replacement_and_a_mention_do_not_count():
    source = (
        '"""Calls active_backend()."""\n'
        "from ada import cad\n"
        "from ada.cad import active_backend, reset_active_backend\n"
        "def test(monkeypatch, backend):\n"
        "    # active_backend()\n"
        "    monkeypatch.setattr(cad, 'active_backend', lambda: backend)\n"
        "    reset_active_backend()\n"
    )
    assert _calls(source) == []


def test_a_count_that_is_too_high_or_too_low_is_reported():
    found = {"new.py": [3], "more.py": [1, 2], "fewer.py": [1], "same.py": [1]}
    listed = {"more.py": 1, "fewer.py": 2, "same.py": 1, "gone.py": 1}
    differences = _differences(found, listed)
    assert [line.split(":")[0] for line in differences] == ["fewer.py", "gone.py", "more.py", "new.py"]


def test_the_message_for_a_new_call_names_every_fixture():
    (message,) = _differences({"new.py": [3]}, {})
    for fixture in ("backend", "pinned_backend", "occ_backend", "both_backends"):
        assert f"`{fixture}`" in message
