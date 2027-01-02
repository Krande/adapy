"""Small made-up results, and one comparison of two of them made in every way there is."""

from __future__ import annotations

import numpy as np

from ada.fem.results.common import FEAResult, FemNodes, Mesh
from ada.fem.results.compare import compare_result_streams, compare_results
from ada.fem.results.field_data import NodalFieldData

NODES = np.arange(1.0, 4.0)


def node_field(step, value, name="U", nodes=NODES):
    """Node 1 holds 0, node 2 ``value`` and node 3 twice that."""
    return NodalFieldData(name, step, ["X"], np.column_stack((nodes, value * np.arange(3.0))))


def make_result(name, fields, step_names=None):
    mesh = Mesh(elements=[], nodes=FemNodes(coords=np.zeros((3, 3)), identifiers=np.arange(1, 4)))
    return FEAResult(name, "test", list(fields), mesh, step_name_map=step_names)


class Chunks:
    """A result as one chunk for each field; ``steps`` is left out, as a reader may."""

    def __init__(self, result):
        self.header = make_result(result.name, [], result.step_name_map)
        self._fields = sorted(result.results, key=lambda f: f.step)

    def iter_chunks(self):
        for rank, f in enumerate(self._fields):
            yield (f.step, rank), [f]


class ChunksWithSteps(Chunks):
    """The same, read once only: its ``steps`` say what the pairing needs."""

    def __init__(self, result):
        super().__init__(result)
        self.steps = result.get_steps()
        self.reads = 0

    def iter_chunks(self):
        self.reads += 1
        assert self.reads == 1
        yield from super().iter_chunks()


def compare_every_way(base, other, fields=None):
    """The comparison, after checking that every way of making it gives the same one."""
    whole = compare_results(base, other, fields=fields)
    for chunks in (Chunks, ChunksWithSteps):
        streamed = compare_result_streams(chunks(base), chunks(other), fields=fields, keep_difference=True)
        assert repr(streamed) == repr(whole)
        assert streamed.stats(max_rows=None) == whole.stats(max_rows=None)
        for attr in (
            "step_map",
            "only_in_base",
            "only_in_other",
            "steps_only_in_base",
            "steps_only_in_other",
            "not_comparable",
        ):
            assert getattr(streamed, attr) == getattr(whole, attr), attr
        kept, formed = (
            sorted((f.step, f.name, str(f.values.tolist())) for f in c.to_fea_result().results)
            for c in (streamed, whole)
        )
        assert kept == formed
    return whole
