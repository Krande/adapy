import React from "react";

import {massPlane, useSectionMassStore} from "@/state/sectionMassStore";
import {useSectionStore} from "@/state/sectionStore";

// The switch "Weight on each side of <plane>". What it shows while it is on is `SectionMassDetails`, and what
// works that out `state/sectionMassSession`: both are loaded when it is first switched on, so that a page on
// which nobody does loads and runs neither.

const Details = React.lazy(() =>
    import("./SectionMassDetails").catch((e: unknown) => {
        console.error("section mass: the panel could not be loaded", e);
        // In place of an error that would take the panel around it down.
        const Failed = () => <p role="alert">The weights could not be loaded. Reload the page to try again.</p>;
        return {default: Failed};
    }),
);

const ignored = (others: number): string => (others === 1 ? "1 other plane is ignored." : `${others} other planes are ignored.`);

/** It may be mounted in several places: what it shows and is set to is in the stores. */
export function SectionMassPanel() {
    const enabled = useSectionMassStore((s) => s.enabled);
    const scoped = useSectionMassStore((s) => s.result?.overview.scoped ?? false);
    const others = useSectionMassStore((s) => s.result?.otherPlanes ?? 0);
    // Its label, not the plane: one that moves is no reason to draw this before its numbers are there.
    const label = useSectionStore(() => massPlane()?.label);
    return (
        <section className="flex flex-col gap-1.5 p-1 text-xs text-[var(--ada-panel-text)]" aria-label="Weight on each side" data-section-mass="">
            <label className="flex items-center gap-2 font-semibold" title={others > 0 ? `Plane ${label} counts. ${ignored(others)}` : undefined}>
                <input type="checkbox" checked={enabled} onChange={(e) => useSectionMassStore.getState().setEnabled(e.target.checked)} />
                <span>
                    Weight on each side{label === undefined ? "" : ` of ${label}`}
                    {scoped ? " (selection)" : ""}
                </span>
            </label>
            {enabled && (
                <React.Suspense fallback={<p className="italic">Working it out…</p>}>
                    <Details />
                </React.Suspense>
            )}
        </section>
    );
}

export default SectionMassPanel;
