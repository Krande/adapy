// What the section mass panel says, as text: its column titles, its numbers, its warnings, and the lines "Copy
// table" puts on the clipboard. No React, no stores.

import type {SectionMassResult, SectionMassWay} from "@/state/sectionMassStore";
import type {MassTakeoffResult, Vec3} from "./massTakeoff";

/** m/s2: what a mass is multiplied by to give its weight. */
export const GRAVITY = 9.81;

export type Side = "above" | "below";
export const SIDES: readonly Side[] = ["above", "below"];

const AXES = ["X", "Y", "Z"] as const;

export const WAY_LABELS: Readonly<Record<SectionMassWay, string>> = {
    precise: "Precise",
    within: "Fully within",
    partly: "Partially within",
};

/** What each way does, as a sentence; the last one goes on with the side. */
export const WAY_SENTENCES: Readonly<Record<SectionMassWay, string>> = {
    precise: "Objects the plane cuts are split at the plane.",
    within: "Objects the plane cuts count on neither side.",
    partly: "Objects the plane cuts count whole on:",
};

/** The side that takes cut objects whole, as the columns name it. */
export const PICKED: Readonly<Record<SectionMassResult["partlySide"], Side>> = {upper: "above", lower: "below"};

/** `toFixed`, not `toLocaleString`: forty numbers are written for every step of a drag. */
const number = (v: number, digits: number): string => (Math.abs(v) < 0.5 * 10 ** -digits ? 0 : v).toFixed(digits);

/** kg, shown in tonnes. */
export const tonnes = (kg: number): string => number(kg / 1000, 3);
/** kg, shown as its weight in kN. */
export const kilonewtons = (kg: number): string => number((kg * GRAVITY) / 1000, 2);
/** One coordinate of a centre of gravity, to the millimetre; a dash without one. */
export const coordinate = (cog: Vec3 | null, axis: number): string => (cog ? number(cog[axis], 3) : "–");
export const objects = (n: number): string => `${n} ${n === 1 ? "object" : "objects"}`;

type Placed = Pick<SectionMassResult, "upper" | "position">;

/** The axis the plane is square to, as an index; -1 for a sloped one. */
const axisOf = (r: Pick<SectionMassResult, "upper">): number => r.upper.findIndex((v) => Math.abs(v - 1) < 1e-9);

/** The position rounded as the field beside the slider rounds it (`formatSectionPosition`), always with three
 *  decimals. `+ 0`: no "-0.000". */
const position = (r: Placed): string => (Math.round(r.position * 1000) / 1000 + 0).toFixed(3);

/** One word for a side, by position: across Z above and below, across X or Y over and under, else upper and lower. */
export function sideWord(r: Pick<SectionMassResult, "upper">, side: Side): string {
    const axis = axisOf(r);
    const [up, down] = axis < 0 ? ["Upper", "Lower"] : axis === 2 ? ["Above", "Below"] : ["Over", "Under"];
    return side === "above" ? up : down;
}

/** A side's name, such as "Above Z 12.400" or "Upper side": the same when the plane is flipped. */
export function sideTitle(r: Placed, side: Side): string {
    const axis = axisOf(r);
    return axis < 0 ? `${sideWord(r, side)} side` : `${sideWord(r, side)} ${AXES[axis]} ${position(r)}`;
}

/** The direction the upper side of a sloped plane lies in, also when it is flipped; null for one square to an axis. */
export const slopeText = (r: Pick<SectionMassResult, "upper">): string | null =>
    axisOf(r) < 0 ? `normal ${r.upper.map((v) => number(v, 3)).join(", ")}` : null;

/** "shown" or "cut away"; nothing while the plane is off. */
export const sideState = (r: Pick<SectionMassResult, "shown">, side: Side): string => (!r.shown ? "" : r.shown === side ? "shown" : "cut away");

/** What a marker in the view says: it stands at a centre of gravity, not where its side is. */
export const markerText = (r: Pick<SectionMassResult, "upper">, side: Side): string => `COG ${sideWord(r, side).toLowerCase()}`;

/** The rows, and in the copy the columns: the categories the model has. */
export const shownCategories = (r: Pick<SectionMassResult, "overview" | "present">): number[] =>
    r.overview.categories.flatMap((c, i) => (r.present.includes(c.key) ? [i] : []));

/** The plane for the copy: its position on an axis, or the normal of its upper side and the constant that goes with it. */
function planeText(r: Placed, planeLabel: string): string {
    const axis = axisOf(r);
    const where =
        axis < 0
            ? `normal ${r.upper.map((v) => number(v, 6)).join(", ")}, constant ${position({...r, position: -r.position})} m (normal · x + constant = 0)`
            : `${AXES[axis]} ${position(r)} m`;
    return `Plane ${planeLabel}: ${where}, model coordinates`;
}

/** How many objects of the ticked categories a take-off holds. */
export const countOf = (t: MassTakeoffResult): number => t.categories.reduce((n, c) => n + (c.included ? c.count : 0), 0);

/** What the "within" way leaves out, said at 0 too. */
export const notCountedText = (r: SectionMassResult): string =>
    `Cut by the plane, not counted: ${objects(countOf(r.sides.notCounted))}, ${tonnes(r.sides.notCounted.totalMass)} t`;

/** What the two sides and what is not counted come to. It is the overview's own figure: the store takes the
 *  selection and the ticks from the overview, so the two cannot differ in scope. */
export const allText = (r: SectionMassResult): string => `Both sides and not counted: ${tonnes(r.overview.totalMass)} t.`;

/** What a reader has to know to trust the numbers; empty when there is nothing to say. `MassSides` has
 *  what is behind the first two. */
export function warnings(r: SectionMassResult): string[] {
    const {rough, whole} = r.sides;
    const [is, its] = rough === 1 ? ["is", "its shape"] : ["are", "their shapes"];
    const notClosed = rough === 1 ? "isn't closed or can't be read" : "aren't closed or can't be read";
    const how = r.way === "precise" ? `split roughly: ${its} ${notClosed}` : `placed by ${rough === 1 ? "its" : "their"} box or length: ${its} can't be read`;
    return [
        ...(rough > 0 ? [`${objects(rough)} ${is} ${how}.`] : []),
        ...(whole === 1 ? ["1 object counts whole where its centre of gravity is: its shape can't be split or isn't known."] : []),
        ...(whole > 1 ? [`${objects(whole)} count whole where their centres of gravity are: their shapes can't be split or aren't known.`] : []),
        ...(r.withoutMass > 0 ? [`${objects(r.withoutMass)} ${r.withoutMass === 1 ? "has no mass and isn't" : "have no mass and aren't"} counted.`] : []),
    ];
}

/** The table for a spreadsheet, tab-separated: a row per side, a unit in the head of each column. Before it how it
 *  was counted, after it what is not in it, when there is any. */
export function sectionMassTable(r: SectionMassResult, planeLabel: string): string {
    const {sides, overview} = r;
    const shown = shownCategories(r);
    const on = shown.filter((i) => overview.categories[i].included);
    const off = shown.filter((i) => !overview.categories[i].included).map((i) => overview.categories[i].label);
    const head = ["Side", ...on.map((i) => `${overview.categories[i].label} (t)`), "Total (t)", "Weight (kN)", ...AXES.map((a) => `COG ${a} (m)`)];
    const row = (side: Side) => {
        const t = sides[side];
        const centre = AXES.map((_, k) => (t.totalCog ? coordinate(t.totalCog, k) : ""));
        return [sideTitle(r, side), ...on.map((i) => tonnes(t.categories[i].mass)), tonnes(t.totalMass), kilonewtons(t.totalMass), ...centre];
    };
    return [
        `${WAY_LABELS[r.way]}: ${WAY_SENTENCES[r.way]}${r.way === "partly" ? ` ${sideWord(r, PICKED[r.partlySide])}` : ""}`,
        planeText(r, planeLabel),
        overview.scoped ? "Selection only" : "Whole model",
        `Categories left out: ${off.join(", ") || "none"}`,
        "",
        ...[head, ...SIDES.map(row)].map((cells) => cells.join("\t")),
        "",
        ...(r.way === "within" && countOf(sides.notCounted) > 0 ? [notCountedText(r)] : []),
        ...warnings(r),
    ]
        .join("\n")
        .trimEnd();
}
