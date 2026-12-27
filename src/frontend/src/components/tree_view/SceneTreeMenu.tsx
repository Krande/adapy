// The Scene's right-click menu -- opened on a tree row or on an object in the 3D view: visibility,
// framing, copying, adding to a saved group, other providers and unloading for the selection, and expanding or collapsing
// the row it was opened on (when opened in the tree).

import React, {useEffect, useMemo, useState} from "react";

import {useSceneMenuStore, type SceneMenuState} from "@/state/sceneMenuStore";
import {onSceneContextClick} from "@/viewport/api/sceneContextClick";
import {selectedLeafNodes} from "@/utils/tree_view/treeNavigation";
import {runCommand} from "@/layout/commands";
import {CORE_COMMAND_IDS} from "@/layout/coreCommandIds";
import {activeViewport} from "@/viewport/api/viewportApi";
import {KebabMenuItem, PositionedMenu} from "@/components/common/PositionedMenu";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {copySelectionNames} from "@/utils/clipboard/copySelectionNames";
import {unload_any_source} from "@/utils/scene/handlers/unload_any_source";
import {forestNodeFor, providerAlternatives, type ProviderAlternative} from "@/assets/otherProviders";
import {realDeliveryDeps} from "@/components/asset_browser/AssetsTab";
import {providerIdTitle} from "@/assets/providerNames";
import {getSingletonViewerStores} from "@/state/AdaViewerContext";
import {providerName} from "@/state/providerNamesStore";
import {requestRender} from "@/state/perfStore";
import {elementPath, modelRootOf, sceneModelOf, parseAssetSourceName} from "@/utils/export/selectionExport";
import {loadAssetNode} from "@/utils/groups/groupLoad";
import {buildTreeIndices} from "@/utils/tree_view/treeGraph";
import {
    frameSelection,
    hiddenCount,
    hideRows,
    isolateRows,
    setSubtreeOpen,
    showAll,
    showRows,
} from "@/utils/tree_view/sceneTreeActions";

import type {TreeNodeData} from "./CustomNode";
import {FeaSceneMenu} from "./FeaSceneMenu";
import {isFeaMenu} from "./feaRowMenu";
import {AddToGroupPromptHost, addToGroupBlocker, useAddToGroupPromptStore} from "./AddToGroupPrompt";
import {BBoxSelectionMenuHost} from "@/components/viewer/BBoxSelectionMenu";
import {addBoxAroundSelection} from "@/utils/bboxSelection/applyBoxSelection";
import {useRelatedActions} from "@/hooks/useRelatedActions";
import {
    OPEN_IN_FEA_STUDIO_LABEL,
    openInFeaStudioBlocker,
    openSelectionInFeaStudio,
    readableProviders,
} from "@/utils/feaSetup/openSelectionInFeaStudio";
import type {RelatedAction} from "@/utils/systems/relatedActions";
import {VIEWPORT_INPUT_ATTR} from "@/viewport/input";

/** The related actions as menu items: one block, after a separator; a disabled line while reading. */
function relatedItems(actions: readonly RelatedAction[], loading: boolean): KebabMenuItem[] {
    if (loading) {
        return [{key: "related-wait", label: "Related…", onClick: () => undefined, disabled: true, title: "Reading what this element is related to", separatorBefore: true}];
    }
    return actions.map((a, i) => ({
        key: a.key,
        label: a.label,
        title: a.title,
        disabled: a.disabled,
        onClick: () => void a.run().then((s) => s && console.info(s)).catch((e) => console.error(e)),
        separatorBefore: i === 0,
    }));
}

/** "Load from <provider>" for a row of a model loaded from a provider: null for a row of anything
 *  else (a file), else the options -- or why there are none. */
function otherProviderLoads(row: TreeNodeData): {
    options: ProviderAlternative[];
    why: string;
    load: (o: ProviderAlternative) => Promise<void>;
} | null {
    const stores = getSingletonViewerStores();
    const treeData = stores.useTreeViewStore.getState().treeData;
    if (!treeData) return null;
    const idx = buildTreeIndices(treeData);
    const root = modelRootOf(row, idx);
    const ref = root?.source_name ? parseAssetSourceName(root.source_name) : null;
    if (!root || !ref) return null;
    const browser = stores.useAssetBrowserStore.getState();
    const scope = browser.scope;
    const load = async (o: ProviderAlternative) => {
        if (!scope) return;
        const deps = realDeliveryDeps((name) => stores.useModelState.getState().loadedSourceNames.has(name));
        // Named as the row it was asked from, with the provider: it sits beside that row's model.
        const base = (row.id === root.id ? root.top_name : row.name) ?? row.name;
        try {
            await loadAssetNode(scope, deps, {
                kind: "node",
                provider: o.provider,
                collection: ref.collection,
                subject: o.subject,
                revision: o.revision,
                node: o.node !== o.subject ? o.node : null,
            }, `${base} · ${providerName(o.provider)}`);
            requestRender();
        } catch (e) {
            // Recorded on the row in the Sources tab as well (the shared load does that).
            console.error(`Load from ${o.provider} failed:`, e);
        }
    };
    if (!scope || browser.collection !== ref.collection) {
        return { options: [], why: `Open collection ${ref.collection.toUpperCase()} in the Sources tab to find this node's other providers`, load };
    }
    const start = ref.node ?? ref.subject;
    const id = row.id === root.id ? start : forestNodeFor(browser.forest, start, elementPath(row, root, idx));
    if (!id) {
        return { options: [], why: "This row is not in the Sources tree yet -- open its branch there first", load };
    }
    const options = providerAlternatives(browser.index, browser.forest, ref.collection, id, ref.provider);
    return { options, why: `No other provider publishes geometry for ${row.name}`, load };
}

/** The menu, wherever it was opened: rendered once (beside the viewer) from `useSceneMenuStore`. */
export const SceneMenuHost: React.FC = () => {
    const menu = useSceneMenuStore((s) => s.menu);
    const close = useSceneMenuStore((s) => s.close);
    // A right-click on an object in a viewport that does its own picking (the WebGPU one): the same
    // menu, for the row that object has in the tree, acting on the selection it is part of.
    useEffect(
        () =>
            onSceneContextClick(({model, id, x, y}) => {
                const tv = getSingletonViewerStores().useTreeViewStore.getState();
                const row = tv.findNodeByRangeId(model, id);
                if (!row) return;
                const rows = selectedLeafNodes();
                const api = tv.tree && typeof tv.tree.get === "function" ? tv.tree.get(row.id) : null;
                useSceneMenuStore.getState().open({
                    row,
                    rows: rows.length ? rows : [row],
                    node: api ?? undefined,
                    x,
                    y,
                    owner: document.elementFromPoint?.(x, y)?.closest<HTMLElement>(`[${VIEWPORT_INPUT_ATTR}]`) ?? undefined,
                });
            }),
        [],
    );
    return (
        <>
            {menu && (isFeaMenu(menu.rows.length ? menu.rows : [menu.row])
                ? <FeaSceneMenu {...menu} onClose={close}/>
                : <SceneTreeMenu {...menu} onClose={close}/>)}
            <AddToGroupPromptHost/>
            <BBoxSelectionMenuHost/>
        </>
    );
};

const SceneTreeMenu: React.FC<SceneMenuState & {onClose: () => void}> = ({row, rows: selection, node, x, y, owner, onClose}) => {
    // The right-click made the row part of the selection, so the selection is what the menu acts on.
    const rows = selection.length ? selection : [row];
    const {hidden, total} = useMemo(() => hiddenCount(rows), [selection]); // eslint-disable-line react-hooks/exhaustive-deps
    const what = rows.length === 1 ? "" : ` ${rows.length} rows`;
    const noGeometry = total === 0 ? "Nothing under the selection is drawn in the scene" : undefined;
    const groupBlocker = useMemo(() => addToGroupBlocker(rows), [selection]); // eslint-disable-line react-hooks/exhaustive-deps
    // Which providers the server can read decides whether a mesh-only model can be partitioned.
    const [providers, setProviders] = useState<Awaited<ReturnType<typeof readableProviders>>>(null);
    useEffect(() => {
        let live = true;
        void readableProviders().then((list) => live && setProviders(list));
        return () => {
            live = false;
        };
    }, []);
    const feaBlocker = useMemo(() => openInFeaStudioBlocker(rows, providers), [selection, providers]); // eslint-disable-line react-hooks/exhaustive-deps

    const items: KebabMenuItem[] = [
        {
            key: "goto",
            label: "Go to  (Shift+F)",
            onClick: frameSelection,
            disabled: total === 0,
            title: noGeometry,
        },
        {
            key: "hide",
            label: `Hide${what}  (Shift+H)`,
            onClick: () => hideRows(rows),
            disabled: total === 0 || hidden === total,
            title: noGeometry,
            separatorBefore: true,
        },
        {
            key: "show",
            label: hidden && hidden < total ? `Unhide${what}  (${hidden} hidden)` : `Unhide${what}`,
            onClick: () => showRows(rows),
            disabled: hidden === 0,
            title: hidden === 0 ? "Nothing under the selection is hidden" : undefined,
        },
        {
            key: "isolate",
            label: "Hide all others  (Shift+I)",
            onClick: () => isolateRows(rows),
            disabled: total === 0,
            title: noGeometry,
        },
        {key: "show-all", label: "Unhide all  (Shift+U)", onClick: showAll},
        // The menu acts on the selection, and so do these: the same commands as the palette's.
        {
            key: "colour",
            label: `Set colour${what}…`,
            onClick: () => runCommand(CORE_COMMAND_IDS.setObjectColour),
            disabled: total === 0,
            title: noGeometry ?? "A colour for the selection, in place of the model's own",
            separatorBefore: true,
        },
        {
            key: "colour-reset",
            label: `Model's own colour${what}`,
            onClick: () => void import("@/utils/scene/objectColorActions").then((m) => m.colourSelection(null)),
            disabled: total === 0 || (activeViewport()?.objectColorCount() ?? 0) === 0,
            title: noGeometry ?? "Take back a colour given to the selection",
        },
        {
            key: "cog",
            label: "Centre of gravity…",
            onClick: () => {
                // Selected explicitly (as a tree click would), not assumed from whatever the 3D
                // selection already is: the overlay must be pinned to exactly this row/these rows.
                void import("@/utils/tree_view/treeSelectionActions").then((m) => m.selectRows(rows));
                void import("@/state/massStore").then((m) => m.useMassOverlayStore.getState().setEnabled(true));
            },
            disabled: total === 0,
            title: noGeometry ?? "Mass and centre of gravity of the selection, in the top-right overlay",
        },
        {
            key: "bbox-select",
            label: "Select with bounding box",
            onClick: () => void addBoxAroundSelection(),
            disabled: total === 0,
            title: noGeometry ?? "A box around the selection that selects what it touches or contains; move it and drag its faces",
            separatorBefore: true,
        },
        {
            key: "copy",
            label: "Copy names  (Ctrl+C)",
            separatorBefore: true,
            onClick: () => void copySelectionNames(),
        },
        {
            key: "add-to-group",
            label: rows.length > 1 ? `Add${what} to group…` : "Add to group…",
            onClick: () => useAddToGroupPromptStore.getState().open({rows, x, y}),
            disabled: groupBlocker !== null,
            title: groupBlocker ?? "Put the selection in a saved group -- an existing one, or a new one",
        },
        {
            key: "download-as",
            label: "Download as…",
            onClick: () => runCommand(CORE_COMMAND_IDS.exportSelection),
            title: "The selection and everything under it as STEP or IFC, or in a format its provider offers",
            separatorBefore: true,
        },
        {
            key: "open-in-fea-studio",
            label: OPEN_IN_FEA_STUDIO_LABEL,
            onClick: () => void openSelectionInFeaStudio(rows),
            disabled: feaBlocker !== null,
            title: feaBlocker ?? "Partition the selection's solid bodies on the server and open the run in FEM > Partition",
        },
    ];
    // What the element is related to: its system and run, and the elements it names.
    const related = useRelatedActions(rows.length === 1 ? row : null);
    items.push(...relatedItems(related.actions, related.loading));
    // The same node from the other providers that publish it -- for the row right-clicked.
    const alt = useMemo(() => otherProviderLoads(row), [row]);
    if (alt) {
        if (alt.options.length) {
            alt.options.forEach((o, i) =>
                items.push({
                    key: `load-from-${o.provider}`,
                    label: `Load from ${providerName(o.provider)}`,
                    title: `${row.name} as ${providerName(o.provider)} publishes it${o.subject !== o.node ? ` (under ${o.subject})` : ""}\n${providerIdTitle(o.provider)}`,
                    onClick: () => void alt.load(o),
                    separatorBefore: i === 0,
                }),
            );
        } else {
            items.push({
                key: "load-from-none",
                label: "Load from another provider",
                onClick: () => undefined,
                disabled: true,
                title: alt.why,
                separatorBefore: true,
            });
        }
    }
    // Unload acts on whole models: the loaded model each selected row belongs to, each once.
    const models = useMemo(() => {
        const out = new Map<string, string>();
        const treeData = getSingletonViewerStores().useTreeViewStore.getState().treeData;
        if (!treeData) return out;
        const idx = buildTreeIndices(treeData);
        for (const r of rows) {
            const top = sceneModelOf(r, idx);
            if (top?.source_name) out.set(top.source_name, top.name);
        }
        return out;
    }, [selection]); // eslint-disable-line react-hooks/exhaustive-deps
    items.push({
        key: "unload",
        label: models.size > 1 ? `Unload ${models.size} models` : "Unload model",
        onClick: () => {
            for (const name of models.keys()) void unload_any_source(name);
        },
        disabled: models.size === 0,
        title: models.size ? [...models.values()].join("\n") : "Not part of a loaded model that can be unloaded",
        destructive: true,
        separatorBefore: true,
    });
    if (node?.isInternal) {
        items.push(
            {key: "expand", label: "Expand all below", onClick: () => setSubtreeOpen(node, true), separatorBefore: true},
            {key: "collapse", label: "Collapse all below", onClick: () => setSubtreeOpen(node, false)},
        );
    }

    return <PositionedMenu items={items} anchor={{kind: "point", x, y}} onClose={onClose} header={row.name} owner={owner}/>;
};

export default SceneTreeMenu;
