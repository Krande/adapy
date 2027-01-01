import React, {useEffect, useId, useState} from "react";

import {ApiError, detailText} from "@/services/api/client";
import {feedbackApi, type ShareSettings} from "@/services/api/feedback";
import {sizeInWords} from "@/utils/feedback/shareWords";

// Admin > Issues, beside the Feedback switch: whether users can share a copy of a model with the admins, how
// large the files of one report and all copies may be, and how much room they take now.

const GIB = 1024 ** 3;
type Change = Partial<Pick<ShareSettings, "enabled" | "max_bytes" | "total_bytes">>;

const inGb = (bytes: number) => String(Math.round((bytes / GIB) * 1000) / 1000);
/** The bytes of what was typed as GB, or null when it is no size. */
export function gbToBytes(text: string): number | null {
    const n = Number(text.trim().replace(",", "."));
    return text.trim() && Number.isFinite(n) && n > 0 ? Math.max(1, Math.round(n * GIB)) : null;
}

const FIELD = "w-24 rounded-sm border border-gray-600 bg-gray-900 px-2 py-1 text-gray-100 min-h-6 pointer-coarse:min-h-11";

export const ShareSettingsView: React.FC<{settings: ShareSettings; busy: boolean; error: string | null; onChange: (change: Change) => void}> = ({settings, busy, error, onChange}) => {
    const id = useId();
    const [one, setOne] = useState(inGb(settings.max_bytes));
    const [all, setAll] = useState(inGb(settings.total_bytes));
    useEffect(() => setOne(inGb(settings.max_bytes)), [settings.max_bytes]);
    useEffect(() => setAll(inGb(settings.total_bytes)), [settings.total_bytes]);
    const [max, total] = [gbToBytes(one), gbToBytes(all)];
    const wrong =
        max === null || total === null
            ? "Write each limit as a number of GB, more than 0."
            : max > settings.max_bytes_limit
              ? `One report can have ${sizeInWords(settings.max_bytes_limit)} at most.`
              : null;
    const change: Change = {
        ...(one !== inGb(settings.max_bytes) && max !== null ? {max_bytes: max} : {}),
        ...(all !== inGb(settings.total_bytes) && total !== null ? {total_bytes: total} : {}),
    };
    const changed = one !== inGb(settings.max_bytes) || all !== inGb(settings.total_bytes);
    return (
        <div className="space-y-2 rounded-sm border border-gray-700 p-3" data-share-settings="">
            <div className="flex items-center gap-3">
                <h3 id={`${id}-title`} className="text-sm font-semibold text-gray-100">
                    Sharing models with a report
                </h3>
                <label className="ml-auto flex min-h-6 items-center gap-2 text-xs text-gray-200 pointer-coarse:min-h-11">
                    <input
                        type="checkbox"
                        checked={settings.enabled}
                        disabled={busy}
                        aria-labelledby={`${id}-title`}
                        onChange={(e) => onChange({enabled: e.target.checked})}
                        data-share-switch=""
                    />
                    {settings.enabled ? "On" : "Off"}
                </label>
            </div>
            <p className="text-xs text-gray-400">
                Lets a user who sends feedback share copies of its models with the administrators, for that report only. Every opening is recorded, and the user can stop
                sharing at any time, which deletes the copy.
            </p>
            <form
                className="flex flex-wrap items-end gap-3 text-xs text-gray-200"
                onSubmit={(e) => {
                    e.preventDefault();
                    if (!wrong && changed) onChange(change);
                }}
            >
                <label className="space-y-1">
                    <span className="block">One report, GB</span>
                    <input className={FIELD} inputMode="decimal" value={one} aria-describedby={wrong ? `${id}-wrong` : undefined} onChange={(e) => setOne(e.target.value)} data-share-max="" />
                </label>
                <label className="space-y-1">
                    <span className="block">All copies, GB</span>
                    <input className={FIELD} inputMode="decimal" value={all} aria-describedby={wrong ? `${id}-wrong` : undefined} onChange={(e) => setAll(e.target.value)} data-share-total="" />
                </label>
                <button
                    type="submit"
                    className="min-h-6 rounded-sm bg-blue-700 px-3 py-1 text-white hover:bg-blue-600 disabled:bg-gray-700 disabled:text-gray-300 pointer-coarse:min-h-11"
                    disabled={busy || !changed || wrong !== null}
                >
                    Save limits
                </button>
            </form>
            {wrong && (
                <p id={`${id}-wrong`} role="alert" className="text-xs text-amber-300">
                    {wrong}
                </p>
            )}
            <p className="text-xs text-gray-300" data-share-used="">
                {`${sizeInWords(settings.used_bytes)} of ${sizeInWords(settings.total_bytes)} used. A lower limit deletes nothing that is shared already.`}
            </p>
            {error && (
                <p className="text-xs text-red-400" role="alert">
                    {error}
                </p>
            )}
        </div>
    );
};

const inWords = (err: unknown): string => (err instanceof ApiError && detailText(err.detail ?? "")) || (err instanceof Error ? err.message : String(err));

const ShareSettingsSection: React.FC = () => {
    const [settings, setSettings] = useState<ShareSettings | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    useEffect(() => {
        feedbackApi
            .adminShareSettings()
            .then(setSettings)
            .catch((err) => setError(inWords(err)));
    }, []);
    if (!settings) return error ? <p className="px-4 text-xs text-red-400">{error}</p> : null;
    const change = (to: Change) => {
        setBusy(true);
        setError(null);
        feedbackApi
            .adminSetShare(to)
            .then(setSettings)
            .catch((err) => setError(inWords(err)))
            .finally(() => setBusy(false));
    };
    return <ShareSettingsView settings={settings} busy={busy} error={error} onChange={change} />;
};

export default ShareSettingsSection;
