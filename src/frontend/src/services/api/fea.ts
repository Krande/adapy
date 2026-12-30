// FEA result inventory: the manifest (steps/fields) behind the Fields
// panel, plus the artefact sidecar (history CSVs etc.) some workers write
// alongside a result conversion.

import { runtime } from "@/runtime/config";

import type { FemConcepts } from "@/extensions/design_and_analysis_extension";
import { fetchFeaCase, fetchFeaManifest, fetchResultMeta } from "@/services/feaManifestPoll";
import { authedFetch, authHeader, jsonOrThrow, runOnWorkerHeaders, withRunOnWorker, type ScopeUrl } from "./client";
import { conversionApi } from "./conversion";

export interface ResultMetaField {
  name: string;
  steps: number[];
}

export interface ResultMeta {
  steps: number[];
  fields: ResultMetaField[];
  default_step: number;
  default_field: string;
}

// ── Component-spec wire types ────────────────────────────────────────
//
// Mirrors ada.api.connections.spec.spec_to_form_schema +
// ada.comms.rest.components_manifest.expose_manifest. Inputs round-
// trip the same dict shape build_component accepts on the backend.

// ── Streaming-viewer manifest ────────────────────────────────────────
//
// Backend mirror: ada.fem.results.artefacts.build_manifest. Wire
// shape is locked at version 1 — schema changes bump the version
// field and the client picks a code path off it.

export interface FeaManifestStep {
  /** 0-based index into the field's step stack. */
  i: number;
  /** Time, eigen-frequency, or other monotonic step value. */
  value: number;
  /** Picker display label. */
  label: string;
  /** Result-case name, when the reader knows one -- a Sesam deck names its
   *  cases (TDRESREF), and "lcc2" identifies a step in a way "10" does not. */
  name?: string;
}

export type FeaScalarRange = { [component: string]: [number, number] };

/** Coarse semantic tag from the bake. Frontend uses this to decide
 *  whether a field drives mesh deformation (only "displacement"
 *  does) and whether the deformation toggle should default on
 *  (everything except "reaction"). Mirrors the backend
 *  FieldCategory Literal type — keep in sync. */
export type FeaFieldCategory =
  | "displacement"
  | "reaction"
  | "stress"
  | "strain"
  /** Model input data (thickness, material, section) painted like a result.
   *  Results pickers hide the category; an inspect/properties panel lists it. */
  | "property"
  | "other";

/** One per (logical-field, element-type) bucket for element fields.
 *  Element fields have an extra axis (integration points) and may
 *  have multiple buckets within a single field — one per element
 *  type the source shipped with. */
/** A section's properties as the bake writes them (adapy ``section_to_dict``), metres. */
export interface FeaSectionProps {
  name?: string | null;
  type?: string | null;
  h?: number | null;
  w_top?: number | null;
  w_btn?: number | null;
  t_w?: number | null;
  t_ftop?: number | null;
  t_fbtn?: number | null;
  r?: number | null;
  wt?: number | null;
}

/** A material's properties as the bake writes them (adapy ``material_to_dict``), SI. */
export interface FeaMaterialProps {
  name?: string | null;
  E?: number | null;
  rho?: number | null;
  sig_y?: number | null;
  sig_u?: number | null;
  v?: number | null;
}

export interface FeaElementPropertyTables {
  sections?: Record<string, FeaSectionProps | null>;
  materials?: Record<string, FeaMaterialProps | null>;
  /** Source element-type code -> its name (Sesam "SCQS", "BEAS", ...). */
  element_types?: Record<string, string>;
}

export interface FeaManifestFieldPerType {
  /** Adapy-canonical element type ("quad", "triangle", "tetra10", …). */
  elem_type: string;
  n_elements: number;
  n_ips: number;
  /** Optional metadata for the layer / IP pickers. One dict per
   *  integration point, in payload order. Sesam shell fixtures
   *  populate ``layer`` ("top"|"bottom"|"mid") and ``in_plane``
   *  (free-form). Empty when the reader couldn't infer the layout. */
  ip_layout: Array<{
    ip: number;
    layer: string;
    in_plane: string;
    /** Optional source-node corner or natural/axial coordinates used for
     * exact result-point marker placement. */
    node_index?: number;
    natural_coordinates?: number[];
  }>;
  /** Element labels in payload order — frontend maps draw-range
   *  labels back to ``element_labels.indexOf(label)`` to find the
   *  row in the AFEL blob. Absent in a split manifest (bake_version 6):
   *  the field's ``detail`` sidecar carries it, and
   *  ``withFieldDetail`` (services/fea/feaFieldDetail.ts) fills it in. */
  element_labels?: number[];
  /** Source mesh node indices for each element row. Enables exact marker
   * placement even when line elements have no triangle draw range. Same
   * split-manifest rule as ``element_labels``. */
  element_node_indices?: number[][];
  blob: {
    url: string;
    header_bytes: number;
    stride_bytes: number;
    dtype: string;
    byte_order: "little" | "big";
  };
  /** Per-component min/max within this bucket. The field-level
   *  ``scalar_range`` rolls these up across all buckets. */
  scalar_range: FeaScalarRange;
}

export interface FeaManifestField {
  /** Picker display name; canonicalised across solvers. */
  name_canonical: string;
  /** Solver-native name (e.g. "DEPL", "DISP", "U"). */
  name_native: string;
  /** scalar | vector3 | vector6 | tensor6 | tensor9 | vectorN. */
  kind: string;
  /** Semantic tag set by the reader. Drives the warp-source choice
   *  in the simulation controls. */
  category: FeaFieldCategory;
  support:
    | "nodal"
    | "element_nodal"
    | "element_average"
    | "result_point"
    | "line_result_point"
    | "gauss";
  /** Optional source-defined hierarchy. Older manifests omit these and use
   * the existing flat field picker. */
  semantic_key?: string;
  group_path?: string[];
  coordinate_system?: string;
  surface?: string;
  /** Separate AFBL fields that represent surfaces of one semantic nodal
   * result. Element fields normally carry this dimension in ip_layout. */
  surface_variants?: Array<{ surface: string; field_name: string }>;
  derived?: boolean;
  unit?: string;
  /** Unit aligned with each component. Required when one field mixes
   * dimensions (for example beam forces and moments). */
  component_units?: string[];
  /** Categorical fields only (a material id, a section id): what each stored
   * numeric value means, keyed by the value's string form. */
  value_labels?: Record<string, string>;
  /** The values are a difference of two results (adapy ``FEAResultComparison``):
   *  ``scalar_range`` is centred on zero, and the legend marks the field as a change. */
  difference?: boolean;
  /** Drives the deformation-scale slider range in the picker:
   * 'static' = [0, 1] (one-directional displacement, signed sweep
   * isn't physical), 'eigen' = [-1, +1] (mode shape has no
   * inherent sign). 'transient' = the steps are time frames of one
   * run: the field opens on its last frame and play steps through
   * time (see utils/scene/fea/timeHistory.ts). */
  analysis_kind: "static" | "eigen" | "transient";
  components: string[];
  /** Nodal fields only — element fields use ``per_type`` instead. */
  blob?: {
    /** Filename relative to the manifest's directory. */
    url: string;
    header_bytes: number;
    stride_bytes: number;
    dtype: string;
    byte_order: "little" | "big";
  };
  /** Element fields only — present iff this field's values live on
   *  integration points (support === "gauss" or "element_nodal").
   *  Nodal fields carry ``blob`` instead. */
  per_type?: FeaManifestFieldPerType[];
  /** bake_version 6: where this element field's per-bucket
   *  ``element_labels`` / ``element_node_indices`` live -- a JSON sidecar
   *  relative to the manifest, shared by every field over the same mesh.
   *  Fetched on demand by ``withFieldDetail``. Absent on an inline manifest. */
  detail?: { url: string; version?: number };
  n_steps: number;
  steps: FeaManifestStep[];
  /** Per-component min/max baked at write time so the colormap
   * stays fixed across all steps. Vector fields also carry a
   * "magnitude" entry. */
  scalar_range: FeaScalarRange;
  default_view: {
    reduction: "magnitude" | "scalar" | string;
    colormap: string;
    /** Element fields default to the top layer and ``max_abs``
     *  reduction across IPs. Unused for nodal fields. */
    layer?: string;
    ip_reduction?: string;
  };
  /** bake_version 4+: components a load combination superposes term by term
   *  (sum of coefficient x stored-case value). Absent: the field is not
   *  combinable client-side (property fields, unknown semantics). */
  linear_components?: string[];
  /** bake_version 4+: components re-derived from the superposed linear ones by
   *  a named derivation op (see the backend's artefacts/combine.py). ``field``
   *  names another field the args come from; absent means this field. */
  derived_components?: Record<string, FeaDerivedComponent>;
}

/** One derived (non-linear) component of a field: ``op(args...)``. */
export interface FeaDerivedComponent {
  op: string;
  args: string[];
  field?: string;
}

/** A load combination the base bake did NOT store (bake_version 4+): a recipe
 *  over stored cases, materialised on request (``GET .../fea/case``). */
export interface FeaCombinationStep {
  /** The deck's result-case number. */
  n: number;
  name?: string;
  /** Human-readable recipe, e.g. ``1.2·dead + 1.1·live``. */
  makeup?: string;
  /** Whether the COMBINED case is complex (presented as its real part). */
  complex: boolean;
  /** ``[basic case n, factor, phase in radians]`` in file order. */
  terms: [number, number, number][];
  /** Per term ``[float32(F cos phi), float32(F sin phi)]`` -- the exact
   *  coefficients every engine applies, so none recomputes a cosine. */
  coefficients: [number, number][];
  /** True when the case cannot be superposed from the baked strides (a
   *  complex basic case at a non-zero phase, a basic case the bake left out,
   *  or a stored case itself): it is baked from the source records -- by the
   *  server's raw path, or in the browser (Pyodide) where the execution policy
   *  lets the browser bake the source. */
  needs_raw: boolean;
  raw_reason?: string;
  /** sha256 of the recipe (64 hex); the case cache key is ``<n>-<hash[:8]>``. */
  recipe_hash: string;
  /** A STORED result case the bake left out on purpose (the browser bake holds
   *  the mesh and the first stored case only), listed as the trivial recipe
   *  ``1.0 x n`` and baked from the source records on request. Not a load
   *  combination: never enveloped, labelled "baked on request". */
  stored?: boolean;
}

export interface FeaLazyCases {
  version: number;
  /** The server materialises cases on request (``GET .../fea/case``). */
  server: boolean;
  /** Combinations without ``needs_raw`` can be superposed from base strides. */
  client_tier_a: boolean;
  /** Prefix of the case tree under the bake's directory (``cases/``). */
  cases_prefix?: string;
}

/** One field of a materialised case: single-step blobs relative to the
 *  overlay's ``prefix``, and this case's own range. */
export interface FeaCaseField {
  name_canonical: string;
  components?: string[];
  n_steps: number;
  steps: FeaManifestStep[];
  scalar_range: FeaScalarRange;
  blob?: FeaManifestField["blob"];
  per_type?: Array<{
    elem_type: string;
    n_elements?: number;
    n_ips?: number;
    blob: FeaManifestFieldPerType["blob"];
    scalar_range: FeaScalarRange;
  }>;
}

/** ``GET .../fea/case`` 200 body: a materialised load combination. */
export interface FeaCaseOverlay {
  version: number;
  kind: "fea_case";
  bake_version?: number;
  src?: string;
  /** Storage key prefix of the case's blobs:
   *  ``_derived/<src>.fea/cases/<n>-<hash8>/``. */
  prefix: string;
  case: {
    n: number;
    name?: string;
    complex?: boolean;
    terms?: [number, number, number][];
    coefficients?: [number, number][];
    recipe_hash: string;
  };
  producer?: { engine: string; version?: string; tier?: "A" | "raw" | string };
  fields: FeaCaseField[];
}

/** ``GET .../fea/envelope`` 200 body: one field's range over every combination. */
export interface FeaEnvelope {
  version: number;
  kind: "fea_envelope";
  field: string;
  cases: number[];
  scalar_range: FeaScalarRange;
}

/** The totals of a result's model, and its super-elements. */
export interface FeaModelInfo {
  n_nodes: number;
  n_elements: number;
  super_elements: {
    index: number;
    name: string;
    n_nodes: number | null;
    n_elements: number | null;
  }[];
}

export interface FeaManifest {
  version: number;
  /** A running bake's partial manifest (mesh first): the mesh and the fields
   *  done so far; ``pending_fields`` names the rest. The final manifest replaces
   *  it and carries neither key. */
  preliminary?: boolean;
  pending_fields?: string[];
  /** With ``preliminary``: the job producing it. */
  bake_job_id?: string;
  /** Not in the stored manifest: the version of the source it was made from, as the server said
   *  when it was fetched (``X-Fea-Source-Etag``; services/feaManifestPoll.ts). */
  source_etag?: string;
  /** Freshness stamp of the bake that produced this tree (not the manifest
   * FORMAT version above). The server compares it against its expected value
   * and re-bakes older trees; the frontend never needs to read it. */
  bake_version?: number;
  src: string;
  /** What the model is made of: totals and the super-element breakdown (written by the result bake). A per-super-element
   *  count is null where a deck has several and the format does not carry the element-to-super-element association. */
  model_info?: FeaModelInfo;
  mesh: {
    url: string;
    n_points: number;
    n_cells: number;
    /** Solver node ids aligned to the points array — what a node-number
     * label prints. Omitted when the reader has no identifiers; never
     * fall back to row indices, which lie on renumbered decks. */
    node_labels?: number[];
    /** bake_version 6: ``node_labels`` as a JSON sidecar instead (read it
     *  through ``manifestNodeLabels``). */
    node_labels_url?: string;
    /** Part instances whose element labels the bake moved to keep labels unique across
     * instances (an Abaqus ODB numbers elements per instance): each instance's name and the
     * offset added to its labels. Omitted when every label was unique already. */
    element_instances?: {name: string; offset: number}[];
    /** Optional sidecar carrying deduped per-element edge index
     * pairs. When present, the frontend overlays them as a
     * THREE.LineSegments sharing the mesh's position attribute
     * so deformation drives both surface and edges. */
    edges_url?: string;
    /** The subset of ``edges_url`` belonging to LINE elements, same format.
     *  Absent on a model with no beams, and on any bake older than the split.
     *  Drawn in its own colour, and removed from ``edges_url`` before that is
     *  drawn, so no edge is painted twice. */
    line_edges_url?: string;
    n_edges?: number;
    /** Optional AFEM sidecar — per-element (label, tri_start,
     * tri_count). Frontend hydrates these into
     * userdata.id_hierarchy + userdata.draw_ranges_<meshName> so
     * the FEA mesh enters the existing CustomBatchedMesh pick +
     * highlight pipeline. */
    elements_url?: string;
    n_elements?: number;
    /** Optional AFEP sidecar: per element its type, material, section and shell
     *  thickness, keyed into the top-level ``element_properties`` tables. Read by
     *  the Selected Object panel (``feaElementProps.ts``). */
    element_props_url?: string;
    /** Optional beam-solid mesh: a parallel GLB carrying every
     *  beam (line) element tessellated as an extruded 3D solid
     *  via OCC. Emitted only when the reader has section + axis
     *  info per beam (SIF today). The companion
     *  ``beam_solids_elements_url`` is an AFEM-format sidecar
     *  keyed by the line-element label, so the frontend can
     *  paint AFEL element fields onto the solid faces with the
     *  same draw-range lookup as the main mesh. */
    beam_solids_url?: string;
    beam_solids_elements_url?: string;
    n_beam_solids?: number;
    /** Optional AFBS artefact — the same beam solids as
     *  ``beam_solids_url`` shipped as their generators: a
     *  per-section outline table plus a 56-byte frame per beam,
     *  which the viewer expands in a worker into the same vertex,
     *  index, draw-range and warp buffers. An order of magnitude
     *  smaller, and there is no GLB to parse on the main thread.
     *  A separate key rather than a new value under
     *  ``beam_solids_url`` so a viewer that predates the format
     *  sees no beam-solid URL it knows and falls back to line
     *  rendering. Mutually exclusive with the GLB trio: the bake
     *  writes one artefact set or the other
     *  (``beam_solid_format``). Beams the compact format has no
     *  room for — tapered, swept, boolean — are counted in
     *  ``beam_solids_skip_reasons`` and render as lines. */
    beam_solids_compact_url?: string;
    /** Optional AFBV sidecar — per-beam-solid-vertex
     *  ``(node0_idx, node1_idx, t)``. The frontend lerps nodal
     *  displacements onto the solid vertices so the solid mesh
     *  deforms in lockstep with its parent beam's endpoints —
     *  without this, large morph-scale factors visually detach
     *  the rigid solid beams from the flexing shells. */
    beam_solids_warp_url?: string;
    n_beam_solid_verts?: number;
    /** Optional AFEG sidecar covering the beam-solid mesh. Same
     *  format as ``edges_url`` but indices reference the
     *  beam-solid vertex buffer. Frontend wires this into a
     *  THREE.LineSegments sharing the beam-solid's position +
     *  morph attributes so the seams between adjacent beam
     *  elements stay visible under deformation. Without this
     *  sidecar the solid beams render as one continuous tube. */
    beam_solids_edges_url?: string;
    n_beam_solid_edges?: number;
  };
  fields: FeaManifestField[];
  /** Optional history-output section (manifest v2+).
   *
   * Field outputs paint values onto the whole mesh; history outputs
   * are a sparse time-series at a hand-picked set of points (the
   * Abaqus *Output, history equivalent / Sesam monitor pts /
   * Code_Aster suivi.). The two have different axes — region ×
   * variable × step × time — so they live in their own section. */
  history?: FeaManifestHistory;
  /** CAD↔FEA lineage stamped by adapy's FEM writer (currently the
   *  code_aster ``<name>.beams.json`` sidecar carries this). The
   *  frontend feeds it to ``useLineageStore`` on load so a click
   *  in this baked FEA model can resolve back to the source CAD
   *  Beam/Plate when the parent assembly's GLB is also loaded. */
  lineage?: FeaManifestLineage;
  /** FEA *input* concepts — point masses, boundary conditions, and
   *  per-case / combination load scenarios — carried from adapy's
   *  deck-write sidecar (the .rmed result file itself holds none of
   *  them). Same shape as the ``fem_concepts`` glTF-extension block,
   *  so the frontend feeds it to ``useFemConceptsStore`` and the
   *  FemConceptsController renders the same masses / BCs / load
   *  overlay it draws for a CAD/FEM GLB's embedded concepts. */
  fem_concepts?: FemConcepts;
  /** FEM node/element sets (design-model meshes). The streaming mesh.glb carries no ADA_EXT,
   *  so the frontend feeds these into useSceneInfoStore for the Scene > FEM groups picker.
   *  Members are tagged EL{id} / P{id} to resolve against the AFEM element ranges. */
  groups?: {
    name: string;
    members: string[];
    fe_object_type?: "node" | "element";
    /** What the members ARE, when the reader knows (adapy ``SetRoles``): "dummy_mass" for
     *  the beams that hang a nodal mass off the deck. Absent on a deck's own sets. */
    role?: string;
  }[];
  /** bake_version 6: ``groups`` as a JSON sidecar instead (read it through
   *  ``manifestGroups``), and how many sets it holds. */
  groups_url?: string;
  n_groups?: number;
  /** What the AFEP sidecar's keys mean (see ``mesh.element_props_url``). */
  element_properties?: FeaElementPropertyTables;
  legacy_glb?: { url_template: string };
  /** Every result case the source offers, stored or combined; not narrowed by a
   *  bake of chosen steps (see ``baked_steps``). */
  result_cases?: { n: number; name?: string; combination?: boolean; makeup?: string }[];
  /** bake_version 4+: the load combinations this bake did not store, each
   *  materialised on request. Absent on older bakes and on decks without
   *  unstored combinations. */
  combination_steps?: FeaCombinationStep[];
  /** bake_version 4+: what can materialise ``combination_steps``. */
  lazy_cases?: FeaLazyCases;
  /** A Sesam SIN's record index, written beside the manifest by the base bake
   *  (``fea.sin_index.bin``): a one-case bake opens the source from it instead of
   *  scanning the whole file. */
  source_index?: { url: string; format: string; version: number; bytes?: number };
  /** The AFST sidecar: mass, applied loads and reactions of the static cases (read it
   *  through ``feaStatics.ts``). ``covered: false``: the result has none, ``reason``
   *  says why. Absent on a bake from before the file existed. */
  statics?: { url: string; bytes: number; version: number; covered: boolean; reason?: string };
  /** The step values a bake of chosen steps holds; absent for a bake of every
   *  step. Empty: the model only, with no result field. */
  baked_steps?: number[];
  /** With ``baked_steps``: the producer's one line on how to get other steps
   *  baked, shown where the viewer says a step is not baked. */
  baked_steps_hint?: string;
  /** Reserved plugin data map (Decision 3). Each key is a plugin id; the value
   *  is OPAQUE to core — a plugin's result-sidecar loader reads its own entry
   *  (`manifest.plugins["<id>"]`) and its `{sidecarPrefix}.*` blobs. Core never
   *  interprets the shape, so the manifest schema stays stable as plugins come
   *  and go. This is the pass-through a result plugin's manifest sub-object
   *  rides on. */
  plugins?: Record<string, unknown>;
}

export interface FeaManifestLineage {
  /** ``ada.Assembly.guid`` of the source. Matches the
   *  ``assembly_guid`` written into a CAD GLB's ``ADA_EXT_data``
   *  extension when both were exported from the same Assembly. */
  assembly_guid?: string | null;
  /** Dedup table — one entry per unique material referenced by
   *  any group, keyed by material name. Groups reference by
   *  ``material_name``. Optional: an .adapy_fem.json sidecar
   *  predating the bump will simply lack it and the frontend
   *  falls back to a name-only material row. */
  materials?: Record<string, any>;
  /** Same dedup pattern for sections (one per profile, not one
   *  per beam). Groups reference by ``section_name``. */
  sections?: Record<string, any>;
  groups: FeaManifestLineageGroup[];
}

export interface FeaManifestLineageGroup {
  /** Discriminator for the panel's row layout — Beam shows
   *  section + material; Plate shows thickness + material. */
  type?: "Beam" | "Plate";
  /** adapy guid of the CAD-side Beam/Plate this group's elements
   *  were meshed from (``FemSection.refs[0].guid``). */
  parent_object_guid: string;
  /** Human-readable CAD-side name, for the panel display when the
   *  parent CAD isn't loaded as an overlay (so we can show the
   *  name without falling back to the guid string). */
  parent_object_name?: string | null;
  /** Beam-only: reference into ``lineage.sections``. */
  section_name?: string | null;
  /** Plate-only: shell section thickness in SI metres. */
  thickness?: number | null;
  /** Reference into ``lineage.materials``. */
  material_name?: string | null;
  /** FEA element labels in this group, prefixed with ``E`` to
   *  match the bake's element-range naming
   *  (load_fea_streaming.ts:183). */
  members: string[];
}

export type FeaHistoryRegionKind = "node" | "element" | "model" | "set";

export type FeaHistoryDomain = "time" | "frequency" | "mode";

export interface FeaHistoryRegion {
  id: string;
  kind: FeaHistoryRegionKind;
  instance: string;
  label: string;
  display_name: string;
  /** (x, y, z) — only present for node regions where the bake could
   *  resolve coordinates from the source mesh. Used for picker
   *  tooltip; absent for element / model / set regions. */
  coords?: [number, number, number];
}

export interface FeaHistoryVariable {
  name_native: string;
  name_canonical: string;
  category: FeaFieldCategory;
  component: string;
  group: string;
  unit: string;
}

export interface FeaHistoryStep {
  i: number;
  name: string;
  procedure: string;
  domain: FeaHistoryDomain;
}

export interface FeaHistorySeries {
  region_id: string;
  /** Native variable name — joins to FeaHistoryVariable.name_native. */
  variable: string;
  /** Index into FeaManifestHistory.steps. */
  step_idx: number;
  times: number[];
  values: number[];
}

export interface FeaManifestHistory {
  regions: FeaHistoryRegion[];
  variables: FeaHistoryVariable[];
  steps: FeaHistoryStep[];
  series: FeaHistorySeries[];
}

function sourceEtagParam(etag: string | null): string {
  return etag ? `&source_etag=${encodeURIComponent(etag)}` : "";
}

export const feaApi = {
  /** Upload a browser-baked FEA artefact tree (a zip of fea.manifest.json
   * + fea.mesh.glb + fea.*.bin) produced by the in-browser FEM stack. The
   * server unpacks it under ``_derived/<source>.fea/`` with the worker's
   * gzip policy. Returns the manifest key. */
  async uploadFeaArtefacts(
    scope: ScopeUrl,
    sourceKey: string,
    zip: BodyInit,
    /** The version of the source the bake read: the server refuses the tree (409) when the source
     * has changed since, and does not use a tree that names none. */
    sourceEtag: string | null,
  ): Promise<string> {
    const url =
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/fea/artefacts` +
      `?source=${encodeURIComponent(sourceKey)}${sourceEtagParam(sourceEtag)}`;
    const r = await authedFetch(url, {
      method: "POST",
      body: zip,
      headers: { "Content-Type": "application/zip" },
    });
    const j = await jsonOrThrow<{ manifest_key: string; count: number }>(
      r,
      "uploadFeaArtefacts",
    );
    return j.manifest_key;
  },

  /** Build the per-file FEA artefact upload target (URL + auth headers) for
   * the pyodide worker's synchronous-XHR POSTs (``POST /fea/artefact``, one
   * file each). The worker thread can't reach the SPA's auth module, so we
   * capture the bearer header now; all of one bake's POSTs ride this token.
   * The ``manifest_key`` for the streamed tree is deterministic, so the
   * caller computes it without a round-trip. */
  feaArtefactUploadTarget(
    scope: ScopeUrl,
    sourceKey: string,
    /** The version of the source the bake reads, as for uploadFeaArtefacts. */
    sourceEtag: string | null,
  ): { url: string; headers: Record<string, string> } {
    const url =
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/fea/artefact` +
      `?source=${encodeURIComponent(sourceKey)}${sourceEtagParam(sourceEtag)}`;
    return { url, headers: authHeader() };
  },

  /** The ``POST /download-url`` request that renews a streamed source's presigned URL, for
   * the pyodide worker's synchronous reads (which cannot wait for the page): its URL, body
   * and the bearer header captured now. */
  downloadUrlRenewal(
    scope: ScopeUrl,
    sourceKey: string,
    expiresInSeconds: number,
  ): { url: string; body: Record<string, unknown>; headers: Record<string, string> } {
    return {
      url: `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/download-url`,
      body: { key: sourceKey, expires_in_seconds: expiresInSeconds },
      headers: authHeader(),
    };
  },

  /** A ``.sin`` source's record index (``GET /fea/source-index``): 200 with where it is, or
   * 202 with the worker job writing it (poll ``convertStatus``, then ask again).
   * ``runOnWorker``: the caller chose the worker for it (the ``fea_index`` policy). */
  async feaSourceIndex(
    scope: ScopeUrl,
    sourceKey: string,
    opts?: { runOnWorker?: boolean },
  ): Promise<{ status: 200; key: string; bytes: number } | { status: 202; jobId: string }> {
    const r = await authedFetch(
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/fea/source-index?key=${encodeURIComponent(sourceKey)}`,
      { headers: runOnWorkerHeaders(opts?.runOnWorker, "fea_index") },
    );
    if (r.status === 202) {
      const body = await r.json();
      return { status: 202, jobId: String(body.job_id) };
    }
    const body = await jsonOrThrow<{ key: string; bytes: number }>(r, `feaSourceIndex(${sourceKey})`);
    return { status: 200, key: body.key, bytes: body.bytes };
  },

  /** Inventory of (steps, fields) for a FEA result file.
   *
   * Cache hit: returns the parsed inventory immediately.
   * Cache miss: server enqueues a worker SIF parse and returns 202;
   * this client polls /api/convert/{job_id} until done, then
   * re-fetches the endpoint and returns the parsed body.
   *
   * Orchestration lives in feaManifestPoll.ts so tests can drive
   * mock fetchers + clocks without spinning up React.
   *
   * 415 if the source isn't a result file; 422 if it is but has
   * no usable result data.
   *
   * This is the server's answer only; ``resolveResultMeta`` (services/conversion)
   * reads it from the browser bake first, as the execution policy orders. */
  async resultMeta(
    scope: ScopeUrl,
    sourceKey: string,
    /** The user chose the worker over the browser bake (X-Ada-Run-On). */
    opts?: { runOnWorker?: boolean },
  ): Promise<ResultMeta> {
    return fetchResultMeta({
      fetcher: opts?.runOnWorker ? withRunOnWorker(authedFetch) : authedFetch,
      convertStatus: (jobId) => conversionApi.convertStatus(jobId),
      apiBase: runtime.apiBase(),
      scope,
      sourceKey,
    });
  },

  /** Streaming-viewer manifest for a FEA source (.rmed or .sif).
   *
   * Cache hit: returns the manifest immediately.
   * Cache miss: server enqueues a worker bake job and returns 202.
   * This client polls /api/convert/{job_id} until the job hits
   * status=done (or error), then re-fetches the manifest endpoint
   * and returns the body.
   *
   * The bake runs in the worker container — the slim API container
   * doesn't carry the ada.fem deps that h5py / trimesh / RMED parse
   * need. Frontend doesn't see that detail; it just polls.
   *
   * 415 on unsupported source extensions, 404 on missing source.
   * Throws on bake error. */
  async feaManifest(
    scope: ScopeUrl,
    sourceKey: string,
    opts?: {
      onProgress?: (info: {
        jobId: string;
        stage: string;
        progress: number;
        status: "queued" | "running" | "done";
      }) => void;
      signal?: AbortSignal;
      /** Mesh first: each preliminary manifest of a running bake. */
      onPartial?: (manifest: FeaManifest, info: { jobId: string }) => void | Promise<void>;
      /** The user chose the worker over an in-browser bake (X-Ada-Run-On). */
      runOnWorker?: boolean;
    },
  ): Promise<FeaManifest> {
    return fetchFeaManifest({
      fetcher: opts?.runOnWorker ? withRunOnWorker(authedFetch) : authedFetch,
      convertStatus: (jobId) => conversionApi.convertStatus(jobId),
      apiBase: runtime.apiBase(),
      scope,
      sourceKey,
      signal: opts?.signal,
      onProgress: opts?.onProgress,
      onPartial: opts?.onPartial,
    });
  },

  /** One materialised load combination (``GET .../fea/case``): 200 overlay,
   * or 202 + poll like the manifest. Prefer ``resolveCase`` in
   * services/fea/feaCaseResolver.ts, which caches and dedupes. */
  async feaCase(
    scope: ScopeUrl,
    sourceKey: string,
    caseN: number,
    opts?: {
      field?: string;
      onProgress?: (info: {
        jobId: string;
        stage: string;
        progress: number;
        status: "queued" | "running" | "done";
      }) => void;
      signal?: AbortSignal;
    },
  ): Promise<FeaCaseOverlay> {
    return fetchFeaCase({
      fetcher: authedFetch,
      convertStatus: (jobId) => conversionApi.convertStatus(jobId),
      apiBase: runtime.apiBase(),
      scope,
      sourceKey,
      caseN,
      field: opts?.field,
      signal: opts?.signal,
      onProgress: opts?.onProgress,
    });
  },

  /** Compose the full URL of a FEA artefact blob (mesh GLB or
   * field blob) under the existing /blobs/{key} route. The
   * manifest carries plain filenames; this helper makes them
   * absolute with the right scope + source-prefix shape so callers
   * don't have to re-encode the convention. */
  feaArtefactBlobUrl(
    scope: ScopeUrl,
    sourceKey: string,
    filename: string,
  ): string {
    const cleanSrc = sourceKey.replace(/^\/+/, "");
    const cleanFile = filename.replace(/^\/+/, "");
    return (
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/blobs/` +
      `_derived/${cleanSrc}.fea/${cleanFile}`
    );
  },
};
