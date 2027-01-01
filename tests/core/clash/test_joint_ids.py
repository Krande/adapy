"""The ids of a result's joints: none is given to two joints, and the browser gives the same ones."""

import hashlib
import json
from pathlib import Path

import pytest

import ada
from ada.clash import ClashOptions, run_clash_check
from ada.clash.detail import joints_by_id
from ada.clash.joint_ids import joint_ids

# The viewer's suite reads the same file (src/__tests__/clash/jointIds.test.ts).
VECTORS = json.loads((Path(__file__).parent / "vectors" / "joint_id_vectors.json").read_text(encoding="utf-8"))

BEAMS_ONLY = ClashOptions(include_plate_joints=False)


def _names_hash(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _two_bays(unit: ada.Units = ada.Units.M) -> ada.Assembly:
    """Two parts that name their members alike: a column and a girder each, 20 m apart."""
    mm = 1000 if unit == ada.Units.MM else 1
    model = ada.Assembly("model", units=unit)
    for name, x in (("p1", 0.0), ("p2", 20.0)):
        part = model.add_part(ada.Part(name, units=unit))
        section = ada.Section(f"s{name}", from_str="IPE300", units=unit)
        part.add_beam(ada.Beam("c", (x * mm, 0, 0), (x * mm, 0, 5 * mm), section, units=unit))
        part.add_beam(ada.Beam("g", (x * mm, 0, 5 * mm), ((x + 5) * mm, 0, 5 * mm), section, units=unit))
    return model


@pytest.mark.parametrize("case", VECTORS["results"], ids=lambda c: c["why"])
def test_the_ids_both_languages_give(case):
    got = joint_ids((j["origin"], j["names"], j["centre"]) for j in case["joints"])
    assert got.ids == [j["id"] for j in case["joints"]]
    assert len(set(got.ids)) == len(got.ids)
    assert not set(got.shared) & set(got.ids)


def test_two_joints_with_the_same_member_names_have_two_ids():
    result = run_clash_check(_two_bays(), source_key="m", options=BEAMS_ONLY)
    by_place = {tuple(round(c, 6) for c in j.centre): j.id for j in result.joints}
    assert set(by_place) == {(0.0, 0.0, 5.0), (20.0, 0.0, 5.0)}
    assert len(set(by_place.values())) == 2

    found = joints_by_id(_two_bays(), BEAMS_ONLY)
    for place, ident in by_place.items():
        assert found[ident].centre == pytest.approx(place)


def test_the_id_two_joints_used_to_share_names_neither():
    shared = _names_hash("beam-beam", "c", "g")
    found = joints_by_id(_two_bays(), BEAMS_ONLY)
    assert shared not in found
    assert found.shared == {shared: 2}


def test_a_model_in_millimetres_has_the_ids_of_the_same_model_in_metres():
    in_m = run_clash_check(_two_bays(), source_key="m", options=BEAMS_ONLY)
    in_mm = run_clash_check(
        _two_bays(ada.Units.MM),
        source_key="m",
        options=ClashOptions(include_plate_joints=False, out_of_plane_tol=100.0, point_tol=1e-2),
    )
    assert len(in_mm.joints) == 2
    assert {j.id for j in in_mm.joints} == {j.id for j in in_m.joints}


def test_a_joint_with_names_of_its_own_keeps_the_hash_of_the_names():
    model = ada.Assembly("model") / (
        ada.Part("p") / [ada.Beam("g1", (0, 0, 0), (2, 0, 0), "IPE200"), ada.Beam("g2", (1, 0, 0), (1, 2, 0), "IPE200")]
    )
    (joint,) = run_clash_check(model, source_key="m", options=BEAMS_ONLY).joints
    assert joint.id == _names_hash("beam-beam", "g1", "g2")
