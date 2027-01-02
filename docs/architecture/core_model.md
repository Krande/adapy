# Core object model

Everything you model in adapy is a tree of `Part`s under one `Assembly`. Each node of the
tree is a `Root`, so it has a name, a guid, metadata, units and a parent. Physical objects
(beams, plates, shapes, pipes, walls) are `BackendGeom`s, which describe their own geometry.

## Class hierarchy

```mermaid
classDiagram
    direction TB
    class Root {
        name
        guid
        metadata
        units: Units
        parent
        change_type
        get_assembly()
        get_ancestors()
        remove()
    }
    class BackendGeom {
        placement: Placement
        color
        booleans
        elem_refs
        solid_geom() / shell_geom() / line_geom()
        solid_occ() / shell_occ() / line_occ()
        shape(geom_repr)
        shape_global()
        to_fem() · to_stp() · to_trimesh() · show()
    }
    class Part {
        fem: FEM
        concept_fem: ConceptFEM
        add_beam / add_plate / add_pipe / add_wall
        add_shape / add_part / add_joint / add_weld
        add_group / add_instance
        get_all_physical_objects()
        to_fem_obj()
        to_gltf() · to_trimesh_scene() · to_stp()
    }
    class Assembly {
        ifc_store: IfcStore
        to_ifc(writer)
        to_fem(name, fem_format, execute)
        to_genie_xml() · to_gnx() · to_pickle()
    }
    class Equipment {
        add_port()
    }
    class Connection
    class Beam {
        n1, n2: Node
        section: Section
        material: Material
        concept_fem: BeamConceptFEM
    }
    class Plate {
        poly
        thickness
        material
    }
    class Shape {
        geom
    }
    class Pipe {
        segments
    }
    class Wall
    class Section
    class Material

    Root <|-- BackendGeom
    BackendGeom <|-- Part
    Part <|-- Assembly
    Part <|-- Equipment
    Part <|-- Connection
    BackendGeom <|-- Beam
    BackendGeom <|-- Plate
    BackendGeom <|-- Shape
    BackendGeom <|-- Pipe
    BackendGeom <|-- Wall
    Root <|-- Section
    Root <|-- Material
    Part "1" o-- "*" Part : parts
    Part "1" o-- "*" BackendGeom : objects
    Beam --> Section
    Beam --> Material
    Plate --> Material
```

| Area | Classes | Where |
|---|---|---|
| Base | `Root`, `BackendGeom`, `Units` (`M`, `MM`), `GeomRepr` (`SOLID`, `SHELL`, `LINE`) | `ada/base/` |
| Hierarchy | `Assembly`, `Part`, `Equipment` | `ada/api/spatial/` |
| Beams | `Beam`, `BeamTapered`, `BeamSweep`, `BeamRevolve`, `BeamCurved` | `ada/api/beams/` |
| Plates | `Plate`, `PlateCurved` | `ada/api/plates/` |
| Primitives | `Shape`, `PrimBox`, `PrimCyl`, `PrimCone`, `PrimSphere`, `PrimExtrude`, `PrimRevolve`, `PrimSweep`, `BoolHalfSpace`, `ShapeProxy` | `ada/api/primitives/` |
| Piping | `Pipe`, `PipeSegStraight`, `PipeSegElbow` | `ada/api/piping/` |
| Walls | `Wall`, `WallInsert` | `ada/api/walls/` |
| Connections | `Connection`, `JointBase`, `ConnectionSpec`, `MemberCriteria` | `ada/api/connections/` |
| Fasteners | `Weld`, `Bolts` | `ada/api/fasteners.py` |
| Systems | `PipingSystem`, `DuctSystem`, `CableSystem`, … | `ada/api/systems/` |
| Sections | `Section` and subclasses (`SectionI`, `SectionBox`, `SectionTubular`, `SectionPoly`, `SectionGeneral`, …), profile library, string parser (`Section.from_str("IPE300")`) | `ada/sections/` |
| Materials | `Material`, `CarbonSteel`, `Aluminium`, `DnvGl16Mat` | `ada/materials/` |
| Placement | `Placement`, `Transform`, `Rotation`, `Instance`, `EquationOfPlane` | `ada/api/transforms.py` |

## Building a model

There are two ways to put objects into a part: `add_object` / `add_beam` / …, or the `/`
operator, which works like `pathlib`:

```python
import ada

bm = ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "IPE300")
pl = ada.Plate("pl1", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01)
a = ada.Assembly("MyAssembly") / (ada.Part("MyPart") / (bm, pl))
```

The `Assembly` is the root of the tree. It owns the `IfcStore` used for IFC export and
offers the whole-model exports (`to_ifc`, `to_fem`, `to_genie_xml`, `to_gnx`).

## Geometry on the object

Each physical object answers for its own geometry at two levels:

```mermaid
flowchart LR
    OBJ["Beam / Plate / Shape / Pipe …"]
    OBJ -- "solid_geom() · shell_geom() · line_geom()" --> G["ada.geom.Geometry<br/>(kernel-free description)"]
    OBJ -- "solid_occ() · shell_occ() · line_occ()" --> H["ShapeHandle<br/>(opaque CAD-kernel shape)"]
    H -. "cached by" .-> SC["ada.cad.shape_cache<br/>get_solid_occ()"]
    G -- "geom_to_occ_geom / NGEOM" --> H
    OBJ -- "shape_global()" --> W["world-space shape<br/>active_backend().transform(world_matrix())"]
```

The `*_geom()` methods return plain data (`ada.geom`), which the IFC writer, NGEOM
serialiser and tessellators consume without a kernel. The `*_occ()` methods build a kernel
shape through the active `ada.cad` backend and are cached by `ada.cad.shape_cache`.
To build many bodies up front, `shape_cache.prebuild_solids(objects, threads=0)` fills that
cache in one go and returns a per-object error (or None); under the adacpp backend the faceted
B-rep bodies among them (weld beads, `FacetedBrep` of plain polygons) are built together in
parallel in C++ (`ada.cad.build_solids` is the same over bare `ada.geom.Geometry`).
[Geometry & visualisation](geometry_and_visualisation.md) covers this in more detail.

## FEM ownership

Every `Part` owns:

- `part.fem`: an `ada.fem.FEM`, the finite element model of this part (nodes, elements, sets,
  sections, steps, loads, constraints). It is empty until you mesh the part
  (`to_fem_obj()`), read an FE deck into it (`ada.from_fem`) or build it by hand.
- `part.concept_fem`: a `ConceptFEM`, which holds concept-level loads and constraints
  defined on the physical objects rather than on mesh nodes.

See [FEA](fea.md).

## Configuration

`ada.config.Config` is a singleton settings tree. Values come from a config file and are
overridden by `ADA_<SECTION>_<KEY>` environment variables. `update_config_globally` sets the
variable and reloads.

| Section | Notable keys |
|---|---|
| `general` | `point_tol`, `mtol`, `use_experimental_cache` |
| `ifc` | `export_props`, `import_shape_geom` |
| `cad` | `lazy_shape_store`, `shape_store_compress`, `native_ngeom_export`, `ngeom_blob_cache`, `ngeom_blob_cache_mb` |
| `occ_tess` | `linear_deflection`, `angular_deg` |
| `meshing` | `check_hanging_nodes`, `array_backed` (default on: FEM meshes use `MeshArrays`) |
| `fem_convert_options` | `ecc_to_mpc`, `hinges_to_coupling` |
| `procedures` | `script_dir` |
| `geom` | `thickness_anchor`, `beam_no_offset_reference` |

Other sections: `gxml`, `sat`, `fea`, `code_aster`, `websockets`.

`geom_beam_no_offset_reference` (`ADA_GEOM_BEAM_NO_OFFSET_REFERENCE`) is what a beam that states no
offset (no `e1`/`e2`, justification NA or unset) has on its node line: `"centroid"` (the default)
puts the section's centroid there, as GeniE does; `"origin"` puts the profile origin there, i.e. an
angle's or a bulb flat's web top, a T's mid-height and the back of a channel's web at mid-height. For an
I, a box or a tube the two are the same point. The solid, the COG, the FEM eccentricity (Sesam GECCEN, Code_Aster offset nodes), the IFC, STEP
and GLB exports, the E3D JUSLINE and the GeniE/IFC/FEM readers all follow it; under `"origin"` a
no-offset angle, T or channel carries its centroid shift as an eccentricity.

The setting is for straight beams. Along a curved path (`BeamCurved`, `BeamRevolve`, `BeamSweep`) a channel has
its centroid and every other section its profile origin, whatever the setting says: such a beam states no
offset, so a file could not say which of the two it is.

With an offset the setting has no say. `e1`/`e2` run from the profile origin to the node. Flush moves a
section up or down only, so a channel has its centroid straight below or above the node line.

An IFC file adapy wrote while channels had the back of the web on the node line is read with its nodes and
its bodies where they are in the file: the distance between the beam's `Axis` and its body becomes
`e1`/`e2`. A file of another program states no such thing, so its channels keep their body and have the line
of the extrusion as node line.

```python
from ada.config import Config

Config().update_config_globally("geom_beam_no_offset_reference", "origin")
```
