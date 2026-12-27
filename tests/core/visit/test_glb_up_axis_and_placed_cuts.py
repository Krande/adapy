"""A GLB says which axis is up whichever writer drew it, a cut whose primitive has a placement cuts where the
primitive is, and the members of a turned or mirrored part are where its placement says."""

from __future__ import annotations

import io
import json
import math
import struct

import numpy as np
import pytest

import ada
from ada.visit.glb_export import export_glb


def _asset(data: bytes) -> dict:
    n = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20 : 20 + n])["asset"]


def _tapered():
    return ada.BeamTapered("tap", (0, 0, 0), (2, 0, 0), "IG600x300x20x30", "IG400x300x20x30", up=(0, 0, 1))


def _straight():
    return ada.Beam("bm", (0, 0, 0), (2, 0, 0), "IG600x300x20x30", up=(0, 0, 1))


@pytest.mark.parametrize("make", [_tapered, _straight], ids=["scene writer (a tapered beam)", "record writer"])
def test_a_glb_says_its_up_axis_and_that_adapy_wrote_it(make):
    data = export_glb(ada.Assembly("A") / (ada.Part("P") / [make()]), None, meshopt=False)
    asset = _asset(data)
    # A tapered beam goes through the scene writer, whose generator trimesh used to name itself:
    # a reader could not tell its Z-up geometry from a Y-up glTF and turned the beam on its side.
    assert (asset.get("extras") or {}).get("up_axis") == "Z"
    assert "ada" in asset.get("generator", "")


def _plate(placed: bool):
    pl = ada.Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.012, origin=(0, 6, 0))
    if placed:
        box = ada.PrimBox("b", (-0.15, -0.1, -0.05), (0.15, 0.1, 0.05), placement=ada.Placement(origin=(1.0, 6.5, 0.0)))
    else:
        box = ada.PrimBox("b", (0.85, 6.4, -0.05), (1.15, 6.6, 0.05))
    pl.add_boolean(box)
    ada.Assembly("A") / (ada.Part("P") / [pl])
    return pl


def test_a_placed_box_cuts_where_it_is_placed():
    op = _plate(True).solid_geom().bool_operations[0].second_operand.geometry
    np.testing.assert_allclose(np.asarray(op.position.location, float), [0.85, 6.4, -0.05], atol=1e-9)


def test_a_placed_box_cuts_the_plate_in_its_glb_as_an_unplaced_one_does():
    trimesh = pytest.importorskip("trimesh")

    def volume(placed: bool) -> float:
        data = export_glb(ada.Assembly("A") / (ada.Part("P") / [_plate(placed)]), None, meshopt=False)
        scene = trimesh.load(io.BytesIO(data), file_type="glb", force="scene")
        return sum(abs(g.volume) for g in scene.dump())

    full = 2.0 * 1.0 * 0.012
    assert volume(False) == pytest.approx(full - 0.3 * 0.2 * 0.012, rel=1e-3)
    assert volume(True) == pytest.approx(volume(False), rel=1e-3)


def _oblique(mirrored: bool) -> np.ndarray:
    """The 4x4 of 50 degrees about (1, 2, 3) and a move to (1, 2, 3), after a flip of x where ``mirrored``."""
    x, y, z = np.array([1.0, 2.0, 3.0]) / math.sqrt(14.0)
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    a = math.radians(50.0)
    m = np.eye(4)
    m[:3, :3] = np.eye(3) + math.sin(a) * k + (1.0 - math.cos(a)) * k @ k
    m[:3, 3] = (1.0, 2.0, 3.0)
    return m @ np.diag([-1.0, 1.0, 1.0, 1.0]) if mirrored else m


@pytest.mark.parametrize("writer", ["native", "python"])
@pytest.mark.parametrize("mirrored", [False, True], ids=["turned", "mirrored"])
def test_the_beams_of_an_oblique_part_are_where_its_placement_says(mirrored, writer):
    """The axes of the placement are rounded; made rigid again, a mirrored one must not become a rotation."""
    trimesh = pytest.importorskip("trimesh")

    def vertices(placement) -> np.ndarray:
        beams = [
            ada.Beam("along_x", (0, 0, 0), (2, 0, 0), "IG600x300x20x30"),
            ada.Beam("along_y", (0, 1, 0), (0, 2, 0), "IG600x300x20x30"),
        ]
        model = ada.Assembly("A") / (ada.Part("P", placement=placement) / beams)
        data = export_glb(model, None, meshopt=False, writer=writer)
        scene = trimesh.load(io.BytesIO(data), file_type="glb", force="scene")
        return np.vstack([g.vertices for g in scene.dump()])

    m = _oblique(mirrored)
    placed = vertices(ada.Placement(m[:3, 3], xdir=m[:3, 0], ydir=m[:3, 1], zdir=m[:3, 2]))
    want = vertices(ada.Placement()) @ m[:3, :3].T + m[:3, 3]

    np.testing.assert_allclose(placed.min(axis=0), want.min(axis=0), atol=1e-4)
    np.testing.assert_allclose(placed.max(axis=0), want.max(axis=0), atol=1e-4)
