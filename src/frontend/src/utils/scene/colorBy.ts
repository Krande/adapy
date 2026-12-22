// Colour by property: paint the scene by an attribute, with a legend and a reset.
//
// No second colouring pipeline. A source either goes through the one that
// exists or through the batched mesh's own range colours:
//
//   fea:<field>  a model property of a loaded FEA result (section, material,
//                thickness - the manifest's "property" fields). Selecting it is
//                selecting a result field, so the FEA painter colours the
//                elements and the colour legend draws the categories.
//   model        every loaded model in its own colour (`CustomBatchedMesh.setRangeColors`),
//                with a legend of the models.
//   <registered> a source a plugin adds with `registerColorBySource`.
//
// Reset puts the previous result field back (or switches result colours off if
// there was none), and clears range colours.

import * as THREE from "three";

import {useColorStore} from "@/state/colorLegendStore";
import {useColorByStore, type ColorByLegendData} from "@/state/colorByStore";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {useLineageStore} from "@/state/lineageStore";
import {loadedSourceGroups} from "@/state/modelState";
import {requestRender} from "@/state/perfStore";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {idHierarchyOf, resolveRangeName} from "@/utils/scene/meshLookup";
import {categoryColor, isPropertyField} from "@/utils/scene/fea/propertyColors";
import {defaultResultField} from "@/utils/scene/fea/streaming/defaultField";
import {noteOwnerPainted} from "@/utils/scene/fea/modeSceneColor";
import {selectFeaResultComponent} from "@/utils/scene/fea/resultSelection";
import {setFeaResultColorsVisible} from "@/utils/scene/fea/streaming/visibility";
import {activeModeDef, modeShowsFeaMesh} from "@/layout/shellModes";

export const COLOR_BY_MODEL = "model";
export const COLOR_BY_FEA_PREFIX = "fea:";
export const COLOR_BY_DESIGN_PREFIX = "design:";

/** A thing the scene can be coloured by. */
export interface ColorBySource {
    id: string;
    label: string;
    /** Offered only while this holds (default: always). */
    available?(): boolean;
    /** Paint; return a legend if core's colour legend does not draw this one. */
    apply(): Promise<ColorByLegendData | void> | ColorByLegendData | void;
    /** Undo `apply` (default: nothing to undo). */
    reset?(): Promise<void> | void;
}

const registered = new Map<string, ColorBySource & {owner: string}>();
const listeners = new Set<() => void>();
let version = 0;
const changed = () => {
    version++;
    for (const l of listeners) l();
};

/** Add a source (a later one with the same id replaces it). */
export function registerColorBySource(source: ColorBySource, owner: string): void {
    registered.set(source.id, {...source, owner});
    changed();
}

export function unregisterColorBySource(id: string): void {
    if (registered.delete(id)) changed();
}

export function subscribeColorBySources(cb: () => void): () => void {
    listeners.add(cb);
    return () => listeners.delete(cb);
}

export function colorBySourcesVersion(): number {
    return version;
}

function cssRgb(rank: number): string {
    const c = new Float32Array(3);
    categoryColor(rank, c);
    return `rgb(${Math.round(c[0] * 255)}, ${Math.round(c[1] * 255)}, ${Math.round(c[2] * 255)})`;
}

/** The FEA model-property fields of the loaded FE mesh, with or without results (`sessionActive`
 *  says results are open, which a freshly meshed model has none of) -- offered only while the
 *  active mode's own content actually includes the FEA mesh (`behaviour.feaMesh`, see
 *  `@/layout/modes.ts`; default true -- a shell with no modes, or a mode that says nothing, is
 *  unaffected). A loaded mesh alone is not enough: it stays loaded across a mode switch (cleared
 *  only when the scene is replaced), so one opened in FEM Results used to keep offering
 *  "Properties/MATERIAL" in Topology Output too -- where there is no FEA mesh to paint at all, not
 *  the compiled model the "Material" design-property entry already colours correctly.
 *
 *  This is deliberately NOT the scene-colour ownership check (`activeOwner()`): a mode can own the
 *  colouring (suspend an active result field) while still showing the mesh -- the FE model mode,
 *  with its own material/section/thickness but no result loaded yet -- and that mode must keep
 *  offering these fields, as the scene-colour owner on its own cannot tell the two cases apart. */
export function feaPropertyFields(): {id: string; label: string}[] {
    const {manifest} = useFeaAnimationStore.getState();
    if (!manifest) return [];
    if (!modeShowsFeaMesh(activeModeDef())) return [];
    return manifest.fields
        .filter((f) => isPropertyField(f))
        .map((f) => ({id: COLOR_BY_FEA_PREFIX + f.name_canonical, label: f.group_path?.join(" / ") ?? f.name_canonical}));
}

// ── Design (CAD) object-metadata properties ─────────────────────────────────────────────────
//
// A loaded design GLB with no FEA result at all (the common case for Topology Output's own
// CAD/design models) carries its material/section/thickness in the ADA_EXT_data extension's
// ``object_metadata`` -- what the Properties panel already reads for a picked object
// (ObjectMetadataPanel.tsx's BeamMeta/PlateMeta: ``material.name``, ``section.name``,
// ``thickness``) -- but `feaPropertyFields()` only ever looks at an ACTIVE FEA session's
// manifest, so a design-only model offered none of them at all.
//
// These paint the same way `paintModels()` (the "model" source) already does -- per-object
// `CustomBatchedMesh.setRangeColors`, not the FEA result pipeline (which has nothing to select:
// there is no per-element result data for a design GLB, only per-object metadata keyed by the
// object's own name, which IS the draw-range id `prepareLoadedModel.ts` built from the GLB's own
// ``draw_ranges_<mesh>`` extras). Reusing `paintModels()`'s own `painted` set means its SAME
// reset (`clearModelPaint`) undoes these too, with no new bookkeeping.
//
// DECISION (when an FEA session ALSO offers a property of the same name): keep both as
// SEPARATE sources -- the FEA one keeps colouring the FEA result mesh (selectFeaResultComponent,
// its own pipeline), the design one keeps colouring the design models (setRangeColors) -- rather
// than merging them into one id that would have to drive both pipelines from one `apply()`. The
// FEA and design meshes are different objects to begin with (a design model's own mesh is never
// the FEA session's `mesh`), so two separate entries each do exactly one thing. To avoid the
// picker showing "Material" twice with no way to tell them apart, the design entry is suffixed
// "(models)" ONLY while an FEA field of the same label is also offered; alone, it keeps the
// plain FEA-style label ("Material", "Section", "Thickness").
interface DesignObjectMeta {
    material?: {name?: string | null} | null;
    section?: {name?: string | null} | null;
    thickness?: number | null;
}

const DESIGN_PROPERTIES: readonly {
    key: "material" | "section" | "thickness";
    label: string;
    valueOf(meta: DesignObjectMeta | null | undefined): string | number | null | undefined;
}[] = [
    {key: "material", label: "Material", valueOf: (meta) => meta?.material?.name},
    {key: "section", label: "Section", valueOf: (meta) => meta?.section?.name},
    // Numeric, like the FEA pipeline's own thickness: categorical by distinct value (see
    // `paintDesignProperty`'s ranking below), not a colormap -- there is no existing numeric
    // ramp for design metadata to defer to.
    {key: "thickness", label: "Thickness", valueOf: (meta) => meta?.thickness},
];

/** Every loaded design model's own object-metadata dicts (every CAD lineage entry's
 *  `metadataByName`, regardless of file). */
function designObjectMetas(): DesignObjectMeta[] {
    const out: DesignObjectMeta[] = [];
    for (const entry of useLineageStore.getState().entries.values()) {
        if (entry.cad) out.push(...entry.cad.metadataByName.values());
    }
    return out;
}

/** Whether at least one loaded design model's metadata actually carries `key`. */
function designPropertyAvailable(key: "material" | "section" | "thickness"): boolean {
    const prop = DESIGN_PROPERTIES.find((p) => p.key === key)!;
    return designObjectMetas().some((meta) => {
        const v = prop.valueOf(meta);
        return v !== null && v !== undefined && v !== "";
    });
}

/** The design-metadata properties at least one loaded model carries. */
export function designPropertyFields(): {id: string; label: string}[] {
    return DESIGN_PROPERTIES.filter((p) => designPropertyAvailable(p.key)).map((p) => ({
        id: COLOR_BY_DESIGN_PREFIX + p.key,
        label: p.label,
    }));
}

/** Everything the scene can be coloured by now, in the order a picker lists it. */
export function colorBySources(): {id: string; label: string}[] {
    const fea = feaPropertyFields();
    const feaLabels = new Set(fea.map((f) => f.label));
    // Disambiguate only where both exist under the same name (see the DECISION note above).
    const design = designPropertyFields().map((f) => (feaLabels.has(f.label) ? {...f, label: `${f.label} (models)`} : f));
    const out: {id: string; label: string}[] = [...fea, ...design];
    if (loadedSourceGroups.size > 1) out.push({id: COLOR_BY_MODEL, label: "Model"});
    for (const s of registered.values()) {
        if (!s.available || s.available()) out.push({id: s.id, label: s.label});
    }
    return out;
}

// Meshes painted by the `model` source, so a reset reaches exactly them.
const painted = new Set<CustomBatchedMesh>();

function clearModelPaint(): void {
    for (const m of painted) m.disableVertexColorsAndResetMaterial();
    painted.clear();
    requestRender();
}

function paintModels(): ColorByLegendData {
    const fea = useFeaAnimationStore.getState().mesh;
    const entries: ColorByLegendData["entries"] = [];
    let rank = 0;
    for (const [name, group] of [...loadedSourceGroups.entries()].sort((a, b) => a[0].localeCompare(b[0]))) {
        const css = cssRgb(rank);
        const c = new Float32Array(3);
        categoryColor(rank, c);
        const color = new THREE.Color(c[0], c[1], c[2]);
        rank++;
        entries.push({label: name, color: css});
        group.traverse((o) => {
            if (!(o instanceof CustomBatchedMesh) || o === (fea as unknown)) return;
            o.setRangeColors(new Map([...o.drawRanges.keys()].map((id) => [id, color])));
            painted.add(o);
        });
    }
    requestRender();
    return {title: "Colour by model", entries};
}

/**
 * Colour every loaded design model's objects by one metadata property (material/section/
 * thickness), categorically by distinct value -- numbers sorted ascending, names alphabetical,
 * so the rank (and so the colour) of a value never depends on which model happened to load
 * first. Paints through `CustomBatchedMesh.setRangeColors`, keyed by the object's own name (the
 * draw-range id), exactly like `paintModels()` -- added to the SAME `painted` set, so
 * `clearModelPaint()` already undoes this too.
 *
 * `metadataByName` is keyed by the object's DISPLAY name (lineageStore.ts), not its draw-range id
 * -- the same thing for an IFC-sourced model, but a compiled PROCEDURAL model's own range ids are
 * a plain running integer ("5", "6", ...). `idHierarchyOf`/`resolveRangeName` (`meshLookup.ts`)
 * resolve a range id back to that name via the group's own `id_hierarchy`, read once per group.
 */
function paintDesignProperty(key: "material" | "section" | "thickness"): ColorByLegendData {
    const prop = DESIGN_PROPERTIES.find((p) => p.key === key)!;
    const feaMesh = useFeaAnimationStore.getState().mesh;
    // Collect every (mesh, rangeId, value) hit before colouring anything, so ranks are decided
    // over every loaded model's values at once, not model by model.
    const hits: {mesh: CustomBatchedMesh; rangeId: string; value: string | number}[] = [];
    for (const entry of useLineageStore.getState().entries.values()) {
        const cad = entry.cad;
        if (!cad) continue;
        const group = loadedSourceGroups.get(cad.fileName);
        if (!group) continue;
        const hierarchy = idHierarchyOf(group);
        group.traverse((o) => {
            if (!(o instanceof CustomBatchedMesh) || o === (feaMesh as unknown)) return;
            for (const rangeId of o.drawRanges.keys()) {
                const name = resolveRangeName(hierarchy, rangeId);
                const value = prop.valueOf(cad.metadataByName.get(name));
                if (value === null || value === undefined || value === "") continue;
                hits.push({mesh: o, rangeId, value});
            }
        });
    }
    const distinct = [...new Set(hits.map((h) => h.value))].sort((a, b) =>
        typeof a === "number" && typeof b === "number" ? a - b : String(a).localeCompare(String(b), undefined, {numeric: true}),
    );
    const rankOf = new Map(distinct.map((v, i) => [v, i]));
    const byMesh = new Map<CustomBatchedMesh, Map<string, THREE.Color>>();
    for (const {mesh, rangeId, value} of hits) {
        const c = new Float32Array(3);
        categoryColor(rankOf.get(value)!, c);
        if (!byMesh.has(mesh)) byMesh.set(mesh, new Map());
        byMesh.get(mesh)!.set(rangeId, new THREE.Color(c[0], c[1], c[2]));
    }
    for (const [mesh, colors] of byMesh) {
        mesh.setRangeColors(colors);
        painted.add(mesh);
    }
    requestRender();
    const entries: ColorByLegendData["entries"] = distinct.map((value) => ({label: String(value), color: cssRgb(rankOf.get(value)!)}));
    return {title: `Colour by ${prop.label.toLowerCase()}`, entries};
}

/** Colour the scene by source `id`. */
export async function applyColorBy(id: string): Promise<void> {
    const store = useColorByStore.getState();
    const fromFea = store.activeId?.startsWith(COLOR_BY_FEA_PREFIX) ?? false;
    const toFea = id.startsWith(COLOR_BY_FEA_PREFIX);
    // A property to a property keeps the result field remembered from before the first.
    if (!(fromFea && toFea)) await resetColorBy();
    if (toFea) {
        const fea = useFeaAnimationStore.getState();
        const name = id.slice(COLOR_BY_FEA_PREFIX.length);
        const field = fea.manifest?.fields.find((f) => f.name_canonical === name);
        if (!field) throw new Error(`Unknown property ${name}`);
        if (!fromFea) {
            const cur = fea.manifest?.fields.find((f) => f.name_canonical === fea.fieldName);
            useColorByStore.getState().set({
                previousField: fea.fieldName && cur && !isPropertyField(cur) ? {fieldName: fea.fieldName, reduction: fea.reduction} : null,
            });
        }
        // The mode on top paints this (a property, in Inspect): say so before the load, so
        // the loader credits the repaint to it rather than setting it aside as a result.
        noteOwnerPainted();
        await selectFeaResultComponent(name);
        showResultColors(true);
        useColorStore.getState().setShowLegend(true);
        useColorByStore.getState().set({activeId: id, legend: null});
        return;
    }
    if (id === COLOR_BY_MODEL) {
        const legend = paintModels();
        useColorByStore.getState().set({activeId: id, legend});
        return;
    }
    if (id.startsWith(COLOR_BY_DESIGN_PREFIX)) {
        const key = id.slice(COLOR_BY_DESIGN_PREFIX.length) as "material" | "section" | "thickness";
        const legend = paintDesignProperty(key);
        useColorByStore.getState().set({activeId: id, legend});
        return;
    }
    const src = registered.get(id);
    if (!src) throw new Error(`Unknown colour source ${id}`);
    const legend = (await src.apply()) || null;
    useColorByStore.getState().set({activeId: id, legend});
    requestRender();
}

/** Result colours on or off, in the store and on the three.js mesh, which does not follow the
 *  store by itself. The store first: the overlays are decided from it. */
function showResultColors(on: boolean): void {
    useFeaAnimationStore.getState().setResultColorsVisible(on);
    setFeaResultColorsVisible(on);
}

/** Take the property colours off a mesh that has no results: back to a mesh with no result open,
 *  as it was loaded. The colours are off for this mesh only, not for a result opened after it. */
function endPropertyColors(): void {
    const fea = useFeaAnimationStore.getState();
    showResultColors(false);
    fea.setSessionActive(false);
    fea.setFieldName(null);
    useColorStore.getState().setShowLegend(false);
    const stop = useFeaAnimationStore.subscribe((s) => {
        if (s.resultColorsVisible) return stop();
        if (s.manifest === fea.manifest) return;
        stop();
        showResultColors(true);
    });
}

/** Undo the colouring: the previous result field (or no result colours), no range colours, no legend. */
export async function resetColorBy(): Promise<void> {
    const {activeId, previousField} = useColorByStore.getState();
    if (!activeId) return;
    useColorByStore.getState().set({activeId: null, legend: null, previousField: null});
    if (activeId.startsWith(COLOR_BY_FEA_PREFIX)) {
        if (previousField) await selectFeaResultComponent(previousField.fieldName, previousField.reduction);
        else if (!defaultResultField(useFeaAnimationStore.getState().manifest?.fields)) endPropertyColors();
        else showResultColors(false);
    } else if (activeId === COLOR_BY_MODEL || activeId.startsWith(COLOR_BY_DESIGN_PREFIX)) {
        // Both paint through the SAME `CustomBatchedMesh.setRangeColors` mechanism and the SAME
        // `painted` set, so one reset undoes either.
        clearModelPaint();
    } else {
        await registered.get(activeId)?.reset?.();
    }
    requestRender();
}

/** The source after the active one in the picker's order (the first when none is active). */
export function nextColorBySource(): string | null {
    const all = colorBySources();
    if (!all.length) return null;
    const i = all.findIndex((s) => s.id === useColorByStore.getState().activeId);
    return all[(i + 1) % all.length].id;
}

/** Clear -- unit tests only. */
export function resetColorBySources(): void {
    registered.clear();
    painted.clear();
    changed();
}
