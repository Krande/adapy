import React, {useSyncExternalStore} from "react";

import {setCustomisablePanels, useCustomisablePanels, useCustomisablePanelsRequired} from "@/layout/customisable";
import {setUiFrozen, useUiFreezeOffered, useUiFrozen} from "@/layout/uiFreeze";
import {setCleanPanels, useCleanPanels} from "@/layout/cleanPanels";
import {setMarkingMenuOn, useServedMarkingMenu} from "@/layout/markingMenuState";
import {activeUiShellId, activeUiShellVersion, getUiShell, subscribeActiveUiShell} from "@/plugins/uiShells";

// The "Customisable panels" setting: the user's per UI, and not theirs at all in a
// UI that requires it (a composed shell such as the Desktop UI), where it is shown on and disabled.
const LayoutOptions: React.FC<{className?: string}> = ({className}) => {
    useSyncExternalStore(subscribeActiveUiShell, activeUiShellVersion, activeUiShellVersion);
    const on = useCustomisablePanels();
    const required = useCustomisablePanelsRequired();
    const label = getUiShell(activeUiShellId())?.label ?? "this";
    const marking = useServedMarkingMenu();
    const frozen = useUiFrozen();
    const freezeOffered = useUiFreezeOffered();
    const clean = useCleanPanels();
    return (
        <div className={`space-y-3 ${className ?? ""}`}>
            <label className={`flex items-start space-x-2 ${required ? "opacity-60" : ""}`} title={required ? `Always on in the ${label} UI` : undefined}>
                <input
                    type="checkbox"
                    className="mt-1"
                    checked={on}
                    disabled={required}
                    aria-describedby={required ? "customisable-panels-required" : undefined}
                    data-testid="customisable-panels"
                    onChange={() => setCustomisablePanels(!on)}
                />
                <span className="leading-tight">
                    Customisable panels
                    <span className="block text-xs text-gray-400">
                        Float panels in windows, dock and stack them beside the view, minimise them to the top bar.
                    </span>
                    {required && (
                        <span id="customisable-panels-required" className="block text-xs text-gray-400">
                            {`Always on in the ${label} UI: its docked layout is built on them.`}
                        </span>
                    )}
                </span>
            </label>
            <label className="flex items-start space-x-2">
                <input
                    type="checkbox"
                    className="mt-1"
                    checked={clean}
                    data-testid="clean-panels"
                    onChange={() => setCleanPanels(!clean)}
                />
                <span className="leading-tight">
                    Clean panels
                    <span className="block text-xs text-gray-400">
                        Panel headers show their title only. Right-click a header (or a tab) for float, dock, move, pop out, minimise and close; they are in Ctrl+K too.
                    </span>
                </span>
            </label>
            {freezeOffered && (
                <label className="flex items-start space-x-2">
                    <input
                        type="checkbox"
                        className="mt-1"
                        checked={frozen}
                        data-testid="ui-freeze"
                        onChange={() => setUiFrozen(!frozen)}
                    />
                    <span className="leading-tight">
                        Freeze layout
                        <span className="block text-xs text-gray-400">
                            Lock the arrangement: panels stay where they are (no floating, docking, moving or dragging). Tabs, dividers, close and reopen still work.
                        </span>
                    </span>
                </label>
            )}
            {marking.available && (
                <label className="flex items-start space-x-2">
                    <input
                        type="checkbox"
                        className="mt-1"
                        checked={marking.on}
                        data-testid="marking-menu"
                        onChange={() => setMarkingMenuOn(!marking.on)}
                    />
                    <span className="leading-tight">
                        Marking menu
                        <span className="block text-xs text-gray-400">
                            {"Hold the right mouse button over the 3D view (or press Shift+E) for a wheel of commands: flick towards one and let go. A quick right-click still opens the object's menu, and a right-drag still pans."}
                        </span>
                    </span>
                </label>
            )}
        </div>
    );
};

export default LayoutOptions;
