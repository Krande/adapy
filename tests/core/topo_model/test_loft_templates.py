"""L1-A: the loft demo templates (box/column/jacket/floater) file under their own
structure in the viewer's Model panel, not "Unassigned".

The viewer's ``itemStructure`` (``utils/cellbuilder/include.ts``) only resolves a
loft band's structure when its member's ``STRUCTURE_NAME`` names a ``groups[]``
entry the SAME doc also carries -- a member with ``STRUCTURE_NAME`` set but no
matching group (or none at all) reads as "no structure" and the whole loft-only
model lands in the "Unassigned" bucket. The templates under ``templates_data/``
had neither, so every one of them hit that case. These tests pin the data half of
the fix: each template's loft members now name a structure, and that structure is
declared as a real group the same doc carries.
"""

from __future__ import annotations

from ada.topo_model.templates import procedural_template_specs


def _loft_template(slug: str) -> dict:
    for spec in procedural_template_specs():
        if spec["slug"] == f"adapy:{slug}":
            return spec["doc"]
    raise AssertionError(f"template adapy:{slug} is not registered")


def test_every_loft_template_names_a_real_structure():
    for slug in ("loft-box", "loft-column", "loft-jacket", "loft-floater"):
        doc = _loft_template(slug)
        members = doc.get("loft_members") or []
        assert members, f"{slug}: no loft_members at all"
        group_names = {g["name"] for g in (doc.get("groups") or []) if isinstance(g, dict) and g.get("name")}
        assert group_names, f"{slug}: no groups[] at all -- every member would be Unassigned"
        for member in members:
            name = member.get("STRUCTURE_NAME")
            assert name, f"{slug}: loft member {member.get('NAME')!r} has no STRUCTURE_NAME"
            assert name in group_names, (
                f"{slug}: loft member {member.get('NAME')!r} names structure {name!r}, "
                f"which is not one of this doc's groups ({sorted(group_names)}) -- it would still read as Unassigned"
            )


def test_a_multi_member_template_shares_one_structure():
    # The floater's eight members (four columns + four pontoons) are one jack-up-style
    # structure, not eight separate ones -- a single group, named by every member.
    doc = _loft_template("loft-floater")
    names = {m["STRUCTURE_NAME"] for m in doc["loft_members"]}
    assert names == {"Floater"}
    assert [g["name"] for g in doc["groups"]] == ["Floater"]
