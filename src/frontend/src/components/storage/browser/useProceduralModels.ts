import React, {useEffect, useMemo, useRef, useState} from "react";
import {viewerApi, type ProceduralModelSummary, type ProceduralTemplate} from "@/services/viewerApi";
import type {KebabMenuItem} from "@/components/common/PositionedMenu";
import {CORE_PANEL_IDS, hide} from "@/layout/panelActions";
import {isGlobalPanel} from "@/layout/presets/classicPlace";
import {useCellBuilderStore, placedCellsFromDoc} from "@/state/cellBuilderStore";
import {
    companionSourceName,
    useCompanionModelStore,
    type CompanionRep,
} from "@/state/companionModelStore";
import {cellsWidthX, nextModelOffsetX} from "@/utils/cellbuilder/modelPlacement";
import {placedCells} from "@/utils/cellbuilder/include";
import {unload_any_source} from "@/utils/scene/handlers/unload_any_source";
import {
    getSourceOffset,
    placeNextToExisting,
    resetSourceOffset,
    setSourceOffset,
} from "@/utils/scene/handlers/model_translate";
import {writeToClipboard} from "@/utils/clipboard/copySelectionNames";
import {alertDialog, confirmDialog, errorText, promptDialog} from "@/plugins/dialogs";
import {createAndOpenProceduralModel} from "@/utils/cellbuilder/newModel";
import {buildProceduralMenuItems} from "../storageMenuItems";
import type {FolderPicker} from "./useUploads";

// Procedural cell models in the storage browser: pg-backed pseudo-entries
// listed inside the file tree. Each row refers to the single postgres source,
// not a blob — no rename/move through storage; delete archives the row
// server-side. Also the start-from templates and the companion (side-by-side)
// model handling.

/**
 * Opening a model from a row gets the storage overview out of the way - unless Storage is
 * a global panel of the served shell (a docked file browser beside the view): closing it
 * there is remembered for every mode and the next visit, as if the user had closed it.
 */
export function collapseStorageOnOpen(): void {
    if (!isGlobalPanel(CORE_PANEL_IDS.storage)) hide(CORE_PANEL_IDS.storage);
}

export function useProceduralModels(p: {
    scopeKey: string;
    loadedSourceNames: ReadonlySet<string>;
    canMutate: boolean;
    setPicker: (picker: FolderPicker | null) => void;
    /** Close the "+" menu (a template pick swaps it for the template list). */
    setPlusOpen: (open: boolean) => void;
}) {
    const {scopeKey, loadedSourceNames, canMutate, setPicker, setPlusOpen} = p;

    // Procedural cell models: pg-backed pseudo-entries listed above the file
    // tree. Each row refers to the single postgres source, not a blob — no
    // rename/move; delete archives the row server-side.
    const [proceduralModels, setProceduralModels] = useState<ProceduralModelSummary[]>([]);
    const activeProcedural = useCellBuilderStore((s) => s.active?.modelId ?? null);
    // Engine-picker prompt raised by the store when an imported workbook has no
    // _ADA_META engine (hand-made / legacy). Rendered here because import is now
    // triggered from the + menu, not the cellbuilder panel.
    const importPrompt = useCellBuilderStore((s) => s.importPrompt);
    const importEngines = useCellBuilderStore((s) => s.engines);
    const refreshProceduralModels = React.useCallback(async () => {
        try {
            setProceduralModels(await viewerApi.listProceduralModels(scopeKey));
        } catch {
            // shared-only deployments (503) or older APIs: hide the section
            setProceduralModels([]);
        }
    }, [scopeKey]);
    useEffect(() => {
        void refreshProceduralModels();
    }, [refreshProceduralModels]);
    // A model becoming active (created / opened / imported) may be new to the
    // list — refresh so an Excel-imported model appears without a manual reload.
    useEffect(() => {
        if (activeProcedural) void refreshProceduralModels();
    }, [activeProcedural, refreshProceduralModels]);

    // Start-from templates for the "New model from template" dropdown — the
    // union of the demo templates advertised by every currently-live worker
    // (base worker → adapy-default; a capability worker → its loft demos, etc.).
    // Refetched on scope change; empty when no workers are up.
    const [allTemplates, setAllTemplates] = useState<ProceduralTemplate[]>([]);
    const [templatesOpen, setTemplatesOpen] = useState(false);
    const templatesBtnRef = useRef<HTMLButtonElement | null>(null);
    const refreshTemplates = React.useCallback(async () => {
        try {
            setAllTemplates(await viewerApi.listProceduralTemplates(scopeKey));
        } catch {
            setAllTemplates([]);
        }
    }, [scopeKey]);
    useEffect(() => {
        void refreshTemplates();
    }, [refreshTemplates]);

    const openProceduralModel = async (m: ProceduralModelSummary, opts?: {collapsePanel?: boolean}) => {
        try {
            const detail = await viewerApi.getProceduralModel(scopeKey, m.id);
            useCellBuilderStore.getState().open(detail.id, detail.name, detail.revision, detail.doc);
            // Opening from a row means "show me this model", so the storage
            // overview gets out of the way. Switching the ACTIVE model from the
            // menu does not: the operator is arranging several and needs the
            // list to keep arranging them.
            if (opts?.collapsePanel !== false) {
                collapseStorageOnOpen();
            }
        } catch (e) {
            void alertDialog({title: "Failed to open procedural model", body: errorText(e), tone: "danger"});
        }
    };

    // One scene source per model, named from the model rather than from
    // whatever happened to be active when it was loaded. That is what lets a
    // row answer "is my result in the scene?" — and for the active model it is
    // the same string the cellbuilder's own compile path produces.
    const proceduralSourceName = (m: ProceduralModelSummary) => `procedural:${m.name}`;
    const isProceduralLoaded = (m: ProceduralModelSummary) =>
        // In the scene by any route: the edited model, a companion drawing its
        // topology, or a companion whose compiled result is loaded.
        activeProcedural === m.id ||
        !!companions[m.id] ||
        loadedSourceNames.has(proceduralSourceName(m));

    // The checkbox on a model row means what it means on a file row: put this
    // in the scene. Loading also makes the model ACTIVE — you ticked it to work
    // on it — while anything already loaded stays in the scene and simply stops
    // being the one being edited. Several visible, one active.
    // Companion = present in the scene but not the model being edited. The
    // first model loaded becomes ACTIVE (there is nothing to compare it with
    // yet); each subsequent one joins as a companion, placed clear of whatever
    // is already there.
    const companions = useCompanionModelStore((st) => st.companions);

    const addCompanion = async (m: ProceduralModelSummary) => {
        const detail = await viewerApi.getProceduralModel(scopeKey, m.id);
        const cells = placedCellsFromDoc(detail.doc);
        const placed = Object.values(useCompanionModelStore.getState().companions).map((c) => ({
            offsetX: c.offsetX,
            width: cellsWidthX(c.cells),
        }));
        const active = useCellBuilderStore.getState();
        if (active.active) {
            placed.push({offsetX: 0, width: cellsWidthX(Object.values(placedCells(active.cells, active.groups, active.loftMembers)))});
        }
        useCompanionModelStore.getState().add({
            modelId: m.id,
            name: m.name,
            cells,
            rep: "topology",
            offsetX: nextModelOffsetX(placed, cellsWidthX(cells)),
            latestGlbKey: m.latest_glb_key ?? null,
        });
    };

    /** Promote a model to the edited one, demoting whatever held that role.
     *
     * A SWAP, not a replace: the model you were editing stays in the scene as a
     * companion at the offset it already had, so "make active" changes what is
     * editable without changing what is visible. Before companions existed this
     * necessarily closed the previous model, which is what made two models look
     * impossible. */
    const makeProceduralActive = async (m: ProceduralModelSummary, opts?: {collapsePanel?: boolean}) => {
        const cb = useCellBuilderStore.getState();
        const store = useCompanionModelStore.getState();
        const prev = cb.active;
        if (prev?.modelId === m.id) {
            // Already the edited one: a row click means "show me it".
            if (opts?.collapsePanel) collapseStorageOnOpen();
            return;
        }

        // The incoming model must stop being a companion before it is drawn as
        // the editable one, or its cells render twice.
        const incoming = store.companions[m.id];
        if (incoming) {
            if (incoming.rep !== "topology") {
                await unload_any_source(companionSourceName(incoming.name, incoming.rep)).catch(
                    () => undefined,
                );
            }
            store.remove(m.id);
        }

        await openProceduralModel(m, {collapsePanel: opts?.collapsePanel === true});

        if (prev && prev.modelId !== m.id) {
            const detail = await viewerApi.getProceduralModel(scopeKey, prev.modelId);
            store.add({
                modelId: prev.modelId,
                name: prev.name,
                cells: placedCellsFromDoc(detail.doc),
                rep: "topology",
                // Keep the outgoing model where the incoming one had been, so
                // the two trade places instead of landing on each other.
                offsetX: incoming?.offsetX ?? 0,
                latestGlbKey: detail.latest_glb_key ?? null,
            });
        }
    };

    const removeCompanion = async (m: ProceduralModelSummary) => {
        const c = useCompanionModelStore.getState().companions[m.id];
        if (c && c.rep !== "topology") {
            await unload_any_source(companionSourceName(c.name, c.rep)).catch(() => undefined);
        }
        useCompanionModelStore.getState().remove(m.id);
    };

    /** Switch a companion between its cell topology and a compiled result. */
    const setCompanionRep = async (m: ProceduralModelSummary, rep: CompanionRep) => {
        const store = useCompanionModelStore.getState();
        const c = store.companions[m.id];
        if (!c || c.rep === rep) return;
        // Drop whatever the previous representation put in the scene, so the two
        // never stack on one model.
        if (c.rep !== "topology") {
            await unload_any_source(companionSourceName(c.name, c.rep)).catch(() => undefined);
        }
        store.setRep(m.id, rep);
        if (rep === "topology") return;
        if (!c.latestGlbKey) return;
        const sourceName = companionSourceName(c.name, rep);
        await useCellBuilderStore.getState().viewResult(c.latestGlbKey, rep === "detail" ? "detail" : "sim", sourceName);
        // Keep the compiled result where the topology was, so switching
        // representation does not also move the model.
        setSourceOffset(sourceName, {x: c.offsetX});
    };

    /** Take a model out of the scene altogether: the builder closes when it is the
     *  edited one, a companion is removed, and whatever representation of it was
     *  loaded (its compiled result, its detail model) goes with it. */
    const unloadProcedural = async (m: ProceduralModelSummary) => {
        const cb = useCellBuilderStore.getState();
        if (cb.active?.modelId === m.id) cb.close();
        if (useCompanionModelStore.getState().companions[m.id]) {
            await removeCompanion(m);
        }
        for (const rep of ["simulation", "detail"] as const) {
            await unload_any_source(companionSourceName(m.name, rep)).catch(() => undefined);
        }
    };

    // The checkbox is the model's presence, nothing less: unticked, the model is
    // out of the scene AND out of the builder. "Stop editing but keep it in the
    // scene" is not a box state; a second model made active does that (the first
    // stays as a companion), and so does hiding its compiled result from the menu.
    const toggleProceduralLoaded = async (m: ProceduralModelSummary, next: boolean) => {
        try {
            if (!next) {
                await unloadProcedural(m);
                return;
            }
            // First model in: it becomes the one being EDITED — there is
            // nothing to compare it against yet, and an empty cellbuilder
            // beside a loaded model would be an odd place to land.
            // Every later one joins as a companion, so the model you are
            // working on is not swapped out from under you by a tick.
            if (!useCellBuilderStore.getState().active) {
                await openProceduralModel(m, {collapsePanel: false});
                return;
            }
            await addCompanion(m);
        } catch (e) {
            void alertDialog({title: "Failed", body: errorText(e), tone: "danger"});
        }
    };

    /** Show a model's compiled result beside the edited model: a companion drawn as
     *  its simulation result, so the menu's representation switch applies to it. */
    const viewProceduralResult = async (m: ProceduralModelSummary) => {
        if (!m.latest_glb_key) return;
        try {
            if (!useCompanionModelStore.getState().companions[m.id]) await addCompanion(m);
            await setCompanionRep(m, "simulation");
        } catch (e) {
            void alertDialog({title: "Failed to load compiled result", body: errorText(e), tone: "danger"});
        }
    };

    const createProceduralModel = async () => void (await createAndOpenProceduralModel(scopeKey, refreshProceduralModels));

    // Instantiate a new model from a template: commit the template's document
    // verbatim (so loft members / systems survive untouched — the cellbuilder's
    // box round-trip would drop them), then open it. Nothing is compiled here:
    // the model opens like any stored model and builds when the user asks
    // (Compile, or opening a result view, which previews it). A build started here
    // would be one the user did not ask for, landing whenever it finishes (a first
    // browser build installs the engine first, so many seconds later) in the middle
    // of whatever the user is doing with the model by then. The server compile this
    // used to post only stored a GLB it never showed; a browser build stores nothing.
    const createProceduralModelFromTemplate = async (tpl: ProceduralTemplate) => {
        setTemplatesOpen(false);
        setPlusOpen(false);
        const name = await promptDialog({
            title: "New model from template",
            label: "Name for the new procedural model",
            initial: tpl.name,
            confirmLabel: "Create",
        });
        if (!name || !name.trim()) return;
        try {
            const store = useCellBuilderStore.getState();
            const enginesReady = store.engines.length === 0 ? store.fetchEngines().catch(() => undefined) : null;
            // A template belongs to its engine: the model is created for it and its doc names
            // it, whatever the deployment's default engine is.
            const detail = await viewerApi.createProceduralModel(scopeKey, name.trim(), {engine: tpl.engine});
            const doc = tpl.doc.engine ? tpl.doc : {...tpl.doc, engine: tpl.engine};
            const {revision} = await viewerApi.commitProceduralModel(scopeKey, detail.id, doc, detail.revision);
            const fresh = await viewerApi.getProceduralModel(scopeKey, detail.id);
            await refreshProceduralModels();
            await enginesReady;
            useCellBuilderStore.getState().open(fresh.id, fresh.name, revision, fresh.doc);
        } catch (e) {
            void alertDialog({title: "Failed to create from template", body: errorText(e), tone: "danger"});
        }
    };

    // Rename and Move are ONE server call — the model's name is its path — but
    // they stay two menu entries because they are two different intentions, and
    // a file offers both. Rename edits the leaf and keeps the folder; Move
    // keeps the leaf and picks a folder from the ones that already exist.
    const applyProceduralName = async (m: ProceduralModelSummary, next: string) => {
        if (!next || next === m.name) return;
        try {
            await viewerApi.renameProceduralModel(scopeKey, m.id, next);
            void refreshProceduralModels();
        } catch (e) {
            // A 409 here is the scope-unique index reporting the same collision
            // a filesystem would for two entries at one path.
            void alertDialog({title: "Failed", body: errorText(e), tone: "danger"});
        }
    };

    const renameProceduralModel = async (m: ProceduralModelSummary) => {
        const folder = m.name.includes("/") ? m.name.slice(0, m.name.lastIndexOf("/")) : "";
        const leaf = m.name.slice(m.name.lastIndexOf("/") + 1);
        const next = await promptDialog({title: "Rename procedural model", initial: leaf, confirmLabel: "Rename"});
        if (next === null) return;
        const trimmed = next.trim();
        if (!trimmed) return;
        await applyProceduralName(m, folder ? `${folder}/${trimmed}` : trimmed);
    };

    const moveProceduralModel = (m: ProceduralModelSummary) => {
        const leaf = m.name.slice(m.name.lastIndexOf("/") + 1);
        setPicker({
            title: `Move "${leaf}" to folder`,
            onPick: (folder) => void applyProceduralName(m, folder ? `${folder}/${leaf}` : leaf),
        });
    };

    // Placement acts on a SCENE SOURCE, so one implementation serves both row
    // kinds: a file's source name is its key, a model's is procedural:<name>.
    const placementItems = (sourceName: string, label: string) => {
        const loaded = loadedSourceNames.has(sourceName);
        const offset = loaded ? getSourceOffset(sourceName) : {x: 0, y: 0, z: 0};
        const isOffset = loaded && (offset.x !== 0 || offset.y !== 0 || offset.z !== 0);
        return {
            isLoaded: loaded,
            isOffset,
            onPlaceNextTo: () => {
                const x = placeNextToExisting(sourceName);
                if (x === null) void alertDialog({title: `"${label}" is not in the scene.`});
            },
            onTranslate: async () => {
                const cur = getSourceOffset(sourceName);
                const raw = await promptDialog({
                    title: `Translate "${label}"`,
                    label: "Offset from the shared origin, as \"x, y, z\" in metres",
                    initial: `${cur.x}, ${cur.y}, ${cur.z}`,
                    confirmLabel: "Apply",
                });
                if (raw === null) return;
                const parts = raw.split(",").map((v) => Number(v.trim()));
                if (parts.length !== 3 || parts.some((v) => !Number.isFinite(v))) {
                    void alertDialog({title: 'Expected three numbers, e.g. "25, 0, 0".'});
                    return;
                }
                setSourceOffset(sourceName, {x: parts[0], y: parts[1], z: parts[2]});
            },
            onResetPlacement: () => resetSourceOffset(sourceName),
        };
    };

    const proceduralMenuItems = (m: ProceduralModelSummary, displayName: string): KebabMenuItem[] =>
        buildProceduralMenuItems(displayName, {
            canMutate,
            ...placementItems(proceduralSourceName(m), m.name),
            isActive: activeProcedural === m.id,
            companionRep: companions[m.id]?.rep ?? null,
            hasCompiled: !!m.latest_glb_key,
            onShowRep: (rep) => void setCompanionRep(m, rep),
            onMakeActive: () => void makeProceduralActive(m),
            onViewResult: m.latest_glb_key ? () => void viewProceduralResult(m) : undefined,
            onCopyPath: () => void writeToClipboard(m.name),
            onRename: () => void renameProceduralModel(m),
            onMoveToFolder: () => moveProceduralModel(m),
            onDelete: () => void deleteProceduralModel(m),
        });

    const deleteProceduralModel = async (m: ProceduralModelSummary) => {
        if (!await confirmDialog({
            title: `Delete procedural model "${m.name}"?`,
            confirmLabel: "Delete",
            tone: "danger",
        })) return;
        try {
            await viewerApi.deleteProceduralModel(scopeKey, m.id);
            const st = useCellBuilderStore.getState();
            if (st.active?.modelId === m.id) st.close();
            void refreshProceduralModels();
        } catch (e) {
            void alertDialog({title: "Failed to delete", body: errorText(e), tone: "danger"});
        }
    };

    const proceduralByName = useMemo(
        () => new Map(proceduralModels.map((m) => [m.name, m])),
        [proceduralModels],
    );

    return {
        proceduralModels,
        proceduralByName,
        activeProcedural,
        importPrompt,
        importEngines,
        refreshProceduralModels,
        allTemplates,
        templatesOpen,
        setTemplatesOpen,
        templatesBtnRef,
        openProceduralModel,
        makeProceduralActive,
        proceduralSourceName,
        isProceduralLoaded,
        companions,
        toggleProceduralLoaded,
        createProceduralModel,
        createProceduralModelFromTemplate,
        applyProceduralName,
        placementItems,
        proceduralMenuItems,
        deleteProceduralModel,
    };
}
