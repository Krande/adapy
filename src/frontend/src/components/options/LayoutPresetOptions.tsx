import React, {useSyncExternalStore} from "react";

import {LAYOUT_PRESETS, addressPreset, setStoredPreset, startupPreset, storedPreset, subscribeStoredPreset, type PresetChoice} from "@/layout/presets/presetFlag";
import {useRailStore} from "@/layout/presets/minimal/railStore";
import {layoutChoiceApplies, minimalServed} from "@/layout/presets/minimal/served";
import {activeUiShellVersion, subscribeActiveUiShell} from "@/plugins/uiShells";
import {useIsMobile} from "@/utils/useIsMobile";

/**
 * The "Layout" choice of core's own UI, and with the Minimal one its tool rail's switch. A page keeps
 * the layout it was opened with: the 3D view is built inside it, and swapping it would tear the view
 * and its models down, so the choice says that it needs a reload and offers one. Nothing in a
 * composed UI shell, which has a layout of its own.
 */
const LayoutPresetOptions: React.FC<{className?: string}> = ({className}) => {
    useSyncExternalStore(subscribeActiveUiShell, activeUiShellVersion, activeUiShellVersion);
    const chosen = useSyncExternalStore(subscribeStoredPreset, storedPreset, storedPreset);
    const railHidden = useRailStore((s) => s.hidden);
    const phone = useIsMobile();
    if (!layoutChoiceApplies()) return null;
    const fromAddress = addressPreset();
    return (
        <div className={`space-y-2 ${className ?? ""}`}>
            <label className="block text-sm">
                <span className="block mb-1">Layout</span>
                <select
                    className="w-full bg-gray-700 text-white rounded-sm px-2 py-1"
                    value={chosen}
                    data-testid="layout-preset"
                    data-option="layout-preset"
                    onChange={(e) => setStoredPreset(e.target.value as PresetChoice)}
                >
                    {LAYOUT_PRESETS.map((c) => (
                        <option key={c.value} value={c.value}>
                            {c.label}
                        </option>
                    ))}
                </select>
            </label>
            {fromAddress ? (
                <p className="text-xs text-gray-400" data-testid="layout-preset-address">
                    {`This page's address asks for a layout (?preset=${fromAddress}), which comes before this choice. The choice applies to pages opened without it.`}
                </p>
            ) : chosen !== startupPreset() ? (
                <div className="flex items-start gap-2" role="status" data-testid="layout-preset-pending">
                    <p className="flex-1 text-xs text-gray-400">Applies after a reload. The stored file in the address opens again; other loaded models only if session restore reopens them.</p>
                    <button
                        type="button"
                        className="shrink-0 bg-gray-700 hover:bg-gray-600 text-white text-sm py-1 px-2 rounded-sm"
                        data-testid="layout-preset-reload"
                        onClick={() => window.location.reload()}
                    >
                        Reload now
                    </button>
                </div>
            ) : null}
            {minimalServed() && !phone && (
                <label className="flex items-center space-x-2">
                    <input
                        type="checkbox"
                        checked={!railHidden}
                        data-testid="layout-preset-rail"
                        onChange={() => useRailStore.getState().setRailHidden(!railHidden)}
                    />
                    <span>Show the tool rail</span>
                </label>
            )}
        </div>
    );
};

export default LayoutPresetOptions;
