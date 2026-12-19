// "Load all" of the Sources tab: which rows of the tree it loads, per provider.
//
// Per provider, the TOP-MOST rows that carry that provider's own or covering claim: walking down
// from the roots, a row with a deliverable claim (`solid` or `ghost`, never `below`) is taken and
// its subtree is not entered for that provider -- loading a site and its children would load the
// same geometry twice. Rows without a claim are descended into, so a project that only holds
// geometry at its sites yields the sites. Pure over accessors, so it is tested without a view.

export interface LoadAllTree {
    roots: readonly string[];
    childrenOf: (id: string) => readonly string[];
    /** Providers with a deliverable claim at or above this row (`below` claims left out). */
    claimedBy: (id: string) => readonly string[];
    /** Every provider that can claim rows. */
    providers: readonly string[];
}

/** provider -> the rows to load from it, in tree order. A provider with no claim has no entry. */
export function loadAllTargets(tree: LoadAllTree): Map<string, string[]> {
    const out = new Map<string, string[]>();
    // `done`: the providers already taken higher up this branch. A row claimed by A alone is still
    // descended into for B's claims below it.
    const stack: { id: string; done: ReadonlySet<string> }[] = [...tree.roots].reverse().map((id) => ({ id, done: new Set() }));
    while (stack.length) {
        const { id, done } = stack.pop()!;
        const mine = tree.claimedBy(id).filter((p) => !done.has(p));
        for (const p of mine) {
            const list = out.get(p) ?? [];
            list.push(id);
            out.set(p, list);
        }
        const next = mine.length ? new Set([...done, ...mine]) : done;
        if (tree.providers.every((p) => next.has(p))) continue;
        const kids = tree.childrenOf(id);
        for (let i = kids.length - 1; i >= 0; i--) stack.push({ id: kids[i], done: next });
    }
    return out;
}
