// Tabular view alongside SimulationControls. Two presentation modes:
//
//   1. Streaming-FEA session (the new path): rows = nodes, columns =
//      the active field's components plus a magnitude column for
//      vector fields. Range-fetches just the shown step via
//      ``fetchFieldStep`` (shared per-step cache with load_fea_streaming,
//      so a step the render path already pulled is free here) and tracks
//      ``stepIndex`` / ``fieldName`` / ``reduction`` from
//      feaAnimationStore so the table follows the controls.
//
//   2. Legacy GLB SimulationDataExtensionMetadata: kept as-is for the
//      old non-streaming path so existing fixtures still render their
//      software / version / step / field metadata.
//
// Virtualization: real FEA meshes hit ~50k+ nodes; rendering one DOM
// row each kills frame budget. ``@tanstack/react-virtual`` windows the
// scroll, keeping the header sticky and only mounting visible rows.

import React, {useDeferredValue, useEffect, useMemo, useRef, useState, useSyncExternalStore} from "react";
import {useVirtualizer} from "@tanstack/react-virtual";
import {useShallow} from "zustand/react/shallow";

import {isMirroredWindow} from "@/layout/sceneActions";
import {useMainWindowLive, windowBus} from "@/layout/windows";
import {sendMirrorCommand} from "@/layout/windowMirror";
import {FEA_GOTO_NODE_COMMAND, FEA_TABLE_QUERY_COMMAND, FEA_TABLE_WATCH_COMMAND, receivedFeaTable, subscribeReceivedFeaTable} from "@/utils/scene/fea/feaTableMirror";
import type {TableSort} from "@/utils/scene/fea/feaTableRows";
import {useViewerRefs} from "@/state/AdaViewerContext";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {useScopeStore, scopeUrlPart} from "@/state/scopeStore";
import {useTableNavStore} from "@/state/tableNavStore";
import {mergeCaseSteps} from "@/utils/scene/fea/caseSteps";
import {loadFeaStepValues, tableRowIndices} from "@/utils/scene/fea/feaTableRows";
import {goToNode, clearGoToNode} from "@/utils/scene/fea/goToNode";
import type {SimulationDataExtensionMetadata, FieldObject} from "@/extensions/design_and_analysis_extension";
import type {
    FeaManifest,
    FeaManifestField,
    FeaManifestHistory,
} from "@/services/viewerApi";
import {readableFieldName} from "@/utils/scene/fea/readableFieldName";

const ROW_HEIGHT_PX = 24;

export default function SimulationDataInfoPanel() {
    const sessionActive = useFeaAnimationStore((s) => s.sessionActive);
    if (sessionActive) return <FeaNodalDataPanel/>;
    // A pop-out has no glTF simulation data to read: only a streamed result is mirrored.
    if (isMirroredWindow()) return <PanelShell><div className="text-xs italic text-gray-500">No result data is loaded.</div></PanelShell>;
    return <LegacyGltfSimDataPanel/>;
}

// ── Streaming-FEA: nodal table ────────────────────────────────────────

const FeaNodalDataPanel: React.FC = () => {
    const {manifest, sourceName, fieldName, reduction, stepIndex} = useFeaAnimationStore(
        useShallow((s) => ({
            manifest: s.manifest,
            sourceName: s.sourceName,
            fieldName: s.fieldName,
            reduction: s.reduction,
            stepIndex: s.stepIndex,
        })),
    );
    const scope = useScopeStore((s) => s.current);

    const activeField = useMemo<FeaManifestField | null>(() => {
        if (!manifest || !fieldName) return null;
        return manifest.fields.find((f) => f.name_canonical === fieldName) ?? null;
    }, [manifest, fieldName]);

    if (!manifest || !sourceName || !activeField) {
        return (
            <PanelShell>
                <h2 className="text-lg font-semibold text-gray-800">
                    No FEA field selected
                </h2>
            </PanelShell>
        );
    }

    // Element fields don't have per-node values — they live on
    // integration points inside each element. The nodal table can't
    // show them; surface a hint so the user knows to switch to a
    // nodal field rather than wonder why the table is empty.
    if (activeField.per_type && activeField.per_type.length > 0) {
        const totalElements = activeField.per_type.reduce(
            (sum, bk) => sum + bk.n_elements,
            0,
        );
        return (
            <PanelShell>
                <FeaTableHeader
                    manifest={manifest}
                    sourceName={sourceName}
                    field={activeField}
                    stepIndex={stepIndex}
                    reduction={reduction}
                />
                <div className="text-sm text-gray-700 mt-3 space-y-2">
                    <p>
                        <span className="font-semibold" title={activeField.name_canonical}>{readableFieldName(activeField.name_canonical)}</span>{" "}
                        is an element field — its values live on integration
                        points inside elements, not on nodes. The mesh is
                        coloured using the active layer + IP reduction shown
                        in the Sim Controls options panel.
                    </p>
                    <p className="text-gray-500">
                        {totalElements.toLocaleString()} elements across{" "}
                        {activeField.per_type.length} type
                        {activeField.per_type.length === 1 ? "" : "s"}
                        {": "}
                        {activeField.per_type.map((bk) => `${bk.elem_type} (${bk.n_elements})`).join(", ")}.
                    </p>
                    <p className="text-gray-500">
                        Pick a nodal field (e.g. displacement, reaction) above
                        to inspect raw per-node values here.
                    </p>
                </div>
            </PanelShell>
        );
    }

    return (
        <PanelShell>
            <FeaTableHeader
                manifest={manifest}
                sourceName={sourceName}
                field={activeField}
                stepIndex={stepIndex}
                reduction={reduction}
            />
            {isMirroredWindow() ? (
                <MirroredNodalTable field={activeField} sourceName={sourceName} stepIndex={stepIndex}/>
            ) : (
                <FeaNodalTable
                    scopeUrl={scopeUrlPart(scope)}
                    sourceName={sourceName}
                    field={activeField}
                    stepIndex={stepIndex}
                    reduction={reduction}
                />
            )}
            {manifest.history && manifest.history.regions.length > 0 && (
                <FeaHistorySection history={manifest.history}/>
            )}
        </PanelShell>
    );
};

const FeaTableHeader: React.FC<{
    manifest: FeaManifest;
    sourceName: string;
    field: FeaManifestField;
    stepIndex: number;
    reduction: string;
}> = ({manifest, sourceName, field, stepIndex, reduction}) => {
    const slot = mergeCaseSteps(manifest, field)[stepIndex];
    const stepLabel = slot ? (slot.name ? `${slot.label} · ${slot.name}` : slot.label) : `${stepIndex + 1}`;
    return (
        <div className="text-xs text-gray-700 mb-2 space-y-0.5">
            <div className="font-mono truncate" title={sourceName}>
                {sourceName}
            </div>
            <div>
                <span className="text-gray-500">Field:</span>{" "}
                <span title={field.name_native || field.name_canonical}>{readableFieldName(field.name_canonical)}</span>
                {" · "}
                <span className="text-gray-500">Step:</span> {stepLabel}
                {" · "}
                <span className="text-gray-500">Comp:</span> {reduction}
                {" · "}
                <span className="text-gray-500">Nodes:</span> {manifest.mesh.n_points}
            </div>
        </div>
    );
};

const FeaNodalTable: React.FC<{
    scopeUrl: string;
    sourceName: string;
    field: FeaManifestField;
    stepIndex: number;
    reduction: string;
}> = ({scopeUrl, sourceName, field, stepIndex, reduction}) => {
    const [stepValues, setStepValues] = useState<Float32Array | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);

    // Row-level "go to in 3D" state. Clicking the eye icon on a row
    // both marks that row's node in the 3D scene (sphere marker +
    // camera frame) and highlights the row visually so the user can
    // keep track of which one's currently scoped.
    const activeNodeId = useTableNavStore((s) => s.activeNodeId);
    const setActiveNodeId = useTableNavStore((s) => s.setActiveNodeId);
    const goToTarget = useTableNavStore((s) => s.goToTarget);
    const setGoToTarget = useTableNavStore((s) => s.setGoToTarget);
    const onGoToNode = (nodeId: number) => {
        if (activeNodeId === nodeId) {
            // Toggle off: second click on the same row clears the
            // spotlight (marker disappears, row de-highlights). The
            // camera frame stays where it is — un-framing back to
            // the prior view would be surprising.
            clearGoToNode();
            setActiveNodeId(null);
            return;
        }
        goToNode(nodeId);
        setActiveNodeId(nodeId);
    };

    // Fetch only the *shown* step (HTTP-Range), not the whole multi-step
    // blob — so opening the table on a 200-mode deck pulls ~one stride,
    // not every mode. Refetches on step change; fetchFieldStep caches per
    // step, so revisiting a step (and the render path, which shares the
    // cache) is free. Falls back to whole-blob automatically where Range
    // isn't available (legacy gzip blob / no-Range transport).
    useEffect(() => {
        let cancelled = false;
        setError(null);
        setLoading(true);
        // A load-combination slot reads the materialised case (feaCaseResolver); the step
        // is range-fetched and cached (`loadFeaStepValues`).
        loadFeaStepValues(scopeUrl, sourceName, field, stepIndex)
            .then((sv) => {
                if (cancelled) return;
                setStepValues(sv);
                setLoading(false);
            })
            .catch((err) => {
                if (cancelled) return;
                setError(String(err?.message ?? err));
                setLoading(false);
            });
        return () => {
            cancelled = true;
        };
    }, [scopeUrl, sourceName, field.name_canonical, field.blob?.url, stepIndex]);

    const isVector = field.kind.startsWith("vector");
    const components = field.components;
    const n_components = components.length;
    // Last column is the "Go" affordance — empty header label, the
    // row renders an eye-icon button there. Sort handler ignores it
    // (no data to sort on). Kept in headerCols so the grid count
    // matches between header and rows.
    const headerCols = useMemo(() => {
        const cols = ["Node", ...components];
        if (isVector) cols.push("|·|");
        cols.push("");
        return cols;
    }, [components, isVector]);

    // Node count is implicit in the step's length (n_points × n_components
    // float32s) — the whole-blob header isn't fetched anymore.
    const n_points = stepValues && n_components > 0 ? stepValues.length / n_components : 0;

    // Filter + sort state. Both live as table-local state (not in
    // the store) since they don't affect the scene — just the table
    // view. ``sort`` is tri-state: null = natural (insertion) order,
    // {col, dir} = sorted. Header clicks cycle null → asc → desc →
    // null on the same column; clicking a different column resets
    // to asc on that column. Filter is a substring match on the
    // 1-based node id rendered as a decimal string.
    const [filter, setFilter] = useState("");
    const deferredFilter = useDeferredValue(filter);
    const [sort, setSort] = useState<{col: number; dir: "asc" | "desc"} | null>(null);

    // Sort/filter pipeline. Both produce a list of source-row
    // indices the virtualizer iterates over; the table row reads
    // ``stepValues`` at that index. Memoised on the input arrays so
    // a step change (which swaps stepValues) re-sorts but a filter
    // keystroke doesn't re-fetch.
    const visibleRowIndices = useMemo<Int32Array>(
        () => tableRowIndices(n_points, deferredFilter, sort, stepValues, n_components, isVector),
        [n_points, deferredFilter, sort, stepValues, n_components, isVector],
    );

    const parentRef = useRef<HTMLDivElement | null>(null);
    const rowVirtualizer = useVirtualizer({
        count: visibleRowIndices.length,
        getScrollElement: () => parentRef.current,
        estimateSize: () => ROW_HEIGHT_PX,
        overscan: 16,
    });

    // External nav requests (Phase 1b: ObjectInfoBoxComponent's
    // "Show in data" button). When ``goToTarget`` becomes non-null,
    // find the row, scroll it into view, mark it active, and clear
    // the target so the same trigger can fire twice in a row.
    //
    // Filter clear: if the user's current filter would hide the
    // target node, the scroll would land nowhere. Auto-clear the
    // filter so the requested node is always visible — the user
    // clicked "Show in data" expecting to see it.
    useEffect(() => {
        if (!goToTarget) return;
        if (goToTarget.kind !== "node") return;
        const targetRow = goToTarget.id - 1; // 1-based id → 0-based row
        if (targetRow < 0 || targetRow >= n_points) {
            setGoToTarget(null);
            return;
        }

        let pos = -1;
        for (let k = 0; k < visibleRowIndices.length; k++) {
            if (visibleRowIndices[k] === targetRow) {
                pos = k;
                break;
            }
        }
        if (pos < 0) {
            // Wait for a deferred filter update before deciding the target is hidden.
            if (filter !== deferredFilter) return;
            // Filter hides the target. Drop it and re-run on the
            // next render — the cleared filter will produce a fresh
            // visibleRowIndices that contains the row.
            if (filter) setFilter("");
            return;
        }

        rowVirtualizer.scrollToIndex(pos, {align: "center"});
        setActiveNodeId(goToTarget.id);
        setGoToTarget(null);
    }, [goToTarget, visibleRowIndices, n_points, filter, deferredFilter,
        rowVirtualizer, setActiveNodeId, setGoToTarget]);

    const onHeaderClick = (col: number) => {
        // Tri-state cycle on the same column; reset to asc on a
        // different column. Node-id (col 0) participates in the
        // cycle — useful for jumping to high/low node IDs after a
        // filter narrows the table.
        setSort((prev) => {
            if (!prev || prev.col !== col) return {col, dir: "asc"};
            if (prev.dir === "asc") return {col, dir: "desc"};
            return null;
        });
    };

    if (error) {
        return (
            <div className="text-xs text-red-600 font-mono whitespace-pre-wrap">
                Failed to load field data: {error}
            </div>
        );
    }
    if (loading || !stepValues) {
        return (
            <div className="text-xs text-gray-500 italic">Loading nodal data…</div>
        );
    }

    // Header + body share one scroll container so vertical AND
    // horizontal scroll move them together — without this the header
    // misaligns on narrow viewports where the body overflows
    // horizontally (mobile). Header is ``sticky top-0`` so vertical
    // scroll keeps it pinned; the inner div carries ``minWidth`` so
    // the body grid overflows the viewport rather than crushing
    // columns to unreadable width.
    const minTableWidth = gridMinWidth(headerCols.length);

    return (
        <div className="flex flex-col flex-1 min-h-0">
            <TableToolbar
                filter={filter}
                onFilter={setFilter}
                idLabel="Node"
                resultCount={visibleRowIndices.length}
                totalCount={n_points}
            />
            <div
                ref={parentRef}
                className="flex-1 overflow-auto border border-gray-200 rounded-sm bg-white"
                style={{maxHeight: 320}}
            >
                <div style={{minWidth: minTableWidth, position: "relative"}}>
                    <FeaTableHead
                        headerCols={headerCols}
                        sort={sort}
                        onHeaderClick={onHeaderClick}
                    />
                    <div
                        style={{
                            height: rowVirtualizer.getTotalSize(),
                            position: "relative",
                        }}
                    >
                        {rowVirtualizer.getVirtualItems().map((vRow) => {
                            const row = visibleRowIndices[vRow.index];
                            const off = row * n_components;
                            const nodeId = row + 1;
                            return (
                                <FeaTableRow
                                    key={row}
                                    top={vRow.start}
                                    height={vRow.size}
                                    nodeId={nodeId}
                                    values={stepValues}
                                    offset={off}
                                    n_components={n_components}
                                    isVector={isVector}
                                    active={activeNodeId === nodeId}
                                    onGoTo={onGoToNode}
                                />
                            );
                        })}
                    </div>
                </div>
            </div>
        </div>
    );
};

// ── A pop-out window's table: the main window's rows ─────────────────

/** Rows per second of typing: the filter goes to the main window after this long without a key. */
const QUERY_DEBOUNCE_MS = 250;

/**
 * The nodal table in a pop-out window, which has no scene and no step to read: the main
 * window applies this table's filter and sort to the step and sends the first
 * `FEA_TABLE_ROW_CAP` rows (`@/utils/scene/fea/feaTableMirror`), with how many matched.
 */
const MirroredNodalTable: React.FC<{field: FeaManifestField; sourceName: string; stepIndex: number}> = ({field, sourceName, stepIndex}) => {
    const bus = windowBus();
    const mainLive = useMainWindowLive();
    const snap = useSyncExternalStore(subscribeReceivedFeaTable, receivedFeaTable, receivedFeaTable);
    const activeNodeId = useTableNavStore((s) => s.activeNodeId);
    const [filter, setFilter] = useState("");
    const [sort, setSort] = useState<TableSort | null>(null);

    // The main window reads the step only while a table watches.
    useEffect(() => {
        if (!mainLive) return;
        sendMirrorCommand(bus, FEA_TABLE_WATCH_COMMAND, {on: true});
        return () => sendMirrorCommand(bus, FEA_TABLE_WATCH_COMMAND, {on: false});
    }, [bus, mainLive]);
    useEffect(() => {
        const t = setTimeout(() => sendMirrorCommand(bus, FEA_TABLE_QUERY_COMMAND, {filter, sort}), filter ? QUERY_DEBOUNCE_MS : 0);
        return () => clearTimeout(t);
    }, [bus, filter, sort, mainLive]);

    const isVector = field.kind.startsWith("vector");
    const nComponents = field.components.length;
    const headerCols = useMemo(() => ["Node", ...field.components, ...(isVector ? ["|·|"] : []), ""], [field.components, isVector]);
    const parentRef = useRef<HTMLDivElement | null>(null);
    const rows = snap?.state === "ready" ? snap.ids.length : 0;
    const virtualizer = useVirtualizer({count: rows, getScrollElement: () => parentRef.current, estimateSize: () => ROW_HEIGHT_PX, overscan: 16});

    const key = `${sourceName}\u0000${field.name_canonical}\u0000${stepIndex}`;
    if (snap?.state === "error" && snap.key === key) {
        return <div className="text-xs text-red-600 font-mono whitespace-pre-wrap">Failed to load field data: {snap.error}</div>;
    }
    // A snapshot of another step is not this one's: wait for the main window's.
    if (!snap || snap.state !== "ready" || snap.key !== key) {
        return <div className="text-xs text-gray-500 italic">Loading nodal data…</div>;
    }
    const onHeaderClick = (col: number) =>
        setSort((prev) => (!prev || prev.col !== col ? {col, dir: "asc"} : prev.dir === "asc" ? {col, dir: "desc"} : null));
    const onGoTo = (nodeId: number) => sendMirrorCommand(bus, FEA_GOTO_NODE_COMMAND, {id: activeNodeId === nodeId ? null : nodeId});
    const capped = snap.matched > snap.ids.length;
    return (
        <div className="flex flex-col flex-1 min-h-0" data-testid="fea-table-mirrored">
            <TableToolbar filter={filter} onFilter={setFilter} idLabel="Node" resultCount={snap.matched} totalCount={snap.nPoints}/>
            {capped && (
                <div className="mb-1 text-xs text-amber-700" data-testid="fea-table-capped">
                    Showing the first {snap.ids.length.toLocaleString()} of {snap.matched.toLocaleString()} rows. Filter or sort to reach the others.
                </div>
            )}
            <div ref={parentRef} className="flex-1 overflow-auto border border-gray-200 rounded-sm bg-white" style={{maxHeight: 320}}>
                <div style={{minWidth: gridMinWidth(headerCols.length), position: "relative"}}>
                    <FeaTableHead headerCols={headerCols} sort={sort} onHeaderClick={onHeaderClick}/>
                    <div style={{height: virtualizer.getTotalSize(), position: "relative"}}>
                        {virtualizer.getVirtualItems().map((v) => (
                            <FeaTableRow
                                key={snap.ids[v.index]}
                                top={v.start}
                                height={v.size}
                                nodeId={snap.ids[v.index]}
                                values={snap.values}
                                offset={v.index * nComponents}
                                n_components={nComponents}
                                isVector={isVector}
                                active={activeNodeId === snap.ids[v.index]}
                                onGoTo={onGoTo}
                            />
                        ))}
                    </div>
                </div>
            </div>
        </div>
    );
};
const TableToolbar: React.FC<{
    filter: string;
    onFilter: (v: string) => void;
    idLabel: string;
    resultCount: number;
    totalCount: number;
}> = ({filter, onFilter, idLabel, resultCount, totalCount}) => (
    <div className="flex flex-row items-center gap-2 mb-1 text-xs text-gray-700">
        <span className="text-gray-500">{idLabel}:</span>
        <input
            type="text"
            inputMode="numeric"
            placeholder="filter…"
            value={filter}
            onChange={(e) => onFilter(e.target.value)}
            className="border border-gray-300 rounded-sm px-1 py-0.5 w-24 font-mono"
        />
        {filter && (
            <button
                className="text-gray-500 hover:text-gray-800 underline"
                onClick={() => onFilter("")}
            >
                clear
            </button>
        )}
        <span className="ml-auto text-gray-400">
            {resultCount === totalCount
                ? `${totalCount} rows`
                : `${resultCount} / ${totalCount}`}
        </span>
    </div>
);

const FeaTableHead: React.FC<{
    headerCols: string[];
    sort: {col: number; dir: "asc" | "desc"} | null;
    onHeaderClick: (col: number) => void;
}> = ({headerCols, sort, onHeaderClick}) => (
    // ``sticky top-0 z-10`` keeps the header visible while the body
    // virtualizer scrolls; combined with the parent's horizontal
    // overflow it also moves left/right in lockstep with the rows.
    <div
        className="grid border-b border-gray-300 bg-gray-100 text-xs font-semibold text-gray-700 sticky top-0 z-10"
        style={{gridTemplateColumns: gridCols(headerCols.length)}}
    >
        {headerCols.map((c, i) => {
            // Empty trailing label is the "Go" affordance column —
            // no data, so no sort. Render a static cell instead of
            // a button so it doesn't accept clicks. ``key`` falls
            // back to index since the empty string would collide.
            if (c === "") {
                return (
                    <div
                        key={`go-${i}`}
                        className="px-2 py-1 border-gray-300"
                        aria-hidden="true"
                    />
                );
            }
            const active = sort && sort.col === i;
            const arrow = active ? (sort!.dir === "asc" ? "▲" : "▼") : "";
            return (
                <button
                    key={c}
                    onClick={() => onHeaderClick(i)}
                    className={
                        "px-2 py-1 border-r border-gray-300 last:border-r-0 truncate " +
                        "text-left hover:bg-gray-200 cursor-pointer flex items-center justify-between gap-1 " +
                        (active ? "bg-blue-50 text-blue-800" : "")
                    }
                    title="Click to sort (asc → desc → off)"
                >
                    <span className="truncate">{c}</span>
                    {arrow && <span className="text-[10px]">{arrow}</span>}
                </button>
            );
        })}
    </div>
);

const FeaTableRow: React.FC<{
    top: number;
    height: number;
    nodeId: number;
    values: Float32Array;
    offset: number;
    n_components: number;
    isVector: boolean;
    active: boolean;
    onGoTo: (nodeId: number) => void;
}> = ({top, height, nodeId, values, offset, n_components, isVector, active, onGoTo}) => {
    let mag = 0;
    if (isVector) {
        for (let c = 0; c < Math.min(n_components, 3); c++) {
            const v = values[offset + c] || 0;
            mag += v * v;
        }
        mag = Math.sqrt(mag);
    }
    // Active row: light-blue background and a subtle left border so
    // it stands out even in the dense alternating-stripe table.
    // ``!important`` not needed because the active class comes after
    // ``odd:`` / ``even:`` in the className string and Tailwind's
    // generated stylesheet keeps them at the same specificity —
    // last-write-wins via source order.
    const rowBg = active
        ? "bg-blue-100 ring-1 ring-inset ring-blue-400"
        : "odd:bg-white even:bg-gray-50";
    // Trailing data-col count for the gridCols template: 1 (id) +
    // n_components + (magnitude?) + 1 (go) — match FeaTableHead.
    const totalCols = 1 + n_components + (isVector ? 1 : 0) + 1;
    return (
        <div
            className={
                "absolute left-0 right-0 grid text-xs font-mono text-gray-800 " + rowBg
            }
            style={{
                top,
                height,
                gridTemplateColumns: gridCols(totalCols),
            }}
        >
            <div className="px-2 py-0.5 border-b border-r border-gray-200 truncate">
                {nodeId}
            </div>
            {Array.from({length: n_components}, (_, c) => (
                <div
                    key={c}
                    className="px-2 py-0.5 border-b border-r border-gray-200 truncate"
                >
                    {fmt(values[offset + c])}
                </div>
            ))}
            {isVector && (
                <div className="px-2 py-0.5 border-b border-r border-gray-200 truncate">
                    {fmt(mag)}
                </div>
            )}
            <button
                className={
                    "px-1 border-b border-gray-200 flex items-center justify-center " +
                    (active
                        ? "text-blue-700 hover:text-blue-900"
                        : "text-gray-400 hover:text-blue-600")
                }
                onClick={() => onGoTo(nodeId)}
                title={
                    active
                        ? `Clear marker for node ${nodeId}`
                        : `Show node ${nodeId} in the 3D scene`
                }
                aria-pressed={active}
            >
                <EyeIcon/>
            </button>
        </div>
    );
};

const EyeIcon: React.FC = () => (
    <svg
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="w-3.5 h-3.5"
        aria-hidden="true"
    >
        <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/>
        <circle cx="12" cy="12" r="3"/>
    </svg>
);

// Sticky-header table layout constants. Pulled out so the scroll
// container's ``minWidth`` and the grid template stay in sync;
// without that, the header and body grids would lay out
// independently and drift on horizontal scroll.
const NODE_ID_COL_PX = 70;
const VALUE_COL_MIN_PX = 88;  // ~7 chars of float scientific notation
const GO_COL_PX = 36;         // square button at row end

function gridCols(n: number): string {
    // ``minmax(VALUE_COL_MIN_PX, 1fr)`` is the load-bearing piece:
    // 1fr alone lets columns crush to zero on narrow viewports,
    // making float values unreadable on mobile. Setting a sensible
    // minimum makes the grid overflow its parent instead — combined
    // with the parent's ``overflow-x-auto`` the user gets horizontal
    // scroll rather than truncated values. Trailing ``GO_COL_PX``
    // hosts the eye-icon "go to in 3D" button per row; in the
    // header it's a static label slot.
    return (
        `${NODE_ID_COL_PX}px ` +
        `repeat(${n - 2}, minmax(${VALUE_COL_MIN_PX}px, 1fr)) ` +
        `${GO_COL_PX}px`
    );
}

function gridMinWidth(nCols: number): number {
    // Mirror of the gridCols template so the scroll container can
    // pre-reserve the right width and trigger horizontal overflow.
    return NODE_ID_COL_PX + (nCols - 2) * VALUE_COL_MIN_PX + GO_COL_PX;
}

function fmt(v: number | undefined): string {
    if (v === undefined || !isFinite(v)) return "—";
    const abs = Math.abs(v);
    if (abs === 0) return "0";
    if (abs >= 1e4 || abs < 1e-3) return v.toExponential(3);
    return v.toPrecision(5);
}

// History output — sparse time-series at monitored points. Field
// output is a 3D paint; history output is a per-frame value at a
// hand-picked node/element/model region. v1 keeps the layout flat:
// three dropdowns (Region / Variable / Step) drive a small (time,
// value) table. The future graph view is tracked in
// project-data-table-graph but lands after this section is live.
const FeaHistorySection: React.FC<{history: FeaManifestHistory}> = ({history}) => {
    const [regionId, setRegionId] = useState<string>(
        history.regions[0]?.id ?? "",
    );
    const [variable, setVariable] = useState<string>(
        history.variables[0]?.name_native ?? "",
    );
    const [stepIdx, setStepIdx] = useState<number>(
        history.steps[0]?.i ?? 0,
    );

    // Match the active series by all three keys. A missing match is
    // expected when, e.g., a node region has only U1 recorded but the
    // user picks ALLAE — surface that case in the table area.
    const series = useMemo(() => {
        return history.series.find(
            (s) =>
                s.region_id === regionId &&
                s.variable === variable &&
                s.step_idx === stepIdx,
        ) ?? null;
    }, [history.series, regionId, variable, stepIdx]);

    const region = history.regions.find((r) => r.id === regionId) ?? null;
    const variableMeta = history.variables.find(
        (v) => v.name_native === variable,
    ) ?? null;

    return (
        <div className="mt-3 pt-3 border-t border-gray-300">
            <div className="text-xs font-semibold text-gray-700 mb-2">
                History output
                <span className="ml-2 font-normal text-gray-500">
                    ({history.regions.length} region
                    {history.regions.length === 1 ? "" : "s"}, {" "}
                    {history.variables.length} variable
                    {history.variables.length === 1 ? "" : "s"})
                </span>
            </div>
            <div className="flex flex-wrap gap-2 mb-2 text-xs text-gray-700">
                <label className="flex items-center gap-1 min-w-0 flex-1 sm:flex-none">
                    <span className="text-gray-500 shrink-0">Region:</span>
                    <select
                        className="border border-gray-300 rounded-sm px-1 py-0.5 font-mono min-w-0 flex-1 sm:flex-none truncate sm:max-w-56"
                        value={regionId}
                        onChange={(e) => setRegionId(e.target.value)}
                    >
                        {history.regions.map((r) => (
                            <option key={r.id} value={r.id}>
                                [{r.kind}] {r.display_name || r.label}
                            </option>
                        ))}
                    </select>
                </label>
                <label className="flex items-center gap-1 min-w-0 flex-1 sm:flex-none">
                    <span className="text-gray-500 shrink-0">Variable:</span>
                    <select
                        className="border border-gray-300 rounded-sm px-1 py-0.5 font-mono min-w-0 flex-1 sm:flex-none truncate sm:max-w-40"
                        value={variable}
                        onChange={(e) => setVariable(e.target.value)}
                    >
                        {history.variables.map((v) => (
                            <option key={v.name_native} value={v.name_native}>
                                {v.name_native}
                                {v.component ? ` (${v.component})` : ""}
                            </option>
                        ))}
                    </select>
                </label>
                <label className="flex items-center gap-1 min-w-0 flex-1 sm:flex-none">
                    <span className="text-gray-500 shrink-0">Step:</span>
                    <select
                        className="border border-gray-300 rounded-sm px-1 py-0.5 font-mono min-w-0 flex-1 sm:flex-none truncate sm:max-w-40"
                        value={stepIdx}
                        onChange={(e) => setStepIdx(parseInt(e.target.value, 10))}
                    >
                        {history.steps.map((s) => (
                            <option key={s.i} value={s.i}>
                                {s.name}
                            </option>
                        ))}
                    </select>
                </label>
            </div>

            {region && variableMeta && (
                <div className="text-[11px] text-gray-500 mb-1">
                    {region.instance && (
                        <span className="font-mono">{region.instance}</span>
                    )}
                    {region.coords && (
                        <span className="ml-2 font-mono">
                            ({region.coords.map((c) => c.toFixed(3)).join(", ")})
                        </span>
                    )}
                    {variableMeta.category !== "other" && (
                        <span className="ml-2">{variableMeta.category}</span>
                    )}
                    {variableMeta.unit && (
                        <span className="ml-2">[{variableMeta.unit}]</span>
                    )}
                </div>
            )}

            {!series ? (
                <div className="text-xs italic text-gray-500">
                    No samples for this combination.
                </div>
            ) : (
                <FeaHistoryTable times={series.times} values={series.values}/>
            )}
        </div>
    );
};

const FeaHistoryTable: React.FC<{
    times: number[];
    values: number[];
}> = ({times, values}) => {
    const parentRef = useRef<HTMLDivElement | null>(null);
    const rowVirtualizer = useVirtualizer({
        count: times.length,
        getScrollElement: () => parentRef.current,
        estimateSize: () => ROW_HEIGHT_PX,
        overscan: 16,
    });
    return (
        <div
            ref={parentRef}
            className="border border-gray-200 rounded-sm bg-white overflow-auto"
            style={{maxHeight: 160}}
        >
            <div
                className="grid border-b border-gray-300 bg-gray-100 text-xs font-semibold text-gray-700 sticky top-0 z-10"
                style={{gridTemplateColumns: "minmax(80px, 1fr) minmax(120px, 2fr)"}}
            >
                <div className="px-2 py-1 border-r border-gray-300">Time</div>
                <div className="px-2 py-1">Value</div>
            </div>
            <div style={{height: rowVirtualizer.getTotalSize(), position: "relative"}}>
                {rowVirtualizer.getVirtualItems().map((vRow) => {
                    const i = vRow.index;
                    return (
                        <div
                            key={i}
                            className={`absolute left-0 right-0 grid text-xs font-mono text-gray-800 ${i % 2 === 0 ? "bg-white" : "bg-gray-50"}`}
                            style={{
                                top: vRow.start,
                                height: vRow.size,
                                gridTemplateColumns: "minmax(80px, 1fr) minmax(120px, 2fr)",
                            }}
                        >
                            <div className="px-2 py-0.5 border-b border-r border-gray-200 truncate">
                                {fmt(times[i])}
                            </div>
                            <div className="px-2 py-0.5 border-b border-gray-200 truncate">
                                {fmt(values[i])}
                            </div>
                        </div>
                    );
                })}
            </div>
        </div>
    );
};

const PanelShell: React.FC<{children: React.ReactNode}> = ({children}) => (
    <div className="p-3 border rounded-lg shadow-xs bg-white bg-opacity-90 flex flex-col min-h-0 max-h-[420px] overflow-auto">
        {children}
    </div>
);

// ── Legacy GLB-extension path (unchanged) ─────────────────────────────

const LegacyGltfSimDataPanel: React.FC = () => {
    const {simulationData} = useViewerRefs();
    const simData = simulationData.current as SimulationDataExtensionMetadata | null;
    const [selectedStep, setSelectedStep] = useState(0);
    const [selectedField, setSelectedField] = useState(0);

    useEffect(() => {
        if (simData) {
            setSelectedStep(0);
            setSelectedField(0);
        }
    }, [simData]);

    if (!simData) {
        return (
            <PanelShell>
                <h2 className="text-lg font-semibold text-gray-800">
                    No Simulation Loaded
                </h2>
                <p className="text-sm text-gray-500 mt-2">
                    Load a GLB with the ADA simulation metadata extension, or
                    open a streaming-FEA file from storage to view nodal data.
                </p>
            </PanelShell>
        );
    }

    const steps = simData.steps;
    if (!steps || steps.length === 0) {
        return (
            <PanelShell>
                <h2 className="text-lg font-semibold text-gray-800">No Simulation Steps</h2>
            </PanelShell>
        );
    }
    const safeStep = Math.min(Math.max(selectedStep, 0), steps.length - 1);
    const currentStep = steps[safeStep];
    const fields = currentStep?.fields ?? [];
    if (fields.length === 0) {
        return (
            <PanelShell>
                <h2 className="text-lg font-semibold text-gray-800">No Fields in Step</h2>
            </PanelShell>
        );
    }
    const safeField = Math.min(Math.max(selectedField, 0), fields.length - 1);
    const currentField = fields[safeField] as FieldObject;

    return (
        <PanelShell>
            <h2 className="text-xl font-semibold text-gray-800">{simData.name}</h2>
            <p className="text-sm text-gray-500 mt-1">
                {new Date(simData.date).toLocaleString()}
            </p>
            <div className="mt-3 text-sm text-gray-700">
                <div>
                    <strong>Software:</strong> {simData.fea_software}
                </div>
                <div className="mt-1">
                    <strong>Version:</strong> {simData.fea_software_version}
                </div>
            </div>
            <div className="mt-4">
                <div className="flex flex-row gap-4 items-center">
                    <label className="flex items-center text-sm text-gray-700">
                        <span>Step:</span>
                        <select
                            className="ml-2 p-1 border rounded-sm"
                            value={selectedStep}
                            onChange={(e) => {
                                const idx = parseInt(e.target.value, 10);
                                setSelectedStep(idx);
                                setSelectedField(0);
                            }}
                        >
                            {steps.map((step, idx) => (
                                <option key={idx} value={idx}>
                                    Step {idx + 1}: {step.analysis_type}
                                </option>
                            ))}
                        </select>
                    </label>
                    <label className="flex items-center text-sm text-gray-700">
                        <span>Field:</span>
                        <select
                            className="ml-2 p-1 border rounded-sm"
                            value={selectedField}
                            onChange={(e) => setSelectedField(parseInt(e.target.value, 10))}
                        >
                            {fields.map((f, fi) => (
                                <option key={fi} value={fi}>
                                    {f.name}
                                </option>
                            ))}
                        </select>
                    </label>
                </div>
                <div className="mt-3 p-3 border rounded-sm bg-white text-sm">
                    <div><strong>Name:</strong> {currentField.name}</div>
                    <div><strong>Type:</strong> {currentField.type}</div>
                    <div>
                        <strong>BufferView:</strong> {currentField.data.bufferView}
                        {currentField.data.byteOffset !== undefined && (
                            <span> @ {currentField.data.byteOffset} bytes</span>
                        )}
                    </div>
                </div>
            </div>
        </PanelShell>
    );
};
