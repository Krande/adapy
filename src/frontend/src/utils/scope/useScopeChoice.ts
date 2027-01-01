// Picking the active scope: what every scope picker shares (the Options drawer's select, the Minimal
// preset's pill). The scopes on offer, the current one by its URL form, and a pick by that form,
// which switches scope through `applyScopeChange` (it tears down the scope being left).
import {scopeUrlPart, useScopeStore, type ScopeOption} from "@/state/scopeStore";
import {applyScopeChange} from "@/utils/scope/scopeChange";

export interface ScopeChoice {
    current: ScopeOption | null;
    available: ScopeOption[];
    /** The current scope's URL form (`scopeUrlPart`); "" with none. */
    value: string;
    /** Switch to the scope whose URL form is `key`. False when none on offer has it. */
    pick: (key: string) => boolean;
}

/** The scope a picker offers and how it switches. */
export function useScopeChoice(): ScopeChoice {
    const {current, available} = useScopeStore();
    return {
        current,
        available,
        value: current ? scopeUrlPart(current) : "",
        pick: (key) => {
            const picked = available.find((s) => scopeUrlPart(s) === key);
            if (!picked) return false;
            applyScopeChange(picked);
            return true;
        },
    };
}

/** A scope as the Options drawer's select lists it: its name, and its kind but for the provider store. */
export function scopeOptionLabel(s: ScopeOption): string {
    return s.kind === "providers" ? s.name : `${s.name} (${s.kind})`;
}

/** A scope's kind in words, for a picker that shows it apart from the name. */
export const SCOPE_KIND_LABEL: Readonly<Record<ScopeOption["kind"], string>> = {
    shared: "Shared",
    user: "Personal",
    project: "Project",
    corpus: "Corpus",
    providers: "Providers",
    report: "Report",
};
