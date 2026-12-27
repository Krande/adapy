"""The edges of a CAD shape as polylines, from the backend's ``edge_samples``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ada.cad.exceptions import UnableToSampleEdges
from ada.config import logger

if TYPE_CHECKING:
    import numpy as np

    from ada.cad import CadBackend, ShapeHandle

#: The most steps the polyline of one edge is given.
MAX_STEPS = 4096
#: Samples per step of the polyline, at least: three points between the ends of every chord. One is not
#: enough, as the middle of an S-shaped piece of a curve lies on its chord.
_SAMPLES_PER_STEP = 4
#: Steps of the first sampling
_FIRST_STEPS = 32
#: The least steps of a closed edge, so that a circle smaller than the tolerance keeps its shape
_MIN_CLOSED_STEPS = 8
#: The farthest point of a chord may lie between two samples. With three samples to a chord, an evenly
#: curved piece is up to 1/15 farther off than the samples show.
_SHARE_OF_TOLERANCE = 0.9


def edge_polylines(shape: ShapeHandle, tolerance: float = 0.01, backend: CadBackend | None = None) -> list[np.ndarray]:
    """The edges of ``shape`` as polylines, one ``(n, 3)`` array for each edge, in the order of ``backend.edges``.

    The points lie on the edge, from its start to its end, and no point of the edge is farther than
    ``tolerance`` from the polyline. A straight edge has 2 points. An edge that needs more than
    :data:`MAX_STEPS` steps gets that many, with a warning that says how far off it is.

    The distance is measured at two sets of samples at equal steps of the curve's parameter, each of 32 steps
    or more to an edge and 4 or more to a step of the polyline. A detail smaller than that can be missed.

    ``backend``: the one that built ``shape``; found from the shape when left out. Raises
    :class:`~ada.cad.exceptions.UnableToSampleEdges` when it cannot sample an edge.
    """
    from ada.cad import active_backend, backend_for_body

    if not tolerance > 0:
        raise ValueError(f"tolerance must be above 0, got {tolerance}")
    backend = backend or backend_for_body(shape) or active_backend()
    try:
        return [_edge_polyline(backend, edge, tolerance) for edge in backend.edges(shape)]
    except Exception as e:
        raise UnableToSampleEdges(f"The edges cannot be sampled: {type(e).__name__}: {e}") from e


def _edge_polyline(backend, edge, tolerance: float) -> np.ndarray:
    import numpy as np

    n = _FIRST_STEPS
    while True:
        samples = _samples(backend, edge, n)
        # An odd number of steps: but for the ends, no point is one of ``samples``. A curve that crosses its
        # chord at every one of those does not do so here.
        others = _samples(backend, edge, n + 5)
        size = float(np.ptp(samples, axis=0).max())
        closed = float(np.linalg.norm(samples[-1] - samples[0])) <= 1e-9 * size
        steps = _MIN_CLOSED_STEPS if closed else 1
        finest = n // _SAMPLES_PER_STEP
        while steps <= finest:
            points = samples[:: n // steps]
            distance = max(_distance(samples, points), _distance(others, points))
            if distance <= _SHARE_OF_TOLERANCE * tolerance:
                return points
            steps *= 2
        if finest >= MAX_STEPS:
            logger.warning(
                f"An edge is drawn with {finest} steps, the most allowed, and is up to {distance:.3g} from its "
                f"curve, where {tolerance:.3g} was asked for."
            )
            return points
        n *= 2


def _samples(backend, edge, steps: int) -> np.ndarray:
    import numpy as np

    samples = np.asarray(backend.edge_samples(edge, steps + 1)[0], dtype=float).reshape(-1, 3)
    if len(samples) != steps + 1 or not np.isfinite(samples).all():
        raise ValueError(f"{steps + 1} points asked for, {len(samples)} given, or not all of them are finite")
    return samples


def _distance(samples: np.ndarray, points: np.ndarray) -> float:
    """The longest distance from a sample to the chord between the two ``points`` it lies between. Both are at
    equal steps of the same curve."""
    import numpy as np

    steps = len(points) - 1
    chord = np.minimum(np.arange(len(samples)) * steps // (len(samples) - 1), steps - 1)
    a, along = points[chord], points[chord + 1] - points[chord]
    length2 = np.sum(along**2, axis=1)
    t = np.clip(np.sum((samples - a) * along, axis=1) / np.where(length2 > 0, length2, 1.0), 0.0, 1.0)
    return float(np.linalg.norm(samples - a - t[:, None] * along, axis=1).max())
