"""Manifest builder and writer."""

from __future__ import annotations

import json
import os
import pathlib
from collections import defaultdict

from ada.fem.results.field_data import FieldPresentation

from .formats import (
    BLOB_HEADER_BYTES,
    ELEM_FIELD_HEADER_BYTES,
    FEA_BAKE_VERSION,
    MANIFEST_VERSION,
)
from .history import HistoryRecords, build_history_payload
from .specs import ElementFieldArtefactMeta, FieldArtefactMeta, FieldSpec, MeshGeometry

# ---------------------------------------------------------------------------
# Manifest writer
# ---------------------------------------------------------------------------


def _default_view_for(spec: FieldSpec) -> dict:
    """Pick the picker's initial state for a field. Vector fields default
    to magnitude reduction; scalars default to the field itself. All
    fields use viridis."""

    return {
        "reduction": (
            spec.components[0]
            if spec.presentation is not None and spec.components
            else ("magnitude" if spec.n_components >= 3 else "scalar")
        ),
        "colormap": "viridis",
    }


def _centred_on_zero(scalar_range: dict[str, list[float]]) -> dict[str, list[float]]:
    """A difference field's ranges as ``[-m, m]``, so zero ("unchanged") sits mid-scale and a
    change of either sign reads as far from it as its size says. ``magnitude`` stays
    ``[lo, hi]``: it is never negative. An all-zero difference stays ``[0, 0]`` -- one colour."""
    out = {}
    for key, (lo, hi) in scalar_range.items():
        if key == "magnitude":
            out[key] = [lo, hi]
            continue
        m = max(abs(float(lo)), abs(float(hi)))
        out[key] = [-m, m]
    return out


def _value_label_key(value: float) -> str:
    """JSON key for a labelled value, matching JavaScript's ``String(number)``:
    an integral id prints as ``"3"``, never ``"3.0"`` — the frontend looks the
    stored value up by exactly that string."""

    v = float(value)
    return str(int(v)) if v.is_integer() else str(v)


def _presentation_payload(presentation: FieldPresentation | None) -> dict:
    if presentation is None:
        return {}
    return {
        "semantic_key": presentation.semantic_key,
        "group_path": list(presentation.group_path),
        "coordinate_system": presentation.coordinate_system,
        "surface": presentation.surface,
        "derived": bool(presentation.derived),
        "unit": presentation.unit,
        "component_units": list(presentation.component_units),
        **(
            {"value_labels": {_value_label_key(value): label for value, label in presentation.value_labels}}
            if presentation.value_labels
            else {}
        ),
    }


def analysis_kind_from_result_cases(cases) -> str | None:
    """``"static"`` when a deck defines load-case combinations, else ``None``.

    Split out from the adapter so the decision can be tested without building a
    whole ``FEAResult``. See ``_named_case_analysis_kind`` for why it matters.
    """
    for case in cases or ():
        if isinstance(case, dict) and case.get("combination"):
            return "static"
    return None


def _infer_analysis_kind(spec: FieldSpec) -> str:
    """The field's analysis kind: what its reader stated, else a fallback from the step count.

    Readers state the kind where the file says it (``FieldSpec.analysis_kind``: a Code_Aster result's command, a
    CalculiX step's analysis type, an Abaqus step's domain, a Sesam deck's combinations, an explicit run). This is for
    a source that does not, and it does not read the step values as frequencies: a mode's frequency and an instant are
    both positive and ascending, and the guess "positive and ascending is a mode" made every time series whose first
    stored instant was not 0 (a time window, a solver that skips t = 0) animate as mode shapes. Without positive modal
    evidence: one step (or none) is static, several are a time series.

    The picker drives the deformation-scale slider from this: static and transient = [0, 1] at true scale (a
    displacement has a direction), eigen = [-1, +1] (a mode shape has no sign).
    """
    if spec.analysis_kind is not None:
        return spec.analysis_kind
    if spec.n_steps <= 1:
        return "static"
    return "transient"


def build_manifest(
    src: str,
    mesh_geom: MeshGeometry,
    mesh_glb_filename: str,
    field_metas: list[FieldArtefactMeta],
    *,
    source_sha256: str | None = None,
    elem_field_metas: list[ElementFieldArtefactMeta] | None = None,
    mesh_edges_filename: str | None = None,
    mesh_line_edges_filename: str | None = None,
    n_edges: int = 0,
    beam_solids_glb_filename: str | None = None,
    beam_solids_elements_filename: str | None = None,
    beam_solids_warp_filename: str | None = None,
    beam_solids_compact_filename: str | None = None,
    n_beam_solids: int = 0,
    n_beam_solid_verts: int = 0,
    n_beam_total: int = 0,
    beam_solids_skip_reasons: dict | None = None,
    mesh_elements_filename: str | None = None,
    n_elements: int = 0,
    element_props_filename: str | None = None,
    element_props_tables: dict | None = None,
    history: "HistoryRecords | None" = None,
    lineage: dict | None = None,
    fem_concepts: dict | None = None,
    groups: list[dict] | None = None,
    step_names: dict[int, str] | None = None,
    result_cases: list[dict] | None = None,
    legacy_glb_url_template: str | None = None,
    baked_steps: list[int | float] | None = None,
    baked_steps_hint: str | None = None,
    combination_steps: list[dict] | None = None,
) -> dict:
    """Compose the manifest dict from the bake outputs.

    Element-field metas are grouped by ``spec.name`` so a single
    logical field (e.g. ``STRESS``) carries multiple ``per_type``
    buckets — one per element type the source ships with.

    ``lineage`` (optional) carries the CAD↔FEA back-reference that
    adapy's writers stamp into format-specific sidecars (currently
    the code_aster ``<name>.adapy_fem.json``). Shape:
    ``{"assembly_guid": str, "groups": [{"parent_object_guid": str,
    "parent_object_name": str, "members": ["E17", ...]}]}``.
    Frontend feeds this to ``useLineageStore`` so a click in the FEA
    viewer can jump to the parent beam in a loaded CAD overlay.

    ``fem_concepts`` (optional) carries the FEA *input* concepts —
    point masses, boundary conditions, and per-case / combination load
    scenarios — read back from the same deck-write sidecar (the .rmed
    result has none of them). Same shape as the ``fem_concepts``
    glTF-extension block; the frontend renders it via the shared
    FemConceptsController overlay in the viewer's FEM mode.

    ``baked_steps`` (optional): the step values a partial bake was asked for,
    written as ``baked_steps``. Absent means every step the source has; a
    reader of the manifest that wants to know whether a case was baked looks
    here rather than inferring it from the fields' steps.

    ``baked_steps_hint`` (optional, with ``baked_steps`` only): what the
    producer of the bake says to do to get the other steps baked, written as
    ``baked_steps_hint``; the viewer shows it where it says a step is not
    baked.

    ``combination_steps`` (optional): the load combinations this bake did NOT
    bake and a server or client can materialise on request (entries from
    :func:`~.combine.combination_entry`). Written with a ``lazy_cases`` block
    saying so. Every field that a combination can be superposed for also gets
    ``linear_components`` / ``derived_components`` (see
    :func:`~.combine.classify_fields`), whether or not the bake has any."""

    n_cells = sum(int(cb.data.shape[0]) for cb in mesh_geom.cell_blocks)
    fields_payload = []
    for fm in field_metas:
        spec = fm.spec
        scalar_range = {**fm.scalar_range_per_component}
        # Every non-scalar kind ("vector2" included) must carry a magnitude
        # range: the manifest contract promises one for kind "vector*".
        if spec.n_components >= 2:
            scalar_range["magnitude"] = list(fm.scalar_range_magnitude)
        # Convert tuple → list for JSON-friendly shape.
        scalar_range = {k: list(v) for k, v in scalar_range.items()}
        if spec.difference:
            scalar_range = _centred_on_zero(scalar_range)

        steps = [_step_entry(i, v, _format_step_label(spec, i, v), step_names) for i, v in enumerate(spec.step_values)]

        fields_payload.append(
            {
                "name_canonical": spec.name,
                "name_native": spec.name,
                "kind": spec.kind,
                "category": spec.category,
                "support": spec.support,
                "analysis_kind": _infer_analysis_kind(spec),
                "components": spec.components,
                "blob": {
                    "url": fm.blob_filename,
                    "header_bytes": BLOB_HEADER_BYTES,
                    "stride_bytes": fm.stride_bytes,
                    "dtype": spec.dtype.name,
                    "byte_order": "little",
                },
                "n_steps": spec.n_steps,
                "steps": steps,
                "scalar_range": scalar_range,
                "default_view": _default_view_for(spec),
                **_presentation_payload(spec.presentation),
                **({"mode_normalization": fm.mode_normalization} if fm.mode_normalization else {}),
                **({"difference": True} if spec.difference else {}),
            }
        )

    # Link separate nodal upper/lower blobs as variants of one semantic field.
    # Element-backed shell fields carry surfaces on their IP axis and therefore
    # need no duplicate field. Optional metadata keeps older manifests valid.
    semantic_variants: dict[str, list[dict]] = defaultdict(list)
    for field_payload in fields_payload:
        semantic_key = field_payload.get("semantic_key")
        surface = field_payload.get("surface")
        if semantic_key and surface in {"upper", "lower"}:
            semantic_variants[semantic_key].append({"surface": surface, "field_name": field_payload["name_canonical"]})
    for variants in semantic_variants.values():
        if len(variants) < 2:
            continue
        variants.sort(key=lambda item: 0 if item["surface"] == "upper" else 1)
        for variant in variants:
            field_payload = next(item for item in fields_payload if item["name_canonical"] == variant["field_name"])
            field_payload["surface_variants"] = variants

    # Element fields. Group by field name so STRESS on QUAD + TRI lands
    # under one manifest entry with two per_type buckets. Within a
    # logical field the bake assumes step counts + canonical step
    # values match across element types (Sesam emits parallel step
    # sets for all element types) — surface a hard error otherwise so
    # the frontend doesn't silently de-sync per-type animation.
    elem_by_name: dict[str, list[ElementFieldArtefactMeta]] = defaultdict(list)
    for em in elem_field_metas or []:
        elem_by_name[em.spec.name].append(em)
    # An element field whose reader states no kind takes the kind of the nodal
    # fields recorded at exactly its instants: the same run, sampled at the same
    # frames. Falling straight back to "static" baked the stress of an explicit
    # run as static next to its transient displacement, so the viewer swept one
    # frame's deformation instead of playing the history.
    # Transient only: a modal result's stress keeps the "static" it always had.
    nodal_kind_by_instants: dict[tuple, str] = {}
    for fm in field_metas:
        if fm.spec.n_steps > 1 and _infer_analysis_kind(fm.spec) == "transient":
            nodal_kind_by_instants.setdefault(tuple(fm.spec.step_values), "transient")

    for name, metas in elem_by_name.items():
        primary = metas[0].spec
        for em in metas[1:]:
            if em.spec.step_values != primary.step_values:
                raise ValueError(
                    f"Element field {name!r}: step_values differ between "
                    f"types ({primary.elem_type} vs {em.spec.elem_type}); "
                    f"the bake currently requires aligned step sets."
                )
            if em.spec.components != primary.components:
                raise ValueError(
                    f"Element field {name!r}: components differ between "
                    f"types ({primary.elem_type} vs {em.spec.elem_type})."
                )

        # Roll up per-component range across all per_type buckets so
        # the colour LUT stays fixed when the user switches IP / layer
        # / reduction without re-fetching.
        roll_comp: dict[str, tuple[float, float]] = {}
        roll_mag = (float("inf"), float("-inf"))
        for em in metas:
            for cname, (lo, hi) in em.scalar_range_per_component.items():
                if cname in roll_comp:
                    rlo, rhi = roll_comp[cname]
                    roll_comp[cname] = (min(rlo, lo), max(rhi, hi))
                else:
                    roll_comp[cname] = (lo, hi)
            mlo, mhi = em.scalar_range_magnitude
            roll_mag = (min(roll_mag[0], mlo), max(roll_mag[1], mhi))
        if not (roll_mag[0] != float("inf") and roll_mag[1] != float("-inf")):
            roll_mag = (0.0, 0.0)

        scalar_range_payload = {k: list(v) for k, v in roll_comp.items()}
        # Same contract as the nodal payload: kind "vector*" carries magnitude.
        if primary.n_components >= 2:
            scalar_range_payload["magnitude"] = list(roll_mag)
        if primary.difference:
            scalar_range_payload = _centred_on_zero(scalar_range_payload)

        eigen = (primary.analysis_kind or None) == "eigen"
        steps = [
            _step_entry(
                i,
                v,
                (
                    eigen_step_label(i, v, primary.step_values_are)
                    if eigen
                    else _format_step_label_simple(primary.n_steps, primary.name, v)
                ),
                step_names,
            )
            for i, v in enumerate(primary.step_values)
        ]

        per_type = []
        for em in metas:
            es = em.spec
            per_type.append(
                {
                    "elem_type": es.elem_type,
                    "n_elements": es.n_elements,
                    "n_ips": es.n_ips,
                    "ip_layout": es.ip_layout,
                    "element_labels": es.element_labels,
                    "element_node_indices": es.element_node_indices,
                    "blob": {
                        "url": em.blob_filename,
                        "header_bytes": ELEM_FIELD_HEADER_BYTES,
                        "stride_bytes": em.stride_bytes,
                        "dtype": es.dtype.name,
                        "byte_order": "little",
                    },
                    "scalar_range": {k: list(v) for k, v in em.scalar_range_per_component.items()},
                }
            )

        # Synthesise a kind so the frontend's existing
        # ``kind.startsWith("vector")`` checks treat 3-component
        # element fields the same as 3-component nodal vectors.
        n_comp = len(primary.components)
        if n_comp == 1:
            kind = "scalar"
        elif n_comp == 3:
            kind = "vector3"
        elif n_comp == 6:
            kind = "tensor6"
        else:
            kind = f"vector{n_comp}"

        fields_payload.append(
            {
                "name_canonical": primary.name,
                "name_native": primary.name,
                "kind": kind,
                "category": primary.category,
                "support": primary.support,
                "analysis_kind": primary.analysis_kind
                or nodal_kind_by_instants.get(tuple(primary.step_values))
                or "static",
                "components": primary.components,
                "n_steps": primary.n_steps,
                "steps": steps,
                "scalar_range": scalar_range_payload,
                "default_view": {
                    "reduction": (
                        primary.components[0]
                        if primary.presentation is not None and primary.components
                        else ("magnitude" if n_comp >= 3 else "scalar")
                    ),
                    "colormap": "viridis",
                    # Default layer/IP for element fields — the frontend's
                    # picker uses these as the initial dropdown values.
                    "layer": "top",
                    "ip_reduction": "max_abs",
                },
                # ``per_type`` distinguishes element fields from nodal in
                # the manifest — when present, the frontend takes the
                # AFEL render path; when absent, the legacy nodal path.
                "per_type": per_type,
                **_presentation_payload(primary.presentation),
                # A categorical field's buckets can each know different ids (the
                # materials used by shells vs by beams); the merged field must
                # label them all, not just the primary bucket's.
                **(
                    {
                        "value_labels": {
                            _value_label_key(value): label
                            for em in metas
                            if em.spec.presentation is not None
                            for value, label in em.spec.presentation.value_labels
                        }
                    }
                    if any(em.spec.presentation is not None and em.spec.presentation.value_labels for em in metas)
                    else {}
                ),
                **({"difference": True} if primary.difference else {}),
            }
        )

    # Which components superpose and how the others are re-derived -- what a lazy
    # combination (or any other linear combination of steps) needs to know.
    from .combine import classify_fields

    classes = classify_fields(fields_payload)
    for field_payload in fields_payload:
        cls = classes.get(field_payload["name_canonical"])
        if cls is not None:
            field_payload["linear_components"] = cls["linear_components"]
            field_payload["derived_components"] = cls["derived_components"]

    mesh_meta: dict = {
        "url": mesh_glb_filename,
        "n_points": int(mesh_geom.points.shape[0]),
        "n_cells": n_cells,
    }
    # Solver node ids aligned to the points array — what a node-number label
    # prints. Omitted (not synthesised) when the reader has none: a row index
    # shown as a node number would be wrong on renumbered decks, which is
    # worse than no label. getattr, not attribute access: callers may hand in
    # any geometry-shaped object (the plugin tests do), and node_labels is the
    # optional extra here, not part of that duck type's core.
    node_labels = getattr(mesh_geom, "node_labels", None)
    if node_labels is not None:
        mesh_meta["node_labels"] = [int(x) for x in node_labels]
    element_instances = getattr(mesh_geom, "element_instances", None)
    if element_instances:
        mesh_meta["element_instances"] = list(element_instances)
    if mesh_edges_filename is not None:
        mesh_meta["edges_url"] = mesh_edges_filename
        mesh_meta["n_edges"] = int(n_edges)
    if mesh_line_edges_filename is not None:
        # The subset of edges_url belonging to line elements. Optional: a model
        # with no beams omits it, and a viewer that does not know about it draws
        # edges_url whole, exactly as before.
        mesh_meta["line_edges_url"] = mesh_line_edges_filename
    if mesh_elements_filename is not None:
        mesh_meta["elements_url"] = mesh_elements_filename
        mesh_meta["n_elements"] = int(n_elements)
    if element_props_filename is not None:
        # AFEP: per element its type, material, section and thickness, keyed into the
        # tables at the top level (``element_properties``). For the Selected Object
        # panel; a viewer that does not know it simply never fetches it.
        mesh_meta["element_props_url"] = element_props_filename
    if beam_solids_compact_filename is not None:
        # AFBS — the same beam solids as the block below, shipped as the
        # per-section outline table plus one 56-byte record per beam and
        # expanded in the viewer's worker. A DIFFERENT key, not a different
        # value under ``beam_solids_url``: a viewer that predates the format
        # must see no beam-solid URL it recognises and fall back to line
        # rendering, which it already does for a bake with no solids at all.
        mesh_meta["beam_solids_compact_url"] = beam_solids_compact_filename
        # What the expansion produces, so the frontend can check the buffers
        # it built against the manifest exactly as it checked the AFBV row
        # count against the GLB's vertex count.
        mesh_meta["n_beam_solid_verts"] = int(n_beam_solid_verts)
        mesh_meta["n_beam_solids"] = int(n_beam_solids)
    elif beam_solids_glb_filename is not None:
        # Parallel beam-solid mesh emitted when the reader carried
        # section + axis info per beam (SIF today). Frontend renders
        # it alongside the main mesh and can toggle between line and
        # solid display. Per-element draw ranges are keyed by the
        # line-element label so AFEL element-field colours follow.
        mesh_meta["beam_solids_url"] = beam_solids_glb_filename
        if beam_solids_elements_filename is not None:
            mesh_meta["beam_solids_elements_url"] = beam_solids_elements_filename
        if beam_solids_warp_filename is not None:
            # AFBV — per-vertex (node0_idx, node1_idx, t) mapping that
            # lets the frontend lerp nodal displacements onto the
            # solid mesh's vertices so the solid beam stays connected
            # to the rest of the structure under any morph scale.
            mesh_meta["beam_solids_warp_url"] = beam_solids_warp_filename
            mesh_meta["n_beam_solid_verts"] = int(n_beam_solid_verts)
        mesh_meta["n_beam_solids"] = int(n_beam_solids)
    if beam_solids_compact_filename is not None or beam_solids_glb_filename is not None:
        # Coverage telemetry: total source-side beams + skip reasons
        # by category. Frontend can render "X of Y beams shown as
        # solids" with a tooltip listing the skipped categories so
        # users know what's missing without parsing logs. Same shape
        # whichever artefact was written -- on the compact path the
        # dropped tapered / boolean beams show up as
        # ``compact-unsupported[...]`` buckets.
        if n_beam_total:
            mesh_meta["n_beam_total"] = int(n_beam_total)
        if beam_solids_skip_reasons:
            mesh_meta["beam_solids_skip_reasons"] = {str(k): int(v) for k, v in beam_solids_skip_reasons.items()}

    manifest: dict = {
        "version": MANIFEST_VERSION,
        # Freshness stamp, not a format version: lets a server recognise a
        # cached bake that predates newer bake output (see FEA_BAKE_VERSION).
        "bake_version": FEA_BAKE_VERSION,
        "src": src,
        "mesh": mesh_meta,
        "fields": fields_payload,
    }
    if source_sha256:
        manifest["source_sha256"] = str(source_sha256)
    if history is not None and (history.regions or history.variables or history.series):
        manifest["history"] = build_history_payload(history)
    if lineage is not None and (lineage.get("assembly_guid") or lineage.get("groups")):
        manifest["lineage"] = lineage
    # FEA input concepts (masses / BCs / load scenarios), carried from
    # adapy's deck-write sidecar. Same shape as the ``fem_concepts``
    # glTF-extension block so the frontend renders it via the shared
    # FemConceptsController overlay.
    if fem_concepts:
        manifest["fem_concepts"] = fem_concepts
    # FEM node/element sets, for the Scene > FEM groups picker (the streaming mesh.glb carries
    # no ADA_EXT, so the frontend feeds these into useSceneInfoStore directly).
    if groups:
        manifest["groups"] = groups
    # What AFEP's material / section / element-type keys mean: ``{"materials": {key:
    # {name, E, rho, ...}}, "sections": {key: {name, type, h, ...}}, "element_types":
    # {code: name}}``.
    if element_props_filename is not None and element_props_tables:
        manifest["element_properties"] = element_props_tables
    # Every result case the source OFFERS, which is more than its field steps
    # list. A "smart load combination" deck stores only its basic cases as RV*
    # records and defines the design cases as combinations of them, so a picker
    # built from steps offers the cases nobody checks and omits the ones they do.
    # Separate from `fields[].steps` rather than folded into it: a step is
    # something the colour machinery can read, and a combination is not.
    if result_cases:
        manifest["result_cases"] = result_cases
    # A bake of chosen steps only; ``fields[].steps`` then hold just these, while
    # ``result_cases`` above still lists every case the source offers.
    if baked_steps is not None:
        manifest["baked_steps"] = list(baked_steps)
        if baked_steps_hint:
            manifest["baked_steps_hint"] = str(baked_steps_hint)
    # The combinations left out of the bake, to be materialised on request. The
    # fields' steps stay the stored cases, so a viewer that predates this sees a
    # partial bake (``baked_steps``) and says so, as it always did.
    if combination_steps:
        from .combine import CASES_PREFIX, LAZY_CASES_VERSION

        manifest["combination_steps"] = list(combination_steps)
        manifest["lazy_cases"] = {
            "version": LAZY_CASES_VERSION,
            "server": True,
            "client_tier_a": any(not c.get("needs_raw") for c in combination_steps),
            "cases_prefix": CASES_PREFIX,
        }
    if legacy_glb_url_template is not None:
        manifest["legacy_glb"] = {"url_template": legacy_glb_url_template}

    # Plugin artefact contributors (Decision 3). Core must NOT import any plugin;
    # instead each registered contributor is called with a small bake context and
    # its opaque return lands under the reserved ``manifest["plugins"][id]`` map.
    # Phase 1 registers no contributors, so this adds nothing (the ``plugins`` key
    # only appears when a plugin contributes) — behaviour is unchanged. Every
    # contributor is isolated so a broken plugin can't fail the bake.
    import logging as _logging

    try:
        from ada.plugins import plugin_artefact_contributors

        bake_ctx = {"src": src, "n_cells": n_cells, "n_fields": len(fields_payload)}
        for plugin_id, contribute in plugin_artefact_contributors():
            try:
                contribution = contribute(bake_ctx)
            except Exception:
                _logging.getLogger(__name__).exception("plugin %s artefact contributor failed (skipped)", plugin_id)
                continue
            if contribution is not None:
                manifest.setdefault("plugins", {})[plugin_id] = contribution
    except Exception:
        _logging.getLogger(__name__).exception("plugin artefact-contributor hook failed (non-fatal)")

    return manifest


def _step_entry(i: int, v: float, label: str, step_names: "dict[int, str] | None") -> dict:
    """One step of a field, plus the deck's name for it when there is one.

    `name` is additive and optional: every existing reader of `steps` keys off
    `i` / `value` / `label`, so a manifest without it is unchanged. Keyed on the
    step VALUE rather than the index because that is the deck's case number —
    step 0 is case 1 — and the names come from the deck.
    """
    entry = {"i": i, "value": float(v), "label": label}
    if step_names:
        name = step_names.get(int(v))
        if name:
            entry["name"] = name
    return entry


def _format_step_label(spec: FieldSpec, i: int, v: float) -> str:
    """Picker-display label per step. An eigen field's steps are its modes, "Mode 1 – 19.46 Hz"
    (:func:`eigen_step_label`); otherwise single-step fields show the field name and multi-step
    fields the step value with `:g` formatting, matching meshio's convention."""

    if _infer_analysis_kind(spec) == "eigen":
        return eigen_step_label(i, v, getattr(spec, "step_values_are", "value"))
    return _format_step_label_simple(spec.n_steps, spec.name, v)


def eigen_step_label(i: int, v: float, values_are: str = "value") -> str:
    """``"Mode 1 – 19.46 Hz"`` for the ``i``-th mode at ``v`` Hz; ``"Mode 3"`` when ``v`` is only the
    mode's number (``values_are == "index"``: a Sesam result read without its SESTRA.LIS)."""
    if values_are == "index":
        return f"Mode {int(round(v))}"
    return f"Mode {i + 1} – {v:.4g} Hz"


def _format_step_label_simple(n_steps: int, name: str, v: float) -> str:
    """FieldSpec-free variant for the element-field manifest path —
    those fields use :class:`ElementFieldSpec` which doesn't share a
    base class with :class:`FieldSpec`. Same label semantics."""

    if n_steps == 1:
        return name
    return f"{v:g}"


#: Compact: no indentation and no spaces after separators. The manifest carries
#: per-element tables (``element_labels``, ``element_node_indices`` per field
#: bucket) and group member lists, so ``indent=2`` put every integer on its own
#: line behind a dozen spaces of indentation - about 3x the compact size, 23.7 MB
#: against 7.3 MB for a model-only bake of a 70k-element deck. Every reader
#: parses it as JSON, so the layout is invisible to them.
MANIFEST_JSON_SEPARATORS = (",", ":")


def write_manifest(manifest: dict, out_path: os.PathLike) -> None:
    out_path = pathlib.Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # newline="": no text-mode newline translation, so the bytes are the same on
    # every platform.
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        json.dump(manifest, f, separators=MANIFEST_JSON_SEPARATORS)


# ---------------------------------------------------------------------------
# Split manifest (bake_version 6)
# ---------------------------------------------------------------------------
#
# The inline manifest grows with the MODEL, not with what a viewer opens: every
# element field carries its buckets' ``element_labels`` and
# ``element_node_indices`` (one row per element, repeated for every field), the
# node/element sets carry every member, and ``mesh.node_labels`` one id per
# node. A large SIN model (~64k beams, 32 fields) baked a 148 MB manifest of
# which 124 MB were those per-field tables, 17 MB the sets and 7 MB the node
# ids -- and every open paid for all of it twice, once in the API (parse +
# re-serialise, which OOM-killed a 1 GiB pod) and once in the browser
# (JSON.parse of 148 MB before the first pixel).
#
# The bake now writes the manifest as a compact INDEX -- names, steps, units,
# ranges, blob layouts, the IP layout the pickers read -- and moves the
# per-model tables into sidecars the viewer fetches when it needs them:
#
# * ``fea.detail.<sha16>.json``: one element field's per-bucket
#   ``element_labels`` / ``element_node_indices``, named by the hash of its
#   bytes, so the fields that share a mesh (all of them, on a typical deck)
#   share one file. The field's index entry says where: ``detail.url``.
# * ``fea.groups.json``: the node/element sets (``groups_url``).
# * ``fea.nodelabels.json``: the solver node ids (``mesh.node_labels_url``).
# * ``fea.stamp.json``: the few bytes a server needs to decide whether the
#   bake is current (``bake_version`` and friends), so it can answer that
#   without reading the manifest at all. Written LAST, after the manifest: a
#   stamp older than its manifest belongs to an earlier bake and is ignored.
#
# All four are JSON and stored gzip-at-rest like the manifest. A reader that
# wants the old inline shape back (tests, offline tools) calls
# :func:`read_manifest`.

#: Version of the ``fea.detail.*.json`` payload shape.
FIELD_DETAIL_VERSION = 1

#: Sidecar names, relative to the bake directory like every other artefact URL.
GROUPS_NAME = "fea.groups.json"
NODE_LABELS_NAME = "fea.nodelabels.json"
STAMP_NAME = "fea.stamp.json"
FIELD_DETAIL_PREFIX = "fea.detail."

#: The per-bucket keys that move out of the index into a field's detail sidecar.
FIELD_DETAIL_KEYS = ("element_labels", "element_node_indices")


def _dumps(obj) -> bytes:
    return json.dumps(obj, separators=MANIFEST_JSON_SEPARATORS).encode("utf-8")


def split_manifest(manifest: dict) -> tuple[dict, dict[str, bytes]]:
    """The compact index of an inline ``manifest`` and its sidecars.

    Returns ``(index, {filename: json bytes})``. ``manifest`` is not modified;
    the index shares every untouched sub-object with it. A manifest that is
    already split (no inline tables) comes back unchanged with no sidecars.
    Field detail sidecars are content-addressed, so N fields over one mesh
    produce one file, not N."""
    sidecars: dict[str, bytes] = {}
    index = _split_manifest(manifest, sidecars.setdefault)
    return index, sidecars


def _split_manifest(manifest: dict, put) -> dict:
    """:func:`split_manifest` handing each sidecar to ``put(name, bytes)`` as it
    is made, so a writer holds one sidecar at a time, not all of them. A
    content-addressed name can come round more than once; ``put`` keeps the first."""
    import hashlib

    index = dict(manifest)
    sidecars = _PutOnce(put)

    fields_out = []
    for field in manifest.get("fields") or []:
        buckets = field.get("per_type") or []
        if not any(any(k in b for k in FIELD_DETAIL_KEYS) for b in buckets):
            fields_out.append(field)
            continue
        detail = {
            "version": FIELD_DETAIL_VERSION,
            "per_type": [
                {"elem_type": b.get("elem_type"), **{k: b[k] for k in FIELD_DETAIL_KEYS if k in b}} for b in buckets
            ],
        }
        payload = _dumps(detail)
        name = f"{FIELD_DETAIL_PREFIX}{hashlib.sha256(payload).hexdigest()[:16]}.json"
        sidecars(name, payload)
        del payload
        fields_out.append(
            {
                **field,
                "per_type": [{k: v for k, v in b.items() if k not in FIELD_DETAIL_KEYS} for b in buckets],
                "detail": {"url": name, "version": FIELD_DETAIL_VERSION},
            }
        )
    if "fields" in manifest:
        index["fields"] = fields_out

    if manifest.get("groups"):
        sidecars(GROUPS_NAME, _dumps(manifest["groups"]))
        index.pop("groups")
        index["groups_url"] = GROUPS_NAME
        index["n_groups"] = len(manifest["groups"])

    mesh = manifest.get("mesh")
    if isinstance(mesh, dict) and mesh.get("node_labels") is not None:
        sidecars(NODE_LABELS_NAME, _dumps(mesh["node_labels"]))
        index["mesh"] = {k: v for k, v in mesh.items() if k != "node_labels"}
        index["mesh"]["node_labels_url"] = NODE_LABELS_NAME

    return index


class _PutOnce:
    """``put(name, payload)`` once per name."""

    def __init__(self, put) -> None:
        self._put = put
        self._seen: set[str] = set()

    def __call__(self, name: str, payload: bytes) -> None:
        if name in self._seen:
            return
        self._seen.add(name)
        self._put(name, payload)


def manifest_stamp(manifest: dict) -> dict:
    """The ``fea.stamp.json`` payload: what a server's freshness check reads.

    Mirrors the manifest's own stamps -- the API's ``fea_manifest_stale_reason``
    takes either -- so the check runs on a few bytes instead of the manifest."""
    stamp = {
        "bake_version": manifest.get("bake_version"),
        "version": manifest.get("version"),
        "src": manifest.get("src"),
        "n_fields": len(manifest.get("fields") or []),
    }
    if manifest.get("source_sha256"):
        stamp["source_sha256"] = manifest["source_sha256"]
    return stamp


def write_manifest_tree(manifest: dict, out_dir: os.PathLike, *, stamp_extra: dict | None = None) -> list[pathlib.Path]:
    """Write ``manifest`` split (see :func:`split_manifest`) into ``out_dir``.

    Returns the written paths in write order: the sidecars, then
    ``fea.manifest.json``, then ``fea.stamp.json``. That order is the contract
    an uploader keeps -- a reader that finds the manifest finds every file it
    names, and a stamp is never older than the manifest it describes.

    Called again on the same directory (a bake re-writing its preliminary
    manifest as fields land), a sidecar already there with the same bytes is
    neither re-written nor returned: it has been shipped. ``stamp_extra`` is
    merged into the stamp."""
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[pathlib.Path] = []

    def put(name: str, payload: bytes) -> None:
        path = out_dir / name
        try:
            if path.stat().st_size == len(payload) and path.read_bytes() == payload:
                return
        except OSError:
            pass
        path.write_bytes(payload)
        written.append(path)

    index = _split_manifest(manifest, put)
    manifest_path = out_dir / "fea.manifest.json"
    write_manifest(index, manifest_path)
    written.append(manifest_path)
    stamp_path = out_dir / STAMP_NAME
    stamp_path.write_bytes(_dumps({**manifest_stamp(index), **(stamp_extra or {})}))
    written.append(stamp_path)
    return written


def inline_manifest(index: dict, read_sidecar) -> dict:
    """The inline manifest an index describes: :func:`split_manifest` undone.

    ``read_sidecar(name) -> bytes`` reads one sidecar of the bake. An inline
    (pre-split) manifest comes back as it is."""
    manifest = dict(index)
    details: dict[str, dict] = {}
    fields_out = []
    for field in index.get("fields") or []:
        ref = field.get("detail")
        if not ref:
            fields_out.append(field)
            continue
        url = str(ref["url"])
        if url not in details:
            details[url] = json.loads(read_sidecar(url))
        per_detail = details[url].get("per_type") or []
        buckets = []
        for i, b in enumerate(field.get("per_type") or []):
            d = per_detail[i] if i < len(per_detail) else {}
            buckets.append({**b, **{k: d[k] for k in FIELD_DETAIL_KEYS if k in d}})
        fields_out.append({**{k: v for k, v in field.items() if k != "detail"}, "per_type": buckets})
    if "fields" in index:
        manifest["fields"] = fields_out
    if index.get("groups_url"):
        manifest["groups"] = json.loads(read_sidecar(str(index["groups_url"])))
        manifest.pop("groups_url")
        manifest.pop("n_groups", None)
    mesh = index.get("mesh")
    if isinstance(mesh, dict) and mesh.get("node_labels_url"):
        manifest["mesh"] = {k: v for k, v in mesh.items() if k != "node_labels_url"}
        manifest["mesh"]["node_labels"] = json.loads(read_sidecar(str(mesh["node_labels_url"])))
    return manifest


def read_manifest(path: os.PathLike, *, inline: bool = True) -> dict:
    """Read a bake's ``fea.manifest.json`` (``path`` is the file or its directory).

    ``inline`` (default): with the sidecars folded back in, i.e. the shape
    :func:`build_manifest` returns, whichever layout the bake wrote."""
    path = pathlib.Path(path)
    if path.is_dir():
        path = path / "fea.manifest.json"
    index = json.loads(path.read_text(encoding="utf-8"))
    if not inline:
        return index
    return inline_manifest(index, lambda name: (path.parent / name).read_bytes())
