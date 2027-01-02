# FEA

adapy covers the whole finite element loop: model → mesh → solver deck → run → results →
post-processing and visualisation. This page follows that loop through the code.

```mermaid
flowchart TB
    subgraph design["Design model"]
        PART["Part / Assembly<br/>beams · plates · shapes"]
        CONC["ConceptFEM<br/>concept loads & constraints"]
    end
    subgraph mesh["Meshing"]
        GMSH["fem/meshing<br/>GmshSession"]
    end
    subgraph femodel["FE model"]
        FEM["FEM on Part.fem<br/>nodes · elements · sets · sections<br/>steps · loads · bcs · constraints"]
        STORE["api/mesh · MeshArrays<br/>(packed numpy store)"]
    end
    subgraph solve["Solver"]
        DECK["deck writer<br/>to_fem_*"]
        RUN["execute_fem<br/>run_*"]
    end
    subgraph post["Results"]
        READ["result readers<br/>read_*_file"]
        RES["FEAResult<br/>Mesh + field data"]
        BAKE["artefact bake<br/>FEAStreamReader → bake_artefacts"]
    end
    DECKIN[(".inp / .fem / .med")]
    RESF[(".rmed / .frd / .SIN / .SIF / .odb / .radanim")]
    VIEW(["viewer · GLB · VTU"])

    PART --> GMSH --> FEM
    CONC --> FEM
    DECKIN -- "from_fem" --> FEM
    FEM --- STORE
    FEM --> DECK --> RUN --> RESF
    RESF --> READ --> RES --> VIEW
    RESF --> BAKE --> VIEW
    DECKIN --> BAKE

    click PART href "architecture/core_model/" "The object model"
    click CONC href "https://github.com/Krande/adapy/tree/main/src/ada/fem/concept" "ConceptFEM: concept-level loads and constraints"
    click GMSH href "https://github.com/Krande/adapy/tree/main/src/ada/fem/meshing" "GmshSession and partitioning"
    click FEM href "https://github.com/Krande/adapy/blob/main/src/ada/fem/base.py" "class FEM"
    click STORE href "https://github.com/Krande/adapy/tree/main/src/ada/api/mesh" "MeshArrays, ArrayNodes/ArrayElements, proxies"
    click DECK href "https://github.com/Krande/adapy/blob/main/src/ada/fem/formats/general.py" "write_to_fem and the per-solver dispatch"
    click RUN href "https://github.com/Krande/adapy/blob/main/src/ada/fem/formats/execute.py" "execute_fem"
    click READ href "https://github.com/Krande/adapy/blob/main/src/ada/fem/formats/postprocess.py" "postprocess → FEAResult"
    click RES href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/common.py" "FEAResult, Mesh, FemNodes, ElementBlock"
    click BAKE href "https://github.com/Krande/adapy/tree/main/src/ada/fem/results/artefacts" "Streaming viewer bake"
```

## The FE model (`ada.fem`)

`ada.fem.base.FEM` is a dataclass owned by every `Part` (`part.fem`):

```mermaid
classDiagram
    direction LR
    class FEM {
        nodes: Nodes | ArrayNodes
        ref_points: Nodes
        elements: FemElements | ArrayElements
        sets, ref_sets: FemSets
        sections: FemSections
        masses, surfaces, amplitudes
        connector_sections, intprops, interactions
        predefined_fields, lcsys, constraints
        bcs: list~Bc~
        steps: list~Step~
        springs (property)
        parent: Part
        add_elem / add_section / add_bc / add_step …
        get_all_loads() · get_all_bcs()
        to_mesh() Mesh
        __add__(other) FEM
    }
    class Step {
        <<abstract>>
    }
    class StepImplicitStatic
    class StepImplicitDynamic
    class StepExplicit
    class StepEigen
    class StepEigenComplex
    class StepSteadyState
    class Load {
        LoadPoint · LoadPressure
        LoadGravity · LoadCase
    }
    FEM "1" o-- "*" Step
    Step <|-- StepImplicitStatic
    Step <|-- StepImplicitDynamic
    Step <|-- StepExplicit
    Step <|-- StepEigen
    Step <|-- StepEigenComplex
    Step <|-- StepSteadyState
    Step o-- Load
```

| Module | Contents |
|---|---|
| `fem/base.py` | `FEM` |
| `fem/containers.py` | `FemElements`, `FemSets`, `FemSections` (object containers); nodes live in `api/containers/nodes.py` (`Nodes`) |
| `fem/elements.py`, `fem/shapes/` | `Elem`, `Mass`, `Spring`, `Connector`; `LineShapes`, `ShellShapes`, `SolidShapes`, `ConnectorTypes`, `ShapeResolver`, `ElemShape`, node ordering |
| `fem/formulations/` | `Formulation`, `BeamTheory`; `ShellTheory` (shell, membrane) and `LineTheory` (beam, truss, cable), held on `FemSection.theory` |
| `fem/cavities.py` | `FluidCavity`, `IdealGas` (on `FEM.fluid_cavities`); `enclosed_volume`, `check_closed` |
| `fem/interface_mesh.py` | `interface_mesh` -> `InterfaceMesh`: a `Surface` / element set as a standalone surface mesh (`.vtu`, `.npz`, `.csv`) for coupling libraries |
| `fem/steps.py` | The step types above, `StepSolverOptions` |
| `fem/loads/` | `Load`, `LoadPressure`, `LoadGravity`, `LoadPoint`, `LoadCase` |
| `fem/concept/` | `ConceptFEM` (on `Part.concept_fem`), `BeamConceptFEM` (`Beam.concept_fem.fix_end()` …), constraint concepts (point, beam end, curve, rigid link) and load concepts (point, line, surface, acceleration field, load cases, combinations) |
| `fem/meshing/` | `GmshSession`, partitioning strategies, `multisession_gmsh_tasker` |
| `fem/concat.py` | `concatenate_fem_meshes`, `concatenate_fem_to_single_part` |
| `fem/conformality.py` | `check_conformal_mesh` |

Concept-level constraints are converted to FE constraints by
`fem/concept/to_fem.add_constraint_concepts_to_fem`. Concept loads are carried to and from
Genie XML (`cadit/gxml`).

### Meshing a design model

`Part.to_fem_obj()` drives gmsh:

```mermaid
sequenceDiagram
    autonumber
    participant P as Part.to_fem_obj
    participant G as GmshSession
    participant F as FEM
    P->>G: open session, add_obj(beams, plates, shapes without a mass)
    Note over P: a shape with a mass is not meshed: its position (cog) is kept
    P->>G: partition_plates() · partition_beams()
    P->>G: embed_points(point loads + point supports + mass positions)
    Note over G: each point on a beam or a plate becomes a vertex of it (not in a quad mesh's plates)
    P->>G: mesh(size, use_quads, use_hex)
    G->>F: get_fem() → nodes, elements, sections
    P->>F: add point masses (on the embedded node, else a node of their own)
    P->>F: remove_standalones()
    P->>F: add_constraint_concepts_to_fem() · add_load_concepts_to_fem()
    P->>F: report point masses on a node nothing holds (suspect)
    P->>F: check_conformal_mesh()
```

`embed_concept_points=False` skips the embedding: a mass then gets a node of its own unless a
mesh vertex is already at its position.

Below an equipment whose `eq_repr` is not `AS_IS`, the solid shapes without a mass are not
meshed, and each such equipment is reported as omitted. Its beams, plates and point masses are
meshed. Meshing the equipment itself meshes its solid shapes too.

## The array-backed mesh store (`ada.api.mesh`)

With `Config().meshing_array_backed` on (the default; opt out with
`ADA_MESHING_ARRAY_BACKED=false`), a `FEM`'s nodes and elements are thin facades over one
packed numpy store, `MeshArrays`. `Node` / `Elem` objects are minted on demand as lazy
proxies.

```mermaid
classDiagram
    direction LR
    class FEM {
        nodes: ArrayNodes
        elements: ArrayElements
    }
    class ArrayNodes {
        store: MeshArrays
        from_id(id) NodeProxy
        renumber(map) · move(…)
        to_fem_nodes() FemNodes
    }
    class ArrayElements {
        store: MeshArrays
        _overflow: Mass / Spring / Connector
        renumber(map)
        to_elem_blocks() list~ElementBlock~
    }
    class MeshArrays {
        coords: float64[n,3]
        node_ids: int64[n]
        blocks: dict~ctype, ElemArrayBlock~
        id2idx (lazy)
        adjacency: CSRAdjacency (lazy)
        proxy caches (weak)
    }
    class ElemArrayBlock {
        ctype
        conn: int32[m,k] row indices
        el_ids: int64[m]
        fem_secs · elsets · formulations
        ecc · hinge · metadata (sparse)
    }
    class NodeProxy {
        store, row
        id → node_ids[row]
        p → coords[row]
    }
    class ElemProxy {
        store, ctype, row
    }
    FEM --> ArrayNodes
    FEM --> ArrayElements
    ArrayNodes --> MeshArrays
    ArrayElements --> MeshArrays
    MeshArrays "1" o-- "*" ElemArrayBlock
    ArrayNodes ..> NodeProxy : mints
    ArrayElements ..> ElemProxy : mints
```

- **Connectivity holds row indices, not node ids.** Renumbering nodes only rewrites
  `node_ids`. Handing the mesh to the results side (`FEM.to_mesh()`) is zero-copy:
  `to_elem_blocks()` passes `conn` and `el_ids` through as
  `ElementBlock(..., node_refs_are_indices=True)`.
- **Node→element adjacency** is a CSR incidence (`CSRAdjacency`), built lazily, instead of
  per-node reference lists. `Node.refs` (`RefsView`) chains it with a side-table of the
  other refs: sets, csys, and the `Mass` / `Spring` / `Connector` objects in `_overflow`,
  which have no block row, so that a node a spring alone holds is seen as held.
- **The Sesam, Abaqus and Code_Aster readers** fill a `MeshArrays` directly from the deck
  (Sesam can stream the file). Other FEMs are converted with `to_array_backed(fem)`.
  `GmshSession.get_fem()` still produces object containers, which
  `fem/formats/utils.convert_part_objects` converts.
- **`fem/concat.py`** merges multi-part models at store level, offsetting ids and re-keying
  sets, sections, boundary conditions and masses.

## Solver integration

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant A as Assembly.to_fem
    participant W as general.write_to_fem
    participant X as execute.execute_fem
    participant S as Solver
    participant P as postprocess.postprocess
    participant R as FEAResult

    U->>A: to_fem(name, fem_format, execute=True)
    A->>W: merge parts (except Abaqus) → Setup.default_pre_processor
    W-->>A: analysis_dir/deck
    A->>X: Setup.default_executor
    X->>S: run solver, write run_log.txt
    S-->>X: result file
    A->>P: Setup.default_post_processor
    P-->>R: FEAResult
    R-->>U: to_gltf · to_vtu · show · get_eig_summary
```

With `overwrite=False` (the default) and a result file already in the folder, nothing is written or solved. A digest of
the model (`formats/model_digest.py`), kept beside the deck as `adapy_model.json`, says whether the result is this
model's. The result of a finished run of this model is read back. The result of another model is refused, and so is a
call that asks for the model to be written (`return_fea_results=False`, `write_input_files_only=True`). `overwrite=True`
replaces the folder.

A solver's own verdict decides whether its run finished, after the run and before a result is reused:
`FEASolveFailed` names the log file that says so (Code_Aster's `.mess`, CalculiX's saved output, Sestra's `SESTRA.MLG`,
Abaqus' `.sta`, `.msg` and `.dat`, OpenCourant's `starter.log` and `engine.log`). A failed run can leave a result file
that holds only a part.

`ada.from_fem_res(path)` starts from an existing result file at the `postprocess` step.
[Interoperability](interop.md#finite-element-formats) lists each solver's functions. Abaqus
runs can wait for FlexNet licence tokens (`abaqus/licensing.abaqus_license_slot`, opt-in via
`ADA_ABAQUS_LICENSE_WAIT_S`).

### Membranes, trusses, cables and gas cavities

What each writer makes of a non-default section theory and of a `FluidCavity`. A writer without
the construct raises (`IncompatibleElements`, `UnsupportedFeature`) rather than writing a
bending shell, a beam or no gas.

| | Membrane | Truss | Cable (tension only) | `FluidCavity` |
|---|---|---|---|---|
| Abaqus | `M3D*`, `*Membrane Section` | `T3D*`, `*Solid Section` (area) | `T3D*` on a `*No Compression` copy of the material | `*Fluid Cavity` + `*Fluid Behavior` |
| CalculiX | `M3D*`, `*Membrane Section` | `T3D*`, `*Solid Section` | refused; `options.CALCULIX.cable_as_truss` writes a truss | refused |
| Code_Aster | `MEMBRANE` (`ELAS_MEMBRANE`; `ELAS_MEMBRANE_SV` + `GROT_GDEP` in an nlgeom step) | `BARRE` | `CABLE`, solved with `STAT_NON_LINE` | refused |
| OpenCourant | `/PROP/SHELL` with one integration point (`N = 1`: no bending); no pretension yet | `/PROP/TRUSS`, `/TRUSS` | refused | `/MONVOL/GAS` (adiabatic) on a shell-group surface, `CavityVent` vent holes, `/TH/MONV` history (read by `read_th`) |
| Sesam, Usfos | refused | refused | refused | refused |

A membrane has no stiffness across itself until it is in tension: a pressure on a flat membrane
needs a pre-stress that is a real stress (a stretch, an Abaqus initial stress) and a
geometrically nonlinear step. Code_Aster's `N_INIT` (`FemSection.pretension`) only seeds the
first tangent matrix; it is not a load.

## Results (`ada.fem.results`)

Every result reader produces the same read-only snapshot:

```mermaid
classDiagram
    direction LR
    class FEAResult {
        name
        software: FEATypes
        results: list~NodalFieldData | ElementFieldData~
        mesh: Mesh
        step_name_map
        eigen_mode_data
        to_gltf() · to_vtu() · show()
        get_eig_summary() EigenDataSummary
    }
    class Mesh {
        elements: list~ElementBlock~
        nodes: FemNodes
        elem_data · sections · materials · vectors
        sets · eccentricities
        create_mesh_stores() MeshStore
    }
    class FemNodes {
        coords: float[n,3]
        identifiers: int[n]
    }
    class ElementBlock {
        elem_info: ElementInfo
        node_refs: int[m,k]
        identifiers: int[m]
        node_refs_are_indices: bool
    }
    class NodalFieldData
    class ElementFieldData
    FEAResult --> Mesh
    FEAResult o-- NodalFieldData
    FEAResult o-- ElementFieldData
    Mesh --> FemNodes
    Mesh "1" o-- "*" ElementBlock
```

| Module | Contents |
|---|---|
| `common.py` | `FEAResult`, `Mesh`, `FemNodes`, `ElementBlock`, `ElementInfo`, `MeshStore` |
| `field_data.py` | `NodalFieldData`, `ElementFieldData`, `FieldPosition`, line-section integration points |
| `eigenvalue.py` | `EigenDataSummary`, `EigenMode` |
| `sqlite_store.py` | `SQLiteFEAStore` |
| `case_result.py`, `line_sections.py` | Cached per-case results; beam line-section tables |
| `docs.py` | FEA bundles for the verification report (`bake_fea_bundles`, `collect_fea_bundles`, `restore_fea_bundles`) |

Result readers use the ids from the source file. `node_refs_are_indices=False` (the
default) means `node_refs` holds node ids, which consumers map to rows. Only
`FEM.to_mesh()` produces row-index blocks.

## Viewer bake

Large results are not loaded into the browser as one GLB. The **bake**
(`fem/results/artefacts`) streams a result source into a set of files that the viewer fetches
piece by piece:

```mermaid
flowchart TB
    SRC["source file"] --> REG{"readers.make_stream_reader<br/>(by suffix)"}
    REG -- ".rmed" --> R1["RmedStreamReader"]
    REG -- ".sif" --> R2["SifStreamReader<br/>(adapter if ADA_FEA_SIF_STREAMER=0)"]
    REG -- ".sin" --> R3["FEAResultStreamAdapter(read_sin_file)<br/>SinStreamReader for steps=, ADA_FEA_SIN_STREAMER=1,<br/>or (unset) a deck too large to materialise"]
    REG -- ".radanim" --> R6["make_radanim_stream_reader<br/>OpenCourant time history (transient)"]
    REG -- ".inp .fem .med" --> R4["_make_fem_reader<br/>from_fem → concatenate_fem_meshes<br/>(mesh only, plus property fields)"]
    REG -- "register_stream_reader()" --> R5["plugins (e.g. .odb)"]
    R1 & R2 & R3 & R4 & R5 & R6 --> P["FEAStreamReader protocol<br/>read_mesh_geometry · field_specs · iter_field_steps<br/>element_field_specs · iter_element_field_steps<br/>try_solid_beams · try_history_records · try_statics"]
    P --> B["bake.bake_artefacts()"]
    B --> M["fea.mesh.glb<br/>+ edges · line_edges · elements"]
    B --> F["fea.FIELD.bin (nodal, AFBL)<br/>fea.FIELD.ETYPE.elements.bin (AFEL)<br/>step-major float32"]
    B --> BS["fea.beam_solids.compact.bin (AFBS)<br/>or beam-solid GLB + warp + elements"]
    B --> ST["fea.statics.bin (AFST)<br/>masses · loads · reactions"]
    B --> MF["fea.manifest.json (written last)<br/>fields · ranges · steps · groups"]

    click REG href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/artefacts/readers.py" "Suffix → stream-reader registry"
    click R1 href "https://github.com/Krande/adapy/blob/main/src/ada/fem/formats/code_aster/read/med_stream_reader.py" "RmedStreamReader"
    click R2 href "https://github.com/Krande/adapy/blob/main/src/ada/fem/formats/sesam/results/sif_stream.py" "SifStreamReader"
    click R3 href "https://github.com/Krande/adapy/blob/main/src/ada/fem/formats/sesam/results/read_sin.py" "read_sin_file / SinStreamReader"
    click R4 href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/artefacts/readers.py" "_make_fem_reader"
    click P href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/artefacts/protocol.py" "The FEAStreamReader protocol"
    click B href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/artefacts/bake.py" "bake_artefacts / bake_fea_artefacts_from_source"
    click M href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/artefacts/mesh.py" "Mesh GLB and sidecar writers"
    click F href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/artefacts/fields.py" "FieldBlobWriter / ElementFieldBlobWriter"
    click BS href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/artefacts/beam_compact.py" "Compact beam-solid instances"
    click ST href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/artefacts/statics.py" "Loads, reactions and masses per static case"
    click MF href "https://github.com/Krande/adapy/blob/main/src/ada/fem/results/artefacts/manifest.py" "build_manifest / write_manifest"
```

- Fields are written **one step at a time** (`FieldBlobWriter`, `ElementFieldBlobWriter`), so
  peak memory does not grow with the number of steps. Each blob has a fixed JSON header and
  then a contiguous `[steps × entities × components]` array that the viewer range-fetches
  per step.
- `FEAResultStreamAdapter` makes any eager reader that returns a `FEAResult` fit the protocol.
- `beam_solids.py` / `beam_compact.py` extrude beam elements to solids with their real
  section profiles. The compact format stores one instance per beam and lets the viewer
  expand them.
- Extras: `mode_normalization` (mode-shape scale factors), `step_subset`
  (`restrict_to_steps`), `history` (time-history records), `posters` (offscreen PNG posters
  via adacpp's WebGPU renderer, `bake_with_posters`).
- On the platform, the `fea_artefacts` job runs `bake_fea_artefacts_from_source` and writes to
  `_derived/<source>.fea/`. The REST routes in `routes/fea.py` serve the artefacts and the
  manifest (see [Viewer platform](platform.md)).

### Loads, reactions and masses (`fea.statics.bin`)

What acts on the model in each static case, so that the force through any plane can be added up without the
source file: the force the other side puts on a side is minus the sum of mass times acceleration, applied loads,
reactions and the forces of springs to ground on it. `artefacts/statics.py` writes, checks and reads the file;
`src/frontend/src/services/feaStatics.ts` reads it in the browser, and only when a caller asks for it.

The manifest entry `statics` is `{url, bytes, version, covered}`, with `reason` when `covered` is false. Three
states are kept apart:

| Manifest | Meaning |
|---|---|
| no `statics` | baked before the file existed, or without the mesh artefacts: nothing is known |
| `covered: false` + `reason` | the source is not covered (another format, an eigenvalue analysis, time steps ...) |
| `covered: true` | the file has the cases; each says itself what is missing in it |

`FEA_BAKE_VERSION` was not raised for it: the file is an addition, and older bakes stay valid.

**Layout**, little-endian: a 16-byte header (`AFST`, uint32 version, uint32 JSON length, zero), a JSON header padded
with blanks to 4 bytes, then the arrays. The JSON names an array by `{offset, type, shape}`: bytes from the end of
the JSON, `u32` or `f32`.

| JSON key | Contents |
|---|---|
| `units` | `{length, force, length_to_si, force_to_si}`, or `null`: not known |
| `element_mass` | analysis mass per element, in the order of `fea.mesh.elements.bin`; NaN: not known; taken as spread evenly over the element |
| `lines` | element row and both end points; the first `n_axes` are the line elements themselves, offsets included; the rest are the stretches line loads act on, so a load on a part of an element has the ends of that part |
| `faces` | element row and corner nodes (a triangle repeats its last) of the faces that carry loads |
| `point_masses` | node, mass in x, y and z |
| `cases` | per basic case: `n` and `name` as in the manifest's steps (where every step has the same value, `step` says which one is meant: `{fields, value, k}`, the `k`-th step of that value in the fields whose names start with `fields`), `acceleration` (the whole model's), `rigid_acceleration` (`{point, linear, angular}`; no key: none), `nodal_accelerations` (values per node, with `nodes` where they are not all named; no key: none), `nodal_loads`, `line_loads` (force per length at both ends), `pressures` (positive along the right-hand normal of the face's nodes; `uniform` one value, `varying` one per corner), `tractions` (force per area by components), `reactions` (the supports', on the structure; `null`: none in the result), `springs` (node, force and moment on the structure of each spring to ground; no key: none), `left_out`, `check` |
| `combinations` | `terms` as `[basic case, factor]`, never cut off, and `check`; `stored_reactions`: the sum of the reactions the source has for the combination itself |
| `refused` | cases that are not static or can't be added up, with the reason |
| `left_out` | what is not in the file for any case: `kind`, `count`, `why`; `mass_only`: matters only with an acceleration |

**Versions.** Version 2 added `springs`, and `springs` in each `check`. The number went up because a reader that does
not know them would add up a part of the model without the forces that hold it, and get a wrong sum with no sign of it;
it refuses the file instead. Both readers still read version 1: such a file has no spring forces and lists its springs
under `left_out`. Version 3 added `rigid_acceleration` and `nodal_accelerations` for the same reason: a reader without
them would leave that inertia out. A file of version 1 or 2 has neither, and names the source's under `left_out`.

**Accelerations.** A case's acceleration is the sum of the three: mass times it is the force on the structure. A rigid
body's at `r` is `linear + angular x (r - point)`, at the real ends of a line element, offsets included. A node's value
goes with the node, also for an end with an offset. The acceleration is linear between an element's corners and the
mass is spread evenly, so an element's force and moment are integrals over it: `artefacts/inertia.py`, and
`elementInertia` with `accelerationField` in `feaStatics.ts`, one fixture for both. Mass times the acceleration at the
centre is not enough: more of the force acts where the acceleration is larger. The integrals are exact for lines,
triangles, flat quads and solids; a point mass has the acceleration of its node. A quad that is not
flat is added up closely: while the normals at its corners lean by at most 0.1 (as a sine) from that of its middle, its
force is off by at most 1e-4 of mass times the largest acceleration, and its moment by 3e-4 of that times its longer
diagonal. A quad warped further, a folded element of any size, and one whose mid-side nodes have accelerations that are not linear between its corners, is counted under the case's `left_out`
(`inertia of an element`) when the acceleration varies over it. A rotation's speed has no key of its own: its
acceleration goes with the square of the speed, so the file holds that acceleration, and a combination adds up its
cases' forces. The values per node take 12 bytes a node, or 16 for each node named; a rigid body's about 100 bytes a case.

**The check.** For every case and combination `check_model` adds up inertia, loads, reactions and spring forces over the
whole model, as force and as moment about the middle of the bounding box. A static model's sum is zero; what is there
instead is `left_over`. `complete` is true only if the result has reactions, nothing that matters to the case was left
out, the source's own sums (where it has them) agree, and at most 0.1 % is left over: of the sizes of all
single forces added up, and of all single moments, because totals may cancel. A combination is worked out from its
basic cases, and compared with the reactions the source has for the combination itself. The source's own sum of the
reactions (`RSUMREAC`) holds the springs' forces too, so it is compared with supports and springs together.
`reasons` lists what fails.

**Coverage**, by the reader's `try_statics`:

- **Sesam** `.SIN` and `.SIF` (`sesam/results/statics.py`): gravity and acceleration (`BGRAV`), accelerations
  at nodes (`BNACCLO`) and of a turning body (`BRIGAC`), nodal loads (`BNLOAD`), line loads (`BELOAD1`), pressures and surface loads (`BEUSLO`, `BELLO2`), point and element masses,
  reactions (`RVNODREA`), springs to ground, combinations with their nested ones resolved. Load records of any other
  kind, held nodes without a reaction, masses with an offset, eccentricities of shells and
  eccentricities that are not in the file are listed under `left_out`.
  `BNACCLO` and `BRIGAC` give the body's own acceleration, so the force is minus mass times it; the file has them with
  the sign turned. The angular part of a `BNACCLO` record and the linear part of a `BRIGAC` record were in no result
  that could be compared with the solver's sums: they are listed under `left_out` where they are not zero.
  A `BELOAD1` record with `OPT` 0 can repeat the inertia that these or `BGRAV` already stand for, which Sestra counts
  once. Each such record is compared with its own beam: it is taken for the repeat, and is no load, only if it is on
  the whole beam and its force per length is the beam's mass per length times the case's acceleration there, by component
  and at both ends, within 1e-4 of its size. One such record for a beam and case is the repeat; a second one, any
  other `OPT` 0 record that isn't all zeros, and any on a beam of unknown mass, stays under `left_out`.
  The force of a spring to ground (element type 18) is in no record of the result. It is minus its stiffness
  (`MGSPRNG`) times the node's displacement in the case (`RVNODDIS`), both turned into global axes, and only those
  nodes' displacements are read. At a held node it stands beside the support's reaction. `left_out` counts a spring for
  each case that has no displacement of its node, and for the model one with an offset or axes of its own, with an
  `ELTYAD` other than 0, or with no matrix that can be read.
  Superelement assemblies are not covered.
- **Code_Aster** `.rmed` (`code_aster/read/statics.py`): reactions from the result's `REAC_NODA`; masses and loads from
  the `statics` block of the `<name>.adapy_fem.json` that adapy writes beside the deck
  (`code_aster/write/statics_sidecar.py`). A load case is solved on its own, a combination too, so each is a basic
  case. The forces of rigid links, couplings and ties are kept apart from the supports'. Springs to ground, rotation
  loads and an acceleration of a part of the model are listed under `left_out`. Without the block the cases have
  their reactions only, and `left_out` names the masses, the loads and the held nodes. Nonlinear steps, time steps,
  modes and buckling are not covered.
- Everything else writes `covered: false` with the reason.

The mass is what the analysis used (density, section area or thickness, added mass of the mesh), not that of the
design model.

## Verification report

`verification/` is a [paradoc](https://github.com/Krande/paradoc) project that builds the
[FEA verification report](../fea/verification.md):

```mermaid
flowchart TB
    T["verification/tasks.py<br/>@task DAG"] --> D["design"] --> ME["mesh<br/>(geom repr × order × hex/quad × reduced int.)"]
    ME --> RE["run_eig<br/>(fan-out over solvers)"]
    RE --> PP["postprocess"]
    PP --> OUT["eig_tables · modal_tables · freq_plot · fea_outputs"]
    CACHE[(".cache/ · .cache-plate/<br/>Abaqus & Sesam replays")] --> RE
    OUT --> PD["paradoc build<br/>(report/ markdown)"]
    PD --> WEB["docs/_static/fea-report/<br/>static web bundle"]
    PD --> FILES["fea-report.pdf / .docx / .odt<br/>docs/_static/fea-report-files/"]

    click T href "https://github.com/Krande/adapy/blob/main/verification/tasks.py" "The report's task DAG"
    click CACHE href "https://github.com/Krande/adapy/tree/main/verification/.cache" "Committed Abaqus / Sesam results"
    click PD href "https://github.com/Krande/adapy/blob/main/verification/paradoc.toml" "paradoc build profiles"
    click WEB href "fea/verification/" "Open the report page"
```

Code_Aster and CalculiX run on every build. Abaqus and Sesam need licences, so their results
replay from committed caches (`_CACHE_ONLY_SOLVERS`). `fea_outputs` bakes the mode-shape
artefact bundles that the report's interactive 3D views load.

## Solver executables

adapy finds a solver in this order, and the launcher and `get_available_software` share the lookup:

1. `[fea] fem_exe_paths` in `ada_config.toml`, for example:

   ```toml
   [fea]
   fem_exe_paths = { abaqus = "/opt/abaqus/Commands/abaqus", sestra = "C:/DNV/Sestra/sestra.exe" }
   ```

   `ADA_FEA_FEM_EXE_PATHS` overrides it per key, as JSON: `ADA_FEA_FEM_EXE_PATHS='{"abaqus": "/x/abaqus"}'`.
2. The older per-solver variables, which are deprecated and warn when used: `ADA_<solver>_exe` (such as `ADA_abaqus_exe`,
   `ADA_ccx_exe`), `ADA_ABAQUS_EXE`, `ADA_SESTRA_EXE`.
3. `PATH` and the environment's own bin folders.
4. Install defaults, such as the DNV Application Version Manager's for Sestra.

A path set in step 1 with nothing at it is an error rather than a reason to look elsewhere.
