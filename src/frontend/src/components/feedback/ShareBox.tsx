import React, {useEffect, useRef, useState} from "react";

import type {ShareConfig} from "@/services/api/feedback";
import {capabilities} from "@/services/capabilities";
import {modelName, type ModelRef} from "@/utils/feedback/modelChoice";
import {isTicked, keepFile, knownSize, sizeKey, useListedSizes, useSharedFiles, whyNotShared, type ShareState} from "@/utils/feedback/shareChoice";
import {sizeInWords} from "@/utils/feedback/shareWords";

import {ACTION_CLASS, ALERT_CLASS, NOTE_CLASS} from "./feedbackStyles";

// "Share this model with the developers": the box of one model, and what to know of the ticks where the
// boxes are folded away.

const BUTTON = `${ACTION_CLASS} min-h-6 pointer-coarse:min-h-11`;

/** Read the sizes of the stored ones of `refs` that aren't known, once per scope; the form shows them. */
export function useListedSizesOf(refs: readonly ModelRef[]): void {
    useListedSizes();
    useSharedFiles();
    const asked = useRef(new Set<string>());
    const scopes = [...new Set(refs.flatMap((r) => (r.kind === "stored" && r.scope && knownSize(r) === null ? [r.scope] : [])))].join("\n");
    useEffect(() => {
        for (const scope of scopes.split("\n")) {
            if (!scope || asked.current.has(scope)) continue;
            asked.current.add(scope);
            capabilities.files.listFiles(scope).then(
                (files) => useListedSizes.setState((s) => ({sizes: {...s.sizes, ...Object.fromEntries(files.map((f) => [sizeKey(scope, f.key), f.size]))}})),
                () => undefined, // the size is left out; the server checks it
            );
        }
    }, [scopes]);
}

export interface ShareBoxProps {
    model: ModelRef;
    index: number;
    shared: readonly ModelRef[];
    share: ShareConfig;
    describedBy: string;
    onTick: (on: boolean) => void;
}

export const ShareBox: React.FC<ShareBoxProps> = ({model, index, shared, share, describedBy, onTick}) => {
    const why = whyNotShared(model, shared, share, knownSize);
    const size = knownSize(model);
    const whyId = `${describedBy}-why-${index}`;
    return (
        <div className="space-y-0.5">
            <label className={`flex min-h-6 items-center gap-2 pointer-coarse:min-h-11 ${why ? "text-gray-400" : "cursor-pointer text-gray-100"}`}>
                <input
                    type="checkbox"
                    className="size-4 shrink-0"
                    checked={!why && isTicked(shared, model)}
                    disabled={!!why}
                    aria-describedby={why ? whyId : describedBy}
                    onChange={(e) => onTick(e.target.checked)}
                    data-share-model={index}
                />
                <span className="min-w-0 [overflow-wrap:anywhere]">
                    Share this model with the developers{" "}
                    <span className="text-gray-400">
                        ({modelName(model)}
                        {size === null ? "" : `, ${sizeInWords(size)}`})
                    </span>
                </span>
            </label>
            {why && (
                <p id={whyId} className="pl-6 text-gray-300" data-share-why="">
                    {why}
                </p>
            )}
        </div>
    );
};

/** Under the form's line, folded or not: what was ticked and can't be shared as it stands. */
export const ShareNotes: React.FC<{state: ShareState; onPicked: (ref: ModelRef, by: ModelRef) => void; onUntick: (ref: ModelRef) => void}> = ({state, onPicked, onUntick}) => (
    <>
        {state.toPick.map((ref) => (
            <PickAgain key={ref.path} model={ref} onPicked={(by) => onPicked(ref, by)} onUntick={() => onUntick(ref)} />
        ))}
        {state.refused.map(({ref, why}) => (
            <div key={`${ref.kind}|${ref.scope}|${ref.path}`} className={`space-y-1 ${NOTE_CLASS}`} data-share-refused="">
                <p className="[overflow-wrap:anywhere]">{`${modelName(ref)} won't be shared. ${why}`}</p>
                <button type="button" className={BUTTON} aria-label={`Don't share it, ${modelName(ref)}`} onClick={() => onUntick(ref)}>
                    {"Don't share it"}
                </button>
            </div>
        ))}
    </>
);

const PickAgain: React.FC<{model: ModelRef; onPicked: (by: ModelRef) => void; onUntick: () => void}> = ({model, onPicked, onUntick}) => {
    const input = useRef<HTMLInputElement>(null);
    const [problem, setProblem] = useState<string | null>(null);
    const name = modelName(model);
    const pick = (file: File | undefined) => {
        if (!file) return;
        if (file.name !== name) return setProblem(`That is another file, ${file.name}. Pick ${name}.`);
        keepFile(model, file);
        // (saved again since, maybe: its size is the one that is sent)
        onPicked({...model, claimed: {...model.claimed, size: file.size}});
    };
    return (
        <div className={`space-y-1 ${NOTE_CLASS}`} data-share-pick="">
            <p className="[overflow-wrap:anywhere]">{`To share ${name}, pick it again: the browser doesn't keep a file from your computer when the page is loaded again.`}</p>
            <div className="flex flex-wrap gap-2">
                <button type="button" className={BUTTON} aria-label={`Pick the file ${name}`} onClick={() => input.current?.click()}>
                    Pick the file
                </button>
                <button type="button" className={BUTTON} aria-label={`Don't share it, ${name}`} onClick={onUntick}>
                    {"Don't share it"}
                </button>
            </div>
            <input
                ref={input}
                type="file"
                hidden
                data-share-file=""
                onChange={(e) => {
                    pick(e.target.files?.[0]);
                    e.target.value = "";
                }}
            />
            {problem && (
                <p role="alert" className={`[overflow-wrap:anywhere] ${ALERT_CLASS}`}>
                    {problem}
                </p>
            )}
        </div>
    );
};
