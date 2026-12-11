"""hexpipe.conform and the partition scheduler, on synthetic plates and blocks."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe.conform import ALGORITHM_FIELD, ALGORITHMS
from ada.fem.hexpipe.conform.imprint import ImprintJob, run_imprint
from ada.fem.hexpipe.conform.interfaces import check_interfaces, interface_summary
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.partition.scheduler import partition, rank_bodies


def _backends():
    return [b.value for b in available_backends() if b.value != "solidcore"]


@pytest.fixture(params=_backends() or [pytest.param(None, marks=pytest.mark.skip("no CAD backend"))])
def kernel(request):
    k = Kernel(request.param)
    try:  # (an older backend build lacks the conformity verbs)
        k.backend.edge_infos(k.backend.make_box(1, 1, 1))
        k.backend.copy_shapes([k.backend.make_box(1, 1, 1)])
        k.backend.partition_state([k.backend.make_box(1, 1, 1)])
    except NotImplementedError as exc:
        pytest.skip(f"{request.param}: {str(exc)[:80]}")
    return k


def _box(bk, dx, dy, dz, at=(0.0, 0.0, 0.0)):
    m = np.eye(4)
    m[:3, 3] = [at[0] + dx / 2, at[1] + dy / 2, at[2] + dz / 2]
    return bk.transform(bk.make_box(dx, dy, dz), m)


def _tee(kernel, gap=0.0, web_at=0.5):
    """A deck plate and a web standing on it (the web's foot is a patch inside the deck's top face)."""
    bk = kernel.backend
    deck = _box(bk, 2, 1, 0.1)
    web = _box(bk, 0.1, 1, 0.6, at=(web_at, 0, 0.1 + gap))
    return {"deck": kernel.cells_to_brep([deck]), "web": kernel.cells_to_brep([web])}


def _imprint(kernel, bodies, body, phase="imprint", fuzzy=1e-4, rank=None):
    rank = rank or {"deck": 0, "web": 1}
    nbs = [(rank[o], o, bodies[o]) for o in sorted(bodies) if o != body]
    return run_imprint(
        ImprintJob(body, bodies[body], nbs, rank[body], phase, 0.0 if phase == "imprint" else fuzzy, fuzzy), kernel
    )


def test_imprint_makes_the_contact_one_shared_face(kernel):
    bodies = _tee(kernel)
    assert interface_summary(check_interfaces(kernel, bodies, 1e-5))["mismatched"] == 1  # the deck face is whole
    r = _imprint(kernel, bodies, "deck")
    assert r.cells_in == 1 and r.cells_out == 1 and r.volume_out == pytest.approx(0.2, rel=1e-6)
    assert r.stats["imprint"]["failed"] == []
    assert [x[ALGORITHM_FIELD] for x in r.stats["conform"]] == [ALGORITHMS["imprint"]]
    out = check_interfaces(kernel, dict(bodies, deck=r.cells), 1e-5)
    assert interface_summary(out) == {"interfaces": 1, "mismatched": 0, "mismatched_pairs": []}
    assert out[("deck", "web")]["matched"] == 2  # (each side's face of the pair)


def test_fuzzy_gap_is_closed(kernel):
    """A web 5 um above the deck: the exact imprint shares no face, the fuzzy one does."""
    bodies = _tee(kernel, gap=5e-6)
    r = _imprint(kernel, bodies, "deck", fuzzy=1e-5)
    rec = r.stats["conform"][0]
    assert rec["kind"] == "imprint_fuzzy" and rec["fuzzy"] == pytest.approx(1e-5)
    assert r.stats["imprint"]["fuzzy_pairs"] == {"web": pytest.approx(1e-5)}
    assert r.volume_out == pytest.approx(0.2, rel=1e-5)


def test_fuse_gives_an_overlap_to_the_better_body(kernel):
    """The web sinks 10 mm into the deck: the overlap stays with the deck (rank 0), the web loses it."""
    bodies = _tee(kernel, gap=-0.01)
    r = _imprint(kernel, bodies, "web", phase="fuse", fuzzy=0.0)
    assert r.volume_out == pytest.approx(0.1 * 1 * 0.6 - 0.1 * 1 * 0.01, rel=1e-6)
    assert r.stats["imprint"]["overlap_given"] == pytest.approx(1e-3, rel=1e-6)
    assert ALGORITHMS["overlap_given"] in [x[ALGORITHM_FIELD] for x in r.stats["conform"]]


def test_scheduler_is_conformal_and_deterministic(kernel):
    """Two plates of a tee through the scheduler: fused, swept (the deck is cut at the web), imprinted;
    the same cells with one process or a pool."""
    bodies = _tee(kernel, web_at=0.7)
    dirs = {"deck": (0, 0, 1), "web": (1, 0, 0)}
    runs = [partition(bodies, kernel, dirs=dirs, fuzzy=1e-4, procs=p) for p in (1, 2)]
    for run in runs:
        assert interface_summary(check_interfaces(kernel, run.cells, 1e-5))["mismatched"] == 0
        assert sum(run.volume.values()) == pytest.approx(0.2 + 0.06, rel=1e-6)
        assert not run.stats.get("par_failed")
    a, b = runs
    assert a.count == b.count and a.rank == b.rank == {"web": 1, "deck": 0}
    for s in a.cells:
        ca = kernel.mass_props(kernel.cells_from_brep(a.cells[s]))
        cb = kernel.mass_props(kernel.cells_from_brep(b.cells[s]))
        assert np.allclose(ca.centroids, cb.centroids, atol=1e-12) and np.allclose(ca.volumes, cb.volumes, rtol=1e-12)
    assert [c[ALGORITHM_FIELD] for c in a.stats.get("cuts", [])] == [
        c[ALGORITHM_FIELD] for c in b.stats.get("cuts", [])
    ]


def test_rank_is_geometric(kernel):
    """Two plates of the same volume to 1e-7: the rank follows their place, not the last digits."""
    bk = kernel.backend
    a = kernel.cells_to_brep([_box(bk, 1, 1, 0.1)])
    b = kernel.cells_to_brep([_box(bk, 1, 1, 0.1 * (1 + 1e-7), at=(3, 0, 0))])
    b2 = kernel.cells_to_brep([_box(bk, 1, 1, 0.1 * (1 - 1e-7), at=(3, 0, 0))])
    assert rank_bodies(kernel, {"p": a, "q": b}) == rank_bodies(kernel, {"p": a, "q": b2}) == {"p": 0, "q": 1}
    big = kernel.cells_to_brep([_box(bk, 1, 1, 0.2, at=(3, 0, 0))])
    assert rank_bodies(kernel, {"p": a, "q": big}) == {"q": 0, "p": 1}


def test_micro_cell_is_merged(kernel):
    """An imprint that leaves a micro cell (a 0.05 mm sliver of the deck under a web edge): merged into
    its neighbour, the volume kept."""
    from ada.fem.hexpipe.config import HexPipeConfig
    from ada.fem.hexpipe.conform.slivers import remove_micro_cells

    bk = kernel.backend
    fr = bk.fragment(
        [_box(bk, 1, 1, 0.1), bk.polygon_face([(1e-5, -1, -1), (1e-5, 2, -1), (1e-5, 2, 1), (1e-5, -1, 1)])]
    )
    st_ = bk.partition_state(fr.images(0))
    cur = st_.ids()
    st = {}
    cfg = HexPipeConfig()
    cfg = replace(cfg, partition=replace(cfg.partition, sliver_cell=2e-6))  # (the sliver is 1e-6 m3)
    left = remove_micro_cells(kernel, st_, cur, "deck", "imprint", cfg, st=st)
    assert len(left) == 1 and st_.volume(left[0]) == pytest.approx(0.1, rel=1e-6)
    assert [r["kind"] for r in st["sliver_cells"]] == ["sliver_cell_merged"]
    assert st["sliver_cells"][0][ALGORITHM_FIELD] == ALGORITHMS["sliver_cell_merged"]


def test_conform_ids_are_trace_groups():
    """Every conformity id is a group of the partition trace (and so of the viewer's mirror table)."""
    from ada.comms.rest.partition_trace import ALGORITHMS as TRACE

    assert set(ALGORITHMS.values()) <= set(TRACE)
    assert all(k in TRACE[ALGORITHMS[k]][1] for k in ALGORITHMS if k != "sliver_cell_removed")


def test_import_rules():
    """conform reaches the kernel only through the facade (no gmsh, OCC or adacpp imports)."""
    import ast
    from pathlib import Path

    import ada.fem.hexpipe.conform as conf

    bad = []
    for py in Path(conf.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(py.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            bad += [f"{py.name}: {n}" for n in names if n.split(".")[0] in ("gmsh", "OCC", "OCP", "adacpp")]
    assert not bad
