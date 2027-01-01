"""Comparing element fields whose values are held per element, point and component, without id columns:
those of a Code_Aster ``.rmed``."""

from __future__ import annotations

import copy

import h5py
import numpy as np
import pytest

import ada
from ada.fem.results.field_data import ElementFieldData
from ada.fem.shapes.definitions import ShellShapes

from .comparing import compare_every_way, make_result


def _stress(values, labels=(11, 12), name="S", step=1, **kwargs):
    values = np.array(values, dtype=float)
    return ElementFieldData(name, step, ["A", "B"][: values.shape[-1]], values, elem_labels=np.array(labels), **kwargs)


#: Two elements, two points each, components A and B.
VALUES = [[[1, 10], [2, 20]], [[3, 30], [4, 40]]]


def _changed(element, point, component, by):
    values = np.array(VALUES, dtype=float)
    values[element, point, component] += by
    return values


def test_the_place_is_element_and_point_and_the_difference_has_the_layout_of_base():
    a, b = make_result("a", [_stress(VALUES)]), make_result("b", [_stress(_changed(1, 0, 1, -10))])
    comparison = compare_every_way(a, b)

    (d,) = comparison.differing()
    assert (d.num_points, d.num_unmatched, d.components) == (4, 0, ["A", "B"])
    assert d.max_abs_diff.tolist() == [0, 10]
    assert d.rel_diff.tolist() == [0, 0.25]  # of 40
    assert d.max_diff_at[1] == (12, 1)
    assert comparison.stats().splitlines()[-1].split() == ["S", "1", "B", "40", "40", "10", "25.00%", "12,1"]

    (difference,) = comparison.to_fea_result().results
    assert difference.values.tolist() == [[[0, 0], [0, 0]], [[0, -10], [0, 0]]]
    assert difference.elem_labels.tolist() == [11, 12]
    assert difference.difference


def test_elements_in_another_order_are_paired_by_id():
    a, b = make_result("a", [_stress(VALUES)]), make_result("b", [_stress(_changed(0, 1, 0, 5)[::-1], (12, 11))])
    (d,) = compare_every_way(a, b).diffs

    assert (d.num_unmatched, d.max_abs_diff.tolist(), d.max_diff_at[0]) == (0, [5, 0], (11, 2))


def test_an_element_only_one_side_has_is_left_out_of_the_difference():
    comparison = compare_every_way(
        make_result("a", [_stress(VALUES)]), make_result("b", [_stress(_changed(1, 1, 0, 1)[1:], (12,))])
    )
    (d,) = comparison.diffs
    assert (d.num_points, d.num_unmatched, d.max_abs_diff.tolist()) == (2, 2, [1, 0])
    nan = np.nan
    np.testing.assert_array_equal(
        comparison.to_fea_result().results[0].values, [[[nan, nan], [nan, nan]], [[0, 0], [1, 0]]]
    )


def test_a_value_only_one_side_has_is_listed_with_element_and_point():
    comparison = compare_every_way(
        make_result("a", [_stress(VALUES)]), make_result("b", [_stress(_changed(1, 1, 0, np.nan))])
    )
    assert comparison.num_one_sided_values() == (1, 0)
    assert comparison.stats().splitlines()[-1].split() == ["S", "1", "A", "base", "1", "12,2"]


@pytest.mark.parametrize("values", [[[1, 5], [2, 6], [3, 7]], [1, 2, 3]])
def test_one_point_or_one_value_per_element(values):
    """The first columns are values here, not an element id and a point."""
    values = np.array(values, dtype=float)
    other = values.copy()
    other[2] += 1
    a, b = (
        make_result(n, [ElementFieldData("S", 1, ["A", "B"], v, elem_labels=np.array([5, 6, 7]))])
        for n, v in (("a", values), ("b", other))
    )
    comparison = compare_every_way(a, b)
    assert comparison.diffs[0].max_diff_at[0] == (7, 1)
    assert comparison.diffs[0].max_abs_diff.tolist() == [1] * (2 if values.ndim == 2 else 1)
    assert comparison.to_fea_result().results[0].values.tolist() == (other - values).tolist()


def test_values_held_with_and_without_id_columns_are_compared():
    rows = [[11, 1, 1, 10], [11, 2, 2, 20], [12, 1, 3, 30], [12, 2, 4, 41]]
    keyed = ElementFieldData("S", 1, ["A", "B"], np.array(rows, dtype=float))
    (d,) = compare_every_way(make_result("a", [_stress(VALUES)]), make_result("b", [keyed])).differing()
    assert (d.max_abs_diff.tolist(), d.max_diff_at[1]) == ([0, 1], (12, 2))


def test_values_without_element_ids_are_refused_with_the_reason():
    field = ElementFieldData("S", 1, ["A", "B"], np.array(VALUES, dtype=float))
    with pytest.raises(ValueError, match="'S' at step 1: .* need elem_labels"):
        make_result("a", [field]).compare(make_result("b", [field]))


def _write_rmed(path, add=0.0):
    """Two triangles and a quad, no cell numbers, so both types count from 0; one field of one
    component at times 0.25 and 0.5, with 1 point in a triangle and 2 in the quad."""
    with h5py.File(path, "w") as f:
        mesh = f.create_group("ENS_MAA/mesh")
        mesh.attrs["ESP"] = 3
        xyz = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, 0, 0], [2, 1, 0]], dtype=float)
        mesh.create_dataset("NOE/COO", data=xyz.ravel(order="F")).attrs["NBR"] = len(xyz)
        for cell, refs in (("TR3", [[1, 2, 3], [1, 3, 4]]), ("QU4", [[2, 5, 6, 3]])):
            nod = mesh.create_dataset(f"MAI/{cell}/NOD", data=np.array(refs).ravel(order="F"))
            nod.attrs["NBR"] = len(refs)
        field = f.create_group("CHA/S_ELGA")
        field.attrs["NOM"] = np.bytes_("SXX".ljust(16) + "SYY".ljust(16))
        for i, time in enumerate((0.25, 0.5), start=1):
            step = field.create_group(f"{i:020d}")
            step.attrs["PDT"], step.attrs["NDT"] = time, i
            # Component by component, in it cell by cell, in it point by point.
            for cell, n_cells, n_points, co in (("TR3", 2, 1, [1, 2, 3, 4]), ("QU4", 1, 2, [5, 6, 7, 8])):
                group = step.create_group(f"MAI.{cell}")
                group.attrs["PFL"] = np.bytes_("MED_NO_PROFILE_INTERNAL")
                data = group.create_group("MED_NO_PROFILE_INTERNAL")
                data.attrs["NBR"], data.attrs["NGA"] = n_cells, n_points
                co = np.array(co, dtype=float)
                if cell == "QU4" and time == 0.5:
                    co[3] += add  # SYY at point 2
                data["CO"] = co
    return path


def test_a_file_of_two_cell_types_is_compared_type_by_type(tmp_path):
    a, b = (ada.from_fem_res(_write_rmed(tmp_path / f"{n}.rmed", add)) for n, add in (("a", 0), ("b", 8)))
    comparison = a.compare(b)

    assert [(d.step, d.elem_type, d.num_points) for d in comparison.diffs] == [
        (t, e.value, 2) for t in (0.25, 0.5) for e in (ShellShapes.QUAD, ShellShapes.TRI)
    ]
    (d,) = comparison.differing()
    assert (d.step, d.elem_type, d.max_abs_diff.tolist()) == (0.5, "QUAD", [0, 8])
    assert d.max_diff_at[1] == (0, 2)
    difference = comparison.to_fea_result()
    assert [f.values.shape for f in difference.results] == [f.values.shape for f in a.results]


@pytest.mark.parametrize("kind", ["line", "shell", "solid"])
def test_the_difference_of_a_static_file_is_baked_and_written_as_the_file_is(
    example_files, tmp_path, monkeypatch, kind
):
    from ada.fem.results import show_streaming

    monkeypatch.setenv(show_streaming.ENV_FEA_BAKE_DIR, str(tmp_path / "bakes"))
    rmed = example_files / f"fem_files/cantilever/code_aster/static_{kind}_cantilever_code_aster.rmed"
    if not rmed.is_file():
        pytest.skip("the repository's example files aren't here")
    base = ada.from_fem_res(rmed)
    other = copy.deepcopy(base)
    (stress,) = (f for f in other.results if f.name == "result__SIEF_ELGA")
    stress.values[4, 1, 2] += 1000
    comparison = base.compare(other)

    assert len(comparison.diffs) == len(base.results)
    (d,) = comparison.differing(rtol=0)
    assert d.max_abs_diff[2] == pytest.approx(1000)
    assert d.max_diff_at[2] == (int(base.mesh.elements[0].identifiers[4]), 2)
    difference = comparison.to_fea_result()
    (changed,) = (f for f in difference.results if f.name == "result__SIEF_ELGA")
    assert np.argwhere(changed.values).tolist() == [[4, 1, 2]]

    def baked(result):
        names = {p.name for p in show_streaming.bake_for_show(result)[0].iterdir()}
        return {n for n in names if n.startswith("fea.result__")}

    assert baked(difference) == baked(base) != set()
    for name, result in (("base", base), ("difference", difference)):
        result.to_gltf(tmp_path / f"{name}.glb", 0.0, "result__DEPL")
        if kind != "line":  # to_vtu refuses the two-point fields of the file itself
            result.to_vtu(tmp_path / f"{name}.vtu")
            assert (tmp_path / f"{name}.vtu").stat().st_size
