"""The native IFC writer measured against the ifcopenshell writer, on the same export plan.

One model is built once and written twice -- ``to_ifc(writer="native")`` (adacpp's
``stream_ngeom_to_ifc``) and ``to_ifc(writer="ifcopenshell")`` -- and both files are read back
through ifcopenshell, the oracle (a test dependency only). The models are public: the built-in
steel-structure demo (the browser's procedural export path, detail LOD with adapy's detailing) and
a small synthetic probe of the object kinds the procedural builders use (metres and millimetres).

Each feature is one test, comparing per product (paired by GlobalId, else by name):

- ``class_counts``: products per IFC class.
- ``guids``: each product's GlobalId (the object's own, never one derived from file position).
- ``classes``: each product's IFC class.
- ``geometry``: each product's world bounding box, in metres, within tolerance.
- ``openings``: the openings voiding each product, by GlobalId.
- ``psets``: each product's flat property sets.
- ``materials``: each product's material names.
- ``spatial``: the spatial structure (class and name of every spatial element / assembly) and
  each product's container.
- ``groups``: groups and systems with their members.
- ``member_profiles``: how each extruded member states its section and material (the swept
  area's profile class, the material association's class) -- the native writer is the default
  only once this matches on beams.

A difference the native writer is known not to cover yet is listed in ``KNOWN_GAPS`` with the
adacpp (or adapy) work it waits on; the test then xfails with the gap list. A listed gap that no
longer shows fails the test, so the list only ever shrinks: remove the entry as the work lands.
"""

from __future__ import annotations

import collections
import dataclasses
import functools
import json
import pathlib

import numpy as np
import pytest

import ada
from ada.cadit.ifc import backend as ib
from ada.cadit.ifc.native_caps import writer_records_version

pytest.importorskip("ifcopenshell")
import ifcopenshell  # noqa: E402
import ifcopenshell.geom  # noqa: E402
import ifcopenshell.util.element as ifc_el  # noqa: E402

pytestmark = pytest.mark.skipif(
    not ib.NativeIfcBackend().available() or "write.shapes" not in ib.NativeIfcBackend().capabilities(),
    reason="adacpp without the native IFC writer",
)

FEATURES = (
    "class_counts",
    "guids",
    "classes",
    "geometry",
    "openings",
    "psets",
    "materials",
    "spatial",
    "groups",
    "csg_items",
    "member_profiles",
)

#: The writer-records level of the installed adacpp (``native_caps``): 1 = generic product records
#: and ``model=``; 2 = material profile sets and parametric / shared profiles. A gap waits on a level.
WRITER_RECORDS_LEVEL = writer_records_version()

# ------------------------------------------------------------------------------------- models


def _steel_demo():
    from ada.topo_model.compile import build_procedural_assembly
    from ada.topo_model.templates import _steel_structure_demo_doc

    return build_procedural_assembly(
        _steel_structure_demo_doc(), name="SteelDemo", lod="detail", detailing="adapy-default"
    )


def _probe(units: str):
    """Synthetic: a Part with metadata, a beam with property sets, a tapered beam, a plate with a
    box opening, a box with a ``Properties`` set, a group. Built in metres; ``units="mm"``
    converts the finished model."""
    a = ada.Assembly("Probe")
    p = a.add_part(ada.Part("Deck", metadata={"deck_info": {"level": 1, "kind": "main"}}))
    b = p.add_beam(ada.Beam("bm1", (0, 0, 0), (5, 0, 0), "IPE300"))
    b.metadata["props"] = {"FUNCTION": "primary", "NAME": "x"}
    p.add_beam(ada.BeamTapered("bt1", (0, 2, 0), (5, 2, 0), "TG600x300x20x30", "TG400x300x20x30"))
    pl = p.add_plate(ada.Plate("pl1", [(0, 0), (2, 0), (2, 2), (0, 2)], 0.02, origin=(0, 0, 3)))
    pl.add_boolean(ada.PrimBox("hole", (0.5, 0.5, 2.9), (1, 1, 3.1)))
    p.add_shape(ada.PrimBox("box1", (6, 0, 0), (7, 1, 1), metadata={"Properties": {"FUNCTION": "eq"}}))
    p.add_shape(ada.PrimCyl("cyl1", (8, 0, 0), (8, 0, 1), 0.2))
    p.add_shape(ada.PrimCone("cone1", (9, 0, 0), (9, 0, 1), 0.3))
    p.add_shape(ada.PrimSphere("sph1", (10, 0, 0.5), 0.4))
    p.add_group("grp1", [b, pl])
    if units != "m":
        a.units = units
    return a


MODELS = {"steel_demo": _steel_demo, "probe_m": lambda: _probe("m"), "probe_mm": lambda: _probe("mm")}


# ------------------------------------------------------------------------------------- known gaps


@dataclasses.dataclass(frozen=True)
class Gap:
    reason: str
    #: Models it applies to (None: every model).
    models: frozenset[str] | None = None
    #: Oracle classes (ifcopenshell-written side) of the products it covers (None: any).
    classes: frozenset[str] | None = None
    #: Product names it covers (None: any).
    names: frozenset[str] | None = None
    #: It applies while the installed writer-records level is below ``until`` (None: no level
    #: closes it) and from level ``since`` on (a gap a level exposes).
    until: int | None = 1
    since: int = 0

    def applies(self, model: str) -> bool:
        if self.until is not None and WRITER_RECORDS_LEVEL >= self.until:
            return False
        if WRITER_RECORDS_LEVEL < self.since:
            return False
        return self.models is None or model in self.models

    def covers(self, diff: dict) -> bool:
        if self.classes is not None and diff.get("class") not in self.classes:
            return False
        return self.names is None or diff.get("name") in self.names


_ROUTED = frozenset({"IfcCableSegment", "IfcDuctSegment", "IfcPipeSegment", "IfcPipeFitting", "IfcCableFitting"})
_EQUIPMENT = frozenset({"IfcPump", "IfcTank"})
_NON_MEMBERS = _ROUTED | _EQUIPMENT | {"IfcBuildingElementProxy", "IfcFastener"}
#: Products written from a section or a plate outline (``member_profiles`` compares these).
_SECTIONED = frozenset({"IfcBeam", "IfcColumn", "IfcMember", "IfcPlate"}) | _ROUTED
_DEMO = frozenset({"steel_demo"})
_PROBES = frozenset({"probe_m", "probe_mm"})
#: The steel demo's pipe penetration detail (topo_model.penetration): hollow cylinders.
_HOLLOW_CSG = frozenset({"CoolingWater_pen_00_sleeve", "CoolingWater_pen_00_collar"})

KNOWN_GAPS: dict[str, list[Gap]] = {
    "class_counts": [
        Gap(
            "a solid record has no class: pipes, cable/duct segments, fittings and equipment are written as "
            "IfcBuildingElementProxy (adacpp step 3: generic product records)",
            _DEMO,
        ),
        Gap("welds are not written natively (adacpp step 3: IfcFastener product + axis)", _DEMO),
        Gap(
            "BeamTapered has no NGEOM encoding: skipped natively (adacpp step 3: extrusion.end_profile -> "
            "IfcExtrudedAreaSolidTapered)",
            _PROBES,
        ),
    ],
    "guids": [
        Gap(
            "a solid record has no GlobalId field: the emitter derives proxies' GlobalIds from their order "
            "(adacpp step 3: guid on product records)",
            None,
            _NON_MEMBERS,
        ),
    ],
    "classes": [
        Gap("a solid record has no class (adacpp step 3: generic product records)", _DEMO, _ROUTED | _EQUIPMENT),
    ],
    "geometry": [
        Gap(
            "the legacy header states no plane angle unit, so a reader takes IfcRevolvedAreaSolid.Angle "
            "otherwise and every elbow bends the other way (~0.15 m; adacpp: PLANEANGLEUNIT in the unit "
            "assignment)",
            _DEMO,
            frozenset({"IfcPipeFitting", "IfcCableFitting"}),
        ),
        Gap(
            "a fixed-reference sweep is written as an IfcSweptDiskSolid of the profile's circumscribed "
            "radius: box ducts and cable trays become tubes (adacpp step 3: 'sweep' body -> "
            "IfcFixedReferenceSweptAreaSolid)",
            _DEMO,
            frozenset({"IfcCableSegment", "IfcDuctSegment"}),
        ),
        Gap(
            "a CSG cylinder / cone meshes to nothing in the ifcopenshell-written file (ifcopenshell 0.9 builds "
            "no shape for them) and to an extrusion natively (adacpp level 3: CSG `items`)",
            None,
            frozenset({"IfcBuildingElementProxy"}),
            until=3,
        ),
        Gap(
            "the ifcopenshell writer tessellates a plain Shape (an equipment body) and a millimetre-model "
            "sphere into an IfcTriangulatedFaceSet ifcopenshell itself builds no shape from; the native "
            "writer states the solid (from level 3)",
            frozenset({"steel_demo", "probe_mm"}),
            frozenset({"IfcBuildingElementProxy"}),
            frozenset({"SB1_body", "SB2_body", "HVAC1_body", "sph1"}),
            until=None,
            since=3,
        ),
        Gap(
            "a hollow CSG cylinder (a pipe penetration's sleeve and collar: a cylinder with a bore boolean) "
            "is a bare IfcRightCircularCylinder plus an opening from the ifcopenshell writer, which "
            "ifcopenshell 0.9 builds no shape from; the native writer states the IfcBooleanResult",
            _DEMO,
            frozenset({"IfcBuildingElementProxy"}),
            _HOLLOW_CSG,
            until=None,
            since=3,
        ),
    ],
    "csg_items": [
        Gap(
            "CSG primitives are written natively from their solid (an extrusion), not as IfcBlock / "
            "IfcRightCircularCylinder / IfcRightCircularCone / IfcSphere (adacpp level 3: `items`)",
            None,
            frozenset({"IfcBuildingElementProxy"}),
            until=3,
        ),
        Gap(
            "a hollow CSG cylinder's native body is an IfcBooleanResult (cylinder minus bore), not a "
            "top-level IfcRightCircularCylinder",
            _DEMO,
            frozenset({"IfcBuildingElementProxy"}),
            _HOLLOW_CSG,
            until=None,
            since=3,
        ),
    ],
    "openings": [],
    "psets": [
        Gap(
            "property sets are written on member records only (adacpp step 3: psets on product records)",
            None,
            _NON_MEMBERS,
        ),
    ],
    "materials": [
        Gap(
            "materials are written on member records only (adacpp step 3: material on product records)",
            None,
            _NON_MEMBERS,
        ),
        Gap(
            "the ifcopenshell writer drops a shape material the assembly does not list (an equipment "
            "body's ad-hoc material); the native writer states it",
            _DEMO,
            frozenset({"IfcBuildingElementProxy"}),
            until=None,
            since=1,
        ),
    ],
    "member_profiles": [
        Gap(
            "a member's section is written as a polyline profile with a plain material association, where "
            "the ifcopenshell writer writes an IfcMaterialProfileSetUsage over the section's profile "
            "(adacpp writer records level 2: material_profile)",
            None,
            frozenset({"IfcBeam"}) | _ROUTED,
            until=2,
        ),
    ],
    "spatial": [
        Gap(
            "the legacy record form writes every Part as a nested IfcSpatialZone under one root zone "
            "(adacpp step 3: model['spatial'] with each level's class, GlobalId and property sets)",
        ),
    ],
    "groups": [
        Gap(
            "groups and distribution systems are not written natively (adacpp step 3: model['groups'])",
        ),
    ],
}


# ------------------------------------------------------------------------------------- the two files


@functools.lru_cache(maxsize=None)
def _written(model: str, out_dir: str) -> dict[str, pathlib.Path]:
    # One build, so both files state the same objects (a build mints fresh GlobalIds). The native
    # writer goes first: it leaves the model as it found it, while the ifcopenshell writer's sync
    # marks it written.
    a = MODELS[model]()
    out = {}
    for writer in ("native", "ifcopenshell"):
        path = pathlib.Path(out_dir) / f"{model}-{writer}.ifc"
        a.to_ifc(path, file_obj_only=False, writer=writer)
        out[writer] = path
    return out


def _psets(p) -> dict:
    """Flat property sets (nested values left out: the ifcopenshell writer writes them invalidly)."""
    out = {}
    for rel in getattr(p, "IsDefinedBy", None) or []:
        if not rel.is_a("IfcRelDefinesByProperties"):
            continue
        ps = rel.RelatingPropertyDefinition
        if not ps.is_a("IfcPropertySet"):
            continue
        props = {}
        for prop in ps.HasProperties or []:
            if prop.is_a("IfcPropertySingleValue"):
                v = prop.NominalValue.wrappedValue if prop.NominalValue is not None else None
                props[prop.Name] = round(v, 6) if isinstance(v, float) else v
        if props:
            out[ps.Name] = props
    return out


def _body_profile(p) -> str | None:
    """The profile class of an extruded body's swept area (through clipping booleans), else None."""
    for rep in p.Representation.Representations or []:
        if rep.RepresentationIdentifier != "Body":
            continue
        for item in rep.Items:
            while item.is_a("IfcBooleanResult"):
                item = item.FirstOperand
            if item.is_a("IfcSweptAreaSolid"):
                return item.SweptArea.is_a()
    return None


_CSG = {
    "IfcBlock": ("XLength", "YLength", "ZLength"),
    "IfcRightCircularCylinder": ("Height", "Radius"),
    "IfcRightCircularCone": ("Height", "BottomRadius"),
    "IfcSphere": ("Radius",),
}


def _csg_items(p) -> list | None:
    """A CSG body's items by class, dimensions and world position (compared by attribute:
    ifcopenshell 0.9 builds no shape for a cylinder or a cone from either writer), else None."""
    import ifcopenshell.util.placement as ifc_pl

    out = []
    world = ifc_pl.get_local_placement(p.ObjectPlacement) if p.ObjectPlacement is not None else np.eye(4)
    for rep in p.Representation.Representations or []:
        if rep.RepresentationIdentifier != "Body":
            continue
        for item in rep.Items:
            if item.is_a() not in _CSG:
                continue
            loc = item.Position.Location.Coordinates if item.Position is not None else (0.0, 0.0, 0.0)
            origin = world @ np.array([*loc, 1.0])
            dims = tuple(round(float(getattr(item, a)), 6) for a in _CSG[item.is_a()])
            out.append((item.is_a(), dims, tuple(np.round(origin[:3], 6))))
    return sorted(out) or None


@functools.lru_cache(maxsize=None)
def _oracle(path: pathlib.Path) -> dict:
    f = ifcopenshell.open(str(path))
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    boxes: dict[str, tuple] = {}
    it = ifcopenshell.geom.iterator(settings, f)
    if it.initialize():
        while True:
            sh = it.get()
            v = np.asarray(sh.geometry.verts, dtype=float).reshape(-1, 3)
            if len(v) and len(sh.geometry.faces):
                boxes[sh.guid] = (v.min(0), v.max(0))
            if not it.next():
                break
    products = {}
    for p in f.by_type("IfcElement"):
        if p.is_a("IfcOpeningElement") or p.Representation is None:
            continue
        parent = ifc_el.get_aggregate(p) or ifc_el.get_container(p)
        products[p.GlobalId] = {
            "guid": p.GlobalId,
            "class": p.is_a(),
            "name": p.Name,
            "bbox": boxes.get(p.GlobalId),
            "openings": sorted(r.RelatedOpeningElement.GlobalId for r in (p.HasOpenings or [])),
            "psets": _psets(p),
            "materials": sorted({m.Name for m in ifc_el.get_materials(p) if getattr(m, "Name", None)}),
            "parent": (parent.is_a(), parent.Name) if parent is not None else None,
            "profile": _body_profile(p),
            "csg": _csg_items(p),
            "mat_assoc": sorted(
                r.RelatingMaterial.is_a() for r in (p.HasAssociations or []) if r.is_a("IfcRelAssociatesMaterial")
            ),
        }
    spatial = sorted(
        (e.is_a(), e.Name or "")
        for e in f.by_type("IfcSpatialElement") + f.by_type("IfcElementAssembly")
        if not e.is_a("IfcSpatialZone") or e.Name != "Model"
    )
    groups = sorted(
        (
            g.is_a(),
            g.Name or "",
            tuple(sorted(o.GlobalId for r in (g.IsGroupedBy or []) for o in r.RelatedObjects)),
        )
        for g in f.by_type("IfcGroup")
    )
    return {"products": products, "spatial": spatial, "groups": groups}


def _pairs(ios: dict, nat: dict) -> list[tuple[dict, dict]]:
    by_name = {v["name"]: v for v in nat.values()}
    out = []
    for g, a in ios.items():
        b = nat.get(g) or by_name.get(a["name"])
        if b is not None:
            out.append((a, b))
    return out


def _diffs(model: str, feature: str, out_dir: str) -> list[dict]:
    paths = _written(model, out_dir)
    o, n = _oracle(paths["ifcopenshell"]), _oracle(paths["native"])
    op, np_ = o["products"], n["products"]
    out: list[dict] = []
    if feature == "class_counts":
        co = collections.Counter(v["class"] for v in op.values())
        cn = collections.Counter(v["class"] for v in np_.values())
        for cls in sorted(set(co) | set(cn)):
            if co[cls] != cn[cls]:
                out.append({"class": cls, "msg": f"{cls}: ifcopenshell {co[cls]}, native {cn[cls]}"})
        return out
    if feature == "spatial":
        if o["spatial"] != n["spatial"]:
            out.append({"msg": f"spatial elements: ifcopenshell {o['spatial'][:6]}..., native {n['spatial'][:6]}..."})
        for a, b in _pairs(op, np_):
            if a["parent"] != b["parent"]:
                out.append({**a, "msg": f"{a['name']}: container {a['parent']} != {b['parent']}"})
        return out
    if feature == "groups":
        if o["groups"] != n["groups"]:
            out.append(
                {"msg": f"groups: ifcopenshell {[g[:2] for g in o['groups']]}, native {[g[:2] for g in n['groups']]}"}
            )
        return out
    for a, b in _pairs(op, np_):
        if feature == "guids" and a["guid"] != b["guid"]:
            out.append({**a, "msg": f"{a['name']} ({a['class']}): {a['guid']} != {b['guid']}"})
        elif feature == "classes" and a["class"] != b["class"]:
            out.append({**a, "msg": f"{a['name']}: {a['class']} != {b['class']}"})
        elif feature == "geometry":
            if a["bbox"] is None and b["bbox"] is None:
                continue
            if a["bbox"] is None or b["bbox"] is None:
                out.append({**a, "msg": f"{a['name']} ({a['class']}): body only on one side"})
                continue
            lo, hi = a["bbox"]
            tol = max(2e-3, 0.01 * float(np.linalg.norm(hi - lo)))
            d = max(float(np.abs(lo - b["bbox"][0]).max()), float(np.abs(hi - b["bbox"][1]).max()))
            if d > tol:
                out.append({**a, "msg": f"{a['name']} ({a['class']}): bbox off by {d:.3g} m"})
        elif feature == "openings" and a["openings"] != b["openings"]:
            out.append(
                {
                    **a,
                    "msg": f"{a['name']} ({a['class']}): {len(a['openings'])} != {len(b['openings'])} openings or GUIDs differ",
                }
            )
        elif feature == "psets" and json.dumps(a["psets"], sort_keys=True, default=str) != json.dumps(
            b["psets"], sort_keys=True, default=str
        ):
            out.append({**a, "msg": f"{a['name']} ({a['class']}): {sorted(a['psets'])} != {sorted(b['psets'])}"})
        elif (
            feature == "member_profiles"
            and a["class"] in _SECTIONED
            and (a["profile"], a["mat_assoc"]) != (b["profile"], b["mat_assoc"])
        ):
            out.append(
                {
                    **a,
                    "msg": f"{a['name']} ({a['class']}): {a['profile']} {a['mat_assoc']} != "
                    f"{b['profile']} {b['mat_assoc']}",
                }
            )
        elif feature == "csg_items" and a["csg"] is not None and a["csg"] != b["csg"]:
            out.append({**a, "msg": f"{a['name']} ({a['class']}): {a['csg']} != {b['csg']}"})
        elif feature == "materials" and a["materials"] != b["materials"]:
            out.append({**a, "msg": f"{a['name']} ({a['class']}): {a['materials']} != {b['materials']}"})
    return out


@pytest.fixture(scope="module")
def out_dir(tmp_path_factory) -> str:
    return str(tmp_path_factory.mktemp("native_writer_parity"))


@pytest.mark.parametrize("feature", FEATURES)
@pytest.mark.parametrize("model", sorted(MODELS))
def test_native_writer_matches_ifcopenshell_writer(model, feature, out_dir):
    diffs = _diffs(model, feature, out_dir)
    gaps = [g for g in KNOWN_GAPS.get(feature, []) if g.applies(model)]
    unknown = [d for d in diffs if not any(g.covers(d) for g in gaps)]
    stale = [g for g in gaps if not any(g.covers(d) for d in diffs)]
    head = f"{model} [{feature}]"
    if unknown:
        pytest.fail(
            f"{head}: {len(unknown)} difference(s) not in KNOWN_GAPS: " + "; ".join(d["msg"] for d in unknown[:8])
        )
    if stale:
        pytest.fail(
            f"{head}: listed gap(s) no longer show -- remove them from KNOWN_GAPS: "
            + "; ".join(g.reason for g in stale)
        )
    if diffs:
        pytest.xfail(f"{head}: {len(diffs)} known difference(s): " + " | ".join(g.reason for g in gaps))
