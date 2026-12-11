import json

import pytest

from ada.fem.hexpipe.models import (
    Adjustment,
    AdjustmentStatus,
    Body,
    BodyKind,
    Cell,
    CellOutcome,
    Cut,
    CutSource,
    Interface,
    MeshReport,
    PlateCells,
    PlateSpec,
    RefineRound,
    RunResult,
    SolidSpec,
    Veto,
)

CELL = Cell(id="c1", body="wall", locator=(0.5, 0.1, 0.25), volume=0.01, centroid=(0.5, 0.1, 0.25), technique="sweep")
CUT = Cut(
    body="wall",
    cell_locator=(0.5, 0.1, 0.25),
    origin=(0.5, 0.0, 0.0),
    normal=(1.0, 0.0, 0.0),
    extent=(0.0, 0.2, 0.0, 0.5),
    source=CutSource.MIRROR,
    rule="mirror",
    priority=2,
    confidence=0.9,
    why="twin of a cut on the bracket",
)
ADJ = Adjustment(
    kind="plane_snap",
    stage="reconstruct",
    bodies=("wall", "bracket"),
    locator=(0.0, 0.1, 0.2),
    max_move=2e-4,
    volume_delta=-1e-9,
    status=AdjustmentStatus.VETOED,
    reason="vetoed by the journal",
    feature="sc1",
)
MESH = MeshReport(
    meshed_fraction=0.97,
    cells=(CellOutcome(cell="c1", body="wall", outcome="meshed", technique="sweep", elements=120),),
    refusals=(CellOutcome(cell="c2", body="wall", outcome="refused", reason="kink: the caps meet in an edge"),),
    refine_proposals=(CUT.replace(source=CutSource.REFINE, rule="mesher_refusal"),),
    quality={"min_scaled_jacobian": 0.2},
)
RUN = RunResult(
    cells=(PlateCells(body="wall", cells=(CELL,), state_ref="state-1"),),
    interfaces=(Interface(a="wall", b="bracket", matched=True),),
    adjustments=(ADJ,),
    mesh=MESH,
    rounds=(
        RefineRound(round=0, meshed_fraction=0.9, cells=3),
        RefineRound(round=1, meshed_fraction=0.97, cells=4, adopted=True),
    ),
    kept_round=1,
    config={"mesh": {"element_size": 0.05}},
)

MODELS = [
    PlateSpec(
        name="deck",
        origin=(0.0, 0.0, 0.0),
        xdir=(1.0, 0.0, 0.0),
        normal=(0.0, 0.0, 1.0),
        thickness=0.02,
        corners=((0.0, 0.0), (1.0, 0.0), (1.0, 0.5), (0.0, 0.5)),
    ),
    SolidSpec(name="block", brep="DBRep_DrawableShape\n", sweep_dir=(0.0, 0.0, 1.0)),
    Body(name="wall", kind=BodyKind.PLATE, sweep_dir=(0.0, 1.0, 0.0), thickness=0.02),
    Body(name="block", kind=BodyKind.SOLID, shape_brep="DBRep_DrawableShape\n"),
    CELL,
    CUT,
    Cut(body="wall", cell_locator=None, origin=(0, 0, 0), normal=(0, 0, 1)),
    ADJ,
    Veto(locator=(1.0, 2.0, 3.0)),
    Veto(locator=(1.0, 2.0, 3.0), radius=1e-3),
    MESH,
    RUN,
    RunResult(),
]


@pytest.mark.parametrize("model", MODELS, ids=lambda m: type(m).__name__)
def test_json_round_trip(model):
    text = model.to_json()
    json.loads(text)  # plain JSON
    back = type(model).from_json(text)
    assert back == model
    assert back.to_dict() == model.to_dict()


def test_tuples_floats_and_enums_are_restored():
    back = Cut.from_json(CUT.to_json())
    assert isinstance(back.origin, tuple) and isinstance(back.origin[0], float)
    assert back.source is CutSource.MIRROR
    assert CUT.to_dict()["source"] == "mirror"
    assert Adjustment.from_dict(ADJ.to_dict()).status is AdjustmentStatus.VETOED
    assert Cut.from_dict({**CUT.to_dict(), "origin": [0, 0, 0]}).origin == (0.0, 0.0, 0.0)


def test_from_dict_rejects_unknown_keys_and_bad_vectors():
    with pytest.raises(KeyError):
        Cell.from_dict({**CELL.to_dict(), "extra": 1})
    with pytest.raises(ValueError):
        Cell.from_dict({**CELL.to_dict(), "locator": [0.0, 1.0]})
    with pytest.raises(ValueError):
        Cut.from_dict({**CUT.to_dict(), "source": "no_such_rule"})


def test_models_are_frozen():
    with pytest.raises(AttributeError):
        CELL.volume = 1.0  # type: ignore[misc]
