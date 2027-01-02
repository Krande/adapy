# Geometry & visualisation

adapy separates *describing* geometry from *building* it:

- **`ada.geom`** is a kernel-free, IFC-like vocabulary of solids, curves and surfaces. Every
  physical object can produce it without a CAD kernel.
- **`ada.cad`** is the boundary to a CAD kernel. It defines the `CadBackend` protocol and
  selects an implementation at runtime: **adacpp** (native C++ on OpenCascade, preferred) or
  **pythonocc** (`ada.occ`).
- **`ada.visit`** turns models, FE meshes and FE results into glTF/GLB scenes for the viewers.

## Layers

```mermaid
flowchart TB
    subgraph objects["Physical objects (ada.api)"]
        OBJ["Beam · Plate · Shape · Pipe · Wall"]
    end

    subgraph geom["ada.geom (kernel-free)"]
        G["Geometry(id, geometry, color)"]
        SOL["solids.py<br/>ExtrudedAreaSolid · RevolvedAreaSolid<br/>FixedReferenceSweptAreaSolid · SweptDiskSolid<br/>Box · Cylinder · AdvancedBrep …"]
        CUR["curves.py<br/>Line · ArcLine · IndexedPolyCurve<br/>BSplineCurveWithKnots …"]
        SUR["surfaces.py<br/>profiles · AdvancedFace · ClosedShell …"]
        BOOL["booleans.py · placement.py"]
        G --- SOL & CUR & SUR & BOOL
    end

    subgraph cad["ada.cad (backend boundary)"]
        PROTO["CadBackend protocol<br/>build · primitives · booleans · tessellate<br/>tessellate_batch · STEP I/O · topology verbs"]
        SEL["select_backend()<br/>prefer arg → ADAPY_CAD_BACKEND → adacpp → pythonocc"]
        BM["BatchMesh<br/>positions f32 · indices u32 · normals<br/>groups: MeshGroup(node_id, start, length, …)"]
        CACHE["shape_cache.get_solid_occ()"]
        DOC["doc.py · DocBackend<br/>(OCAF/XCAF documents)"]
    end

    subgraph backends["Backends"]
        ACPP["AdacppBackend<br/>adacpp (C++ / OCCT)"]
        OCC["ada.occ · OccBackend<br/>pythonocc · geom_to_occ_geom · OCCStore"]
    end

    NGEOM["ada.cadit.ngeom<br/>binary geometry interchange<br/>ada.geom → adacpp"]

    OBJ -- "solid_geom()" --> G
    OBJ -- "solid_occ()" --> CACHE --> PROTO
    PROTO --> SEL
    SEL --> ACPP
    SEL --> OCC
    G -- "geom_to_occ_geom" --> OCC
    G -- "serialize_geometries" --> NGEOM --> ACPP
    PROTO -- "tessellate_batch" --> BM

    click OBJ href "architecture/core_model/#geometry-on-the-object" "solid_geom() / solid_occ() on every object"
    click G href "https://github.com/Krande/adapy/blob/main/src/ada/geom/core.py" "Geometry"
    click SOL href "https://github.com/Krande/adapy/blob/main/src/ada/geom/solids.py" "Solid definitions"
    click CUR href "https://github.com/Krande/adapy/blob/main/src/ada/geom/curves.py" "Curve definitions"
    click SUR href "https://github.com/Krande/adapy/blob/main/src/ada/geom/surfaces.py" "Surface definitions"
    click BOOL href "https://github.com/Krande/adapy/blob/main/src/ada/geom/booleans.py" "BooleanOperation"
    click PROTO href "https://github.com/Krande/adapy/blob/main/src/ada/cad/__init__.py" "CadBackend protocol"
    click SEL href "https://github.com/Krande/adapy/blob/main/src/ada/cad/__init__.py" "select_backend()"
    click BM href "https://github.com/Krande/adapy/blob/main/src/ada/cad/__init__.py" "BatchMesh / MeshGroup"
    click CACHE href "https://github.com/Krande/adapy/blob/main/src/ada/cad/shape_cache.py" "Shape cache"
    click DOC href "https://github.com/Krande/adapy/blob/main/src/ada/cad/doc.py" "OCAF/XCAF document backends"
    click ACPP href "https://github.com/Krande/adapy/blob/main/src/ada/cad/adacpp_backend.py" "AdacppBackend"
    click OCC href "https://github.com/Krande/adapy/tree/main/src/ada/occ" "pythonocc backend"
    click NGEOM href "https://github.com/Krande/adapy/tree/main/src/ada/cadit/ngeom" "NGEOM serialisation and native export"
```

`ShapeHandle` is opaque: callers never touch kernel types directly. `to_occ_shape()` is the
documented way out to a raw pythonocc shape for code that really needs one. adapy itself
does not depend on adacpp. When it is installed, the IFC/STEP readers and writers, NGEOM
export, mesh optimisation, joint detection and the FEA beam-solid tessellation use it.

Meshing a body is `CadBackend.tessellate`, on the backend that made the body:
`visit.tessellate.tessellate_shape` asks `backend_for_body()`, not the active backend. The verb's
docstring lists its options; a backend that cannot honour one raises `NotImplementedError`. The
pythonocc side is `ada/occ/meshing.py`. A `Mesh` may carry normals; `tessellate_shape` computes them
where the kernel gives none (adacpp). A face whose 2D boundary is missing or broken is
handled there too: `tessellate` computes missing 2D curves when a shape gives no triangle, and
`face_over_parameter_box` (pythonocc only) rebuilds a face without its boundary. A curved plate that
was meshed in part and cannot be rebuilt is drawn flat and recorded as a tessellation failure.

### Partition and hex-mesh verbs

Cell partitioning and hex meshing ask every geometric question through `CadBackend`; they never
import gmsh's OCC API, pythonocc or `adacpp.cad` (gmsh is the mesher only). The verbs, and the
plain types they return, live in
[`ada/cad/partition.py`](https://github.com/Krande/adapy/blob/main/src/ada/cad/partition.py):

| verb | returns | adacpp | OCC |
|---|---|---|---|
| `deserialize_brep(text)` | handle | `shape_from_brep` | `BRepTools` |
| `fragment(shapes, tolerance)` | `FragmentResult` (pieces, origins per piece) | `general_fuse` | `BOPAlgo_Builder` |
| `split_by_plane(solid, origin, normal, extent, tolerance)` | pieces (a miss: `[solid]`) | generic | generic |
| `plane_section(solid, origin, normal)` | `SectionResult` (faces, loops, area; slivers kept) | `plane_section` | `section_with_plane` |
| `extrude(profile, vector)` | solid | normal prism, or polygonal | `BRepPrimAPI_MakePrism` |
| `face_from_loops(loops)` | planar face (line and arc segments, holes) | `build_planar_face` | wires, holes cut |
| `solid_from_faces(faces, tolerance)` | solid | generic (`make_volumes_from_faces`) | generic |
| `mass_props(shapes)` | `MassProps` (volumes, centroids, bboxes arrays) | generic | generic |
| `classify_points(solid, points, tol)` | int8 array (`POINT_OUT/IN/ON/UNKNOWN`) | `SolidClassifier` | `BRepClass3d` |
| `face_infos(shape)` / `edge_infos(shape)` | `FaceInfo` / `EdgeInfo` lists | generic; edges from `analyze_edge_validity` (kind read off ends, midpoint and length) | both |
| `check_shape(shape)` | `ShapeCheck` (valid, closed, max tolerance, counts) | generic | generic |
| `shares_face(a, b)`, `shell_closed(shape)`, `max_tolerance(shape)` | bool, bool, float | native | `TopExp`, `ShapeAnalysis` |
| `heal(shape, tolerance)`, `defeature(shape, faces)` | handle | not yet | `ShapeFix_Shape`, `BRepAlgoAPI_Defeaturing` |
| `tighten_tolerance(shape, target)` | (copy, its max tolerance) | native | `ShapeFix_ShapeTolerance` |
| `partition_state(cells, tolerance, rtol)` | `PartitionState` | `PlateState` | `GenericPartitionState` |

"Generic" means written in other backend verbs, shared by both backends. A `PartitionState` holds
cells under stable ids (a cell keeps its id unless it splits; pieces continue from the highest id)
and splits a cell with its face neighbours, refusing open-shell pieces or a volume change, or as a
non-destructive trial. A verb a backend cannot answer raises `NotImplementedError` naming the
missing kernel feature (an ada-cpp build older than 0.55 lacks most of the native ones);
`PartitionOpsNotImplemented` gives a new backend (solidcore) that behaviour for all of them.
`tests/core/cad/test_backend_partition_contract.py` runs every verb on every available backend
and lists each backend's gaps.

## From model to GLB

```mermaid
sequenceDiagram
    autonumber
    participant U as Part.to_gltf() / show()
    participant SC as visit/scene_converter.py<br/>SceneConverter
    participant SH as visit/scene_handling/*
    participant T as visit/tessellate.py<br/>BatchTessellator
    participant B as ada.cad backend
    participant GS as visit/gltf<br/>GraphStore · meshopt
    participant OUT as GLB

    U->>SC: SceneConverter(source, RenderParams)
    SC->>SC: build_scene(): new GraphStore
    SC->>SH: dispatch on source type
    Note over SH: scene_from_part_or_assembly<br/>scene_from_object · scene_from_fem<br/>scene_from_fem_results · scene_from_step_stream
    SH->>T: tessellate_part → batch_tessellate
    loop per object
        T->>T: tessellate_geom():<br/>1 direct line mesh<br/>2 pre-triangulated geometry<br/>3 NGEOM stream (ADA_STREAM_TESS_PIPELINE)<br/>4 kernel build + tessellate
        T->>B: tessellate / tessellate_batch
        B-->>T: BatchMesh
    end
    T-->>SH: meshes grouped by colour/material
    SH->>GS: nodes + merged meshes (draw ranges per object)
    SC->>OUT: build_glb(): trimesh export("glb")
    SC->>OUT: ADA_EXT_data extension (if embed_ada_extension)
```

Objects that share a material are merged into one glTF mesh, and per-object *draw ranges*
are kept so the viewer can still pick, hide and colour single objects. The `ADA_EXT_data`
extension (schemas in `src/gltf_extension_schema/`, pydantic models in `ada.extension`)
carries the design and simulation metadata next to the geometry: object hierarchy, draw
ranges, FEM concepts and simulation results.

For FE meshes and results, `scene_from_fem` / `scene_from_fem_results` build the scene from
`ada.fem.results.common.Mesh` (`Mesh.create_mesh_stores()` → `MergedMesh` points, lines,
faces and optional solid beams) instead of tessellating B-rep.

## Big-file paths

Some sources never become an `Assembly`:

| Path | What it does |
|---|---|
| `cadit/step/native_step_to_glb.py`, `step2glb_capi` | STEP → GLB inside adacpp. |
| `cadit/step/stream_to_glb.py` + `glb_spill.GlbSpillStore` | STEP streamed through OCC; meshes spill to disk and the GLB is written from the spill (`write_glb_from_spill`), so memory stays bounded. |
| `cadit/ifc/native_ifc_to_glb.py` | IFC → GLB via adacpp. |
| `visit/scene_handling/scene_from_step_stream.py` | Scene from a streamed STEP. |
| `fem/results/artefacts` | FEA results → mesh GLB + per-step field blobs (see [FEA](fea.md#viewer-bake)). |

## Renderers

| Renderer | Where | Used for |
|---|---|---|
| `renderer_manager` | `visit/renderer_manager.py` | What `obj.show()` calls, from any script. In a plain script it puts the GLB into the user's local viewer (`visit/local_runtime.py`, started if needed) and opens it there; without the server's packages it serves the viewer page with the GLB inlined. In Jupyter it embeds the viewer in the cell output instead. |
| `RendererReact` | `visit/rendering/renderer_react.py` | The viewer bundle (`resources/index.zip`): served to the browser, or inlined with the GLB in an `<iframe srcdoc>` in Jupyter. |
| Offscreen | `visit/rendering/offscreen.py`, `adacpp_offscreen.py`, `fea_offscreen.py` | Headless PNG posters and thumbnails (for example the FEA verification report's mode shapes), drawn by adacpp's WebGPU renderer (`adacpp._render`), the renderer Ada Studio's WebGPU mode uses. `chromium_offscreen_utils.py` renders through the real embed as the visual oracle for tests. |
