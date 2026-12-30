// A measurement of both viewports in words: the sentences and rows the panel shows, and the plain text that is
// copied and shared.
import {compareCards} from "./cards";
import {PART_NAMES, PART_ORDER, VIEW_NAMES, type BothViews, type OnScreen, type PartCost, type ViewCost} from "./types";

/** The same view measured again may differ by this much before the numbers are doubted. */
const DRIFT = 0.2;

export const ms = (v: number): string => (v < 10 ? v.toFixed(2) : v < 100 ? v.toFixed(1) : v.toFixed(0));
const grouped = (n: number): string => String(Math.round(n)).replace(/\B(?=(\d{3})+$)/g, " ");

export const partText = (p: PartCost | undefined): string => (p ? `${ms(p.median)} (${ms(p.low)}-${ms(p.high)})` : "-");
const onScreenText = (o: OnScreen | null): string => (o ? `${ms(o.average)} / ${ms(o.worst)}` : "too few frames");

/** Whether the views can be compared at all, first: null with one view. */
export function cardSentence(views: readonly ViewCost[]): string | null {
    if (views.length < 2) return null;
    const [a, b] = views;
    switch (compareCards(a.card, b.card)) {
        case "different":
            return "The two views ran on different graphics cards: the numbers compare the cards, not the views.";
        case "software":
            return "Both views were drawn in software, by the processor: the numbers say nothing about a graphics card.";
        case "same":
            return "Both views ran on the same graphics card.";
        default:
            return "Can't tell whether both views used the same graphics card.";
    }
}

/** Which view was measured first: the machine may be warmer, or busier, for the second. Null with one view. */
export function orderSentence(views: readonly ViewCost[]): string | null {
    if (views.length < 2) return null;
    return `${VIEW_NAMES[views[0].view]} was measured first, ${VIEW_NAMES[views[1].view]} second.`;
}

export function speedChanged(view: ViewCost): boolean {
    const [first, again] = [view.parts["as-is"], view.parts["as-is-again"]];
    return !!first && !!again && Math.abs(again.median - first.median) > DRIFT * first.median;
}

export function speedSentence(views: readonly ViewCost[]): string | null {
    return views.some(speedChanged) ? "The machine's speed changed while measuring: measure again." : null;
}

/** What is known of one view, as label and value. */
export function viewFactRows(v: ViewCost): [string, string][] {
    const culled = {none: "", cpu: ", after culling", gpu: ", before culling"}[v.counts.culling];
    return [
        ["Graphics card", v.card.name ?? "not told by the browser"],
        ["Drawn in software", v.card.software ? "yes" : "no"],
        ["Power", v.power ? `${v.power.charging ? "mains" : "battery"}, ${v.power.percent} %` : "not told by the browser"],
        ["Pixel ratio", String(Math.round(v.pixelRatio * 100) / 100)],
        ["Window", `${v.window[0]} x ${v.window[1]}`],
        ["Pixels drawn", `${v.pixels[0]} x ${v.pixels[1]}`],
        ["Samples a pixel", v.samples.moving === v.samples.resting ? String(v.samples.moving) : `${v.samples.moving} moving, ${v.samples.resting} at rest`],
        ["Triangles", `${grouped(v.counts.triangles)}${culled}`],
        ["Draws", grouped(v.counts.draws)],
    ];
}

export interface CostTable {
    title: string;
    rows: {label: string; cells: string[]}[];
}

/** The numbers, a cell per view in each row. */
export function costTables(views: readonly ViewCost[]): CostTable[] {
    const parts = PART_ORDER.filter((part) => views.some((v) => v.parts[part]));
    return [
        {
            title: "Turning, ms a frame: median (low-high)",
            rows: [
                ...parts.map((part) => ({label: PART_NAMES[part], cells: views.map((v) => partText(v.parts[part]))})),
                {label: "Processor's share, as it is", cells: views.map((v) => (v.parts["as-is"] ? ms(v.parts["as-is"].processor) : "-"))},
            ],
        },
        {
            title: "On screen, ms between frames: average / worst 5 %",
            rows: [
                {label: "Turning", cells: views.map((v) => onScreenText(v.turning))},
                {label: "Zooming", cells: views.map((v) => onScreenText(v.zooming))},
            ],
        },
    ];
}

/** All of it as plain text. */
export function resultText(result: BothViews): string {
    const {views} = result;
    const lines: string[] = [];
    for (const sentence of [cardSentence(views), result.notMeasured]) if (sentence) lines.push(sentence);
    if (lines.length) lines.push("");
    lines.push(["Cost of a frame in the 3D view", result.at, result.platform, result.cores && `${result.cores} processor cores`].filter(Boolean).join(", "));
    const order = orderSentence(views);
    if (order) lines.push(order);
    for (const v of views) {
        lines.push("", VIEW_NAMES[v.view]);
        for (const [label, value] of viewFactRows(v)) lines.push(`  ${label}: ${value}`);
    }
    const tables = costTables(views);
    const first = Math.max(...tables.flatMap((t) => t.rows.map((r) => r.label.length))) + 2;
    const width = Math.max(...views.map((v) => VIEW_NAMES[v.view].length), ...tables.flatMap((t) => t.rows.flatMap((r) => r.cells.map((c) => c.length)))) + 2;
    for (const {title, rows} of tables) {
        lines.push("", title, " ".repeat(first) + views.map((v) => VIEW_NAMES[v.view].padStart(width)).join(""));
        for (const {label, cells} of rows) lines.push(label.padEnd(first) + cells.map((c) => c.padStart(width)).join(""));
    }
    const changed = speedSentence(views);
    if (changed) lines.push("", changed);
    return lines.join("\n");
}
