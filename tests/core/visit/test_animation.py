import os

import trimesh

from ada.api.animations import Animation
from ada.visit.scene_converter import SceneConverter


def test_single_polygon_multiple_animations(polygon_mesh, tmp_path):
    scene = trimesh.Scene()

    node_name = scene.add_geometry(polygon_mesh, node_name="test", geom_name="test")
    node_idx = [i for i, n in enumerate(scene.graph.nodes_geometry) if n == node_name][0]

    animation_store = SceneConverter(None)

    time_keys = [0, 2, 4]
    def_weights_keys = [0, 1, 0]

    origin_vertices = [
        [0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0],
    ]

    move_vertice = [0.5, 0.5, 0.0]
    for i in range(0, 3):
        current_vertices = origin_vertices.copy()
        current_vertices[i] = move_vertice

        animation = Animation(
            f"squirmy_poly_{i}",
            time_keys,
            deformation_weights_keyframes=def_weights_keys,
            deformation_shape=current_vertices,
            node_idx=node_idx,
        )
        animation_store.add_animation(animation)

    os.makedirs(tmp_path, exist_ok=True)
    scene.export(
        file_obj=tmp_path / "animated_poly_x2.glb",
        file_type=".glb",
        buffer_postprocessor=animation_store.buffer_postprocessor,
        tree_postprocessor=animation_store.tree_postprocessor,
    )
