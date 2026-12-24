# Hex partition and mesher (`ada.fem.hexpipe`)

`ada.fem.hexpipe` partitions plate and solid assemblies into sweepable cells and sweeps
conformal hex meshes through them. The steps are: reconstruct the input bodies, partition each
body, make the cells conformal across bodies, mesh, then refine where the mesher refuses. All
geometry goes through the `ada.cad` CadBackend. gmsh is used only by the mesher.

The package is being ported in stages. Present so far:

| module | what it holds |
|---|---|
| `hexpipe.models` | the typed stage data, as frozen dataclasses with a JSON round trip: `Body`, `Cell`, `PlateCells`, `Cut` (with its `CutSource`), `Adjustment`, `Veto`, `Interface`, `MeshReport`, `RefineRound`, `RunResult` |
| `hexpipe.config` | `HexPipeConfig`: every setting, in the sections `kernel`, `reconstruct`, `partition`, `conform`, `classify`, `mesh`, `refine` and `report` |
| `hexpipe.adjust.journal` | the user's journal (`ada.hexpipe/partition-feedback@1` documents and geometry-op lists), parsed into typed ops and sorted into a `JournalPlan` per stage |
| `hexpipe.store` | the `FeedStore` protocol (one case's runs, excludes, journal and geometry ops) and `DirFeedStore`, the feed folder |

The stage packages (`geom`, `input`, `classify`, `partition`, `conform`, `mesh`, `report`) are
still empty.

## Configuration

```python
from ada.fem.hexpipe import HexPipeConfig

cfg = HexPipeConfig()                                     # the reference defaults
cfg = cfg.replace(mesh={"element_size": 0.02}, refine={"rounds": 2})
data = cfg.to_dict()                                      # nested plain dict (JSON-safe)
assert HexPipeConfig.from_dict(data) == cfg
```

The pipeline never reads environment variables. `HexPipeConfig.from_env(environ=None)` is the
only place that does. It maps the prototype's legacy switches onto the fields, so a run set up
with the old variables can be reproduced and compared. Each field names its legacy switch in
`metadata["env"]`, and `ada.fem.hexpipe.config.LEGACY_ENV` maps the switch to its
`(section, field)`. Some examples:

| legacy switch | field |
|---|---|
| `HEXPIPE_BACKEND`, `CAE_NATIVE*`, `CAE_SAFE`, `NC_*` | `kernel.*` |
| `HEXPIPE_FUZZY`, `HEXPIPE_CONTACT`, `HEXPIPE_HEAL`, `RC_*` | `reconstruct.*` (`RC_TOL` -> `reconstruct.tol`) |
| `CAE_PAR_SWEEP_ROUNDS`, `CAE_MIRROR*`, `CAE_SOLID_LEVEL*`, `CAE_SMALL_PLATE*` | `partition.*` |
| `CAE_IMPRINT_*`, `CAE_FILL_*`, `CAE_FUZZY*` | `conform.*` |
| `CAE_MESH_SIZE`, `CAE_MESH_LAYERS`, `TOPO_*` | `mesh.element_size`, `mesh.min_layers`, `mesh.*` |
| `HEXPIPE_REFINE_ROUNDS` / `_SECONDS` / `_PATIENCE`, `CAE_REFINE_MIN*` | `refine.*` |
| `CAE_DUMP`, `CAE_PROGRESS`, `NC_TRACE` | `report.*` |

Values parse by the field's type. A boolean accepts `1/0`, `true/false`, `yes/no` and `on/off`.
A tuple takes a comma list or a JSON list. An empty value gives `None` for an optional field.
Where two switches feed one field, the later one wins (`TOPO_VT` over `CAE_MESH_VT`).

Switches for parts that are not ported are not carried. These are the closure, cellbuild, glue,
patch weld, contact extension and the per-plate split loop, plus dead modes, debug switches and
run plumbing (paths, restart state, journal transport). `DROPPED_ENV` lists them by reason.

## Journal

```python
from ada.fem.hexpipe.adjust.journal import apply_journal, latest_feedback
from ada.fem.hexpipe.store import DirFeedStore

store = DirFeedStore(feed_dir)
run_id, docs = latest_feedback(store)          # [(name, document)] of the newest run
plan = apply_journal(docs + [("geom_ops.json", store.read_geom_ops())])
plan.geom_ops, plan.vetoes, plan.plane_cuts    # what each stage consumes
plan.rows                                      # per op: queued for a stage, or skipped and why
```

The journal works on documents, not folders. Every op keeps its raw form, so
`JournalDocument.to_dict()` returns the input unchanged. Entities are referenced by locator
(a point), never by a run's ids.

## Kernel facade and classifiers

```python
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.classify.topology import CellTopology
from ada.fem.hexpipe.classify.topo_sweep import classify_rounds
from ada.fem.hexpipe.classify.cell_classify import classify_cell

kernel = Kernel("adacpp")                               # or "occ"; Kernel(kernel.name) in a worker
topo = CellTopology.from_dict(kernel.cell_topology(cells))
vt, sweepable, why_not, merges, records = classify_rounds(
    topo, {i: (sweep_dir, i, None) for i in topo.cells}, None, tol=1e-3, lsize=0.05, element_size=0.05, min_layers=2)
classify_cell(cell)   # one cell in the topology@1 shape: technique, permitted, reasons
```

`Kernel.cell_topology` returns the `ada.hexpipe/cell-topology@1` document: the `ada.topo@1`
tables plus what the sweep tests sample from the kernel (edge kinds, ends and lengths, face
normals, the inside probes of each face). A face between two cells has one id in both. The
classifiers import no kernel; they work on that document only.

There is one sweep engine (`classify.topo_sweep`). The mesher and the partitioner read a cell with
the `MESHER` rule; `classify_cell`, whose TypeScript port runs in the viewer on the same golden
cases (`cell-classify-cases@3`), reads it with `SPEC_V3`. A `SweepRule` lists the few points where
the two readings differ: how face roles are found (inside probes and normal samples, or one normal
per face), the line test of the virtual topology, when a closed edge collapses, and the stacked-side
and open-gap repairs of the mesher.

## Welds

```python
from ada.fem.hexpipe import run
from ada.fem.hexpipe.models import WeldSpec

weld = WeldSpec("weld", plate="flange", onto="chord", leg_plate=0.03)   # leg_onto=None: up to the edge
out = run(plates, solids, welds=[weld])
```

A weld is named by its two bodies and its legs, never by coordinates. It is built after every
adjustment and overlap cut, on the faces the two bodies then have, so there is no gap between them.
It runs the full width of the plate's end and follows the plate's outline there.

The weld body holds the triangle and the strip of the plate under it, up to the toe: a four-sided
section, swept along the weld. The strip's volume moves from the plate to the weld. Where the
plate's side edge turns within the weld's width, the weld is cut there over its whole length and
its parts are named `<name>-1`, `<name>-2`. A turn within 0.5 mm of the section's corner is put on
the corner; the largest move is in the `weld_built` adjustment. A body the weld runs through (a web
standing on the plate) gives way to it, recorded as `weld_through`.

A weld that cannot be built this way raises `WeldError`: no common contact plane, a leg past the
edge of the face, a curved side edge, or a hole or notch under the weld. One whose bodies are not
both in the run is recorded as skipped. In a JSON specs file, welds go under `"welds"`.

## Partition rules

```python
from ada.fem.hexpipe.config import HexPipeConfig
from ada.fem.hexpipe.partition.plate_job import PlateJob, run_plate_job

job = PlateJob("plate", brep_texts, sweep_dir=(0, 0, 1), refine_cuts=proposals, mirror_cuts=twin_cuts)
res = run_plate_job(job, "adacpp", HexPipeConfig())    # res.cells: BREP text per cell; res.stats["cuts"]
```

One body is partitioned in one process: its cells go into the backend's `PartitionState`, the
rules cut them, and the job hands the cells back as BREP text. Every kernel call goes through the
`Kernel` facade and `PartitionState`, so the rules run unchanged on any `CadBackend`. A job that
changes the body's volume by more than `PartitionConfig.phase_vol_rtol` raises; the caller keeps
the old cells.

The rules, in the order a sweep job runs them (`partition.rules`):

| rule | cuts | settings |
| --- | --- | --- |
| `solid_levels` | a body without a sweep direction that is a layered prism: planes normal to its axis where a side face ends inside a cell | `solid_level_*` |
| `refine` | the mesher's cut proposals for the cells it refused (whole plane, or a local rectangle with an `extent`) | `RefineConfig` |
| `mirror` | the mirror twin's cuts, mirrored (`find_mirror_pairs`, `mirror_cut`) | `mirror_*`, `sweep_min` |
| `cap_plan` | a cell whose two caps both carry imprints, planned in the plane across the sweep direction (`partition.cap_plan`): the faces of one cap are kept and cut apart along their own edges, each cut as long as its edge, all in one split | `cap_plan` (off by default), `many_to_one_cap` |
| `sweep_loop` | per cell that is not a sweepable prism: cusp cuts, arc-block planes, cap-defect planes | `sweep_iters`, `sweep_min`, `arc_cuts`, `cusp_cuts`, `cusp_*`, `opt_budget`, `loop_seconds` |
| `mesher_loop` | the cells the mesher's own classification refuses: side-face islands and steps, unmatched cap imprints, sharp cap corners | `side_*`, `cap_*`, `MeshConfig` sizes |
| `journal` | the journal's `extend_face` planes and `partition_cells_by_plane` cuts (phase `"journal"`) | `extend_min` |

Before the sweep rounds the `plate_envelope` phase cuts a body along the front and back planes of
the plates that land on it (`plate_envelope_*`: thickness transitions, collars, enclosing flats).
Its cross cuts of thick extruded solids (`plate_envelope_beam_perp`) are off by default: they slice
the whole solid at every landing plate, whether or not a cell needs it, and the sweep and mesher
loops cut only the cells that do.

The plan of `cap_plan` (`partition.cap_plan.plan_cell`, no kernel) reads the two caps as two maps of
one outline. A cut along the sweep direction draws its line on both maps, so the cuts that cost
least are lines one map already has. For each cap as *base* it keeps the base's faces and decides
which stay together: a base face with a line of the other cap inside it is a piece of its own (one
face on the base, which the other cap sweeps onto); base faces without one stay together across
edges the other cap has too (equal caps, at most 8 faces) or does not touch (the other cap is one
face). The cuts are the base's edges between two pieces. The base with fewer pieces is taken, then
the one with shorter cuts. The rule cuts with one rectangle per edge through the cell's height and
takes the plan only when a trial split gives the planned pieces; a twin plans its own cell (the
rectangles are not mirrored). The plan does not depend on the order or the orientation of the faces
(a group over the face limit is divided starting from the faces far from the cap's centre, or from
those with the shortest outline, whichever gives fewer parts), so the two cells of a mirrored pair
get plans that mirror each other. A planned piece with one face on a cap that still does not sweep is
held back by a side face: the sweep loop leaves it to the mesher loop.
A side-face cut of the mesher loop is a plane along the sweep direction through a vertex of the
refused side face. Where an oblique line crosses the side face, that vertex lies on one cap while
the other cap carries an imprint line a few millimetres beside the plane (the edge of a plate
landing there): the cut then leaves a strip between the two, and the landing plate is cut again at
the strip's edge. With `partition.side_cut_beside` (a distance, 15 mm by default; 0: off) such a cut is made along the
imprint line instead, when a straight cap edge inside the cell runs parallel to the plane, closer
than that distance and beside the plane's section over more than that distance
(`mesher_loop.cap_edge_beside`). An edge at the cell's own end does not count: there the cut is made
as before.

Each cut is recorded in `stats["cuts"]` with its plane, the points of its section pieces (where a
mirror twin finds its cells) and a stable algorithm id in the `algorithm` field
(`partition.split.ALGORITHMS`, e.g. `partition.sweep_loop.arc_vertex`,
`partition.mesher_loop.cap_corner`, `partition.refine.mesh_quality`).

Candidates are tried in the order the cell's BREP lists its faces and edges, with an edge's ends in
curve-parameter order. Ellipse and spline edges are sampled through the backend's curve evaluator
(`CadBackend.edge_samples`); a backend without one raises `NotImplementedError` for such cells.
Candidates are tried in that order, except where they tie: the planes at one arc's two ends (and at
its extreme points), and cap planes of equal score and edge length. Their order is only the
orientation of an edge, so tied candidates are ranked by a trial split: the plane whose pieces
sweep (prisms along the sweep direction) first, then the one with fewer pieces; the first on a
tie. The trials are reported in `stats["tie_breaks"]`.

## Conformity and the scheduler

The bodies are partitioned together by `partition.scheduler.partition(bodies, kernel, cfg, ...)`.
The state is `{body: its cells as one BREP text}` (`Kernel.cells_to_brep`, so a face two cells share
stays one face). Each phase runs one job per body in a process pool (`PartitionConfig.procs`,
default half the CPUs, 2 to 24; `procs=1` or a pool that cannot start runs them in the calling
process) and takes the results in body-name order, so the run is the same with any pool size:

1. `fuse` (a fresh run): each body imprinted by its neighbours (`conform.imprint`);
2. `journal`: the journal's extend-face planes and plane cuts, then an imprint of the bodies cut;
3. `sweep` rounds (`sweep_rounds`): the plate jobs above, then an imprint of the bodies cut and
   their neighbours; only those sweep again (`sweep_dirty`). Mirror twins take each other's cuts;
   small bodies (`small_plate`) get at most `small_plate_cuts` optional cuts over all rounds.

A worker that fails or runs over `worker_seconds` leaves its body as it was (`stats["par_failed"]`).

The imprint (`conform.imprint.run_imprint`) fuses a body's cells with its neighbours' on copies
first (exact, the run's fuzzy value, then `fuzzy_wide` times it) and keeps the first result that
shares a face with the neighbour; results that lose volume, open a shell or blow tolerances up
(`tol_accept`) are refused. The fallbacks are an imprint of the neighbour's faces and the sketch fill
(`conform.slivers.sketch_fill`). An overlap goes to the better-ranked body. The rank
(`scheduler.rank_bodies`) is geometric: volume at 3 significant digits, then box diagonal and
centre at 1 mm, then the name, so near-equal bodies keep their order when the inputs move by
microns. Micro cells left by an imprint (`sliver_cell`) are fused into their largest face neighbour
or removed.

Every conformity change is recorded with an algorithm id (`conform.ALGORITHMS`) that is a group of
the partition trace: `conform_imprint` (kinds `imprint`, `imprint_fuzzy`, `face_imprint`,
`imprint_failed`), `conform_overlap` (`overlap_given`), `conform_slivers` (`sliver_cell_merged`,
`sliver_cell_removed`) and `sketch_fill`. The partition rules' own ids (`partition.sweep_loop.cusp`, `partition.refine.<source>` ...) are grouped by rule family (`partition_sweep_loop`, `partition_mesher_loop`, `partition_solid_levels`, `partition_mirror`, `partition_refine`, `partition_journal`, `partition_refused`; `partition_trace.algorithm_group`, the exact id kept as `algorithm_id`). A report's `cuts` and `conform` lists are traced with the other change records.

`conform.interfaces.check_interfaces(kernel, cells, tol)` checks the result: coplanar planar faces
of two bodies that overlap must have the same vertex set (`interface_summary` gives the touching
pairs and those with a mismatched face).

The conformity verbs on `CadBackend` are `copy_shapes`, `fuse_unify`, `serialize_cells` and
`deserialize_cells`; `PartitionState` adds `has`, `remove`, `replace`, `bbox`, `centroid`,
`shared_face_area`, `face_count` and `face_area`.

## Mesh

`mesh.mesh_cells(bodies, kernel, cfg, dirs=..., thickness=..., vetoed=...)` meshes the cells of
`{body: its cells as one BREP text, or shapes}` into a `HexMesh` (second order by default:
hex20 and wedge15; `MeshConfig.order = 1` gives hex8 and wedge6; `mesh.export.write_inp` writes
an Abaqus input). gmsh is the mesher only: it is started in `mesh.gmsh_session` and nowhere else.
The CAD backend answers every geometric question: the shared cell topology
(`Kernel.cell_topology`), curve samples (`CadBackend.edge_samples`; ada-cpp evaluates every curve
type natively from 0.57) and point classification.

Each cell is read with the `MESHER` sweep rule (`classify.topo_sweep`, the virtual topology of
`MeshConfig.vt`), its edges are seeded so that every side face balances, and the side faces are
structured before any cap is meshed. A swept cell's source cap is meshed free by gmsh
(`surface_algorithm`, `recombine_algorithm`) and swept layer by layer to the target cap; a cap a
neighbour has meshed already is reused node for node. With `cap_size_from_boundary` (on by default)
the inside of a free cap takes its element size from the seeds on its boundary; off, it is meshed at
the cell's size, which gives fewer elements in a large cap with many short edges.

The seed counts are only ever raised: a chain with fewer intervals than its partner gets more, on
the edge with the longest intervals. An edge whose count is tied to the partner chain is left for
last (`sweep_mesher._tied_edges`): where raising an edge raises, through the equalities of other
cells, an edge of the partner by the same amount, the gap stays and every balancing round would add
one more interval to it. A cell whose swept elements fail the quality
gate (`min_scaled_jacobian`, `max_aspect_ratio`) is tried again from the other cap and then, with
`cell_retry`, with the cap's bad elements repaired, another algorithm and a triangle cap
(`cell_retry_tri`). The retries of a cell follow that cell's own attempts only: a sharp cap corner
found on an earlier cell does not send a later cell to the triangle cap.

A cap has an all-quad mesh only when its boundary has an even number of intervals. After the seed
counts are balanced, `MeshConfig.even_caps` raises single chains by one interval (and the chains
the sweep ties to them: rails, storeys, bottom and top of a side face) wherever that leaves fewer
caps with an odd count; caps of `even_caps_min` intervals or fewer are not targets, and one change
adds at most `even_caps_max_added` intervals. The outcome is `stats["cap_parity"]` (`odd_before`,
`raised`, `intervals_added`, `odd_after`, `odd_large_after`). A free cap left odd gives up one
triangle at a corner (`MeshConfig.odd_cap_ear`): the convex corner of its outer loop nearest to a
right angle, with legs of like length. The rest of the cap then has an even boundary and an
all-quad mesh, so the cap costs one wedge column (`stats["odd_cap_ears"]` counts them). Without it
the recombination of an odd cap fails as a whole and leaves triangles all over the cap.

A cell that cannot be swept along its body's direction is tried along others (its face normals and
the straight edges between its non-parallel faces): when its caps meet in an edge, when a side face
is a triangle, and when the cap it must be swept onto lies in several planes (a creased cap, which
passes the topological test but not the sweep). The rails of the other direction may be chains of
several edges. On the caps of that direction the cell keeps the seed equalities of its body
direction: a cap that runs between the body direction's two cap planes as a four-sided face gets
equal counts on its two chains and is meshed as a structured strip. Only when no direction sweeps
is the cell refused and a cut proposed.

The nodes of an edge sit at equal steps unless the edge faces, across a side face, a chain of
several edges: a cell met by other cells on one cap only. The single edge then takes the positions
of the chain's nodes, slid onto it along the sweep direction (seed breakpoints), so the columns of
the side face run along the sweep and the cap of the single edge gets the shapes of the cap across.
A single edge facing a single edge with breakpoints takes them too, which carries them through a
stack of cells. This holds for straight and curved edges; a closed edge keeps its equal steps.

Where two consecutive edges of a cap's outline leave their common vertex nearly along each other (an
arc tangent to a line, a taper), the cap between them is a sliver, and its elements are good only
when the nodes of the two sides face each other. For as long as the sides stay within
`MeshConfig.cusp_align` element sizes (0: off), nodes are moved across from the other side's
vertices first, then the side with fewer nodes takes the positions across from the other side's
nodes. No node moves further than half its interval, the seed counts stay as they are, and edges
that have breakpoints already keep them. `Mesher.cusp_info` counts the cusps, edges and nodes.
A narrow free cap has no room for inner nodes (`ladder_caps_width`: twice its area over its
perimeter, in boundary intervals), and gmsh's mesh of one is a row of skewed quads. Such a cap is
meshed as a ladder (`MeshConfig.ladder_caps`): rungs from one side to the other, placed by dynamic
programming over the boundary nodes (a quad on a rung, a triangle where one side has a node more, a
quad around a corner), the sum of the elements' corner defects the least. The ladder is taken as it
is when its smallest corner sine reaches `ladder_caps_q`; otherwise gmsh meshes the cap as well and
the mesh with fewer corners under 45 degrees is kept. Costs are integers and ties go by position,
so two congruent caps get the same mesh.

Every free cap is then polished (`MeshConfig.cap_polish_q`, 0: off): the inner nodes of the elements
whose worst corner sine is below that value are moved by a pattern search that only ever raises the
worst corner of the elements on the node, and never stretches an element beyond 2.5 (or what it
already was). Boundary nodes and the elements themselves stay as they are, so the neighbours'
meshes are not affected.

gmsh's free cap mesh depends on how the cap is handed to it: the order in which the curves are
made, their sense, where each loop starts and the plane's origin. These all follow the geometry,
not the cells' order or ids: curves are made in a canonical geometric order and sense, loops run
counter-clockwise from their first curve, and the origin is the smallest boundary node. So the mesh
is the same for any order of the bodies and cells. Builds of the same gmsh version can still mesh
the same cap differently (the PyPI wheel and the conda-forge build of 4.15.2 do), so compare meshes
from one gmsh build only.

A cell the mesher cannot mesh is left out and recorded as `mesh.refused.<class>`
(`REFUSAL_CLASSES`: `no_direction`, `topology`, `seed_cycle`, `seed`, `quality`, `caps`,
`nonconformal`, ...). With `refine_cuts` it proposes cuts for the cell (`mesh.refine.<source>`),
which the refine rounds apply. Retries, flips and cap fallbacks have their own ids
(`mesh.retry.*`, `mesh.sweep.flip`, `mesh.cap.recombine_fallback`). The mesh records are traced with
the partition records (`mesh_sweep`, `mesh_cap`, `mesh_retry`, `mesh_refused`, `mesh_refine`).

After meshing, a strict node check runs (`MeshConfig.interface_check`):

| mode | an element face has no partner when |
|---|---|
| `geometric` (default) | it is used by one element only and its outside (a small step off the face) lies in another meshed cell |
| `shared_face` | it lies on a face two meshed cells share in the topology (on both cells' boundaries and on that face) and is used by one element only; cells whose touching faces are not shared (not glued) are not checked |

Of two cells whose shared face does not match node for node, the smaller one is taken out of the
mesh (`nonconformal`), and the check is made again. `geometric` can find cracks between cells that
touch without being glued, so it can remove more cells than `shared_face`. The report's
`interface_mesh_check` gives the faces two meshed cells share, the pairs and the faces without a
partner.

Holes that are a single closed edge (a full circle) are kept in the cap, and the hole's
cylindrical face is a side face with its seam. A cell with such a hole is meshed when the sweep
gives good elements. If not, it is refused for quality and the mesher proposes cuts.

## Input reconstruction and geometry builders

```python
from ada.fem.hexpipe.config import HexPipeConfig
from ada.fem.hexpipe.fixtures import stiffened_panel
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.input import reconstruct_input

res = reconstruct_input(stiffened_panel(), [], Kernel("adacpp"), HexPipeConfig())
# res.bodies, res.cell_breps, res.adjustments, res.checks, res.extend_planes
```

`geom.outline` turns corner lists `(x, y[, r])` (with fillets, short-edge merging, collinear drop,
center arcs and near-contact cleaning) into 2D `Loop`s. `input.build` extrudes `PlateSpec`s,
extends cutters past coplanar host faces, cuts them, optionally removes cut slivers, and validates
`SolidSpec`s — all through `CadBackend`.

`input.reconstruct_input` runs the ordered reconstruction pipeline:

1. **Spec-level snaps and projections (`input.snaps`, `input.projections`):**
   - `orientation_snaps` rotates nearly perpendicular plates (`<= perp`) about a contact-preserving
     pivot;
   - `journal_spec_ops` applies user `make_coplanar` / `trim_by_plane` ops at spec level first (and
     re-asserts them last);
   - `plane_snaps` aligns parallel mid-planes and laps within `tol`;
   - `tee_projections` projects outline corners onto perpendicular face planes (`gap_closure`,
     `overlap_trim`, `corner_intersection`, `edge_snap`);
   - `edge_align` aligns outline edges onto through-thickness corner-edge lines of larger plates;
   - `angled_projections` handles two-sided `kink_extension` and one-sided `angled_projection`
     (journal ops first, then automatic);
   - `vertex_snaps` slides footprint corners along contact lines onto partner key points;
   - `cleanup_outlines` drops coincident and collinear vertices.
2. **Build, refit, condition, and body-level journal ops:**
   - `build_bodies` builds the adjusted specs;
   - `input.refit` (`faceted`, `fit_exact`) rebuilds faceted circular chains on layered prisms into
     exact circular arcs;
   - `input.condition` (`condition_inputs`) tightens left-over tolerances, drops micro/degenerate
     solids, self-fills bad-tolerance regions via `conform.slivers.sketch_fill`, and unites a body's
     own overlapping solids;
   - `adjust.geomops` (`apply_geom_ops`) applies body-level `make_coplanar`, `extend_face` (with
     optional mirror and weld fill) and `trim_by_plane`. `adjust.weld` (`weld_grind`, `kink_split`,
     `angled_pairs`) and `adjust.vcrevice` (`fill_vcrevices`) provide the weld/kink and V-crevice
     body operations behind `CadBackend`.
3. **One-part assembly and contact check (`input.overlaps`, `input.assemble`, `input.contacts`):**
   - `single_part` trims kink overshoots (`kink_trim`), splits thicker centred parallel plates at
     thinner partners' faces (`layer_split`), fragments all bodies into one shared-face part, cuts
     design overlaps (`resolve_overlaps`), drops degenerate zero-volume lenses, and reports manifold
     and volume checks;
   - `contact_check` verifies that no unmodified input contact opened into a gap (both pair-level
     and locally at contact sites for rigidly moved bodies).

Two plates that meet at a kink are both extended to the line where their outer faces meet, so they
overlap there. When the overlap goes to one plate (`overlap_cut`), the other is notched
around its square end: it laps `t * tan(angle / 2)` over the first plate's inner face, a strip a few
millimetres wide that no sweep of the notched plate's end fits. With `reconstruct.kink_miter_deg`
(default 40, 0: off) the overlap is divided at the mitre plane instead, through the outer line and the line
where the inner faces meet, when each end then leans at most that many degrees from its plate's
normal (`kink_miter`; a lean below `classify.topo_sweep.SIDE_TILT_DEG` is still a side face of the
sweep). Where the first plate is wider than its partner (two partners with a web between them), what
it keeps beyond the mitre plane goes to the body it shares most face with, so its end is one plane.

`fixtures.py` provides the four synthetic gate assemblies (`stiffened_panel`, `gusset_brace`,
`tube_stub`, `tapered_splice`) built solely through `Kernel`.

## Pipeline, reporting and CLI

`ada.fem.hexpipe.run(plates, solids=(), cfg=None, ...)` orchestrates the complete pipeline:

```python
from ada.fem.hexpipe import HexPipeConfig, run
from ada.fem.hexpipe.fixtures import stiffened_panel
from ada.fem.hexpipe.report import publish_run
from ada.fem.hexpipe.store import DirFeedStore

out = run(stiffened_panel(), cfg=HexPipeConfig())
pub = publish_run(out, DirFeedStore("feed"), tag="panel", validate_step=True)
```

1. **Input & exclusions (`pipeline.py`):** resolves `ada.hexpipe/excludes@1` entries and optional
   `subset` filters, builds raw bodies for per-body volume accounting, and runs either
   `input.reconstruct_input` (`reconstruct.input = "reconstructed"`) or `input.build_bodies` with
   optional `adjust.geomops`, `adjust.vcrevice`, and `adjust.coplanar.snap_coplanar` (`"asgiven"`).
2. **Partition, mesh, and refine loop (`pipeline.py`):** detects mirror twins
   (`partition.rules.mirror.find_mirror_pairs`), runs `partition.scheduler.partition` and
   `mesh.mesher.mesh_cells`, then iterates up to `refine.rounds` refinement passes using the
   mesher's refusal cut proposals (`best-of` meshed volume fraction, continuing up to
   `refine.patience` non-improving rounds within `refine.seconds`). Runs the strict interface check
   and per-body volume accounting on the kept round.
3. **Feed publishing, STEP export, and validity (`report/`):**
   - `report.publish.publish_run` writes the `ada.comms.rest.partition_feed` contract files through
     `FeedStore` (`partition.json` with unified topology IDs and `classify_cell` annotations,
     `topo.glb` via `ada.cadit.topo_glb`, `input.glb`, `mesh.npz`, `mesh.glb`, `mesh.vol.bin` in
     `ada.hexpipe/mesh-vol@1` format, `report.json` trace-annotated via
     `ada.comms.rest.partition_trace.annotate_report`, and `DONE` last).
   - `report.step` exports named AP214 STEP files (`input.step`, `input_regularised.step`,
     `input_all.step`) through `CadBackend.write_step` with optional single-level assembly
     flattening and round-trip verification.
   - `report.validity` implements `input_validity@2` checks and safe tolerance tightening through
     `CadBackend` (no gmsh imports).
   - `report.sliver_audit` audits a partition for the features no good element fits in, across all
     bodies: `audit_cells(kernel, {body: cells}, dirs)` lists strips between two nearly parallel
     edges of one face (closer than `tol`, default 15 mm, over more than `tol`), edges shorter than
     `short`, faces narrower than `tol` and corners below `angle_deg`, each with its position, size,
     length and bodies; a feature seen from two cells or two bodies is one finding. On a side face
     of a body with a sweep direction only edges along the direction pair up (the face's height is
     the plate's thickness). `attribute([(label, findings), ...], {label: cut records})` takes the
     audits of a run's successive states (the fused model, after the envelope cuts, after the sweep
     rounds, the final partition) and gives each finding of the last state its origin: the first
     state that has it, and the cut of that stage whose plane holds one of its edges.
     `origin_table(rows, bad_points)` sums findings and length per origin and counts the bad
     elements within 30 mm of each.
4. **CLI (`cli.py`):** `python -m ada.fem.hexpipe.cli --fixture stiffened_panel --feed-dir <dir> --publish`
   (or `--specs <path.json|pkl>`, `--step <file.step>`, `--config <cfg.json>`, `--from-env` via `HexPipeConfig.from_env()`).

## Members through STEP and an external CAD program

```
python -m ada.fem.hexpipe.cli --specs model.json --export-step model.step
# edit model.step in the CAD program, export it as edited.step
python -m ada.fem.hexpipe.cli --step edited.step --source model.json --out run
```

`input.step_model.write_model` writes the members **as given**, not as the partition adjusted them: a
description builds the given body exactly, and the partition makes its own adjustments again on what comes
back. Each body is one named product (its solid has the same name) with the property set `ada:member`: type,
id, volume and centre, thickness, normal and the whole `PlateSpec`, or a solid's sweep direction. A solid with a tolerance above
`reconstruct.condition_tol_max` is written in the form the partition conditions it to.

`input.step_model.read_model` reads a STEP file in any length unit. Each body is, in this order:

1. the member its properties describe;
2. the member of `--source` with its name or id, or, when it was renamed, with its geometry. Many CAD programs
   keep product names and drop properties, so keep the source: the specs file or the exported STEP file;
3. a plate recognised from its faces (`extract.body.plate_of_solid`): two parallel planar faces, an outline and
   holes of the body's own lines and circles, and cutters for bevels and notches;
4. the exact solid, with `sweep_dir` when a constant profile runs along a straight line (`sweep_of_solid`).

A description (1, 2 and 3) is used only when the body it builds is the body in the file: volume, centre of
mass, bounding box, and every edge of each within 0.01 mm of the other's surface (0.02 mm at most, for a body
whose own tolerance is that large). A solid is the one its properties describe while its volume and centre are
unchanged. An edited member therefore keeps its name, type and id and comes in with
its new shape. The report (`run.step_input.json`) has a row per body with how it was read, which were edited,
why a body stayed a plain solid, and which members of the source are missing.
