"""``GmshSession.partition_plates`` fragments every plate and beam in one OCC boolean
(``fragment_plates_and_beams``); ``partition_plates(pairwise=True)`` is the earlier pass, which fragments one pair at a
time and keeps the inputs of each fragment in the model. These tests pin that the one-boolean pass gives the mesh the
pairwise pass gave (area, mass, beam length, conformity), that nothing in the gmsh model belongs to no object when
gmsh meshes it, and what it does where plates and beams overlap, touch or cross."""

import functools

import gmsh
import numpy as np
import pytest

import ada
from ada.fem.conformality import find_hanging_nodes
from ada.fem.meshing import GmshSession

from .test_meshing_scaling import _stiffened_box


def _pairwise(monkeypatch):
    monkeypatch.setattr(
        GmshSession, "partition_plates", functools.partialmethod(GmshSession.partition_plates, pairwise=True)
    )


def _length(el) -> float:
    return float(np.linalg.norm(np.subtract(el.nodes[1].p, el.nodes[0].p)))


def _metrics(fem) -> dict:
    shells = list(fem.elements.shell)
    lines = list(fem.elements.lines)

    def area(el):
        p = np.array([n.p for n in el.nodes])
        if len(p) == 3:
            return 0.5 * np.linalg.norm(np.cross(p[1] - p[0], p[2] - p[0]))
        return 0.5 * np.linalg.norm(np.cross(p[2] - p[0], p[3] - p[1]))

    shell_nodes = {n.id for el in shells for n in el.nodes}
    beam_nodes = {n.id for el in lines for n in el.nodes}
    pts = np.array([n.p for n in fem.nodes])
    d = np.linalg.norm(pts[:, None, :] - pts[None, :, :], axis=2) if len(pts) < 4000 else None
    coincident = int((np.count_nonzero(d < 1e-6) - len(pts)) // 2) if d is not None else None
    return dict(
        area=sum(map(area, shells)),
        length=sum(map(_length, lines)),
        mass=sum(area(el) * el.fem_sec.thickness * el.fem_sec.material.model.rho for el in shells)
        + sum(_length(el) * el.fem_sec.section.properties.Ax * el.fem_sec.material.model.rho for el in lines),
        hanging=len(find_hanging_nodes(fem)),
        coincident=coincident,
        beam_nodes_off_shells=len(beam_nodes - shell_nodes),
    )


def _owned_closure(gs: GmshSession) -> set[tuple[int, int]]:
    """The curves, surfaces and volumes that are an object's own or bound one. (Points are left out: a lone point
    meshes to a node no element has, and ``get_fem`` takes no element from it.)"""
    keep = {e for d in gs.model_map.values() for e in d.entities}
    for dim in (3, 2):
        level = [e for e in keep if e[0] == dim]
        if level:
            keep |= {(d, abs(t)) for d, t in gs.model.getBoundary(level, combined=False, oriented=False)}
    return {e for e in keep if e[0] > 0}


def _entities(model, visible_only=False) -> set[tuple[int, int]]:
    return {e for e in model.getEntities() if e[0] > 0 and (not visible_only or model.getVisibility(*e))}


@pytest.mark.parametrize("pairwise", [False, True])
def test_gmsh_meshes_only_what_belongs_to_an_object(monkeypatch, pairwise):
    """When gmsh meshes, every entity it meshes is an object's own or bounds one. The one-boolean pass leaves nothing
    else in the model; the pairwise pass leaves a copy of every entity it split, which it hides from the mesher."""
    if pairwise:
        _pairwise(monkeypatch)
    seen = {}
    mesh = GmshSession.mesh

    def mesh_and_look(self, *args, **kwargs):
        everything = _entities(self.model)
        visible = _entities(self.model, visible_only=True)
        only_visible = self.gmsh.option.getNumber("Mesh.MeshOnlyVisible") == 1
        seen.update(everything=everything, meshed=visible if only_visible else everything, owned=_owned_closure(self))
        return mesh(self, *args, **kwargs)

    monkeypatch.setattr(GmshSession, "mesh", mesh_and_look)
    _stiffened_box(nx=3, ny=2).to_fem_obj(0.5, use_quads=True)

    assert seen["meshed"] == seen["owned"]
    if not pairwise:
        assert seen["everything"] == seen["owned"]
    else:
        assert len(seen["everything"]) > len(seen["owned"])  # the hidden copies


@pytest.mark.parametrize("use_quads", [False, True])
def test_one_boolean_gives_the_pairwise_area_mass_and_length(monkeypatch, use_quads):
    new = _metrics(_stiffened_box(nx=3, ny=2).to_fem_obj(0.5, use_quads=use_quads))
    _pairwise(monkeypatch)
    old = _metrics(_stiffened_box(nx=3, ny=2).to_fem_obj(0.5, use_quads=use_quads))

    assert new["area"] == pytest.approx(old["area"], rel=1e-9)
    assert new["length"] == pytest.approx(old["length"], rel=1e-9)
    assert new["mass"] == pytest.approx(old["mass"], rel=1e-9)
    assert new["hanging"] <= old["hanging"]
    assert new["coincident"] <= old["coincident"]
    assert new["beam_nodes_off_shells"] <= old["beam_nodes_off_shells"]


def _plate(name, pts, t=0.01):
    return ada.Plate.from_3d_points(name, pts, t)


def _square(name, x0=0.0, x1=1.0, y0=0.0, y1=1.0):
    return _plate(name, [(x0, y0, 0), (x1, y0, 0), (x1, y1, 0), (x0, y1, 0)])


def _both(monkeypatch, build, size=0.25):
    new = build().to_fem_obj(size)
    with monkeypatch.context() as m:
        _pairwise(m)
        old = build().to_fem_obj(size)
    return new, old


def test_a_beam_along_the_edges_of_two_plates_shares_their_edge_nodes(monkeypatch):
    """A girder along the common edge line of two plates is imprinted on them: its nodes are their edge nodes. The
    pairwise pass left it out of the plates and relied on gmsh merging coincident nodes; on this case both connect it.
    """

    def build():
        p = ada.Part("P")
        p.add_plate(_square("a"))
        p.add_plate(_square("b", 1.0, 2.3))
        p.add_beam(ada.Beam("g", (0, 0, 0), (2.3, 0, 0), "IPE200"))
        return p

    new, old = _both(monkeypatch, build)
    assert _metrics(new)["beam_nodes_off_shells"] == 0
    assert _metrics(new) == pytest.approx(_metrics(old))


def test_overlapping_coplanar_plates_each_keep_their_elements(monkeypatch):
    """A doubler on a plate: the one boolean finds the overlap as one face of both; each plate keeps a face of its own
    there, so both keep their area (and mass) as in the pairwise pass."""

    def build():
        p = ada.Part("P")
        p.add_plate(_square("a"))
        p.add_plate(_square("doubler", 0.5, 1.5))
        return p

    new, old = _both(monkeypatch, build)
    assert _metrics(new)["area"] == pytest.approx(2.0)
    assert _metrics(new)["area"] == pytest.approx(_metrics(old)["area"])
    assert _metrics(new)["mass"] == pytest.approx(_metrics(old)["mass"])


def test_overlapping_collinear_beams_each_keep_their_elements(monkeypatch):
    def build():
        p = ada.Part("P")
        p.add_plate(_plate("a", [(0, 0, 0), (2, 0, 0), (2, 1, 0), (0, 1, 0)]))
        p.add_beam(ada.Beam("s1", (0, 0.5, 0), (1.5, 0.5, 0), "IPE200"))
        p.add_beam(ada.Beam("s2", (0.5, 0.5, 0), (2, 0.5, 0), "IPE300"))
        return p

    new, old = _both(monkeypatch, build)
    assert _metrics(new)["length"] == pytest.approx(3.0)
    assert _metrics(new) == pytest.approx(_metrics(old))


def test_in_plane_beams_split_the_plate_where_they_lie(monkeypatch):
    """A stiffener across the plate and one ending inside it: both are imprinted, as before."""

    def build():
        p = ada.Part("P")
        p.add_plate(_square("a"))
        p.add_beam(ada.Beam("across", (0, 0.4, 0), (1, 0.4, 0), "IPE200"))
        p.add_beam(ada.Beam("inside", (0.2, 0.7, 0), (0.6, 0.7, 0), "IPE200"))
        return p

    new, old = _both(monkeypatch, build)
    assert _metrics(new)["beam_nodes_off_shells"] == 0
    assert _metrics(new) == pytest.approx(_metrics(old))


def test_a_beam_through_a_plate_is_not_joined_to_it(monkeypatch):
    """A beam piercing a plate is not split where it crosses it, as before: a crossing is not a connection."""

    def build():
        p = ada.Part("P")
        p.add_plate(_square("a"))
        p.add_beam(ada.Beam("c", (0.4, 0.4, -1), (0.4, 0.4, 1), "IPE200"))
        return p

    new, old = _both(monkeypatch, build)
    assert _metrics(new) == pytest.approx(_metrics(old))


def test_a_beam_ending_on_a_plate_is_joined_to_it(monkeypatch):
    """A pillar ending on the inside of a plate: its end node is now a node of the plate's mesh. The pairwise pass
    left the end on a node of its own (no plate element had it), so the pillar stood on nothing."""

    def build():
        p = ada.Part("P")
        p.add_plate(_square("a"))
        p.add_beam(ada.Beam("pillar", (0.4, 0.4, 0), (0.4, 0.4, 1), "IPE200"))
        return p

    new, old = _both(monkeypatch, build)
    end = np.array([0.4, 0.4, 0.0])
    shell_pts = np.array([n.p for el in new.elements.shell for n in el.nodes])
    assert np.min(np.linalg.norm(shell_pts - end, axis=1)) < 1e-9
    old_shell_pts = np.array([n.p for el in old.elements.shell for n in el.nodes])
    assert np.min(np.linalg.norm(old_shell_pts - end, axis=1)) > 1e-9
    assert _metrics(new)["area"] == pytest.approx(_metrics(old)["area"])
    assert _metrics(new)["length"] == pytest.approx(_metrics(old)["length"])


def test_a_split_object_lists_all_its_pieces_and_nothing_else():
    """``res_map``: a plate split by a stiffener lists both halves, the stiffener its own curve; every listed entity
    exists, belongs to that object's dimension, and the pieces add up to the original."""
    p = ada.Part("P")
    p.add_plate(_square("a"))
    p.add_beam(ada.Beam("across", (0, 0.4, 0), (1, 0.4, 0), "IPE200"))
    p.add_beam(ada.Beam("far", (3, 0, 0), (4, 0, 0), "IPE200"))  # touches nothing
    with GmshSession(silent=True) as gs:
        for obj in p.get_all_physical_objects():
            gs.add_obj(obj, geom_repr="shell" if isinstance(obj, ada.Plate) else "line", synchronize=False)
        gs.synchronize()
        gs.partition_plates()
        by_name = {o.name: d for o, d in gs.model_map.items()}
        existing = _entities(gmsh.model)

        plate = by_name["a"].entities
        assert len(plate) == 2 and all(dim == 2 for dim, _ in plate)
        assert sum(gmsh.model.occ.getMass(2, t) for _, t in plate) == pytest.approx(1.0)
        assert [dim for dim, _ in by_name["across"].entities] == [1]
        assert [dim for dim, _ in by_name["far"].entities] == [1]
        for d in gs.model_map.values():
            assert set(d.entities) <= existing
        assert existing == _owned_closure(gs)
