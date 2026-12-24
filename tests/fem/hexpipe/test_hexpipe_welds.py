"""Welds as hexpipe input: built on the adjusted bodies' own faces, and meshed over their whole length."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe import HexPipeConfig, run
from ada.fem.hexpipe.cli import load_specs, load_welds
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.input.welds import WeldError, build_weld
from ada.fem.hexpipe.models import PlateSpec, WeldSpec
from ada.geom.booleans import BoolOpEnum

BACKENDS = [b.value for b in available_backends()]


@pytest.fixture(params=BACKENDS)
def kernel(request):
    k = Kernel(request.param)
    try:
        bk = k.backend
        bk.edge_infos(bk.make_box(1, 1, 1))
    except NotImplementedError as exc:
        pytest.skip(str(exc))
    return k


def _prism(bk, pts, vec):
    pts = [tuple(map(float, p)) for p in pts]
    return bk.extrude(bk.face_from_loops([[(a, b) for a, b in zip(pts, pts[1:] + pts[:1])]]), tuple(map(float, vec)))


def _sloped_joint(bk, slope_deg: float, flare_at: float | None = None, flare: float = 0.02):
    """A 40 mm chord ending at x = 0 and a 30 mm plate falling away from it, its lower edge at the chord's.
    ``flare_at``: where along the slope (from the plate's lower corner) its side edges turn outwards."""
    s, c = math.sin(math.radians(slope_deg)), math.cos(math.radians(slope_deg))
    u, n = np.array([c, 0.0, -s]), np.array([s, 0.0, c])
    chord = _prism(bk, [(-0.5, 0.05, 0), (0, 0.05, 0), (0, 0.05, 0.04), (-0.5, 0.05, 0.04)], (0, 0.4, 0))
    length = 0.4
    top = np.array([0.0, 0.0, 0.03 / c])
    plate = _prism(
        bk,
        [(0, -0.1, 0), length * u - (0, 0.1, 0), length * u + 0.03 * n - (0, 0.1, 0), top - (0, 0.1, 0)],
        (0, 0.7, 0),
    )
    y0, y1 = 0.02, 0.48
    if flare_at is None:
        outline = [(-0.1, y0), (0.5, y0), (0.5, y1), (-0.1, y1)]
    else:
        far = 0.5
        outline = [(-0.1, y0), (flare_at, y0), (far, y0 - flare), (far, y1 + flare), (flare_at, y1), (-0.1, y1)]
    region = _prism(bk, [a * u + (0, y, 0) - 0.1 * n for a, y in outline], 0.2 * n)
    plate = bk.boolean(BoolOpEnum.INTERSECTION, plate, region)
    spec = PlateSpec("plate", (0, 0, 0), tuple(u), tuple(n), 0.03, ((0, y0), (length, y0), (length, y1), (0, y1)))
    return spec, {"chord": bk.serialize(chord), "plate": bk.serialize(plate)}


def _volume(bk, brep: str) -> float:
    return sum(float(bk.volume(s)) for s in bk.solids(bk.deserialize_brep(brep)))


def _points(bk, brep: str) -> np.ndarray:
    return np.asarray(bk.vertex_points(bk.deserialize_brep(brep)), float)


@pytest.mark.parametrize("slope", [0.0, 30.0])
def test_the_weld_ends_on_the_edge_of_the_face_it_is_welded_to(kernel, slope):
    bk = kernel.backend
    spec, breps = _sloped_joint(bk, slope)
    built, changed = build_weld(kernel, WeldSpec("w", "plate", "chord", leg_plate=0.03), spec, breps)

    pts = np.vstack([_points(bk, b) for b in built.parts.values()])
    top = pts[np.argsort(pts[:, 2])[-4:]]
    assert np.abs(top[np.abs(top[:, 2] - 0.04) < 1e-3] - [0, 0, 0.04])[:, [0, 2]].max() < 1e-9
    for name in ("chord", "plate"):
        body = bk.deserialize_brep(changed.get(name, breps[name]))
        assert min(float(bk.distance(body, bk.deserialize_brep(b))) for b in built.parts.values()) < 1e-9
    # what was added is the triangle over the plate, and nothing else
    before = sum(_volume(bk, b) for b in breps.values())
    after = sum(_volume(bk, b) for b in ({**breps, **changed, **built.parts}).values())
    leg = 0.04 - 0.03 / math.cos(math.radians(slope))
    bead = 0.5 * leg * 0.03 * math.cos(math.radians(slope)) * 0.46
    assert after - before == pytest.approx(bead, rel=1e-6)
    assert built.records[0]["max_move"] < 1e-9


def test_a_turn_of_the_side_edge_cuts_the_whole_weld(kernel):
    bk = kernel.backend
    spec, breps = _sloped_joint(bk, 0.0, flare_at=0.015)
    built, _ = build_weld(kernel, WeldSpec("w", "plate", "chord", leg_plate=0.03), spec, breps)
    assert list(built.parts) == ["w-1", "w-2"]
    ends = [_points(bk, b)[:, 1].min() for b in built.parts.values()]
    assert ends[0] == pytest.approx(0.02, abs=1e-9)
    assert ends[1] < 0.02 - 1e-4  # the flared part follows the plate's own outline
    assert all(len(bk.faces(bk.deserialize_brep(b))) == 6 for b in built.parts.values())


def test_a_turn_next_to_the_corner_goes_through_the_corner(kernel):
    bk = kernel.backend
    spec, breps = _sloped_joint(bk, 30.0, flare_at=0.0003)
    weld = WeldSpec("w", "plate", "chord", leg_plate=0.03)
    built, _ = build_weld(kernel, weld, spec, breps)
    shortest = min(e.length for b in built.parts.values() for e in bk.edge_infos(bk.deserialize_brep(b)))
    assert shortest > 5e-3
    assert 0 < built.records[0]["max_move"] < 1e-4  # recorded


def test_a_body_the_weld_runs_through_gives_way(kernel):
    bk = kernel.backend
    spec, breps = _sloped_joint(bk, 0.0)
    web = _prism(bk, [(0, 0.24, 0.03), (0.4, 0.24, 0.03), (0.4, 0.24, 0.3), (0, 0.24, 0.3)], (0, 0.02, 0))
    breps["web"] = bk.serialize(web)
    built, changed = build_weld(kernel, WeldSpec("w", "plate", "chord", leg_plate=0.03), spec, breps)
    assert set(changed) == {"plate", "web"}
    assert _volume(bk, breps["web"]) - _volume(bk, changed["web"]) == pytest.approx(0.5 * 0.01 * 0.03 * 0.02, rel=1e-6)
    assert [r["kind"] for r in built.records] == ["weld_built", "weld_through"]


def test_a_weld_that_cannot_be_built_is_refused(kernel):
    bk = kernel.backend
    spec, breps = _sloped_joint(bk, 0.0)
    with pytest.raises(WeldError, match="past its edge"):
        build_weld(kernel, WeldSpec("w", "plate", "chord", leg_plate=0.03, leg_onto=0.02), spec, breps)
    with pytest.raises(WeldError, match="legs must be positive"):
        build_weld(kernel, WeldSpec("w", "plate", "chord", leg_plate=0.0), spec, breps)
    away = bk.transform(
        bk.deserialize_brep(breps["chord"]), np.array([[1, 0, 0, -1e-3], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1.0]])
    )
    with pytest.raises(WeldError, match="no common contact plane"):
        build_weld(
            kernel, WeldSpec("w", "plate", "chord", leg_plate=0.03), spec, {**breps, "chord": bk.serialize(away)}
        )


def _plates() -> list[PlateSpec]:
    chord = PlateSpec(
        "chord", (0, 0, 0), (1, 0, 0), (0, 0, 1), 0.04, ((-0.4, 0.05), (0, 0.05), (0, 0.45), (-0.4, 0.45))
    )
    outline = ((0, 0.02), (0.04, 0.02), (0.4, 0.0), (0.4, 0.5), (0.04, 0.48), (0, 0.48))
    return [chord, PlateSpec("plate", (0, 0, 0), (1, 0, 0), (0, 0, 1), 0.03, outline)]


@pytest.mark.parametrize("mode", ["reconstructed", "asgiven"])
def test_the_weld_is_meshed_to_its_ends_and_matches_the_plates(kernel, mode):
    weld = WeldSpec("w", "plate", "chord", leg_plate=0.06)
    cfg = HexPipeConfig().replace(
        kernel={"backend": kernel.name}, reconstruct={"input": mode}, partition={"procs": 1}, refine={"rounds": 1}
    )
    out = run(_plates(), cfg=cfg, kernel=kernel, procs=1, welds=[weld])

    assert out.result.mesh.meshed_fraction == pytest.approx(1.0, abs=1e-9)
    assert all(i.matched for i in out.result.interfaces), out.result.interfaces
    touching = {frozenset((i.a, i.b)) for i in out.result.interfaces}
    assert {frozenset(("w-1", "chord")), frozenset(("w-2", "plate")), frozenset(("w-1", "w-2"))} <= touching
    assert {a.kind for a in out.result.adjustments} >= {"weld_built"}
    rows = {r["name"]: r for r in out.body_records}
    assert rows["w-1"]["kind"] == "weld" and rows["w-1"]["status"] == "ok"


def test_a_weld_to_a_body_outside_the_run_is_skipped_and_said_so(kernel):
    weld = WeldSpec("w", "plate", "chord", leg_plate=0.06)
    cfg = HexPipeConfig().replace(kernel={"backend": kernel.name}, partition={"procs": 1}, refine={"rounds": 0})
    out = run(_plates(), cfg=cfg, kernel=kernel, procs=1, mesh=False, subset=["plate"], welds=[weld])
    assert [(a.kind, a.status.value) for a in out.result.adjustments if a.kind == "weld_built"] == [
        ("weld_built", "skipped")
    ]


def test_welds_in_a_specs_file(tmp_path):
    weld = WeldSpec("w", "plate", "chord", leg_plate=0.03, leg_onto=0.01)
    doc = {"plates": [p.to_dict() for p in _plates()], "solids": [], "welds": [weld.to_dict()]}
    path = tmp_path / "specs.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert [p.name for p in load_specs(path)[0]] == ["chord", "plate"]
    assert load_welds(path) == [weld]
