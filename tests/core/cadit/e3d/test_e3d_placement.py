"""Where a model lands in E3D: the placement plan, with and without a chosen root, and that the
macro creates exactly the plan's elements, each from its own parent."""

from __future__ import annotations

import re

import numpy as np
import pytest

import ada
from ada.cadit.e3d.placement import E3DRoot, placement_plan
from ada.cadit.e3d.write_mac import E3DWriter


def _deep() -> ada.Assembly:
    """ADA > Zone_A > Stru_A > Frame_A > Sub_A > Sub_B, beams in Frame_A and Sub_B."""
    asm = ada.Assembly("ADA")
    zone, stru, frame, sub_a, sub_b = (ada.Part(n) for n in ("Zone_A", "Stru_A", "Frame_A", "Sub_A", "Sub_B"))
    asm / zone
    zone / stru
    stru / frame
    frame / sub_a
    sub_a / sub_b
    frame / ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "HEA300", "S355")
    sub_b / ada.Beam("bm2", (0, 1, 0), (1, 1, 0), "HEA300", "S355")
    return asm


def _flat() -> ada.Assembly:
    """An IFC-like flat model: geometry directly in a part right under the assembly."""
    asm = ada.Assembly("ADA")
    storey = ada.Part("Storey_1")
    asm / storey
    storey / (
        ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "HEA300", "S355"),
        ada.Plate("pl1", points=((0, 0), (1, 0), (1, 1), (0, 1)), t=0.01, mat="S355"),
    )
    return asm


def _rows(plan):
    return [(p.path, p.name, p.level, p.parent, p.beams, p.plates, p.implicit) for p in plan]


def test_without_a_root_levels_follow_depth_and_sbfr_nests():
    assert _rows(placement_plan(_deep())) == [
        ("", "/ADA", "SITE", None, 0, 0, False),
        ("Zone_A", "/Zone_A", "ZONE", "/ADA", 0, 0, False),
        ("Zone_A/Stru_A", "/Stru_A", "STRU", "/Zone_A", 0, 0, False),
        ("Zone_A/Stru_A/Frame_A", "/Frame_A", "FRMW", "/Stru_A", 1, 0, False),
        ("Zone_A/Stru_A/Frame_A/Sub_A", "/Sub_A", "SBFR", "/Frame_A", 0, 0, False),
        ("Zone_A/Stru_A/Frame_A/Sub_A/Sub_B", "/Sub_B", "SBFR", "/Sub_A", 1, 0, False),
    ]


def test_geometry_above_frmw_gets_implicit_levels_down_to_a_frmw():
    plan = placement_plan(_flat())
    assert _rows(plan) == [
        ("", "/ADA", "SITE", None, 0, 0, False),
        ("Storey_1", "/Storey_1", "ZONE", "/ADA", 0, 0, False),
        ("Storey_1", "/Storey_1_STRU", "STRU", "/Storey_1", 0, 0, True),
        ("Storey_1", "/Storey_1_FRMW", "FRMW", "/Storey_1_STRU", 1, 1, True),
    ]


def test_a_root_takes_the_written_parts_place():
    plan = placement_plan(_flat(), E3DRoot("STRU", "/MY-STRU"))
    assert _rows(plan) == [
        ("Storey_1", "/Storey_1", "FRMW", "/MY-STRU", 1, 1, False),
    ]


def test_a_sbfr_root_nests_everything_as_sbfr():
    plan = placement_plan(_deep(), E3DRoot("SBFR", "MY-SBFR"))
    assert {p.level for p in plan} == {"SBFR"}
    assert plan[0].parent == "/MY-SBFR"


def test_geometry_of_the_written_part_goes_into_the_root_or_below_it():
    asm = ada.Assembly("ADA")
    asm / ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "HEA300", "S355")

    in_frmw = placement_plan(asm, E3DRoot("FRMW", "/F1"))
    assert _rows(in_frmw) == [("", "/F1", "FRMW", None, 1, 0, False)]
    assert in_frmw[0].create is False

    in_zone = placement_plan(asm, E3DRoot("ZONE", "/Z1"))
    assert _rows(in_zone) == [
        ("", "/ADA_STRU", "STRU", "/Z1", 0, 0, True),
        ("", "/ADA_FRMW", "FRMW", "/ADA_STRU", 1, 0, True),
    ]


def test_a_bad_root_is_refused():
    with pytest.raises(ValueError, match="PART"):
        E3DRoot("PART", "/X")
    with pytest.raises(ValueError, match="empty"):
        E3DRoot("ZONE", "/")


def _created(mac: str) -> list[tuple[str, str]]:
    return re.findall(r"^\s*new (site|zone|stru|frmw|sbfr) (\S+)$", mac, flags=re.M)


@pytest.mark.parametrize("root", [None, E3DRoot("ZONE", "/Z1")])
def test_the_macro_creates_exactly_the_plan_from_each_parent(root):
    model = _flat()
    writer = E3DWriter(root=root)
    plan = writer.placement_plan(model)
    mac = writer.write_macro(model)
    assert _created(mac) == [(p.level.lower(), p.name) for p in plan if p.create]
    for p in plan:
        if p.parent:
            # find-or-create scoped to, and started from, the element's own parent
            assert f"{p.parent}\nvar !count COLLECT ALL {p.level} WITH ( NAME EQ '{p.name}' ) FOR {p.parent}" in mac
    # the geometry follows its holder: GENSEC and PANEL come after the FRMW is CE
    holder = [p for p in plan if p.beams or p.plates][-1]
    assert mac.index(f"$!{holder.level.lower()}") < mac.index("new GENSEC") < mac.index("new PANEL")


def test_each_element_says_whether_it_is_new_or_already_there():
    """The find-or-create of every element prints what it does. On a first import every element is
    new; the message names that as creating, not as a failed lookup."""
    model = _flat()
    writer = E3DWriter()
    plan = writer.placement_plan(model)
    mac = writer.write_macro(model)
    for p in plan:
        lvl = p.level.lower()
        assert f"$P {lvl} [{p.name}] is new: creating it" in mac
        assert f"$P {lvl} [{p.name}] exists: adding to it" in mac
    assert "NOT found" not in mac


def _repeated() -> ada.Assembly:
    """Two zones whose parts reuse names, an empty part, a name with a space -- as a pm-engine
    model has them."""
    asm = ada.Assembly("ADA")
    for z in ("mini_fw1", "mini_fw2"):
        zone, rooms, fw1, empty = ada.Part(z), ada.Part("rooms"), ada.Part("fw1"), ada.Part("XML Import")
        asm / zone
        zone / rooms
        zone / empty
        rooms / fw1
        fw1 / ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "HEA300", "S355")
    return asm


def test_names_repeated_in_the_model_are_qualified_by_their_owner():
    plan = placement_plan(_repeated(), E3DRoot("SITE", "/T"))
    names = [p.name for p in plan]
    assert names == [
        "/mini_fw1",
        "/mini_fw1/rooms",
        "/mini_fw1/rooms/fw1",
        "/mini_fw2",
        "/mini_fw2/rooms",
        "/mini_fw2/rooms/fw1",
    ]
    assert len(set(names)) == len(names)


def test_empty_parts_are_left_out_unless_asked():
    assert not any("XML" in p.name for p in placement_plan(_repeated()))
    kept = [p.name for p in placement_plan(_repeated(), prune_empty=False)]
    assert "/mini_fw1/XML_Import" in kept  # also: no space in an E3D name


def test_names_already_in_the_project_are_not_reused():
    from ada.cadit.e3d.placement import E3DNamer

    plan = placement_plan(_flat(), namer=E3DNamer(taken=["/Storey_1", "ADA"]))
    assert [p.name for p in plan][:2] == ["/ADA-2", "/Storey_1-2"]


def test_element_names_are_unique_across_the_macro():
    mac = E3DWriter(root=E3DRoot("SITE", "/T")).write_macro(_repeated())
    gensecs = re.findall(r"^new GENSEC (\S+)$", mac, flags=re.M)
    assert gensecs == ["/mini_fw1/rooms/fw1/bm1", "/mini_fw2/rooms/fw1/bm1"]


@pytest.mark.parametrize(
    "xdir, normal, expect",
    [
        # symmetric rotation (rows == columns): was right by luck
        ((0, 1, 0), (0, 0, -1), "Y is E and Z is D"),
        # not symmetric: ydir is W, and reading rows wrote E -- the plate landed a width off
        ((0, 1, 0), (0, 0, 1), "Y is W and Z is U"),
        ((1, 0, 0), (0, 0, 1), "Y is N and Z is U"),
    ],
)
def test_panel_orientation_follows_the_plates_own_axes(xdir, normal, expect):
    pl = ada.Plate("pl", points=((0, 0), (3.25, 0), (3.25, -3.25), (0, -3.25)), t=0.01, xdir=xdir, normal=normal)
    poly = pl.poly
    assert np.allclose(np.cross(poly.normal, poly.xdir), poly.ydir)
    pml = E3DWriter().create_plate_pml(pl)
    assert f"ORI {expect}" in pml
    # and the ORI's axes are the plate's: Y = ydir, Z = normal
    words = {"E": (1, 0, 0), "W": (-1, 0, 0), "N": (0, 1, 0), "S": (0, -1, 0), "U": (0, 0, 1), "D": (0, 0, -1)}
    y, z = expect.split()[2], expect.split()[6]
    assert np.allclose(words[y], poly.ydir) and np.allclose(words[z], poly.normal)


def test_a_new_site_goes_into_the_database_asked_for():
    """A project may refuse a SITE made outside its generator; one made in a named (e.g. deferred)
    database is allowed. Only the SITE names the DB -- everything below it lives there."""
    mac = E3DWriter(site_db="TEAM/DESIGN-TEMP").write_macro(_flat())
    assert "/*\nvar !count COLLECT ALL SITE WITH ( NAME EQ '/ADA' )" in mac
    assert "new site /ADA DB TEAM/DESIGN-TEMP" in mac
    assert mac.count(" DB TEAM/") == 1
    # without a root SITE to create, the option changes nothing
    assert " DB " not in E3DWriter(root=E3DRoot("ZONE", "/Z"), site_db="X/Y").write_macro(_flat())


def test_to_aveva_mac_takes_a_root(tmp_path):
    dest = tmp_path / "m.mac"
    _flat().to_aveva_mac(dest, root=("STRU", "/MY-STRU"))
    text = dest.read_text()
    assert "under /MY-STRU" in text and "new frmw /Storey_1" in text and "new site" not in text
