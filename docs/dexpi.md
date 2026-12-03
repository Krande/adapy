# From P&ID to 3D model

[DEXPI](https://dexpi.org/) (Data Exchange in the Process Industry) is the vendor-neutral
exchange specification for a P&ID: which equipment exists, which nozzles it has, and which piping,
signal and electrical lines connect them -- with no notion whatsoever of physical size or plant
coordinates. `ada.cadit.dexpi` reads and writes it, and `ada.from_dexpi` closes the gap between
"here is a P&ID" and "here is a routed 3D model": it resolves each item to a physical equipment
definition, generates a plausible topology to put the equipment in, turns the P&ID connectivity into
adapy systems, and routes them.

Nothing here is imported by `import ada` -- `ada.cadit.dexpi` and its readers load lazily, so
the DEXPI support costs nothing until it is used.

The examples below use the `files/dexpi_files/unit_separator_proteus.xml` fixture. Both DEXPI 1.3/1.4
(Proteus XML) and DEXPI 2.0 files are accepted; the flavour is detected from the root tag.

## One call

```python
import ada
from ada.topo_model.build_spec import ProceduralBuildSpec
from ada.topo_model.layout import LayoutRules

spec = ProceduralBuildSpec(layout=LayoutRules(max_length=24.0, max_width=12.0, deck_height=5.0))
a = ada.from_dexpi("files/dexpi_files/unit_separator_proteus.xml", spec=spec)
a.to_ifc("separator_unit.ifc")
```

## Read the P&ID

`SystemModel.from_dexpi` reads and resolves without building anything, so you can inspect it first.

```python
model = ada.SystemModel.from_dexpi("files/dexpi_files/unit_separator_proteus.xml")

print(sorted(eq.name for eq in model.equipment))
# ['E-201', 'P-201A', 'P-201B', 'PV-202.01', 'TE-203', 'TE-204', 'V-201']
print(sorted(s.name for s in model.systems))
# ['201/1', '202/1', '206/1', 'branch-TE-203', 'branch-TE-204']
```

Each equipment item has a size and one port per DEXPI nozzle, but no position yet.

```python
v = model.equipment_by_name["V-201"]
print((v.lx, v.ly, v.lz), [p.name for p in v.ports])
# (5.0, 2.5, 2.5) ['n1', 'n2', 'n3', 'n4', 'n5']
```

Anything the read could not carry is listed in `model.report` (and summarised in one warning).

```python
print(model.report.format())
# 1 of 6 system(s) and 0 of 7 equipment did not reach the 3D model:
#
# Kind    Name   Stage         Reason
# ------  -----  ------------  -----------------------------------------------------------------
# system  205/1  connectivity  1 endpoint(s) outside the segment; a routed run needs exactly two
```

Pass `strict=True` to raise instead.

## Override equipment sizes

A P&ID does not say how big anything is, so the shipped per-class sizes are placeholders. Pass
`definitions` -- a JSON/XLSX definition list, a dict, or a function of the DEXPI item:

```python
def taller(item):
    if item.tag == "V-201":
        return {"bbox": {"lx": 3.0, "ly": 3.0, "lz": 9.0}}
    return None  # fall back to the class default

model = ada.SystemModel.from_dexpi("files/dexpi_files/unit_separator_proteus.xml", definitions=taller)
```

## Build the 3D model

`to_assembly` generates decks, places the equipment and routes the systems; build-stage gaps are
reported on the assembly.

```python
a = model.to_assembly(spec)
print(a.metadata["build"]["stats"], a.metadata["build"]["issues"])
# {'systems': 5, 'equipment': 7} []
```

The layout is shelf packing by footprint, with no process sense -- expect to move things.
`ProceduralBuildSpec(route=False)` places equipment without routing, and `relocate=True` moves
equipment to clear runs that failed to route.

## Export and view

```python
a.to_ifc("separator_unit.ifc")
a.show()
```

## Bind a P&ID to a model you already have

Everything above *generates* the model from the P&ID. When the rooms are drawn and the equipment
is placed already, the P&ID should only say what is connected to what. `bind_dexpi` does that on
a procedural document (the format Ada Studio's builder commits) and moves, resizes and creates
nothing:

```python
from ada.cadit.dexpi.bind import bind_dexpi
from ada.topo_model.compile import build_procedural_assembly

b = bind_dexpi("files/dexpi_files/two_storey_module_proteus.xml", doc)
print(b.summary())
# 2 of 2 P&ID equipment bound, 2 of 2 line(s) wired
a = build_procedural_assembly(b.doc)  # the lines are routed as pipes
```

* **Matching.** A P&ID equipment binds to the model equipment whose `NAME` is its tag; failing
  that, to the one whose name is the same ignoring case, spaces, `-` and `_` (`P-101` = `p101`).
  `mapping={"T-101": "Tank"}` binds what the names do not match; `{"T-101": None}` keeps an item
  unbound. A model equipment is bound to one P&ID item at most.
* **Nozzles become ports.** Each bound item's nozzles are written to that equipment row's `PORTS`,
  placed on the row's **own** box by the per-class strategy (a pump's suction on its `-X` side, its
  discharge on top; a vessel's inlets on its head, its outlets low on `-X`), with direction, category
  and size. They are added to the ports the equipment's type already has.
* **Lines become systems.** Every piping segment whose two ends are on bound equipment becomes a
  system named `<line number>/<segment number>`, with `NOMINAL_DIAMETER` from the segment, its
  line, its nozzles or its valves (in that order). The compiler routes it like any system, at the
  pipe's real outside diameter (DN 100 is routed as 114.3 mm).
* **Nothing is dropped quietly.** `b.lines` lists every line as `wired` or `unbound` with the
  reason (an end on unbound equipment, on an off-page connector, on a branch fitting), and
  `doc["dexpi"]` keeps the whole binding with the model.
* **Re-importing is safe.** The ports and systems a binding writes are marked; the next binding
  replaces them and leaves hand-made ports and systems alone. The explicit mapping is kept in
  `doc["dexpi"]["mapping"]` for the next import.

`doc["route_clearance"]` (metres) sets the gap a run keeps from equipment, beyond its own radius;
without it the gap is a quarter of the run's radius, at least 5 cm.

Routed runs and the steel they pass:

* **Never through a doorway.** A door opening, and the walkway `doc["door_walkway"]` metres
  (default 1.0) in front of and behind it, is a hard obstacle: a run crosses that wall through the
  wall, with a penetration.
* **Penetrations.** Where a pipe passes through a built deck or bulkhead plate, the plate gets a hole
  (pipe outside diameter + 2 x 20 mm), a welded sleeve through it (wall = the plate thickness, at
  least 6 mm, 50 mm proud of each face) and, for a hole of 100 mm or more, a compensation collar
  round the sleeve (half the hole diameter wide, at least 50 mm, as thick as the plate) on the
  stiffened side, so the other face stays flush. `doc["penetration"]` overrides any of these
  (`clearance`, `sleeve`, `sleeve_wt`, `sleeve_projection`, `collar_min_hole`, `collar_width`,
  `collar_thickness`).
* **Between the stiffeners.** With `doc["route_around_structure"]` (always on for a structure
  another engine built), the beams are obstacles: a run keeps the reach of its penetration detail
  clear of every stiffener and girder in the plate's plane, so it crosses a deck or a bulkhead in
  the plate field between them. A crossing that still overlaps a beam is detailed all the same and
  the run gets a warning naming the beam.

In Ada Studio: open the model, go to **Systems**, **Import P&ID (DEXPI)…**, pick the file. The
panel lists each P&ID equipment with the model equipment it binds to (a dropdown binds what the tags
do not match) and each line, wired or not and why. **Apply P&ID** writes it as one undo step; the
equipment's **Systems & I/O** then shows its P&ID nozzles, wired or not, and **Compile** routes the
pipes. The binding runs in the browser (Pyodide).

What a binding does not do: place equipment, size it, or create equipment the model does not have
(bind it, or add it, then import again); route an off-page connector (it has no place in the
model); route a branch (a tee's legs end on a fitting the model has no equipment for); model
in-line valves as geometry (they are recorded on the run's `METADATA`); carry power cabling (DEXPI
has none -- wire an electrical system by hand in **Systems**).

## Write back to DEXPI

The model, not the assembly, is written back: DEXPI has no coordinates. Edits made in Python are
merged into the source file, and everything adapy does not model is kept verbatim.

```python
model.to_dexpi("separator_unit.xml")
```

## Licensing

The generated DEXPI class table and the vendored official test files under
`files/dexpi_files/vendor/` are CC BY 4.0, copyright DEXPI e.V. See the repository-root `NOTICE`
file for the full attribution.
