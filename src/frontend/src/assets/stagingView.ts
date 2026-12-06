// The Sources tab's "Staged, not published" view: what each staged group IS and what to do with it.
//
// The server classifies (`GET /assets/staging?classify=1`, `ada.comms.rest.staging_classes`):
//   publishable  a finished export never published -- publish it (discarding throws an export away)
//   orphaned     nothing will publish it (no export names it, or a newer one exists) -- discard it
//   in_use       a job or live run may still own it -- leave it
// Pure: the panel draws what these return.

import type { StagingClass, WireStagedGroup } from "@/services/api/assets";

export const STAGING_CLASS_ORDER: readonly (StagingClass | "unknown")[] = ["publishable", "orphaned", "in_use", "unknown"];

export const STAGING_CLASS_LABEL: Record<StagingClass | "unknown", string> = {
    publishable: "ready to publish",
    orphaned: "orphaned",
    in_use: "in use",
    unknown: "not classified",
};

/** Tailwind text tone per class. */
export const STAGING_CLASS_TONE: Record<StagingClass | "unknown", string> = {
    publishable: "text-blue-300",
    orphaned: "text-amber-300",
    in_use: "text-gray-400",
    unknown: "text-gray-500",
};

export function stagingClassOf(g: Pick<WireStagedGroup, "class">): StagingClass | "unknown" {
    return g.class ?? "unknown";
}

/** Groups and bytes per class, in display order, only the classes present. */
export function stagingTotals(groups: readonly WireStagedGroup[]): { cls: StagingClass | "unknown"; groups: number; bytes: number }[] {
    const by = new Map<StagingClass | "unknown", { groups: number; bytes: number }>();
    for (const g of groups) {
        const t = by.get(stagingClassOf(g)) ?? { groups: 0, bytes: 0 };
        t.groups += 1;
        t.bytes += g.size;
        by.set(stagingClassOf(g), t);
    }
    return STAGING_CLASS_ORDER.filter((c) => by.has(c)).map((cls) => ({ cls, ...by.get(cls)! }));
}

/** The groups a "Discard orphaned" removes: orphaned ones only -- never publishable or in-use. */
export function discardable<T extends WireStagedGroup>(groups: readonly T[]): T[] {
    return groups.filter((g) => g.class === "orphaned");
}

/** Display order: by class (publishable first), then newest first. */
export function sortStaged<T extends WireStagedGroup>(groups: readonly T[]): T[] {
    const rank = (g: T) => STAGING_CLASS_ORDER.indexOf(stagingClassOf(g));
    return [...groups].sort((a, b) => rank(a) - rank(b) || (b.newest ?? "").localeCompare(a.newest ?? ""));
}

/** What a group is an export of, for its row: "ABC · tree", or null when nothing names it. */
export function stagedSubject(g: WireStagedGroup): string | null {
    const parts = [g.collection, g.target].filter((p): p is string => !!p);
    return parts.length ? parts.join(" · ") : null;
}
