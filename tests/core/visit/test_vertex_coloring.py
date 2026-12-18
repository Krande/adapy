import numpy as np
import trimesh

from ada import Beam
from ada.core.vector_transforms import rot_matrix
from ada.core.vector_utils import unit_vector


def test_vertex_coloring_simple(polygon_mesh, tmp_path):
    scene = trimesh.Scene()

    assert polygon_mesh.visual.kind == "vertex"

    scene.add_geometry(polygon_mesh, node_name="test", geom_name="test")

    scene.export(file_obj=tmp_path / "polygon2.glb", file_type=".glb")


def test_instanced_mapped_geometry(tmp_path):
    bm = Beam("bm1", (0, 0, 0), (1, 0, 0), sec="IPE300")
    obj_mesh = bm.to_obj_mesh()
    scale_vector = bm.xvec * 0.1
    scale_vector[scale_vector == 0.0] = 1.0

    base_mesh = obj_mesh.to_trimesh()[0]
    base_mesh.apply_scale(scale_vector.astype(float))
    scene = trimesh.Scene()

    fem = bm.to_fem_obj(0.1, "line")
    for el in fem.elements.lines:
        name = f"bm_el_{el.id}"
        n1, n2 = el.nodes[0].p, el.nodes[-1].p
        delta = n2 - n1

        vec = unit_vector(delta)
        x, y, z = n1
        m3x3 = rot_matrix(vec, bm.xvec)
        m3x3_with_col = np.append(m3x3, np.array([[x], [y], [z]]), axis=1)
        m4x4 = np.r_[m3x3_with_col, [np.array([0, 0, 0, 1])]]

        scene.add_geometry(base_mesh, name, name, transform=m4x4)

    # rotate scene before exporting
    m3x3 = rot_matrix((0, -1, 0))
    m3x3_with_col = np.append(m3x3, np.array([[0], [0], [0]]), axis=1)
    m4x4 = np.r_[m3x3_with_col, [np.array([0, 0, 0, 1])]]
    scene.apply_transform(m4x4)

    scene.export(file_obj=tmp_path / "mapped_instances.glb", file_type=".glb")
