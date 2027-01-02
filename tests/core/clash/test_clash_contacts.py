"""Convex-contact runs on a viewer GLB (``ada.clash.contacts``) and their hand-off to a builder.

The GLB here is adapy's own export of the model, with the element tables the viewer reads; the run is
measured on it, then bound back to the model by name -- the path a detail job takes.
"""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.clash import contacts
from ada.clash.sidecar import parse_run

pytestmark = pytest.mark.skipif(not contacts.available(), reason="needs an adacpp with adacpp.clash.find_glb_contacts")

TARGET = {"kind": "file", "source_key": "frame.ifc"}


def _frame():
    """A BOX column and a BOX girder whose start end is 2 mm into the column's face."""
    column = ada.Beam("col", (0, 0, 0), (0, 0, 3), "BOX300x300x12x12")
    girder = ada.Beam("girder", (0.148, 0, 2.5), (3.0, 0, 2.5), "BOX300x300x12x12")
    return ada.Assembly("a") / (ada.Part("p") / [column, girder])


def _glb(model, tmp_path) -> bytes:
    path = tmp_path / "frame.glb"
    model.to_gltf(path)
    return path.read_bytes()


def _run(model, tmp_path):
    return contacts.check_glb(_glb(model, tmp_path), target=TARGET, glb_key="_derived/frame.ifc.glb")


def test_a_run_on_a_viewer_glb(tmp_path):
    run = _run(_frame(), tmp_path)
    assert run.engine == "worker" and run.geometry["key"] == "_derived/frame.ifc.glb"
    assert len(run.geometry["sha256"]) == 64
    assert {m["name"] for m in run.members} >= {"col", "girder"}
    (c,) = run.contacts
    assert sorted(run.names(c)) == ["col", "girder"]
    assert c.distance == pytest.approx(-0.002, abs=1e-4)  # 2 mm of overlap, coal's sign
    assert c.contact_area > 0 and c.patches
    assert parse_run(run.to_json()) == run


def _beam_row(n: int):
    """``n`` beams end to end: one contact per joint."""
    beams = [ada.Beam(f"b{i}", (i, 0, 0), (i + 1, 0, 0), "IPE300") for i in range(n)]
    return ada.Assembly("a") / (ada.Part("p") / beams)


@pytest.fixture
def mesh_reads(monkeypatch) -> list[str]:
    """The run id of every read of the members' meshes (``contacts.member_vertices``)."""
    reads: list[str] = []
    read = contacts.member_vertices

    def counted(run, *args, **kwargs):
        reads.append(run.run_id)
        return read(run, *args, **kwargs)

    monkeypatch.setattr(contacts, "member_vertices", counted)
    return reads


def test_a_check_reads_the_meshes_once_for_all_its_members(tmp_path, mesh_reads):
    run = _run(_beam_row(5), tmp_path)
    assert [sorted(run.names(c)) for c in run.contacts] == [[f"b{i}", f"b{i + 1}"] for i in range(4)]
    assert mesh_reads == [run.run_id]


@pytest.mark.parametrize(
    "options, kept",
    [
        ({"min_contact_width_ratio": 0.0}, 2),  # no width is judged
        ({"min_contact_area": 1.0, "keep_penetration_depth": 0.0}, 0),  # every contact goes by its area
    ],
)
def test_a_check_that_judges_no_width_does_not_read_the_meshes(tmp_path, mesh_reads, options, kept):
    glb = _glb(_beam_row(3), tmp_path)
    run = contacts.check_glb(glb, target=TARGET, glb_key="k.glb", options=options)
    assert len(run.contacts) == kept
    assert mesh_reads == []


def test_an_annotate_reads_the_meshes_once_and_only_for_members_that_do_not_bind(tmp_path):
    model = _beam_row(4)
    run = _run(model, tmp_path)
    reads: list[int] = []

    def no_meshes():
        reads.append(1)
        return {}

    contacts.annotate_applicable(run, model, vertices=no_meshes)
    assert reads == []
    # Nothing binds: the criteria and the roles both ask, of a read that found nothing.
    annotated, unbound = contacts.annotate_applicable(run, None, vertices=no_meshes)
    assert unbound == len(annotated.contacts) == 3
    assert reads == [1]


def test_a_clash_binds_back_to_the_members_incoming_first(tmp_path):
    model = _frame()
    run = _run(model, tmp_path)
    (c,) = run.contacts
    by_id, problems = contacts.founds_by_id(run, model, [c.id])
    assert problems == {}
    found = by_id[c.id]
    assert [m.name for m in found.members] == ["girder", "col"]
    assert found.landing.name == "col"
    assert dict(found.roles) == {"girder": "incoming", "col": "landing"}
    assert dict(found.ends) == {"girder": "start"}
    contact = found.contact
    assert contact.penetration_depth == pytest.approx(0.002, abs=1e-4)
    # Incoming -> landing: from the girder's end (+x side) into the column, i.e. towards -x.
    assert np.dot(contact.normal, (-1.0, 0.0, 0.0)) > 0.99
    assert contact.extras["incoming_end"] == "start"
    assert contact.extras["clash_id"] == c.id and contact.extras["run_id"] == run.run_id
    (patch,) = contact.extras["patches"]
    # The incoming polygon is on the girder's end face, the landing one on the column's face.
    assert np.allclose(np.asarray(patch["points_incoming"])[:, 0], 0.148, atol=1e-4)
    assert np.allclose(np.asarray(patch["points_landing"])[:, 0], 0.150, atol=1e-4)


def test_a_member_that_does_not_bind_is_reported_per_clash(tmp_path):
    model = _frame()
    run = _run(model, tmp_path)
    (c,) = run.contacts
    renamed = _frame()
    renamed.get_by_name("girder").name = "something-else"
    by_id, problems = contacts.founds_by_id(run, renamed, [c.id, "not-an-id"])
    assert by_id == {}
    assert "no member named 'girder'" in problems[c.id]
    assert problems["not-an-id"] == "not a clash of this run"


def test_applicable_specs_are_resolved_against_the_rebuilt_members(tmp_path):
    model = _frame()
    run = _run(model, tmp_path)
    annotated, unbound = contacts.annotate_applicable(run, model)
    assert unbound == 0
    assert annotated.provenance["applicability"] == {"resolved": 1, "unbound": 0}
    (c,) = annotated.contacts
    assert isinstance(c.applicable, tuple)
    assert all("spec" in a for a in c.applicable)
    # Round-trips with the specs in it.
    assert parse_run(annotated.to_json()).contacts[0].applicable == c.applicable


def _beam_plate_and_cylinder():
    """A beam whose end is 5 mm into a plate, and a cylinder through another beam's web."""
    plate = ada.Plate("pl", [(0, 0), (2, 0), (2, 2), (0, 2)], 0.02)
    beam = ada.Beam("bm", (1, 1, 0.015), (1, 1, 2), "IPE300")
    beam2 = ada.Beam("bm2", (5, 0, 0), (5, 0, 3), "IPE300")
    cyl = ada.PrimCyl("cyl", (5, 0, 1), (5, 0.5, 1), 0.1)
    return ada.Assembly("a") / (ada.Part("p") / [plate, beam, beam2, cyl])


@pytest.fixture
def beam_on_plate_spec(monkeypatch):
    """A connection spec for a beam landing on a plate (no built-in one is)."""
    from ada.api.connections import spec as spec_mod
    from ada.api.connections.spec import (
        ConnectionSpec,
        MemberCriteria,
        MemberKind,
        MemberRole,
        RegisteredConnection,
    )

    spec = ConnectionSpec(
        name="test-beam-on-plate",
        roles=(
            MemberCriteria(role=MemberRole.LANDING, kind=MemberKind.PLATE),
            MemberCriteria(role=MemberRole.INCOMING, kind=MemberKind.BEAM),
        ),
    )
    monkeypatch.setitem(spec_mod._REGISTRY, spec.name, RegisteredConnection(spec=spec, fn=lambda *a, **k: None))
    return spec


def test_a_clash_with_a_primitive_gets_no_specs_and_the_others_still_do(tmp_path, beam_on_plate_spec):
    """A primitive is no connection member: its clash is left without specs (unbound) instead of
    stopping the annotation of every clash with a TypeError."""
    model = _beam_plate_and_cylinder()
    run = _run(model, tmp_path)
    assert sorted(sorted(run.names(c)) for c in run.contacts) == [["bm", "pl"], ["bm2", "cyl"]]

    annotated, unbound = contacts.annotate_applicable(run, model)
    assert unbound == 1
    assert annotated.provenance["applicability"] == {"resolved": 1, "unbound": 1}
    by_names = {tuple(sorted(run.names(c))): c for c in annotated.contacts}
    assert [a["spec"] for a in by_names[("bm", "pl")].applicable] == [beam_on_plate_spec.name]
    assert by_names[("bm2", "cyl")].applicable == ()


def test_adacpp_version_comes_from_the_package_metadata(monkeypatch):
    import importlib.metadata

    from ada.cad.adacpp_caps import reset_adacpp_caps
    from ada.clash import contacts

    try:
        monkeypatch.setattr(importlib.metadata, "version", lambda name: "9.8.7" if name == "ada-cpp" else "other")
        reset_adacpp_caps()
        assert contacts._adacpp_version() == "9.8.7"

        def absent(name):
            raise importlib.metadata.PackageNotFoundError(name)

        monkeypatch.setattr(importlib.metadata, "version", absent)
        reset_adacpp_caps()
        assert contacts._adacpp_version() == "unknown"
    finally:
        reset_adacpp_caps()
