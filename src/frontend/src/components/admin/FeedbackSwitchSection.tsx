import React, {useCallback, useEffect, useState} from "react";

import {feedbackApi, type FeedbackAdminSettings} from "@/services/api/feedback";

import ShareSettingsSection from "./ShareSettingsSection";

// Admin > Issues: the Feedback button's switch. Users see the button only when it is on AND the
// issue target above is ready (kind, repository and a token present): the panel's items are posted
// there, by the server.

export const FeedbackSwitchView: React.FC<{settings: FeedbackAdminSettings; busy: boolean; error: string | null; onToggle: (on: boolean) => void}> = ({
    settings,
    busy,
    error,
    onToggle,
}) => {
    const t = settings.target;
    return (
        <div className="space-y-2 rounded-sm border border-gray-700 p-3" data-feedback-switch="">
            <div className="flex items-center gap-3">
                <h3 className="text-sm font-semibold text-gray-100">Feedback button</h3>
                <label className="ml-auto flex items-center gap-2 text-xs text-gray-200">
                    <input type="checkbox" checked={settings.enabled} disabled={busy} onChange={(e) => onToggle(e.target.checked)} />
                    {settings.enabled ? "On" : "Off"}
                </label>
            </div>
            <p className="text-xs text-gray-400">
                Lets every signed-in user send feedback (bug, feature request, question, performance, docs / UX) from the status bar and Help menu,
                and follow its status. Items are stored in Admin › Reports; images, recordings and traces stay on this server.
            </p>
            <p className="text-xs text-gray-300" data-feedback-target="">
                Posts to:{" "}
                {t.kind === "disabled" || !t.repo ? (
                    <span className="text-amber-300">no issue target configured</span>
                ) : (
                    <>
                        <span className="font-mono">{t.repo}</span> on {t.kind}
                        {!t.ready && <span className="text-amber-300"> (not ready: its token env var is unset)</span>}
                    </>
                )}
                {t.ready && (
                    <span className="text-gray-400">
                        {" "}
                        · {settings.notes_to_tracker ? "private repository: titles and notes are posted" : "not known to be private: only titles are posted"}
                    </span>
                )}
            </p>
            <p className={`text-xs ${settings.offered ? "text-emerald-300" : "text-gray-500"}`}>
                {settings.offered ? "Users see the Feedback button." : "Users don't see the Feedback button."}
            </p>
            {error && (
                <p className="text-xs text-red-400" role="alert">
                    {error}
                </p>
            )}
        </div>
    );
};

const FeedbackSwitchSection: React.FC = () => {
    const [settings, setSettings] = useState<FeedbackAdminSettings | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const load = useCallback(() => {
        feedbackApi
            .adminSettings()
            .then(setSettings)
            .catch((e) => setError((e as Error).message));
    }, []);
    useEffect(load, [load]);
    if (!settings) return error ? <p className="px-4 text-xs text-red-400">{error}</p> : null;
    const toggle = (on: boolean) => {
        setBusy(true);
        setError(null);
        feedbackApi
            .adminSetEnabled(on)
            .then(setSettings)
            .catch((e) => setError((e as Error).message))
            .finally(() => setBusy(false));
    };
    return (
        <div className="space-y-3">
            <FeedbackSwitchView settings={settings} busy={busy} error={error} onToggle={toggle} />
            <ShareSettingsSection />
        </div>
    );
};

export default FeedbackSwitchSection;
