import React, {useEffect, useId, useMemo, useRef, useState} from "react";

import type {FileEntry} from "@/services/api/types/common";
import {capabilities} from "@/services/capabilities";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import type {ModelRef} from "@/utils/feedback/modelChoice";
import {canOpenInScene} from "@/utils/scene/fileKinds";

import {ACTION_CLASS, ALERT_CLASS, FEEDBACK_FIELD_CLASS} from "./feedbackStyles";

// Picks a stored file from the scopes the user can open: a scope, a search field, and what matches.

/** The rows shown at most: the search narrows it down. */
const SHOWN = 50;

type Listing = {scope: string; files: FileEntry[] | null; failed: boolean};

/** The files of `files` a viewer opens whose path has every word of `search` in it. */
export function matchingFiles<T extends {key: string}>(files: readonly T[], search: string): T[] {
    const words = search.toLowerCase().split(/\s+/).filter(Boolean);
    return files.filter((f) => canOpenInScene(f.key) && words.every((w) => f.key.toLowerCase().includes(w)));
}

export const StoredFilePicker: React.FC<{onPick: (ref: ModelRef) => void; onClose: () => void}> = ({onPick, onClose}) => {
    const id = useId();
    const {current, available} = useScopeStore();
    const [scope, setScope] = useState(() => scopeUrlPart(current));
    const [search, setSearch] = useState("");
    const [listing, setListing] = useState<Listing>({scope, files: null, failed: false});
    const searchField = useRef<HTMLInputElement>(null);

    useEffect(() => searchField.current?.focus(), []);
    useEffect(() => {
        let live = true;
        setListing({scope, files: null, failed: false});
        capabilities.files.listFiles(scope).then(
            (files) => live && setListing({scope, files, failed: false}),
            () => live && setListing({scope, files: null, failed: true}),
        );
        return () => {
            live = false;
        };
    }, [scope]);

    const found = useMemo(() => matchingFiles(listing.files ?? [], search), [listing.files, search]);
    const state = listing.failed
        ? null
        : !listing.files
          ? "Loading…"
          : !found.length
            ? "No file found."
            : found.length > SHOWN
              ? `${found.length} files, the first ${SHOWN} shown.`
              : `${found.length} ${found.length === 1 ? "file" : "files"}`;

    return (
        <div
            role="group"
            aria-label="Pick a stored file"
            className="space-y-2 rounded-sm bg-gray-900 p-2"
            data-feedback-picker=""
            onKeyDown={(e) => {
                if (e.key !== "Escape") return;
                // The picker's, not the dialog's.
                e.preventDefault();
                e.stopPropagation();
                onClose();
            }}
        >
            <div className="flex flex-wrap gap-2">
                <label className="min-w-0 flex-1 basis-32">
                    Where
                    <select
                        className={`${FEEDBACK_FIELD_CLASS} pointer-coarse:min-h-11`}
                        value={scope}
                        onChange={(e) => setScope(e.target.value)}
                        data-picker-scope=""
                    >
                        {available.map((s) => (
                            <option key={scopeUrlPart(s)} value={scopeUrlPart(s)}>
                                {s.name}
                            </option>
                        ))}
                    </select>
                </label>
                <label className="min-w-0 flex-1 basis-40">
                    Search
                    <input
                        ref={searchField}
                        type="search"
                        className={`${FEEDBACK_FIELD_CLASS} pointer-coarse:min-h-11`}
                        value={search}
                        aria-describedby={`${id}-state`}
                        onChange={(e) => setSearch(e.target.value)}
                        data-picker-search=""
                    />
                </label>
            </div>
            <p id={`${id}-state`} role="status" className="text-gray-400">
                {state}
            </p>
            {listing.failed && (
                <p role="alert" className={ALERT_CLASS}>
                    The files could not be listed.
                </p>
            )}
            {found.length > 0 && (
                <ul className="scrollbar max-h-48 overflow-y-auto" aria-label="Stored files">
                    {found.slice(0, SHOWN).map((f) => (
                        <li key={f.key}>
                            <button
                                type="button"
                                className="min-h-6 w-full rounded-sm px-1 py-1 text-left text-gray-100 [overflow-wrap:anywhere] hover:bg-gray-700 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-blue-400 pointer-coarse:min-h-11"
                                data-picker-file=""
                                onClick={() => onPick({kind: "stored", path: f.key, scope: listing.scope, claimed: {size: f.size}})}
                            >
                                {f.key}
                            </button>
                        </li>
                    ))}
                </ul>
            )}
            <button type="button" className={`${ACTION_CLASS} min-h-6 pointer-coarse:min-h-11`} onClick={onClose} data-picker-cancel="">
                Cancel
            </button>
        </div>
    );
};
