# Interoperability

Reading and writing other formats is split in two:

- **`ada.cadit`** handles CAD/BIM formats: IFC, STEP, SAT, Genie XML/GNX, DEXPI and AVEVA E3D
  macros, plus NGEOM, the native interchange with adacpp.
- **`ada.fem.formats`** handles finite element formats: solver input decks, solver execution
  and results.

Both are reached through the functions in `ada/factories.py` and the export methods on
`Part` / `Assembly`.

## Entry points

```mermaid
flowchart LR
    subgraph read["ada.factories"]
        FI["from_ifc(reader=ifcopenshell | native)"]
        FS["from_step(reader=occ | stream | auto | tolerant | native | kernel_free)<br/>iter_from_step()"]
        FA["from_acis()"]
        FG["from_genie_xml() · from_gnx()"]
        FD["from_dexpi() · dexpi_to_procedural()"]
        FF["from_fem()"]
        FR["from_fem_res()"]
        FC["from_sesam_cc() · from_pickle()"]
    end

    subgraph cadit["ada.cadit"]
        IFC["ifc/"]
        STEP["step/ (+ ada.occ.step)"]
        SAT["sat/"]
        GXML["gxml/"]
        DEXPI["dexpi/"]
        E3D["e3d/"]
        NGEOM["ngeom/"]
    end

    subgraph fe["ada.fem.formats"]
        GEN["general.py<br/>get_fem_imports · get_fem_exports<br/>get_fem_executable · write_to_fem"]
        POST["postprocess.py"]
    end

    FI --> IFC
    FS --> STEP
    FA --> SAT
    FG --> GXML
    FD --> DEXPI
    FF --> GEN
    FR --> POST

    ASM(["Assembly"])
    ASM -- "to_ifc()" --> IFC
    ASM -- "to_stp()" --> STEP
    ASM -- "to_genie_xml() · to_gnx()" --> GXML
    ASM -- "to_aveva_mac()" --> E3D
    ASM -- "to_fem()" --> GEN
    IFC & STEP -. "native paths" .-> NGEOM

    click IFC href "https://github.com/Krande/adapy/tree/main/src/ada/cadit/ifc" "IFC read/write, IfcStore"
    click STEP href "https://github.com/Krande/adapy/tree/main/src/ada/cadit/step" "STEP read/write and streaming"
    click SAT href "https://github.com/Krande/adapy/tree/main/src/ada/cadit/sat" "ACIS SAT"
    click GXML href "https://github.com/Krande/adapy/tree/main/src/ada/cadit/gxml" "Genie XML / GNX"
    click DEXPI href "https://github.com/Krande/adapy/tree/main/src/ada/cadit/dexpi" "DEXPI P&ID"
    click E3D href "https://github.com/Krande/adapy/tree/main/src/ada/cadit/e3d" "AVEVA E3D macros"
    click NGEOM href "https://github.com/Krande/adapy/tree/main/src/ada/cadit/ngeom" "Native geometry interchange"
    click GEN href "https://github.com/Krande/adapy/blob/main/src/ada/fem/formats/general.py" "FE format dispatch"
    click POST href "https://github.com/Krande/adapy/blob/main/src/ada/fem/formats/postprocess.py" "Result readers"
    click FI href "https://github.com/Krande/adapy/blob/main/src/ada/factories.py" "from_ifc"
    click FS href "https://github.com/Krande/adapy/blob/main/src/ada/factories.py" "from_step"
    click FF href "https://github.com/Krande/adapy/blob/main/src/ada/factories.py" "from_fem"
    click FR href "https://github.com/Krande/adapy/blob/main/src/ada/factories.py" "from_fem_res"
```

## CAD / BIM formats

| Format | Read | Write | Notes |
|---|---|---|---|
| **IFC** | `cadit/ifc/read/read_ifc.IfcReader` (typed beams, plates, …, via ifcopenshell); `read/native_reader.native_read_ifc_into` (adacpp, `ShapeProxy` objects) | `write/write_ifc.IfcWriter`; `write/stream_ifc.stream_assembly_to_ifc` (memory-bounded); `write/native_ifc_writer.native_write_ifc` (`Assembly.to_ifc(writer="native")`) | `cadit/ifc/store.IfcStore` holds the ifcopenshell file and syncs changes (`sync`, `save_to_file`, `get_ifc_geom_iterator`). `native_ifc_to_glb` skips the object model. |
| **STEP** | `ada/occ/step` (pythonocc); `cadit/step/read/adacpp_store.AdacppStepStore`; native readers | `ada/occ/step/writer`; `cadit/step/write/adacpp_writer.AdacppStepWriter` | `cadit/step/store.py` and `write/writer.py` are re-export shims. Streaming: `stream_to_glb`, `glb_spill`, `native_step_to_{glb,ifc,step,mesh}`, `step2glb_capi`. |
| **SAT (ACIS)** | `sat/store.SatStore`, `SatReader` | `sat/write/writer.py` | Has its own text parser. |
| **Genie XML / GNX** | `gxml/store.GxmlStore`, `gxml/read/*` (including loads) | `gxml/write/write_xml.py`, `write_gnx.py` | The DNV GeniE concept model, with concept loads and constraints. `GxmlStore` leaves the mesh map and guide points empty, to save memory; pass `keep_unused_sections=True` to inspect them in `xml_root`. Reading writes nothing beside the XML: an embedded ACIS body goes to a temporary file (`sat_file`), and a `.sat` of the same name beside the XML is read only when the XML embeds no body but names faces or edges of one. |
| **DEXPI** | `dexpi/store.DexpiStore`, `read_dexpi` (Proteus and DEXPI 2.0) | `dexpi` writers | `read/to_procedural.py` turns a P&ID into a procedural model. |
| **AVEVA E3D** | — | `e3d/write_mac.E3DWriter` | AVEVA macro files. |
| **NGEOM** | — | `ngeom/serialize.serialize_geometries`; `export.native_to_stp`, `native_to_glb`, `native_to_mesh` | Binary hand-off of `ada.geom` to adacpp. An object it cannot express raises `NativeExportUnsupported`, and the caller falls back to the Python writer for the whole model. |

`cadit/load.load_source(path, ext)` reads any of these sources into an `Assembly` by extension, with
a content-hashed parse cache (`ADA_ASSEMBLY_CACHE`). The worker's converters and jobs, the local
server, the clash code and the browser (`cadit/wasm_convert`, the Pyodide core jobs) all read
through it, so a file reads the same way everywhere. Its one runtime-dependent choice is the STEP
reader: under Pyodide it is `kernel_free` (adacpp's C++ parser, then the pure-Python reader, never a
whole-file OCC read), elsewhere `CadConfig.step_reader` (`auto` by default).

The STEP readers differ in what they do when the pure-Python reader cannot read a solid (an entity
outside its scope, or a reference it cannot resolve): `auto` hands the whole file to the OCC reader,
`stream` and `kernel_free` raise `StepStreamUnsupported`, and only `tolerant` skips the solid and
reads the rest.

### IFC to STEP

The converter (`comms/rest/converters/step_stream._via_ifc_to_step`) takes adacpp's own writer when it
keeps the whole file as it is, and otherwise the B-rep writer (`Assembly.to_stp`). Round faces stay
exact: a tube has cylinders in the STEP file, not a row of flat faces. For each kind of curved sweep in
a file (`cadit/step/_ifc_sweeps`: a hollow round profile, an outline with arcs and voids, a disk along
a path, ...) the installed adacpp is given a small solid of that kind, once a process, and its volume is
compared with the exact one (`_native_audit.native_ifc_sweep_fault`). A file with a kind that fails goes
to the B-rep writer, and the engine record of the conversion names the kind. A file without curved
sweeps is only searched for them by its text. The native IFC *reader* (`from_ifc(reader="native")`) does
state such faces as flat ones; the default reader does not.

### STEP export

`Part.to_stp(path, writer=...)` (an `Assembly` is a `Part`) has three writers:

| `writer` | How | Schema |
|---|---|---|
| `"occ"` (default) | The active CAD backend, adacpp or pythonocc, builds each object, and one document holds them all. | AP214, or AP242 with `schema="AP242"` |
| `"stream"` | `cadit/step/write/ap242_stream` writes the B-rep text from the parametric geometry, one object at a time, so memory stays bounded. | AP242, or AP214 with `schema="AP214"` |
| `"native"` | adacpp writes from NGEOM. All or nothing: it raises `NativeExportUnsupported` when an object cannot be written, or would be written as something else: an extrusion or a revolve in IFC's form, an open surface as a closed solid. | AP242 |

`"occ"` and `"stream"` write swept, revolved and cut solids as solids with exact faces:

- **Extrusions, revolves, swept disks and tapers** get planes, cylinders, cones, tori, spheres
  and surfaces of revolution. So do sweeps along lines and arcs.
- **Sweeps along any other path** (a B-spline, a clothoid, an alignment with a gradient) get
  B-spline faces within 1e-5 of the profile's size from the exact surface
  (`ada.geom.sweep_brep.SMOOTH_TOLERANCE`).
- **Boolean operations** are carried out by the CAD backend and the result is written, not the
  uncut solid. The `"stream"` writer needs a backend for this alone; without one it leaves such an
  object out.

With `"occ"`, sweeps are written from their own B-rep (`unbuilt_solids.SolidsFirst`) and not from
the backend's loft, and an object the backend has no builder for is added to the same file by the
kernel-free writer.

**What is left out is named.** Both return a dict, and log a warning for each reason something is
skipped:

| Key | Holds |
|---|---|
| `emitted`, `skipped` | How many objects were written and left out. Always there. |
| `reasons`, `skipped_names` | Each reason with its count, and the names of the objects left out. |
| `faceted`, `faceted_names` | Solids written with flat faces, or lofted by the backend, where the source is curved. |
| `shells`, `shell_names` | Objects written as faces that bound no solid. |

The last three rows are there only when they have something to say. An error other than a missing
builder stops the `"occ"` export, unless `Config().general_occ_silent_fail` is set: the object is
then treated like one without a builder.

`to_stp` of a single object (`beam.to_stp(path)`) writes the backend's shape of it and returns
nothing.

### IFC round trip

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant A as Assembly
    participant S as IfcStore
    participant W as IfcWriter / stream / native
    participant F as .ifc file

    U->>A: ada.from_ifc(path)
    A->>S: load_ifc_content_from_file
    S->>A: IfcReader → Beam / Plate / Shape / Pipe …
    U->>A: edit objects
    U->>A: to_ifc(path, …)
    alt default
        A->>S: sync() → IfcWriter (per-object ChangeAction tracking)
        S->>F: save_to_file
    else streaming=True
        A->>W: stream_assembly_to_ifc (bounded memory)
        W->>F: write
    else writer="native"
        A->>W: native_write_ifc (adacpp, via NGEOM)
        W->>F: write
    end
```

## Finite element formats

`ada/fem/formats/general.py` is the dispatcher. `FEATypes` enumerates `CODE_ASTER`,
`CALCULIX`, `ABAQUS`, `SESAM`, `USFOS`, `OPENCOURANT`, `GMSH` and `XDMF`. Each solver package has a
`config.py` with a `FrameworkConfig` subclass naming its pre-processor (deck writer),
executor and post-processor (results reader):

| Solver | Package | Read deck | Write deck | Execute | Read results |
|---|---|---|---|---|---|
| Abaqus | `abaqus/` | `read_fem` (`.inp`) | `to_fem_abaqus` | `run_abaqus` (with FlexNet token gate) | `read_odb` (`.odb` → results SQLite, pluggable exporter) |
| CalculiX | `calculix/` | — | `calculix_to_fem` | `run_calculix` | `read_from_frd_file_proto` |
| Code_Aster | `code_aster/` | `read_fem` (`.med`) | `to_fem_code_aster` | `run_code_aster` | `read_rmed_file` |
| Sesam | `sesam/` | `read_fem` (`.fem`) | `to_fem_sesam` | `run_sesam` | `read_sin_file` (`.SIN`; `.SIF` via `read_sif_file`) |
| Usfos | `usfos/` | — | `to_fem_usfos` | — | — |
| OpenCourant (explicit) | `opencourant/` | — | `to_fem` (`<name>_0000.rad` starter + `_0001.rad` engine) | `run_opencourant` (starter, then engine) | `read_opencourant_results` (`.radanim`) |

Also present: `mesh_io/` (meshio bridge: `meshio_read_fem`, `meshio_to_fem`, selected with
`FemConverters.MESHIO`), `vtu/`, `xdmf/` and `ifc/` (`to_ifc_fem`: line and shell elements into an IFC file).

`write_to_fem` merges a multi-part model into one part with
`fem.concat.concatenate_fem_to_single_part` before writing, except for Abaqus, which writes
assemblies natively. [FEA](fea.md) has the full analysis flow.

A mesh turned into beams and plates can have its in-line elements merged into one beam (`fem/formats/concept_merge.py`).
Elements are merged through a node only when both have the same section and material and the same offset there, and
the offset runs on along both as along one member. The beam gets the offsets of its two ends, so it lies where its
elements do; where the offset steps, bends or has a gap, the beam ends.
