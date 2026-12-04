// Which tab of the Simulation panel shows. Kept free of React and three.js so the
// rules can be tested.
//
// Built-in tabs: the result controls and the FE model (masses, supports,
// constraints, load scenarios, take-off). Plugin tabs and the phone legend tab
// sit beside them under their own ids.

export const RESULTS_TAB = "animation";
export const MODEL_TAB = "model";
export const LEGEND_TAB = "legend";

export const RESULTS_TAB_LABEL = "Results";
export const MODEL_TAB_LABEL = "Model";

/** The tab the user last picked, and the loaded model it was picked for. */
export interface RememberedSimTab {
    tab: string;
    key: string;
}

/** Is an FE model loaded: a mesh through the FEA path (with or without results),
 *  or a model carrying FE concepts. */
export function feModelLoaded(s: {manifest: unknown; femHasConcepts: boolean}): boolean {
    return s.manifest != null || s.femHasConcepts;
}

/** Does the FE-concepts store hold anything to show? */
export function hasFemConcepts(s: {
    masses: readonly unknown[];
    bcs: readonly unknown[];
    constraints: readonly unknown[];
    scenarios: readonly unknown[];
    equipment: readonly unknown[];
}): boolean {
    return (
        s.masses.length > 0 ||
        s.bcs.length > 0 ||
        s.constraints.length > 0 ||
        s.scenarios.length > 0 ||
        s.equipment.length > 0
    );
}

/** Identifies what is loaded, as far as the tab choice goes: the source, and
 *  whether it has results. A pick is remembered for the model it was made on. */
export function simTabKey(sourceName: string | null, hasResults: boolean): string {
    return `${sourceName ?? ""}|${hasResults ? "results" : "model"}`;
}

export interface SimPanelContent {
    /** A result session or animation clips the Results tab can drive. */
    hasResults: boolean;
    /** An FE model for the Model tab. */
    hasModel: boolean;
}

/** Results when there are any; an FE model without results opens on Model. */
export function defaultSimTab(content: SimPanelContent): string {
    return !content.hasResults && content.hasModel ? MODEL_TAB : RESULTS_TAB;
}

/** The tab to show: the remembered pick while the same model is loaded and the
 *  tab is still there, else the default. */
export function resolveSimTab(
    remembered: RememberedSimTab | null,
    key: string,
    available: (tab: string) => boolean,
    content: SimPanelContent,
): string {
    if (remembered && remembered.key === key && available(remembered.tab)) return remembered.tab;
    return defaultSimTab(content);
}

// `PluginDockId` at runtime; kept in step with the type by hand.
const DOCK_IDS: readonly string[] = ["left", "right", "right-aux", "right-aux2", "bottom", "float", "overlay"];

/** Whether a panel names a dock: in `dock`, or as its `region`. */
export function panelNamesDock(panel: {dock?: unknown; region?: unknown}): boolean {
    return !!panel.dock || (typeof panel.region === "string" && DOCK_IDS.includes(panel.region));
}

/** Plugin tabs minus those whose panel names a dock: a shell that mounts those in its
 *  docks would otherwise show them twice. */
export function withoutDockedTabs<T extends {panel: {dock?: unknown; region?: unknown}}>(tabs: readonly T[]): T[] {
    return tabs.filter((t) => !panelNamesDock(t.panel));
}

// ----- plugin tab groups (`asTab.group`) -------------------------------------------------------

interface GroupableTab {
    panel: {id: string};
    asTab: {label: string; group?: string};
}

/** One entry of the tab strip: a plugin tab on its own, or a group of them shown as one tab. */
export type SimStripItem<T extends GroupableTab> =
    | {kind: "tab"; tab: T}
    | {kind: "group"; group: string; members: T[]};

/** The strip's plugin entries. With `grouping`, tabs sharing an `asTab.group` become one entry
 *  in the place of the first of them, its members in the order given (the tabs' own order);
 *  without, every tab is its own entry, as before groups existed. */
export function simStripItems<T extends GroupableTab>(tabs: readonly T[], grouping: boolean): SimStripItem<T>[] {
    const out: SimStripItem<T>[] = [];
    const groups = new Map<string, {kind: "group"; group: string; members: T[]}>();
    for (const tab of tabs) {
        const name = grouping ? tab.asTab.group?.trim() : undefined;
        if (!name) {
            out.push({kind: "tab", tab});
            continue;
        }
        let g = groups.get(name);
        if (!g) {
            g = {kind: "group", group: name, members: []};
            groups.set(name, g);
            out.push(g);
        }
        g.members.push(tab);
    }
    return out;
}

/** The group entry tab `id` is a member of, or null (not grouped, or no such tab). */
export function simGroupOf<T extends GroupableTab>(items: readonly SimStripItem<T>[], id: string): {group: string; members: T[]} | null {
    for (const item of items) {
        if (item.kind === "group" && item.members.some((m) => m.panel.id === id)) return item;
    }
    return null;
}

/** A member's sub-tab label: its own label less a leading group name ("Capacity run" in the
 *  "Capacity" group -> "Run"); the label as it is when it does not start with the name. */
export function simSubTabLabel(label: string, group: string): string {
    const lead = group.trim();
    if (!label.toLowerCase().startsWith(`${lead.toLowerCase()} `)) return label;
    const rest = label.slice(lead.length).trim();
    return rest ? rest.charAt(0).toUpperCase() + rest.slice(1) : label;
}

/** The toolbar's Simulation button: shown for results, and for an FE model without any. */
export function simulationButtonShown(s: {hasAnimation: boolean; sessionActive: boolean; feModel: boolean}): boolean {
    return s.hasAnimation || s.sessionActive || s.feModel;
}
