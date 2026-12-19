import React from "react";

import {isMirroredWindow} from "@/layout/sceneActions";
import {sceneExtentsHost, sceneExtentsUnavailable, toggleSceneExtents, useSceneExtentsStore} from "@/state/sceneExtentsStore";

// Scene extents: detects the body of the model and hides the geometry stray from it, so fit-to-view
// and navigation stay on the real model. Edit puts the box gizmo on the extents (S resizes a face,
// G moves, X / Y / Z lock an axis, Enter / Escape end).

const SceneExtentsSection: React.FC = () => {
    const {enabled, box, stray, total, editing} = useSceneExtentsStore();
    if (isMirroredWindow()) return <p className="p-1 text-xs italic text-gray-400">Use the main window.</p>;
    const reason = sceneExtentsUnavailable();
    const btn = "rounded-sm bg-blue-600 px-2 py-1 text-white disabled:opacity-50";
    return (
        <div className="space-y-1 p-1 text-xs">
            <div className="flex items-center gap-1.5">
                <button type="button" className={btn} disabled={!!reason} title={reason ?? "Find the model's body and hide the stray geometry"} onClick={() => sceneExtentsHost()?.detect()}>
                    Detect
                </button>
                <button type="button" className={btn} disabled={!!reason} title={reason ?? "Resize or move the extents box with the gizmo"} onClick={() => (editing ? sceneExtentsHost()?.stopEditing() : sceneExtentsHost()?.edit())}>
                    {editing ? "Done" : "Edit"}
                </button>
                <button type="button" className="rounded-sm px-2 py-1 hover:bg-gray-500/40 disabled:opacity-50" disabled={!!reason || (!enabled && !box)} title={enabled ? "Show everything again" : "Apply the extents"} onClick={toggleSceneExtents}>
                    {enabled ? "Off" : "On"}
                </button>
            </div>
            <p className="text-gray-400">
                {reason ?? (enabled ? `${stray} stray of ${total} hidden` : "Off")}
            </p>
        </div>
    );
};

export default SceneExtentsSection;
