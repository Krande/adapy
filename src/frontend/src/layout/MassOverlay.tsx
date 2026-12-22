// The mass-and-COG overview's own top-right viewport overlay (registerViewportOverlay, the same
// anchor/shell `ColorByLegend` draws at): total mass + COG for the whole model, or for the current
// 3D selection when there is one, broken down by contribution with an include tick per row.
//
// Re-renders live: selecting/clearing a 3D selection, loading/unloading a model, and ticking a row
// all change what `massTakeoffNow()` returns. Re-render is driven by subscribing to the stores that
// change (their own selectors below), not by this component doing any of the maths itself.

import React from "react";

import {useFemConceptsStore} from "@/state/femConceptsStore";
import {useLineageStore} from "@/state/lineageStore";
import {massIncluded, useMassOverlayStore, massTakeoffNow} from "@/state/massStore";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {MASS_CATEGORY_DEFS, type MassCategoryKey, type Vec3} from "@/utils/scene/massTakeoff";

const KG_PER_TONNE = 1000;

function fmtTonne(kg: number): string {
    return (kg / KG_PER_TONNE).toLocaleString(undefined, {maximumFractionDigits: 3});
}

function fmtCoord(v: Vec3 | null, i: number): string {
    return v ? v[i].toLocaleString(undefined, {maximumFractionDigits: 3}) : "—";
}

/** Re-render whenever anything `massTakeoffNow()` reads changes: the 3D selection, a loaded
 *  model's lineage (object_metadata) and FemConcepts, and the overlay's own include ticks. */
function useMassOverlayVersion(): void {
    useSelectedObjectStore((s) => s.selectedObjects);
    useLineageStore((s) => s.entries);
    useFemConceptsStore((s) => `${s.masses.length}|${s.equipment.length}`);
    useMassOverlayStore((s) => s.included);
}

export function MassOverlay() {
    const enabled = useMassOverlayStore((s) => s.enabled);
    const setIncluded = useMassOverlayStore((s) => s.setIncluded);
    useMassOverlayVersion();
    // Unconditionally registered (like ColorByLegend): draws nothing while the toolbar toggle and
    // every "Centre of gravity..." menu item are off, exactly as ColorByLegend does for an inactive
    // colour source.
    if (!enabled) return null;
    const takeoff = massTakeoffNow();
    // A selection that resolves to no names at all (every category empty) -- say so, rather
    // than let the table below quietly read "0.000 t everywhere", which looks identical to (and
    // is easy to misread as) an empty model.
    const emptySelection = takeoff.scoped && takeoff.categories.every((c) => c.count === 0);
    // A loaded CAD model whose GLB predates per-object mass/cog metadata (object_metadata.py):
    // it has object_metadata entries (so it is not simply unloaded or still empty), but none of
    // them carries a `mass` -- an older compile, before beams/plates got their own mass/cog, with
    // only whatever FemConcepts point masses/equipment happen to be on screen. The table below
    // still adds those up correctly; this only says why beams/plates themselves never show.
    const hasCadWithoutMass = (() => {
        let anyMeta = false;
        for (const entry of useLineageStore.getState().entries.values()) {
            if (!entry.cad) continue;
            for (const meta of entry.cad.metadataByName.values()) {
                anyMeta = true;
                if (typeof (meta as {mass?: unknown} | undefined)?.mass === "number") return false;
            }
        }
        return anyMeta;
    })();

    return (
        <div
            className="w-64 select-none rounded-sm border border-[var(--ada-panel-border)] bg-[var(--ada-panel-bg)] p-2 text-[11px] leading-tight text-[var(--ada-panel-text)] shadow-lg backdrop-blur-sm"
            data-mass-overlay=""
        >
            <div className="mb-1 flex items-baseline justify-between gap-2 font-semibold">
                <span>{takeoff.scoped ? "Mass (selection)" : "Mass"}</span>
                <span>{fmtTonne(takeoff.totalMass)} t</span>
            </div>
            {emptySelection ? (
                <p className="italic opacity-70">
                    {hasCadWithoutMass
                        ? "Selection has no mass data — recompile the model to populate beam/plate mass metadata."
                        : "Selection has no mass data."}
                </p>
            ) : (
                <>
                    <div className="mb-2 grid grid-cols-3 gap-1 text-[10px] opacity-80">
                        <span>X {fmtCoord(takeoff.totalCog, 0)}</span>
                        <span>Y {fmtCoord(takeoff.totalCog, 1)}</span>
                        <span>Z {fmtCoord(takeoff.totalCog, 2)}</span>
                    </div>
                    <table className="w-full border-collapse text-left">
                        <thead>
                            <tr className="opacity-70">
                                <th className="w-4" aria-label="Included" />
                                <th>Category</th>
                                <th className="pr-1 text-right">Count</th>
                                <th className="text-right">t</th>
                            </tr>
                        </thead>
                        <tbody>
                            {MASS_CATEGORY_DEFS.map(({key, label}) => {
                                const row = takeoff.categories.find((c) => c.key === key);
                                if (!row) return null;
                                return (
                                    <tr key={key}>
                                        <td>
                                            <input
                                                type="checkbox"
                                                checked={massIncluded(key as MassCategoryKey)}
                                                onChange={(e) => setIncluded(key as MassCategoryKey, e.target.checked)}
                                                aria-label={`Include ${label}`}
                                            />
                                        </td>
                                        <td className={row.included ? undefined : "opacity-40"} title={row.cog ? `X ${fmtCoord(row.cog, 0)}  Y ${fmtCoord(row.cog, 1)}  Z ${fmtCoord(row.cog, 2)}` : undefined}>
                                            {label}
                                        </td>
                                        <td className={`pr-1 text-right ${row.included ? "" : "opacity-40"}`}>{row.count}</td>
                                        <td className={`text-right ${row.included ? "" : "opacity-40"}`}>{fmtTonne(row.mass)}</td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                    {hasCadWithoutMass && (
                        <p className="mt-1.5 text-[10px] italic opacity-70">
                            Model GLB has no beam/plate mass metadata — recompile to update.
                        </p>
                    )}
                </>
            )}
        </div>
    );
}

export default MassOverlay;
