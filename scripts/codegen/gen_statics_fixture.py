"""Generate the statics artefact both the Python and the viewer's reader are tested with.

``ada.fem.results.artefacts.statics`` writes ``fea.statics.bin`` and the viewer reads it
(``src/frontend/src/services/feaStatics.ts``). This writes one small file with every kind of entry in it, and beside
it what a reader must find there; the frontend test compares its reader with that.

The model is a unit square of four nodes, a triangle beside it and a beam on the far edge, with values that float32
holds exactly.

Run it from the repo root; ``tests/core/fem/results/test_statics.py`` re-runs it and fails if the committed files have
gone stale.
"""

from __future__ import annotations

import argparse
import json
import pathlib

import numpy as np

FIXTURE_DIR = pathlib.Path("src/frontend/src/__tests__/fixtures/statics")
BIN_NAME = "statics.bin"
JSON_NAME = "statics.expected.json"


def build():
    """``(statics, geometry)`` with one case that has everything, one with a part missing, two whose acceleration
    differs over the model, and a combination."""
    from ada.fem.results.artefacts.specs import CellBlockData, MeshGeometry
    from ada.fem.results.artefacts.statics import (
        LeftOut,
        StaticCase,
        StaticCombination,
        Statics,
        check_model,
        corner_pressures,
    )

    points = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, 0, 0]], dtype=float)
    geom = MeshGeometry(
        points=points,
        cell_blocks=[
            CellBlockData("quad", np.array([[0, 1, 2, 3]]), np.array([11])),
            CellBlockData("triangle", np.array([[1, 4, 2]]), np.array([12])),
            CellBlockData("line", np.array([[3, 2]]), np.array([13])),
        ],
    )
    full = StaticCase(
        1,
        "everything",
        acceleration=(0.0, 0.5, -10.0),
        load_nodes=np.array([2]),
        load_values=np.array([[4, 0, 0, 0, 0, 8]]),
        line_rows=np.array([0, 1]),
        line_values=np.array([[0, 0, -2, 0, 0, -6], [1, 0, 0, 1, 0, 0]]),
        pressure_faces=np.array([0, 1]),
        pressure_values=np.concatenate((corner_pressures([[-3, -3, -3, -3]]), corner_pressures([[1, 2, 3]]))),
        traction_faces=np.array([0]),
        traction_values=np.full((1, 4, 3), 0.25),
        reaction_nodes=np.array([0, 4]),
        reaction_values=np.array([[-5.25, -2.25, 20, 0, 0, 0], [0, 0, 41.75, 0, 0, -1]]),
        spring_nodes=np.array([3]),
        spring_values=np.array([[0, 0, 2.5, 0.5, 0, 0]]),
        solver_reactions=(-5.25, -2.25, 61.75, 0.0, -83.5, -1.0),
    )
    part = StaticCase(
        2,
        "no reactions",
        step={"fields": "result__", "value": 999.5, "k": 1},
        left_out=[LeftOut("BXLOAD", 3, "a load record that is not read")],
    )
    turning = StaticCase(
        4,
        "turning",
        acceleration=(0.0, 0.5, 0.0),
        rigid_acceleration=((1.0, 0.0, 0.5), (0.0, 0.0, -0.25), (0.5, 0.0, 2.0)),
        nodal_acceleration_nodes=np.array([2, 4]),
        nodal_acceleration_values=np.array([[0, 0, 3], [-1, 0.5, 0]]),
    )
    nodal = StaticCase(5, "every node", nodal_acceleration_values=np.arange(15).reshape(5, 3) / 4)
    statics = Statics(
        units={"length": "m", "force": "N", "length_to_si": 1.0, "force_to_si": 1.0},
        element_mass=np.array([2.0, np.nan, 1.5]),
        line_elements=np.array([2, 0]),
        line_ends=np.array([[0, 1, 0.5, 1, 1, 0.5], [0, 0, 0, 1, 0, 0]]),
        n_axes=1,
        face_elements=np.array([0, 1]),
        face_nodes=np.array([[0, 1, 2, 3], [1, 4, 2, 2]]),
        mass_nodes=np.array([4]),
        mass_values=np.array([[2.0, 2.0, 2.0]]),
        cases=[full, part, turning, nodal],
        combinations=[StaticCombination(10, "both", [(1, 1.25), (2, -0.5)], (0.0, 0.0, 77.0, 0.0, 0.0, 0.0))],
        refused=[{"n": 3, "name": "wave", "reason": "a harmonic case: its values have a phase"}],
        left_out=[LeftOut("mass of an element", 1, "no density read for its material", mass_only=True)],
    )
    check_model(statics, geom)
    return statics, geom


#: Corners of one element of each shape, none of them regular.
SHAPES = {
    "line": [[0, 0, 0], [3, 1, 2]],
    "triangle": [[0, 0, 0], [3, 0, 1], [1, 2, 0]],
    "quad": [[0, 0, 0], [4, 0, 0], [3, 2, 0], [0, 3, 0]],
    "tetra": [[0, 0, 0], [2, 0, 0], [0, 3, 0], [0.5, 0.5, 4]],
    "pyramid": [[0, 0, 0], [2, 0, 0], [3, 3, 0], [0, 2, 0], [1, 1, 4]],
    "wedge": [[0, 0, 0], [2, 0, 0], [0, 3, 0], [0, 0, 4], [1, 0, 4], [0, 1, 5]],
    "hexahedron": [[0, 0, 0], [2, 0, 0], [3, 3, 0], [0, 2, 0], [0, 0, 4], [1, 0, 4], [2, 2, 5], [0, 1, 4]],
}


def shapes() -> list[dict]:
    """One element of each shape with an acceleration of its own at each corner, and its force and moment."""
    from ada.fem.results.artefacts.inertia import (
        AS_HEXAHEDRON,
        AS_QUAD,
        mass_shares,
        resultants,
    )

    out, mass, about = [], 2.5, [1.0, -1.0, 0.5]
    for shape, corners in SHAPES.items():
        slots = list(AS_QUAD.get(shape) or AS_HEXAHEDRON.get(shape) or (0, 1))
        xyz = np.array(corners, dtype=float)
        a = np.array([[c, 1 - c, 0.5 * c * c] for c in range(len(corners))])
        shares = mass_shares(xyz[None, slots] - about)
        force, moment = resultants(np.array([mass]), shares, a[None, slots])
        out.append(
            {
                "shape": shape,
                "corners": _flat(xyz),
                "accelerations": _flat(a),
                "mass": mass,
                "about": about,
                # Not all digits: the last few differ from one processor to another.
                "inertia": [round(float(v), 9) + 0.0 for v in [*force[0], *moment[0]]],
            }
        )
    return out


def _flat(values) -> list:
    return [None if isinstance(v, float) and np.isnan(v) else v for v in np.asarray(values).ravel().tolist()]


def expected(statics, geom) -> dict:
    """What the viewer's reader gives, arrays as flat lists and NaN as null."""
    full, _, turning, nodal = statics.cases
    return {
        "elementMass": _flat(statics.element_mass),
        "lineElements": _flat(statics.line_elements),
        "lineEnds": _flat(statics.line_ends),
        "nAxes": statics.n_axes,
        "faceElements": _flat(statics.face_elements),
        "faceNodes": _flat(statics.face_nodes),
        "massNodes": _flat(statics.mass_nodes),
        "massValues": _flat(statics.mass_values),
        "units": statics.units,
        "left_out": [i.payload() for i in statics.left_out],
        "refused": statics.refused,
        "combinations": [
            {
                "n": c.n,
                "name": c.name,
                "terms": [list(t) for t in c.terms],
                "check": c.check,
                "stored_reactions": list(c.stored_reactions),
            }
            for c in statics.combinations
        ],
        "checks": [c.check for c in statics.cases],
        "full": {
            "acceleration": list(full.acceleration),
            "loadNodes": _flat(full.load_nodes),
            "loadValues": _flat(full.load_values),
            "lineRows": _flat(full.line_rows),
            "lineValues": _flat(full.line_values),
            "uniformFaces": [0],
            "uniformValues": [-3],
            "varyingFaces": [1],
            "varyingValues": [1, 2, 3, 3],
            "tractionFaces": _flat(full.traction_faces),
            "tractionValues": _flat(full.traction_values),
            "reactionNodes": _flat(full.reaction_nodes),
            "reactionValues": _flat(full.reaction_values),
            "springNodes": _flat(full.spring_nodes),
            "springValues": _flat(full.spring_values),
            "solver": {"reactions": list(full.solver_reactions)},
        },
        "rigid": dict(zip(("point", "linear", "angular"), map(list, turning.rigid_acceleration))),
        "sparseNodes": _flat(turning.nodal_acceleration_nodes),
        "sparseValues": _flat(turning.nodal_acceleration_values),
        "allValues": _flat(nodal.nodal_acceleration_values),
        "points": _flat(geom.points),
        "elements": [
            {"shape": str(block.cell_type), "nodes": _flat(cell)} for block in geom.cell_blocks for cell in block.data
        ],
        "shapes": shapes(),
        "partStep": statics.cases[1].step,
        "partLeftOut": [i.payload() for i in statics.cases[1].left_out],
    }


def write(out_dir: pathlib.Path) -> None:
    from ada.fem.results.artefacts.statics import write_statics

    out_dir.mkdir(parents=True, exist_ok=True)
    statics, geom = build()
    write_statics(statics, out_dir / BIN_NAME)
    (out_dir / JSON_NAME).write_text(json.dumps(expected(statics, geom), indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=pathlib.Path, default=FIXTURE_DIR)
    write(parser.parse_args().out)
