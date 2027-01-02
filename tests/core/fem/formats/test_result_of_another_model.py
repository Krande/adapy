"""``Assembly.to_fem`` never runs or returns an earlier model for the one it is called on.

The solver is a stand-in put in the place of the format's executor: it writes the solver's own files for a finished
run, and copies the deck it was given into the result, so a test can see which model was solved.
"""

from __future__ import annotations

import json
import pathlib

import numpy as np
import pytest

import ada
from ada.base.units import Units
from ada.fem import (
    Amplitude,
    Bc,
    Connector,
    ConnectorSection,
    Constraint,
    FemSet,
    Load,
    Mass,
    StepImplicitStatic,
)
from ada.fem.base import InterfaceNode
from ada.fem.elements import Eccentricity, EccPoint
from ada.fem.exceptions.fea_execution import FEASolveFailed
from ada.fem.formats import execute as execute_module
from ada.fem.formats.general import FEATypes
from ada.fem.formats.model_digest import (
    DIGEST_VERSION,
    RECORD_NAME,
    model_digest,
    read_record,
    try_model_digest,
)
from ada.fem.formats.utils import default_fem_inp_path, default_fem_res_path

FMT = FEATypes.CALCULIX


def _cantilever(length=1.0, force=-1000.0, section="IPE300"):
    bm = ada.Beam("bm", (0, 0, 0), (length, 0, 0), section)
    p = ada.Part("P") / bm
    a = ada.Assembly("A") / p
    p.fem = bm.to_fem_obj(length / 2, "line")
    nodes = sorted(p.fem.nodes, key=lambda n: n.p[0])
    p.fem.add_bc(Bc("fix", p.fem.add_set(FemSet("root", [nodes[0]])), [1, 2, 3, 4, 5, 6]))
    step = a.fem.add_step(StepImplicitStatic("static"))
    step.add_load(Load("F", Load.TYPES.FORCE, force, dof=3, fem_set=p.fem.add_set(FemSet("tip", [nodes[-1]]))))
    return a


class Solver:
    def __init__(self):
        self.runs = 0
        self.finishes = True

    def __call__(self, inp_path, **kwargs):
        self.runs += 1
        inp_path = pathlib.Path(inp_path)
        inp_path.with_name("run_log.txt").write_text("Job finished\n" if self.finishes else "*ERROR in e_c3d: no\n")
        inp_path.with_name(inp_path.name[: -len(".inp")] + ".frd").write_text(inp_path.read_text())


@pytest.fixture
def solver(monkeypatch):
    stand_in = Solver()
    monkeypatch.setattr(execute_module, "get_fem_executable", lambda: {FMT: stand_in})
    # The results are not what is tested: the file a result was read from is
    monkeypatch.setattr(
        "ada.fem.formats.postprocess.postprocess", lambda path, fem_format=None: _Read(pathlib.Path(path).read_text())
    )
    return stand_in


@pytest.fixture
def warnings(monkeypatch):
    texts = []
    monkeypatch.setattr("ada.api.spatial.assembly.logger.warning", lambda text, *args, **kwargs: texts.append(text))
    return texts


class _Read:
    def __init__(self, text):
        self.text = text


def _files(folder: pathlib.Path) -> dict:
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def _run(a, tmp_path, **kwargs):
    return a.to_fem("m", FMT, scratch_dir=tmp_path, **{"execute": True, **kwargs})


@pytest.mark.parametrize(
    "asked", [dict(return_fea_results=False), dict(write_input_files_only=True), dict()], ids=["run", "write", "read"]
)
def test_the_result_of_another_model_is_refused_and_kept(solver, tmp_path, asked):
    _run(_cantilever(1.0), tmp_path)
    before = _files(tmp_path / "m")
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(_cantilever(9.0), tmp_path, **asked)
    assert solver.runs == 1
    assert _files(tmp_path / "m") == before


def test_with_overwrite_the_model_passed_in_is_written_and_solved(solver, tmp_path):
    old = _run(_cantilever(1.0), tmp_path)
    new = _run(_cantilever(9.0), tmp_path, overwrite=True)
    assert solver.runs == 2
    assert new.text != old.text
    _run(_cantilever(9.0), tmp_path / "alone")
    nodes = [default_fem_inp_path("m", d)[FMT].read_text().split("*NODE")[1] for d in (tmp_path, tmp_path / "alone")]
    assert nodes[0] == nodes[1]


@pytest.mark.parametrize("execute", [True, False])
def test_the_result_of_the_same_model_is_read_without_solving(solver, tmp_path, execute, warnings):
    """Also when the model is built again, as it is by the next run of a script."""
    first = _run(_cantilever(), tmp_path)
    again = _run(_cantilever(), tmp_path, execute=execute)
    assert again.text == first.text and again.executed is True
    assert solver.runs == 1
    assert not [text for text in warnings if "may be of another one" in text]


def test_a_failed_run_is_written_and_run_again_also_without_reading_results(solver, tmp_path):
    solver.finishes = False
    _run(_cantilever(1.0), tmp_path, return_fea_results=False)
    solver.finishes = True
    _run(_cantilever(9.0), tmp_path, return_fea_results=False)
    assert solver.runs == 2
    _run(_cantilever(9.0), tmp_path)  # read: the result is the second model's
    assert solver.runs == 2


def test_a_result_whose_run_left_no_word_is_not_overwritten_unasked(solver, tmp_path):
    _run(_cantilever(), tmp_path)
    (tmp_path / "m" / "run_log.txt").unlink()
    before = _files(tmp_path / "m")
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(_cantilever(), tmp_path)
    with pytest.raises(FEASolveFailed):
        _run(_cantilever(), tmp_path, execute=False)
    assert _files(tmp_path / "m") == before


def test_a_result_with_no_record_of_its_model_is_read_with_a_warning(solver, tmp_path, warnings):
    _run(_cantilever(), tmp_path)
    (tmp_path / "m" / RECORD_NAME).unlink()
    assert _run(_cantilever(), tmp_path).executed is True
    assert [text for text in warnings if "may be of another one" in text]
    assert solver.runs == 1


def test_execute_refuses_a_deck_that_was_replaced(solver, tmp_path):
    first = _run(_cantilever(1.0), tmp_path, execute=False)
    _run(_cantilever(9.0), tmp_path, execute=False, overwrite=True)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        first.execute()
    assert solver.runs == 0


def test_a_deck_that_is_only_written_has_no_record_beside_it(tmp_path):
    _cantilever().to_fem("m", FMT, scratch_dir=tmp_path, write_input_files_only=True)
    assert not (tmp_path / "m" / RECORD_NAME).exists()


# ---- the digest ------------------------------------------------------------------------------------------------


def _moved_node(a):
    next(iter(a.get_part("P").fem.nodes)).p = (0.0, 0.0, 1e-6)


def _other_material(a):
    a.get_part("P").fem.sections[0].material.model.E *= 1.01


def _other_support(a):
    a.get_part("P").fem.bcs[0]._dofs = [1, 2, 3]


def _other_tip(a):
    fem = a.get_part("P").fem
    a.fem.steps[0].loads[0].fem_set = fem.nsets["root"]


def _nonlinear(a):
    a.fem.steps[0]._nl_geom = True


def _other_elements(a):
    a.get_part("P").fem.sections[0].theory = "truss"


@pytest.mark.parametrize(
    "change", [_moved_node, _other_material, _other_support, _other_tip, _nonlinear, _other_elements]
)
def test_a_change_of_what_is_solved_changes_the_digest(change):
    a = _cantilever()
    change(a)
    assert model_digest(a) != model_digest(_cantilever())


def test_the_digest_sees_the_load_the_section_and_the_writing_options():
    digests = [
        model_digest(_cantilever()),
        model_digest(_cantilever(force=-2000.0)),
        model_digest(_cantilever(section="IPE200")),
        model_digest(_cantilever(), metadata={"some_option": 1}),
    ]
    assert len(set(digests)) == len(digests)


@pytest.mark.parametrize("fem_format", ["calculix", "code_aster", "sesam", "usfos", "abaqus"])
def test_the_digest_is_the_same_as_arrays_and_after_writing(tmp_path, fem_format):
    """The writers shorten names and merge sections in the model itself: that is the same model."""
    from ada.api.mesh.containers import to_array_backed

    expected = model_digest(_cantilever())
    a = _cantilever()
    to_array_backed(a.get_part("P").fem)
    assert model_digest(a) == expected
    a.to_fem("m", fem_format, scratch_dir=tmp_path)
    assert model_digest(a) == expected


def test_a_model_the_abaqus_writer_changed_is_known_before_and_after(tmp_path):
    """Its writer replaces the beam's end offset by a constraint in the model itself: the same object, and the model
    built again as the next run of a script does, are both the model of the result."""

    def offset_beam():
        a = _cantilever()
        fem = a.get_part("P").fem
        el = next(iter(fem.elements.lines))
        el.eccentricity = Eccentricity(end1=EccPoint(el.nodes[0], np.array([0.0, 0.0, 0.1])))
        return a

    a = offset_beam()
    a.to_fem("m", "abaqus", scratch_dir=tmp_path)
    assert model_digest(a) != model_digest(offset_beam())
    record = read_record(tmp_path / "m", FEATypes.ABAQUS)
    options = dict(metadata=None, formulations=None, fem_converter="default", model_data_only=False)
    assert record == {model_digest(a, **options), model_digest(offset_beam(), **options)}


@pytest.mark.parametrize("as_arrays", [False, True])
def test_the_digest_sees_the_value_of_a_mass(as_arrays):
    from ada.api.mesh.containers import to_array_backed

    digests = []
    for mass in (10.0, 20.0, 20.0):
        a = _cantilever()
        fem = a.get_part("P").fem
        fem.add_mass(Mass("tip_mass", fem.nsets["tip"], mass))
        if as_arrays:
            to_array_backed(fem)
        digests.append(model_digest(a))
    assert digests[0] != digests[1] == digests[2]


# ---- amplitudes, interface_nodes, ref_sets, units, subpart skip guard ------------------------------------------


def _cantilever_with_amplitude(amp_name="ramp", x=(0.0, 1.0), y=(0.0, 1.0), smooth=None, load_amp="ramp"):
    a = _cantilever()
    if amp_name is not None:
        a.fem.add_amplitude(Amplitude(amp_name, list(x), list(y), smooth=smooth))
    if load_amp is not None:
        a.fem.steps[0].loads[0]._amplitude = load_amp
    return a


def test_amplitude_changes_digest_and_refuses_stale_reuse(solver, tmp_path):
    base = _cantilever_with_amplitude()
    changed_y = _cantilever_with_amplitude(y=(0.0, 2.5))
    changed_x = _cantilever_with_amplitude(x=(0.0, 0.5))
    changed_smooth = _cantilever_with_amplitude(smooth=0.2)
    added = _cantilever_with_amplitude()
    added.fem.add_amplitude(Amplitude("extra", [0.0, 1.0], [1.0, 1.0]))
    removed = _cantilever_with_amplitude(amp_name=None, load_amp="ramp")
    renamed_key = _cantilever_with_amplitude()
    renamed_key.fem.amplitudes["ramp_other"] = renamed_key.fem.amplitudes.pop("ramp")
    renamed_both = _cantilever_with_amplitude(amp_name="ramp_other", load_amp="ramp")

    digests = [
        model_digest(m) for m in (base, changed_y, changed_x, changed_smooth, added, removed, renamed_key, renamed_both)
    ]
    assert len(set(digests)) == len(digests)

    _run(base, tmp_path)
    for variant in (changed_y, added, removed, renamed_key):
        with pytest.raises(FileExistsError, match="overwrite=True"):
            _run(variant, tmp_path)
    assert solver.runs == 1


def test_interface_nodes_change_digest_and_refuse_stale_reuse(solver, tmp_path):
    def _with_interface(extra_node_z=0.0, dofs=(1, 2, 3), con_type="bushing", reverse=False, bare_node=False):
        a = _cantilever()
        fem = a.get_part("P").fem
        nodes = sorted(fem.nodes, key=lambda n: n.p[0])
        n0, n1 = nodes[0], nodes[-1]
        if bare_node:
            fem.interface_nodes.append(ada.Node((0.0, 0.0, extra_node_z), nid=99))
            return a
        m_set = FemSet("if_m", [n0])
        s_set = FemSet("if_s", [n1])
        con = Constraint("if_con", Constraint.TYPES.COUPLING, m_set, s_set, dofs=list(dofs))
        conn = Connector("if_conn", 900, n0, n1, con_type, ConnectorSection("cs", elastic_comp=[10.0]))
        items = [
            InterfaceNode(n0, constraint=con, connector=conn),
            InterfaceNode(ada.Node((1.0, 0.0, extra_node_z), nid=99)),
        ]
        if reverse:
            items.reverse()
        fem.add_interface_nodes(items)
        return a

    plain = _cantilever()
    base = _with_interface()
    reordered = _with_interface(reverse=True)
    moved_iface_node = _with_interface(extra_node_z=0.5)
    other_dofs = _with_interface(dofs=(1, 2))
    other_connector = _with_interface(con_type="weld")
    bare = _with_interface(bare_node=True)

    assert model_digest(base) == model_digest(reordered)
    distinct = [plain, base, moved_iface_node, other_dofs, other_connector, bare]
    assert len({model_digest(m) for m in distinct}) == len(distinct)

    _run(plain, tmp_path)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(base, tmp_path)
    assert solver.runs == 1


def test_ref_sets_change_digest_and_refuse_stale_reuse(solver, tmp_path):
    def _with_ref_set(set_name="rp_a", add_second_member=False, set_type="nset"):
        a = _cantilever()
        fem = a.get_part("P").fem
        rp1 = fem.ref_points.add(ada.Node((0.5, 0.0, 0.0), nid=500))
        rp2 = fem.ref_points.add(ada.Node((0.5, 0.0, 1.0), nid=501))
        if set_name is not None:
            if set_type == "elset":
                el = next(iter(fem.elements))
                fem.ref_sets.add(FemSet(set_name, [el], "elset", parent=fem))
            else:
                members = [rp1, rp2] if add_second_member else [rp1]
                fem.ref_sets.add(FemSet(set_name, members, "nset", parent=fem))
        return a

    no_set = _with_ref_set(set_name=None)
    one_member = _with_ref_set(set_name="rp_a", add_second_member=False)
    two_members = _with_ref_set(set_name="rp_a", add_second_member=True)
    renamed = _with_ref_set(set_name="rp_b", add_second_member=False)
    elset = _with_ref_set(set_name="rp_a", set_type="elset")

    distinct = [no_set, one_member, two_members, renamed, elset]
    assert len({model_digest(m) for m in distinct}) == len(distinct)

    _run(no_set, tmp_path)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(one_member, tmp_path)
    assert solver.runs == 1


def test_units_change_digest_and_refuse_stale_reuse(solver, tmp_path):
    in_m = _cantilever()
    # Changing assembly.units after meshing keeps the frozen mesh unit (Units.M) and writes the same deck.
    geometry_converted_mm = _cantilever()
    geometry_converted_mm.units = "mm"
    assert geometry_converted_mm.get_part("P").fem.units == Units.M
    assert model_digest(in_m) == model_digest(geometry_converted_mm)

    only_fem_mm = _cantilever()
    only_fem_mm.get_part("P").fem._units = Units.MM
    assert only_fem_mm.get_part("P").fem.units == Units.MM

    remeshed_mm = _cantilever()
    remeshed_mm.units = "mm"
    part_mm = remeshed_mm.get_part("P")
    bm_mm = next(iter(part_mm.beams))
    part_mm.fem = bm_mm.to_fem_obj(500.0, "line")
    nodes_mm = sorted(part_mm.fem.nodes, key=lambda n: n.p[0])
    part_mm.fem.add_bc(Bc("fix", part_mm.fem.add_set(FemSet("root", [nodes_mm[0]])), [1, 2, 3, 4, 5, 6]))
    remeshed_mm.fem.steps[0].loads[0].fem_set = part_mm.fem.add_set(FemSet("tip", [nodes_mm[-1]]))
    assert part_mm.fem.units == Units.MM

    def _same_numbers(units: str):
        bm = ada.Beam("bm", (0, 0, 0), (1.0, 0, 0), "IPE300", units=units)
        p = ada.Part("P", units=units) / bm
        a = ada.Assembly("A", units=units) / p
        p.fem = bm.to_fem_obj(0.5, "line")
        nodes = sorted(p.fem.nodes, key=lambda n: n.p[0])
        p.fem.add_bc(Bc("fix", p.fem.add_set(FemSet("root", [nodes[0]])), [1, 2, 3, 4, 5, 6]))
        step = a.fem.add_step(StepImplicitStatic("static"))
        step.add_load(Load("F", Load.TYPES.FORCE, -1000.0, dof=3, fem_set=p.fem.add_set(FemSet("tip", [nodes[-1]]))))
        return a

    built_m = _same_numbers("m")
    built_mm = _same_numbers("mm")

    nodeless_m = ada.Assembly("Empty", units="m")
    nodeless_mm = ada.Assembly("Empty", units="mm")

    assert model_digest(in_m) != model_digest(only_fem_mm)
    assert model_digest(in_m) != model_digest(remeshed_mm)
    assert model_digest(built_m) != model_digest(built_mm)
    assert model_digest(nodeless_m) != model_digest(nodeless_mm)

    _run(in_m, tmp_path)
    for variant in (only_fem_mm, remeshed_mm):
        with pytest.raises(FileExistsError, match="overwrite=True"):
            _run(variant, tmp_path)
    assert solver.runs == 1

    _run(built_m, tmp_path / "same_numbers")
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(built_mm, tmp_path / "same_numbers")
    assert solver.runs == 2


@pytest.mark.parametrize("kind", ["amplitude", "interface_node", "ref_set"])
def test_subpart_with_only_amplitudes_interface_nodes_or_ref_sets_is_not_skipped(kind):
    base = _cantilever()
    extra = ada.Part("Extra")
    base.add_part(extra)
    before = model_digest(base)

    changed = _cantilever()
    sub = ada.Part("Extra")
    changed.add_part(sub)
    if kind == "amplitude":
        sub.fem.add_amplitude(Amplitude("sub_amp", [0.0, 1.0], [0.0, 1.0]))
    elif kind == "interface_node":
        sub.fem.add_interface_nodes([ada.Node((0.0, 0.0, 0.0), nid=77)])
    else:
        sub.fem.ref_sets.add(FemSet("sub_rp", [ada.Node((0.0, 0.0, 0.0), nid=77)], "nset", parent=sub.fem))

    assert model_digest(changed) != before


def test_digest_version_rejects_v1_record(tmp_path):
    assert DIGEST_VERSION == 2
    (tmp_path / RECORD_NAME).write_text(
        json.dumps({"version": 1, "fem_format": FMT.value, "model": ["deadbeef"]}),
        encoding="utf-8",
    )
    assert read_record(tmp_path, FMT) == frozenset()


def test_amplitude_name_on_load_distinguishes_equal_curve_objects(solver, tmp_path):
    def _build(load_amp_name: str):
        a = _cantilever()
        a.fem.add_amplitude(Amplitude("ramp_a", [0.0, 1.0], [0.0, 1.0]))
        a.fem.add_amplitude(Amplitude("ramp_b", [0.0, 1.0], [0.0, 2.0]))
        # Load holds an Amplitude object whose curve matches, differing only in name.
        a.fem.steps[0].loads[0]._amplitude = Amplitude(load_amp_name, [0.0, 1.0], [0.0, 1.0])
        return a

    with_a = _build("ramp_a")
    with_b = _build("ramp_b")
    with_missing = _build("missing")

    digests = [model_digest(m) for m in (with_a, with_b, with_missing)]
    assert len(set(digests)) == 3

    _run(with_a, tmp_path)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(with_b, tmp_path)
    assert solver.runs == 1


def test_mass_with_none_nodes_and_fem_set_in_interface_node(solver, tmp_path):
    def _build(set_name: str = "tip", mass_value: float = 10.0):
        a = _cantilever()
        fem = a.get_part("P").fem
        n0 = sorted(fem.nodes, key=lambda n: n.p[0])[0]
        m = Mass("m", None, mass_value)
        m.fem_set = fem.nsets[set_name]
        fem.add_interface_nodes([InterfaceNode(n0, connector=m)])
        return a

    tip_10 = _build("tip", 10.0)
    root_10 = _build("root", 10.0)
    tip_20 = _build("tip", 20.0)

    assert try_model_digest(tip_10) is not None
    assert len({model_digest(m) for m in (tip_10, root_10, tip_20)}) == 3

    _run(tip_10, tmp_path)
    for variant in (root_10, tip_20):
        with pytest.raises(FileExistsError, match="overwrite=True"):
            _run(variant, tmp_path)
    assert solver.runs == 1


def test_unnumbered_node_in_interface_constraint_fem_set(solver, tmp_path):
    def _build(z: float):
        a = _cantilever()
        fem = a.get_part("P").fem
        n0 = sorted(fem.nodes, key=lambda n: n.p[0])[0]
        m_set = FemSet("if_m", [ada.Node((1.0, 0.0, z))])
        s_set = FemSet("if_s", [n0])
        con = Constraint("if_con", Constraint.TYPES.COUPLING, m_set, s_set, dofs=[1, 2, 3])
        fem.add_interface_nodes([InterfaceNode(n0, constraint=con)])
        return a

    first = _build(0.5)
    second = _build(0.9)

    assert try_model_digest(first) is not None
    assert model_digest(first) != model_digest(second)

    _run(first, tmp_path)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(second, tmp_path)
    assert solver.runs == 1


def test_string_id_connector_in_ref_sets(solver, tmp_path):
    def _build(conn_id: str):
        a = _cantilever()
        fem = a.get_part("P").fem
        nodes = sorted(fem.nodes, key=lambda n: n.p[0])
        conn = Connector("c", conn_id, nodes[0], nodes[-1], "bushing", ConnectorSection("cs", elastic_comp=[10.0]))
        fem.ref_sets.add(FemSet("rp_conn", [conn], "elset", parent=fem))
        return a

    conn_a = _build("conn_a")
    conn_b = _build("conn_b")

    assert try_model_digest(conn_a) is not None
    assert model_digest(conn_a) != model_digest(conn_b)

    _run(conn_a, tmp_path)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(conn_b, tmp_path)
    assert solver.runs == 1


def test_ref_set_with_none_member_id_is_order_independent():
    def _build(order):
        a = _cantilever()
        fem = a.get_part("P").fem
        nodes_by_key = {
            None: ada.Node((0.5, 0.0, 0.0)),
            1: ada.Node((0.5, 0.0, 1.0), nid=1),
            2: ada.Node((0.5, 0.0, 2.0), nid=2),
        }
        fem.ref_sets.add(FemSet("rp_mixed", [nodes_by_key[k] for k in order], "nset", parent=fem))
        return a

    mixed = _build([None, 2, 1])
    assert model_digest(mixed) != model_digest(_cantilever())
    assert model_digest(mixed) == model_digest(_build([1, 2, None]))


@pytest.mark.parametrize("wrapped", [False, True])
def test_interface_node_normalizes_point_and_tuple_coordinates(wrapped):
    def _build(assign_tuple: bool):
        a = _cantilever()
        fem = a.get_part("P").fem
        if assign_tuple:
            n = ada.Node((0.0, 0.0, 0.0), nid=99)
            n.p = (1.0, 0.0, 0.0)
        else:
            n = ada.Node((1.0, 0.0, 0.0), nid=99)
        fem.interface_nodes.append(InterfaceNode(n) if wrapped else n)
        return a

    point_model = _build(assign_tuple=False)
    assert model_digest(point_model) != model_digest(_cantilever())
    assert model_digest(_build(assign_tuple=True)) == model_digest(point_model)


def test_equation_constraint_fem_set_order_changes_digest_and_refuses_stale_reuse(solver, tmp_path):
    def _build(reverse_slave: bool):
        bm = ada.Beam("bm", (0, 0, 0), (4.0, 0, 0), "IPE300")
        p = ada.Part("P") / bm
        a = ada.Assembly("A") / p
        p.fem = bm.to_fem_obj(1.0, "line")
        nodes = sorted(p.fem.nodes, key=lambda n: n.p[0])
        assert len(nodes) == 5
        n0, n1, n2, n3, n4 = nodes
        p.fem.add_bc(Bc("fix", p.fem.add_set(FemSet("root", [n0])), [1, 2, 3, 4, 5, 6]))
        step = a.fem.add_step(StepImplicitStatic("static"))
        step.add_load(Load("F", Load.TYPES.FORCE, -1000.0, dof=3, fem_set=p.fem.add_set(FemSet("tip", [n4]))))
        m_set = p.fem.add_set(FemSet("eq_a", [n1, n2]))
        s_set = p.fem.add_set(FemSet("eq_b", [n4, n3] if reverse_slave else [n3, n4]))
        p.fem.add_constraint(
            Constraint(
                "eq_con",
                Constraint.TYPES.EQUATION,
                m_set,
                s_set,
                equation_terms=[(m_set, 3, 1.0), (s_set, 3, -1.0)],
            )
        )
        return a

    forward = _build(reverse_slave=False)
    reversed_order = _build(reverse_slave=True)
    assert model_digest(forward) != model_digest(reversed_order)

    _run(forward, tmp_path)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(reversed_order, tmp_path)
    assert solver.runs == 1


def test_assembly_ref_point_keeps_digest_when_physical_units_change():
    a = _cantilever()
    a.fem.add_rp("rp1", ada.Node((1.0, 0.0, 0.0), nid=99))
    before = model_digest(a)
    a.units = "mm"
    assert model_digest(a) == before


@pytest.mark.parametrize("via_interface", [False, True])
def test_nonstructural_mass_units_change_digest_and_refuse_stale_reuse(solver, tmp_path, via_interface):
    def _build(mass_units: str):
        a = _cantilever()
        fem = a.get_part("P").fem
        el = next(iter(fem.elements.lines))
        elset = fem.add_set(FemSet("nsm_elset", [el], "elset"))
        mass = Mass("nsm", elset, 100.0, Mass.TYPES.NONSTRU, units=mass_units)
        if via_interface:
            n0 = sorted(fem.nodes, key=lambda n: n.p[0])[0]
            fem.add_interface_nodes([InterfaceNode(n0, connector=mass)])
        else:
            fem.add_mass(mass)
        return a

    total = _build("TOTAL")
    per_len = _build("PER UNIT LENGTH")
    assert model_digest(total) != model_digest(per_len)

    _run(total, tmp_path)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(per_len, tmp_path)
    assert solver.runs == 1


def test_special_elements_preserve_unnumbered_node_coords_and_connector_endpoints(solver, tmp_path):
    def _with_unnumbered_mass(z: float):
        a = _cantilever()
        fem = a.get_part("P").fem
        n0 = sorted(fem.nodes, key=lambda n: n.p[0])[0]
        m = Mass("m_unnum", [ada.Node((0.0, 0.0, z))], 10.0)
        fem.add_interface_nodes([InterfaceNode(n0, connector=m)])
        return a

    def _with_unnumbered_connector(z: float):
        a = _cantilever()
        fem = a.get_part("P").fem
        n0 = sorted(fem.nodes, key=lambda n: n.p[0])[0]
        conn = Connector(
            "c_unnum",
            901,
            ada.Node((0.0, 0.0, z)),
            n0,
            "bushing",
            ConnectorSection("cs", elastic_comp=[10.0]),
        )
        fem.add_interface_nodes([InterfaceNode(n0, connector=conn)])
        return a

    def _with_repointed_connector(repoint: bool):
        a = _cantilever()
        fem = a.get_part("P").fem
        nodes = sorted(fem.nodes, key=lambda n: n.p[0])
        conn = Connector(
            "c_rep",
            902,
            nodes[0],
            nodes[-1],
            "bushing",
            ConnectorSection("cs", elastic_comp=[10.0]),
        )
        if repoint:
            conn.n1 = nodes[1]
        fem.add_interface_nodes([InterfaceNode(nodes[0], connector=conn)])
        return a

    mass_a, mass_b = _with_unnumbered_mass(0.5), _with_unnumbered_mass(0.9)
    assert model_digest(mass_a) != model_digest(mass_b)
    _run(mass_a, tmp_path / "mass")
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(mass_b, tmp_path / "mass")

    conn_a, conn_b = _with_unnumbered_connector(0.5), _with_unnumbered_connector(0.9)
    assert model_digest(conn_a) != model_digest(conn_b)
    _run(conn_a, tmp_path / "conn_unnum")
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(conn_b, tmp_path / "conn_unnum")

    rep_a, rep_b = _with_repointed_connector(False), _with_repointed_connector(True)
    assert model_digest(rep_a) != model_digest(rep_b)
    _run(rep_a, tmp_path / "conn_rep")
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(rep_b, tmp_path / "conn_rep")
    assert solver.runs == 3


# ---- names with a dot ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["m_0.5", "m", "a.b.c"])
def test_the_files_of_an_analysis_keep_its_whole_name(name, tmp_path):
    inp = {k.value: p.name for k, p in default_fem_inp_path(name, tmp_path).items()}
    res = {k.value: p.name for k, p in default_fem_res_path(name, tmp_path).items()}
    assert inp == {
        "code_aster": f"{name}.export",
        "abaqus": f"{name}.inp",
        "calculix": f"{name}.inp",
        "sesam": f"{name}T1.FEM",
        "usfos": f"{name}.raf",
        "opencourant": f"{name}_0000.rad",
    }
    assert res == {
        "code_aster": f"{name}.rmed",
        "abaqus": f"{name}.odb",
        "calculix": f"{name}.frd",
        "sesam": f"{name}R1.SIN",
        "xdmf": f"{name}.xdmf",
        "opencourant": f"{name}.radanim",
    }


@pytest.mark.parametrize("fem_format", ["calculix", "abaqus", "sesam"])
def test_the_deck_of_a_name_with_a_dot_is_where_the_executor_looks(tmp_path, fem_format):
    _cantilever().to_fem("m_0.5", fem_format, scratch_dir=tmp_path)
    assert default_fem_inp_path("m_0.5", tmp_path)[FEATypes.from_str(fem_format)].is_file()


def test_every_code_aster_file_of_a_name_with_a_dot_has_the_whole_name(tmp_path):
    _cantilever().to_fem("m_0.5", "code_aster", scratch_dir=tmp_path)
    names = {p.name for p in (tmp_path / "m_0.5").iterdir()} - {RECORD_NAME}
    assert {"m_0.5.comm", "m_0.5.med", "m_0.5.adapy_fem.json", "m_0.5.name_map.json"} <= names
    assert all(n.startswith("m_0.5.") for n in names), names


def test_a_running_analysis_of_a_name_with_a_dot_is_not_overwritten(tmp_path):
    (tmp_path / "m_0.5").mkdir()
    (tmp_path / "m_0.5" / "m_0.5.lck").touch()
    with pytest.raises(IOError, match="analysis is running"):
        _cantilever().to_fem("m_0.5", "abaqus", scratch_dir=tmp_path, overwrite=True)
