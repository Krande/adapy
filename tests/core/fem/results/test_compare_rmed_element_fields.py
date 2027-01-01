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


def test_values_without_element_ids_are_listed_with_the_reason():
    field = ElementFieldData("S", 1, ["A", "B"], np.array(VALUES, dtype=float))
    comparison = compare_every_way(make_result("a", [field]), make_result("b", [field]))

    reason = "in base, values of shape (2, 2, 2) need elem_labels, the ids of their elements"
    assert comparison.not_comparable == [(("S", 1, ""), reason)]
    assert comparison.why_nothing_compared() == f"it isn't known which elements the values are of: {reason}"
    with pytest.raises(ValueError, match="'S' at step 1: .* need elem_labels"):
        field.keyed_rows()


WHOLE = "MED_NO_PROFILE_INTERNAL"


def _write_rmed(path, cells, fields, structures=None, profiles=None):
    """A ``.rmed`` with ``cells`` ``{MED type: (geometry code, numbers or None, node numbers)}`` and ``fields``
    ``{name: {time: {support: {profile: (points' name, values [cell, point, component])}}}}``, components SXX, SYY.

    ``structures`` is ``{structure element: geometry code}``, ``profiles`` ``{name: 1-based cell numbers}``."""
    with h5py.File(path, "w") as f:
        mesh = f.create_group("ENS_MAA/mesh")
        mesh.attrs["ESP"] = 3
        xyz = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, 0, 0], [2, 1, 0]], dtype=float)
        mesh.create_dataset("NOE/COO", data=xyz.ravel(order="F")).attrs["NBR"] = len(xyz)
        for cell, (geometry, numbers, refs) in cells.items():
            group = mesh.create_group(f"MAI/{cell}")
            group.attrs["GEO"] = geometry
            group.create_dataset("NOD", data=np.array(refs).ravel(order="F")).attrs["NBR"] = len(refs)
            if numbers is not None:
                group["NUM"] = numbers
        for name, geometry in (structures or {}).items():
            f.create_group(f"STRUCT/{name}").attrs["GEO"] = geometry
        for name, numbers in (profiles or {}).items():
            f[f"PROFILS/{name}/PFL"] = numbers
        for name, times in fields.items():
            field = f.create_group(f"CHA/{name}")
            field.attrs["NOM"], field.attrs["NCO"] = np.bytes_("SXX".ljust(16) + "SYY".ljust(16)), 2
            for i, (time, supports) in enumerate(times.items(), start=1):
                step = field.create_group(f"{i:020d}")
                step.attrs["PDT"], step.attrs["NDT"] = time, i
                for support, stored in supports.items():
                    group = step.create_group(support)
                    group.attrs["PFL"] = np.bytes_(next(iter(stored)))
                    for profile, (points, values) in stored.items():
                        values = np.array(values, dtype=float)
                        data = group.create_group(profile)
                        in_mesh = cells.get(support.split(".")[1], next(iter(cells.values())))
                        data.attrs["NBR"] = len(values) if profile == WHOLE else len(in_mesh[2])
                        data.attrs["NGA"], data.attrs["GAU"] = values.shape[1], np.bytes_(points)
                        # Component by component, in it cell by cell, in it point by point.
                        data["CO"] = values.transpose(2, 0, 1).ravel()
    return path


QUADS = {"QU4": (204, [21, 22], [[1, 2, 3, 4], [2, 5, 6, 3]])}


def _two_cell_types(path, add=0.0):
    """Two triangles and a quad without numbers, so both types count from 0, at the times 0.25 and 0.5."""
    cells = {"TR3": (203, None, [[1, 2, 3], [1, 3, 4]]), "QU4": (204, None, [[2, 5, 6, 3]])}
    times = {
        t: {
            "MAI.TR3": {WHOLE: ("TR3_FPG1", [[[1, 3]], [[2, 4]]])},
            "MAI.QU4": {WHOLE: ("QU4_FPG2", [[[5, 7], [6, 8 + (add if t == 0.5 else 0)]]])},
        }
        for t in (0.25, 0.5)
    }
    return _write_rmed(path, cells, {"S_ELGA": times})


def test_a_file_of_two_cell_types_is_compared_type_by_type(tmp_path):
    a, b = (ada.from_fem_res(_two_cell_types(tmp_path / f"{n}.rmed", add)) for n, add in (("a", 0), ("b", 8)))
    comparison = a.compare(b)

    assert [(d.step, d.elem_type, d.num_points) for d in comparison.diffs] == [
        (t, e.value, 2) for t in (0.25, 0.5) for e in (ShellShapes.QUAD, ShellShapes.TRI)
    ]
    (d,) = comparison.differing()
    assert (d.step, d.elem_type, d.max_abs_diff.tolist()) == (0.5, "QUAD", [0, 8])
    assert d.max_diff_at[1] == (0, 2)
    difference = comparison.to_fea_result()
    assert [f.values.shape for f in difference.results] == [f.values.shape for f in a.results]


def _read_pair(tmp_path, write):
    """``write(path, add)`` read for ``add`` 0 and 100."""
    return (ada.from_fem_res(write(tmp_path / f"{n}.rmed", add)) for n, add in (("a", 0), ("b", 100)))


def _layered(n_cells, add=0.0):
    """3 layers at each of 2 points: SXX 1 to 6 in the first cell and 11 to 16 in the next, SYY a tenth of it;
    ``add`` goes on SXX in the last one of the last cell."""
    sxx = np.arange(1.0, 7.0) + 10 * np.arange(n_cells)[:, None]
    values = np.stack((sxx, sxx / 10), axis=-1)
    values[-1, 5, 0] += add
    return values


def test_the_layers_of_a_structure_element_are_compared_on_its_cells(tmp_path):
    """The name of the structure element says nothing of its cells; the file does, in STRUCT."""

    def write(path, add):
        fields = {"S_ELGA": {0.0: {"STR.LAYERED": {WHOLE: ("QU4_FPG2_3_SECT", _layered(2, add))}}}}
        cells = {"TR3": (203, [5], [[1, 2, 3]]), **QUADS}
        return _write_rmed(path, cells, fields, structures={"LAYERED": 204})

    a, b = _read_pair(tmp_path, write)
    (field,) = a.results
    assert (field.elem_type, field.point_set, field.elem_labels.tolist()) == (ShellShapes.QUAD, "LAYERED", [21, 22])
    assert field.values.tolist() == _layered(2).tolist()

    (d,) = a.compare(b).differing()
    assert (d.elem_type, d.num_points) == ("QUAD LAYERED", 12)
    assert (d.max_abs_diff.tolist(), d.max_diff_at[0]) == ([100, 0], (22, 6))
    assert a.compare(a).diffs[0].is_identical


def test_two_kinds_of_elements_on_one_cell_type_keep_to_their_own_cells(tmp_path):
    """Plain quads and layered ones, each listed by a profile, are two fields: point 1 of one isn't the other's.
    Those without layers have the same points for both kinds, in two profiles of one support."""
    cells = {"QU4": (204, [31, 32, 33], [[1, 2, 3, 4], [2, 5, 6, 3], [1, 5, 6, 4]])}

    def write(path, add):
        fields = {
            "S_ELGA": {
                0.0: {
                    "MAI.QU4": {"plain": ("FPG1", [[[7, 8]], [[9, 10]]])},
                    "STR.LAYERED": {"layered": ("FPG2_3_SECT", _layered(1, add))},
                }
            },
            "S_ELNO": {
                0.0: {"NOE.QU4": {"plain": ("", [[[1, 2]], [[3, 4]]]), "layered": ("", [[[5, 6 + add]]])}},
            },
        }
        return _write_rmed(path, cells, fields, {"LAYERED": 204}, {"plain": [1, 3], "layered": [2]})

    a, b = _read_pair(tmp_path, write)
    plain, layered, nodal = a.results
    nan = np.nan
    np.testing.assert_array_equal(plain.values, [[7, 8], [nan, nan], [9, 10]])
    np.testing.assert_array_equal(layered.values[1], _layered(1)[0])
    assert np.isnan(layered.values[[0, 2]]).all()
    np.testing.assert_array_equal(nodal.values, [[1, 2], [5, 6], [3, 4]])

    comparison = a.compare(b)
    assert [(d.name, d.elem_type) for d in comparison.diffs] == [
        ("S_ELGA", "QUAD"),
        ("S_ELGA", "QUAD LAYERED"),
        ("S_ELNO", "QUAD"),
    ]
    places = {d.name: (d.elem_type, d.max_diff_at) for d in comparison.differing()}
    assert places["S_ELGA"][0] == "QUAD LAYERED"
    assert places["S_ELGA"][1][0] == (32, 6)
    assert places["S_ELNO"][1][1] == (32, 1)


def test_a_field_on_one_of_two_groups_is_compared_by_the_cells_of_each(tmp_path):
    """The first file has values for the second cell, the other one for the first."""

    def write(path, add):
        fields = {"S_ELGA": {0.0: {"MAI.QU4": {"group": ("FPG1", [[[1, 2]]])}}}}
        return _write_rmed(path, QUADS, fields, profiles={"group": [1] if add else [2]})

    a, b = _read_pair(tmp_path, write)
    comparison = a.compare(b)
    assert comparison.num_one_sided_values() == (2, 2)
    gaps = comparison.diffs[0].gaps
    assert (gaps.only_in_base_at, gaps.only_in_other_at) == ([(22, 1)] * 2, [(21, 1)] * 2)


def test_families_of_points_on_one_support_are_fields_of_their_own(tmp_path):
    stored = {"one": ("FPG1", [[[1, 2]]]), "two": ("FPG2", [[[3, 4], [5, 6]]])}
    path = _write_rmed(tmp_path / "a.rmed", QUADS, {"S": {0.0: {"MAI.QU4": stored}}}, profiles={"one": [1], "two": [2]})
    a = ada.from_fem_res(path)
    assert [(f.point_set, f.values.shape) for f in a.results] == [("FPG1", (2, 2)), ("FPG2", (2, 2, 2))]
    assert len(a.compare(a).diffs) == 2


@pytest.mark.parametrize(
    "support,profile,why",
    [
        ("STR.NEW", WHOLE, "the file doesn't say which cells its support 'STR.NEW' is on"),
        ("MAI.QU4", "gone", "the file lacks the profile 'gone' that lists its cells"),
        ("MAI.TR3", WHOLE, "it has values for 2 cells, and the mesh 1 of type 'TR3'"),
    ],
)
@pytest.mark.parametrize("n_points", [1, 2])
def test_a_field_on_unknown_cells_is_read_and_said_not_to_be_compared(
    tmp_path, monkeypatch, support, profile, why, n_points
):
    """With one point its values are a table of two columns, which must not be taken for element and point."""
    from ada.fem.results import show_streaming

    values = np.arange(1.0, 1 + 4 * n_points).reshape(2, n_points, 2)

    def write(path, add):
        cells = {"TR3": (203, [5], [[1, 2, 3]]), **QUADS}
        fields = {
            "S_ELGA": {0.0: {support: {profile: ("X", values + add)}}},
            "T_ELGA": {0.0: {"MAI.QU4": {WHOLE: ("FPG1", [[[1, 2]], [[3, 4]]])}}},
        }
        return _write_rmed(path, cells, fields)

    a, b = _read_pair(tmp_path, write)
    field = a.results[0]
    assert (field.elem_type, field.elem_labels, field.elements_unknown) == (None, None, why)
    assert field.values.tolist() == (values if n_points == 2 else values[:, 0]).tolist()

    comparison = a.compare(b)
    assert comparison.not_comparable == [(("S_ELGA", 0, support.removeprefix("STR.")), f"in base, {why}")]
    assert "compared=1, differing=0, unmatched=1, " in repr(comparison)
    assert f"elements unknown=1: S_ELGA step 0: in base, {why}" in repr(comparison)
    line = f"  elements unknown: 1 field/step(s): S_ELGA, not compared: in base, {why}"
    assert line in comparison.stats().splitlines()
    alone = a.compare(b, fields=["S_ELGA"])
    assert why in alone.why_nothing_compared()
    assert "NOTHING COMPARED" in repr(alone)

    monkeypatch.setenv(show_streaming.ENV_FEA_BAKE_DIR, str(tmp_path / "bakes"))
    assert show_streaming.bake_for_show(a)[0].is_dir()
    assert show_streaming.bake_for_show(comparison.to_fea_result())[0].is_dir()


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
