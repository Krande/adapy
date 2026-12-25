"""Building, copying and searching a concept model."""

import models
import numpy as np

import ada


def _add_all(objects):
    part = ada.Part("P")
    for obj in objects:
        part.add_object(obj)
    return part


def test_construct_4000_members(measure):
    beams, plates = measure(lambda _: models.frame_members(4000))
    assert (len(beams), len(plates)) == (3000, 1000)


def test_add_1000_beams_sharing_section_and_material(measure):
    def setup():
        sec, mat = ada.Section("IPE300", from_str="IPE300"), ada.Material("S355")
        return [ada.Beam(f"b{i}", (i, 0, 0), (i, 0, 3), sec, mat) for i in range(1000)]

    part = measure(_add_all, setup)
    assert len(part.beams) == 1000 and len(part.sections) == 1 and len(part.materials) == 1
    assert len(part.sections[0].refs) == 1000


def test_add_2000_plates(measure):
    def setup():
        return [ada.Plate(f"p{i}", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, origin=(i, 0, 0)) for i in range(2000)]

    part = measure(_add_all, setup)
    assert len(part.plates) == 2000 and len(part.materials) == 1 and len(part.nodes) == 4002


def test_copy_part_of_2000(measure):
    copy = measure(lambda a: a.parts["P"].copy_to("P2", (0, 0, 50)), lambda: models.frame(2000))
    assert len(copy.beams) == 1500 and len(copy.plates) == 500


def test_beam_boxes_1500(measure):
    boxes = measure(lambda a: [bm.bbox().minmax for bm in a.parts["P"].beams], lambda: models.frame(2000))
    assert len(boxes) == 1500 and all(lo[k] < hi[k] for lo, hi in boxes for k in range(3))


def test_find_joints_1500_beams(measure):
    def find(a):
        a.parts["P"].connections.find()
        return a.parts["P"].connections

    joints = measure(find, lambda: models.frame(2000))
    assert 450 < len(joints) < 550


def test_scene_of_500_objects(measure):
    scene = measure(lambda a: a.to_trimesh_scene(), lambda: models.frame(500))
    assert sum(len(g.faces) for g in scene.geometry.values()) > 30_000
    assert np.all(np.isfinite(scene.bounds))
