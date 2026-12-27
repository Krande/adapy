"""The reader empties the two sections of a GeniE XML that it never looks at, the mesh map of each meshed analysis
and the guide points, so their elements are not held in memory while the model is built. Nothing else changes."""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET

import pytest

import ada
from ada.cadit.gxml.store import GUIDE_POINTS_PATH, MESH_MAP_PATH, GxmlStore
from ada.fem.formats import conversion_report


def _fill_sections(root: ET.Element) -> None:
    model = root.find("./model")

    analyses = model.find("analysis_domain/analyses")
    for name in ("Analysis1", "Analysis2"):
        analysis = ET.SubElement(analyses, "analysis", {"name": name})
        create_mesh = ET.SubElement(ET.SubElement(analysis, "activities"), "create_mesh")
        sets = ET.SubElement(ET.SubElement(create_mesh, "mirror_model"), "sets")
        ET.SubElement(sets, "set", {"set_ref": "group1", "id": "1"})
        mesh_map = ET.SubElement(create_mesh, "mesh_map")
        on_edge = ET.SubElement(mesh_map, "nodes_on_edge", {"concept_ref": "bm1", "entity": "1"})
        nodes = ET.SubElement(on_edge, "nodes")
        ET.SubElement(nodes, "node", {"id": "1"})
        ET.SubElement(nodes, "node", {"id": "2"})
        on_face = ET.SubElement(mesh_map, "elements_on_face", {"concept_ref": "pl1", "entity": "1"})
        ET.SubElement(ET.SubElement(on_face, "elements"), "element", {"id": "1"})

    utilities = model.find("utilities")
    if utilities is None:
        utilities = ET.SubElement(model, "utilities")
    guide_points = ET.SubElement(ET.SubElement(utilities, "guide_geometry"), "guide_points")
    for i in range(3):
        guide_point = ET.SubElement(guide_points, "guide_point", {"name": f"gp{i}"})
        ET.SubElement(guide_point, "point", {"x": str(i), "y": "0", "z": "0"})


def _without_sections(root: ET.Element) -> ET.Element:
    root = copy.deepcopy(root)
    for path in (MESH_MAP_PATH, GUIDE_POINTS_PATH):
        parent_path, tag = path.rsplit("/", 1)
        for parent in root.findall(parent_path):
            for section in parent.findall(tag):
                parent.remove(section)
    return root


@pytest.fixture
def xml_pair(tmp_path):
    """The same small model, with the two sections filled and without them."""
    part = ada.Part("part1") / (
        ada.Beam("bm1", (0, 0, 0), (2, 0, 0), "IPE200"),
        ada.Beam("bm2", (0, 1, 0), (2, 1, 0), "IPE200"),
        ada.Plate.from_3d_points("pl1", [(0, 0, 0), (2, 0, 0), (2, 1, 0), (0, 1, 0)], 0.01),
    )
    part.add_group("group1", [part.beams.from_name("bm1"), part.plates.from_name("pl1")])
    base = tmp_path / "base.xml"
    (ada.Assembly("assembly1") / part).to_genie_xml(base, embed_sat=True)

    tree = ET.parse(base)
    # a concept of a kind the reader does not read, so that the conversion report has something in it
    structure = ET.SubElement(tree.getroot().find("./model/structure_domain/structures"), "structure")
    ET.SubElement(structure, "stiffened_panel", {"name": "panel1"})
    _fill_sections(tree.getroot())

    filled, bare = tmp_path / "filled.xml", tmp_path / "bare.xml"
    tree.write(filled, encoding="utf-8")
    ET.ElementTree(_without_sections(tree.getroot())).write(bare, encoding="utf-8")
    return filled, bare


def _read(path, **kwargs):
    with conversion_report.collect() as report:
        store = GxmlStore(path, **kwargs)
        part = store.to_part()
    model = dict(
        beams=[(b.name, b.n1.p.tolist(), b.n2.p.tolist(), b.section.name, b.material.name) for b in part.beams],
        plates=[(p.name, [tuple(n) for n in p.poly.points3d], p.t, p.material.name) for p in part.plates],
        sets={name: [m.name for m in group.members] for name, group in part.groups.items()},
    )
    report_dict = report.to_dict()
    del report_dict["generated"]  # the time to the second, which can differ between two reads
    return store, model, report_dict


def test_unused_sections_are_emptied(xml_pair):
    filled, _ = xml_pair
    store = GxmlStore(filled)

    mesh_maps = store.xml_root.findall(MESH_MAP_PATH)
    guide_points = store.xml_root.findall(GUIDE_POINTS_PATH)
    assert (len(mesh_maps), len(guide_points)) == (2, 1)
    assert [len(section) for section in mesh_maps + guide_points] == [0, 0, 0]


def test_the_rest_of_the_tree_and_the_model_are_unchanged(xml_pair):
    filled, bare = xml_pair
    store, model, report = _read(filled)
    bare_store, bare_model, bare_report = _read(bare)

    def canonical(root):
        return ET.canonicalize(ET.tostring(root, encoding="unicode"), strip_text=True)

    assert canonical(_without_sections(store.xml_root)) == canonical(bare_store.xml_root)
    assert [name for name, *_ in model["beams"]] == ["bm1", "bm2"]
    assert [name for name, *_ in model["plates"]] == ["pl1"]
    assert model["sets"] == {"group1": ["bm1", "pl1"]}
    assert report["findings"]
    assert model == bare_model
    assert report == bare_report


def test_unused_sections_can_be_kept(xml_pair):
    filled, _ = xml_pair
    store, model, report = _read(filled, keep_unused_sections=True)
    _, default_model, default_report = _read(filled)

    def sections(root):
        found = root.findall(MESH_MAP_PATH) + root.findall(GUIDE_POINTS_PATH)
        return [ET.canonicalize(ET.tostring(e, encoding="unicode"), strip_text=True) for e in found]

    expected = sections(ET.parse(filled).getroot())
    assert len(expected) == 3
    assert sections(store.xml_root) == expected
    assert model == default_model
    assert report == default_report
