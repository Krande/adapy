import React from "react";

import {useMassOverlayStore} from "@/state/massStore";
import {massPlane, useSectionMassStore, type SectionMassResult, type SectionMassWay} from "@/state/sectionMassStore";
import {useSectionStore} from "@/state/sectionStore";
import {writeToClipboard} from "@/utils/clipboard/copySelectionNames";
import {
    allText,
    coordinate,
    GRAVITY,
    kilonewtons,
    notCountedText,
    objects,
    PICKED,
    sectionMassTable,
    shownCategories,
    SIDES,
    sideState,
    sideTitle,
    sideWord,
    slopeText,
    tonnes,
    warnings,
    WAY_LABELS,
    WAY_SENTENCES,
    type Side,
} from "@/utils/scene/sectionMassText";
import {useSectionBounds} from "@/viewport/api/sectionBounds";

// What `SectionMassPanel` shows while it is on, and loads only then: how the objects the plane cuts are counted,
// and the two sides in columns, upper side first. The numbers are state/sectionMassStore's; the ticks are the mass
// overview's own, so the two always speak of the same objects.

const CONTROL = "Objects cut by the plane";
const WAYS: readonly SectionMassWay[] = ["precise", "within", "partly"];
const PICKS = ["upper", "lower"] as const;
const NUM = "pl-2 text-right tabular-nums whitespace-nowrap";
const LINE = "border-t border-[var(--ada-panel-border)]";
/** Names its sides upper and lower, while there is no result to name them by. */
const NO_PLANE_YET = {upper: [0.6, 0, 0.8]} as const;

/** Radio buttons as parts of one row: the arrow keys and the one tab stop are the browser's own, and the dot says
 *  which is chosen. A name that does not fit wraps inside its part. */
function Parts<T extends string>({label, options, value, onPick, className}: {
    label: string;
    options: readonly (readonly [T, string])[];
    value: T;
    onPick: (v: T) => void;
    className: string;
}) {
    // The panel may be mounted twice: one shared name would make the two one group.
    const name = React.useId();
    return (
        <div role="radiogroup" aria-label={label} className={`${className} divide-x divide-[var(--ada-panel-border)] rounded-sm border border-[var(--ada-panel-border)]`}>
            {options.map(([v, text]) => (
                <label
                    key={v}
                    className={`flex min-h-6 min-w-0 flex-1 cursor-pointer items-center gap-1 px-1.5 py-0.5 pointer-coarse:min-h-11 ${v === value ? "bg-blue-500/30" : "hover:bg-gray-500/20"}`}
                >
                    <input type="radio" className="shrink-0" name={name} value={v} checked={v === value} onChange={() => onPick(v)} />
                    <span className="min-w-0">{text}</span>
                </label>
            ))}
        </div>
    );
}

function CountingWay() {
    const way = useSectionMassStore((s) => s.way);
    const partlySide = useSectionMassStore((s) => s.partlySide);
    // As one text: numbers that change are no reason to draw the control again.
    const words = useSectionMassStore((s) => PICKS.map((p) => sideWord(s.result ?? NO_PLANE_YET, PICKED[p])).join("|")).split("|");
    const {setWay, setPartlySide} = useSectionMassStore.getState();
    return (
        <div className="flex flex-col gap-1">
            <span aria-hidden="true">{CONTROL}</span>
            <Parts label={CONTROL} className="flex" options={WAYS.map((w) => [w, WAY_LABELS[w]] as const)} value={way} onPick={setWay} />
            {/* As high as the parts with their border, so the table stays where it is. */}
            <div className="flex min-h-[26px] flex-wrap items-center gap-x-2 gap-y-1 pointer-coarse:min-h-[46px]" data-section-mass-way="">
                <span>{WAY_SENTENCES[way]}</span>
                {way === "partly" && (
                    <Parts label="Side they count on" className="inline-flex" options={PICKS.map((p, i) => [p, words[i]] as const)} value={partlySide} onPick={setPartlySide} />
                )}
            </div>
        </div>
    );
}

function Row({label, title, value, bold}: {label: string; title?: string; value: (side: Side) => string; bold?: boolean}) {
    const weight = bold ? "font-semibold" : "font-normal";
    return (
        <tr className={weight} title={title}>
            <th scope="row" className={`text-left ${weight}`}>
                {label}
            </th>
            {SIDES.map((side) => (
                <td key={side} className={NUM}>
                    {value(side)}
                </td>
            ))}
        </tr>
    );
}

function Sides({result, planeLabel}: {result: SectionMassResult; planeLabel: string}) {
    const setIncluded = useMassOverlayStore((s) => s.setIncluded);
    const {sides, overview} = result;
    const slope = slopeText(result);
    const rows = shownCategories(result).map((i) => ({c: overview.categories[i], i}));
    return (
        <table className="w-full border-collapse" aria-label={`Weight on each side of plane ${planeLabel}`}>
            <thead>
                <tr>
                    <th aria-label="Quantity" />
                    {SIDES.map((side) => (
                        <th key={side} scope="col" className="pl-2 text-right font-semibold whitespace-nowrap" data-section-mass-side={side}>
                            {sideTitle(result, side)}
                        </th>
                    ))}
                </tr>
                {slope && (
                    <tr>
                        <td colSpan={3} className="text-right opacity-70" data-section-mass-normal="">
                            {slope}
                        </td>
                    </tr>
                )}
                {result.shown && (
                    <tr data-section-mass-state="">
                        <td />
                        {SIDES.map((side) => (
                            <td key={side} className="pl-2 text-right opacity-70 whitespace-nowrap">
                                {sideState(result, side)}
                            </td>
                        ))}
                    </tr>
                )}
            </thead>
            <tbody>
                {rows.map(({c, i}) => (
                    <tr key={c.key} title={`${c.label}: ${objects(c.count)}`}>
                        <th scope="row" className="text-left font-normal">
                            <label className="flex items-center gap-1 whitespace-nowrap pointer-coarse:min-h-6">
                                <input
                                    type="checkbox"
                                    checked={c.included}
                                    onChange={(e) => setIncluded(c.key, e.target.checked)}
                                    title="Also in the mass overview"
                                    aria-label={`Include ${c.label}`}
                                />
                                <span className={c.included ? undefined : "opacity-40"}>{c.label}</span>
                            </label>
                        </th>
                        {SIDES.map((side) => (
                            <td key={side} className={`${NUM} ${c.included ? "" : "opacity-40"}`}>
                                {tonnes(sides[side].categories[i].mass)}
                            </td>
                        ))}
                    </tr>
                ))}
            </tbody>
            <tbody className={LINE}>
                <Row label="Total, t" title={`Cut by the plane: ${objects(sides.cut)}`} value={(s) => tonnes(sides[s].totalMass)} bold />
                <Row label="Weight, kN" title={`Mass × ${GRAVITY} m/s²`} value={(s) => kilonewtons(sides[s].totalMass)} />
                {["X", "Y", "Z"].map((axis, k) => (
                    <Row key={axis} label={`COG ${axis}, m`} title="Centre of gravity, in model coordinates" value={(s) => coordinate(sides[s].totalCog, k)} />
                ))}
            </tbody>
        </table>
    );
}

/** All that has to be said about the numbers, in one place below them. */
function Notes({result}: {result: SectionMassResult}) {
    const said = warnings(result);
    if (result.way !== "within" && said.length === 0) return null;
    return (
        <div data-section-mass-notes="">
            {result.way === "within" && (
                <>
                    <p>{notCountedText(result)}</p>
                    <p className="opacity-70">{allText(result)}</p>
                </>
            )}
            {said.map((text) => (
                <p key={text}>{text}</p>
            ))}
        </div>
    );
}

/** How long the button says what became of a copy. */
const COPY_ANSWER_MS = 1500;

function CopyButton({result, planeLabel}: {result: SectionMassResult; planeLabel: string}) {
    const [answer, setAnswer] = React.useState<string | null>(null);
    React.useEffect(() => {
        if (!answer) return;
        const timer = setTimeout(() => setAnswer(null), COPY_ANSWER_MS);
        return () => clearTimeout(timer);
    }, [answer]);
    const copy = async () => setAnswer((await writeToClipboard(sectionMassTable(result, planeLabel))) ? "Copied" : "Could not copy");
    return (
        <button type="button" className="self-start rounded-sm border border-[var(--ada-panel-border)] px-2 py-0.5 pointer-coarse:min-h-11" onClick={() => void copy()}>
            {answer ?? "Copy table"}
        </button>
    );
}

function Numbers({planeLabel}: {planeLabel: string}) {
    const result = useSectionMassStore((s) => s.result);
    const failed = useSectionMassStore((s) => s.failed);
    if (failed) return <p role="alert">The weights could not be worked out: {failed}</p>;
    if (!result) return <p className="italic">Working it out…</p>;
    // Of every category, ticked or not: with none ticked the ticks have to stay in reach.
    if (result.overview.categories.every((c) => c.count === 0)) {
        return (
            <>
                <p className="italic">{result.overview.scoped ? "Selection has no mass data." : "Nothing in the model has a mass."}</p>
                {warnings(result).map((text) => (
                    <p key={text}>{text}</p>
                ))}
            </>
        );
    }
    return (
        <>
            <Sides result={result} planeLabel={planeLabel} />
            <Notes result={result} />
            <CopyButton result={result} planeLabel={planeLabel} />
        </>
    );
}

export default function SectionMassDetails() {
    const label = useSectionStore(() => massPlane()?.label);
    const hasModel = useSectionBounds() !== null;
    return (
        <>
            <CountingWay />
            {!hasModel ? (
                <p className="italic">Load a model to see its weight on each side.</p>
            ) : label === undefined ? (
                <p className="italic">Choose a plane above.</p>
            ) : (
                <Numbers planeLabel={label} />
            )}
        </>
    );
}
