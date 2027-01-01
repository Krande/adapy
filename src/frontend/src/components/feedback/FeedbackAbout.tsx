import React, {useEffect, useId, useRef, useState} from "react";

import type {ShareConfig} from "@/services/api/feedback";
import {type ScopeOption, scopeFromUrlPart, scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {useSectionStore} from "@/state/sectionStore";
import {MODELS_MAX, leaveOut, modelLine, modelName, putModel, referredModels, sameModel, takeOut, whyNoView, type ModelChoice, type ModelRef} from "@/utils/feedback/modelChoice";
import {useOpenModels} from "@/utils/feedback/openModels";
import {knownSize, sharingOffered, shareState, tick, ticksLeft} from "@/utils/feedback/shareChoice";
import {whoAndHowLong} from "@/utils/feedback/shareWords";
import {planesInWords} from "@/utils/feedback/reportView";
import {formatBytes} from "@/utils/format";
import {captureEnv} from "@/utils/issueReport/collectReport";
import type {ViewFacts} from "@/utils/issueReport/viewFacts";
import {useWebGpuAdapter} from "@/viewport/adacpp/rendererModule";
import {onActiveViewportChange} from "@/viewport/api/viewportApi";

import {ACTION_CLASS, NOTE_CLASS} from "./feedbackStyles";
import {ShareBox, ShareNotes, useListedSizesOf} from "./ShareBox";
import {StoredFilePicker} from "./StoredFilePicker";

// Which models the item is about and how the view looks: one line, opened to change it. It follows
// what is open until the user changes it, and Send takes what it shows (`sendFeedback`).

const BUTTON = `${ACTION_CLASS} min-h-6 pointer-coarse:min-h-11`;

const scopeName = (part: string, available: readonly ScopeOption[]): string =>
    available.find((s) => scopeUrlPart(s) === part)?.name ?? scopeFromUrlPart(part).name;

const ENGINE: Record<string, string> = {webgpu: "WebGPU", "three.js": "standard"};

/** What every report says of the screen (`captureEnv`, as it is sent), read again when it may have changed. */
function useScreenFacts(): [string, string | null][] {
    const [, tick] = useState(0);
    useEffect(() => {
        const on = () => tick((n) => n + 1);
        window.addEventListener("resize", on);
        const offs = [onActiveViewportChange(on), useWebGpuAdapter.subscribe(on)];
        return () => {
            window.removeEventListener("resize", on);
            for (const off of offs) off();
        };
    }, []);
    const {renderer, gpu, viewport} = captureEnv() as ViewFacts & {viewport?: {width: number; height: number; dpr: number} | null};
    return [
        ["Engine", renderer ? ENGINE[renderer] : null],
        ["Graphics card", gpu ?? null],
        ["Pixel ratio", viewport ? String(Math.round(viewport.dpr * 100) / 100) : null],
        ["Window", viewport ? `${viewport.width} × ${viewport.height}` : null],
    ];
}

const Rows: React.FC<{rows: [string, string | null][]}> = ({rows}) => (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5">
        {rows.map(
            ([name, value]) =>
                value !== null && (
                    <React.Fragment key={name}>
                        <dt className="text-gray-400">{name}</dt>
                        <dd className="[overflow-wrap:anywhere]">{value}</dd>
                    </React.Fragment>
                ),
        )}
    </dl>
);

/** `why`: the view isn't sent, for this reason; null when it is. */
const ViewInWords: React.FC<{why: string | null; said?: boolean}> = ({why, said}) => {
    const planes = useSectionStore((s) => s.planes);
    const screen = useScreenFacts();
    return (
        <div className="space-y-1" data-feedback-view="">
            {why && !said && <p data-no-view="">The view isn&apos;t sent: {why}.</p>}
            {!why && (
                <Rows
                    rows={[
                        ["Camera", "where it stands now"],
                        ["Section planes", planesInWords(planes)],
                        ["Display settings", "edges, points, colours and light"],
                    ]}
                />
            )}
            <p className="text-gray-400">Sent with every report:</p>
            <Rows rows={screen} />
        </div>
    );
};

export interface FeedbackAboutProps {
    choice: ModelChoice | null;
    /** An image or a screen recording goes along: it may show what was taken out. */
    hasPictures: boolean;
    /** Whether copies can be shared, as the server says. */
    share?: ShareConfig;
    /** The models ticked to be shared. */
    shared?: readonly ModelRef[];
    onChange: (choice: ModelChoice | null, shared: readonly ModelRef[]) => void;
}

export const FeedbackAbout: React.FC<FeedbackAboutProps> = ({choice, hasPictures, share, shared = [], onChange}) => {
    const id = useId();
    const root = useRef<HTMLDivElement>(null);
    const open = useOpenModels();
    const available = useScopeStore((s) => s.available);
    const [unfolded, setUnfolded] = useState(false);
    /** The row a file is being picked for ("new": beside the others). */
    const [picking, setPicking] = useState<ModelRef | "new" | null>(null);
    const [said, setSaid] = useState("");
    const refs = referredModels(choice, open);
    useListedSizesOf(unfolded && sharingOffered(share) ? refs : []);
    const sharing = shareState(choice, open, shared, share);
    const named = Math.min(refs.length, MODELS_MAX);
    const line = `${modelLine(choice, open)}${!sharing.going.length ? "" : named === 1 ? ", shared" : sharing.going.length === named ? ", all shared" : `, ${sharing.going.length} shared`}`;
    const noView = whyNoView(choice, open);
    const isOut = choice !== null && (choice.leaveOut || choice.out.length > 0);

    // The button pressed is gone, or the picker is: the focus goes on to what is there now.
    const next = useRef<string | null>(null);
    useEffect(() => {
        if (!next.current) return;
        root.current?.querySelector<HTMLElement>(next.current)?.focus();
        next.current = null;
    });

    const change = (to: ModelChoice | null, focus: string, say: string, touched: readonly ModelRef[] = []) => {
        next.current = focus;
        setPicking(null);
        setSaid(say);
        onChange(to, ticksLeft(shared, to, touched));
    };
    const onTick = (ref: ModelRef, on: boolean) => {
        const to = tick(choice, open, shared, ref, on);
        setSaid(on ? `${modelName(ref)} will be shared` : `${modelName(ref)} won't be shared`);
        onChange(to.about, to.shared);
    };
    const onTakeOut = (ref: ModelRef, i: number) => {
        const to = takeOut(choice, open, ref);
        change(to, to.models.length ? `[data-take-out="${Math.min(i, to.models.length - 1)}"]` : "[data-add-file]", `${modelName(ref)} taken out`, [ref]);
    };
    const onPick = (by: ModelRef) => {
        const to = putModel(choice, open, picking === "new" ? null : picking, by);
        change(to, `[data-change-file="${to.models.findIndex((m) => sameModel(m, by))}"]`, `${modelName(by)} chosen`, picking === "new" || picking === null ? [by] : [picking, by]);
    };
    const closePicker = () => {
        const at = picking === "new" || picking === null ? -1 : refs.findIndex((m) => sameModel(m, picking));
        next.current = at < 0 ? "[data-add-file]" : `[data-change-file="${at}"]`;
        setPicking(null);
    };

    const whence = (ref: ModelRef): string => {
        if (ref.kind === "stored") return scopeName(ref.scope!, available);
        if (ref.kind === "builder") return "the model open in the builder";
        if (ref.kind === "other") return "not a stored file";
        const size = knownSize(ref);
        return `${size === null ? "" : `${formatBytes(size)}, `}from your computer, not stored on the server`;
    };

    const picker = <StoredFilePicker onPick={onPick} onClose={closePicker} />;

    return (
        <div ref={root} className="space-y-2 text-xs text-gray-300" data-feedback-about="">
            <button
                type="button"
                aria-expanded={unfolded}
                aria-controls={unfolded ? `${id}-body` : undefined}
                className="flex min-h-6 w-full items-center gap-1 rounded-sm text-left hover:text-gray-100 focus-visible:outline-2 focus-visible:outline-blue-400 pointer-coarse:min-h-11"
                onClick={() => {
                    setUnfolded(!unfolded);
                    setPicking(null);
                }}
                data-feedback-about-line=""
            >
                <span aria-hidden="true">{unfolded ? "▾" : "▸"}</span>
                <span className="min-w-0 [overflow-wrap:anywhere]">{line}</span>
            </button>
            {unfolded && (
                <div id={`${id}-body`} className="space-y-2 rounded-sm border border-gray-700 p-2" data-feedback-about-body="">
                    {choice?.leaveOut ? (
                        <>
                            <p>The model, the camera, the section planes and the display settings are not sent, and the captured lines don&apos;t name the model.</p>
                            <ViewInWords why={noView} said />
                            <button
                                type="button"
                                className={BUTTON}
                                data-put-back=""
                                onClick={() => change(null, "[data-leave-out]", "Model and view are sent again")}
                            >
                                Put model and view back
                            </button>
                        </>
                    ) : (
                        <>
                            {sharingOffered(share) && share.enabled && refs.some((r) => r.kind === "stored" || r.kind === "local") && (
                                <p id={`${id}-share`} className="text-gray-400" data-share-terms="">
                                    {whoAndHowLong(share)}
                                </p>
                            )}
                            {refs.length > 0 && (
                                <ul className="space-y-2" aria-label="Models">
                                    {refs.map((ref, i) => (
                                        <li key={`${ref.kind}|${ref.scope}|${ref.path}`} className="space-y-1" data-feedback-model={ref.kind}>
                                            <p>
                                                <span className="text-gray-100 [overflow-wrap:anywhere]">{ref.path}</span>
                                                <span className="text-gray-400"> · {whence(ref)}</span>
                                            </p>
                                            {sharingOffered(share) && i < MODELS_MAX && (
                                                <ShareBox model={ref} index={i} shared={shared} share={share} describedBy={`${id}-share`} onTick={(on) => onTick(ref, on)} />
                                            )}
                                            <div className="flex flex-wrap gap-2">
                                                <button
                                                    type="button"
                                                    className={BUTTON}
                                                    data-change-file={i}
                                                    aria-label={`Change file, ${modelName(ref)}`}
                                                    onClick={() => setPicking(ref)}
                                                >
                                                    Change file
                                                </button>
                                                <button
                                                    type="button"
                                                    className={BUTTON}
                                                    data-take-out={i}
                                                    aria-label={`Take out ${modelName(ref)}`}
                                                    onClick={() => onTakeOut(ref, i)}
                                                >
                                                    Take out
                                                </button>
                                            </div>
                                            {picking !== null && picking !== "new" && sameModel(picking, ref) && picker}
                                        </li>
                                    ))}
                                </ul>
                            )}
                            {refs.length > MODELS_MAX && <p>Only the first {MODELS_MAX} are sent.</p>}
                            {picking === "new" && picker}
                            <ViewInWords why={noView} />
                            <div className="flex flex-wrap gap-2">
                                <button type="button" className={BUTTON} data-add-file="" onClick={() => setPicking("new")}>
                                    {refs.length ? "Add a stored file" : "Choose a stored file"}
                                </button>
                                {choice && (
                                    <button type="button" className={BUTTON} data-follow="" onClick={() => change(null, "[data-leave-out]", "The models open now")}>
                                        Use what is open
                                    </button>
                                )}
                                <button
                                    type="button"
                                    className={BUTTON}
                                    data-leave-out=""
                                    onClick={() => change(leaveOut(choice, open), "[data-put-back]", "Model and view left out")}
                                >
                                    Leave out model and view
                                </button>
                            </div>
                        </>
                    )}
                </div>
            )}
            <ShareNotes
                state={sharing}
                onPicked={(ref, by) => {
                    const swap = (list: readonly ModelRef[]) => list.map((m) => (sameModel(m, ref) ? by : m));
                    onChange({models: swap(refs), out: choice?.out ?? [], leaveOut: false}, swap(shared));
                    setSaid(`${modelName(ref)} will be shared`);
                    next.current = "[data-feedback-about-line]";
                }}
                onUntick={(ref) => {
                    onTick(ref, false);
                    next.current = "[data-feedback-about-line]";
                }}
            />
            {isOut && hasPictures && (
                <p className={NOTE_CLASS} data-feedback-pictures="">
                    Pictures may still show what you took out.
                </p>
            )}
            <span role="status" className="sr-only">
                {said}
            </span>
        </div>
    );
};
