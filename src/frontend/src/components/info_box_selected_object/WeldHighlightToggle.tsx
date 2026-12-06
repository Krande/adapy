// "Highlight welds": a switch in the Selected Object panel, on a picked weld (its joint) and on each
// welded connection of a picked member, that draws the joint's welds in 3D as the Connections
// panel's Inspect tab draws a joint's -- each weld labelled with its type (and its symbol, name and
// throat, as Connections > Overlays has them) and the welds in the weld colour -- on a model that is
// merely open in the viewer. Every weld of the joint, not only the one picked; a selected weld keeps
// the selection's colour. Off, the welds look as they did.
//
// It is the joint shown with overlays of its own (`jointFocusStore.highlightWelds`), drawn by
// `utils/scene/jointFocusOverlay` through the viewport on screen, so either viewport draws it, and
// the joint is listed in Connections > Review with the rest of its switches. On for the page: it
// stays on while other objects are picked, until it is switched off or its model leaves the scene.

import React from "react";

import {areWeldsHighlighted, useJointFocusStore} from "@/state/jointFocusStore";
// What draws a shown joint's overlays: running before the first joint is shown.
import "@/utils/scene/jointFocusOverlay";

const WeldHighlightToggle: React.FC<{file: string; joint: string; welds: number}> = ({file, joint, welds}) => {
    const on = useJointFocusStore((s) => areWeldsHighlighted(s.joints, file, joint));
    const highlight = useJointFocusStore((s) => s.highlightWelds);
    return (
        <label
            className="inline-flex items-center gap-1.5 cursor-pointer select-none"
            title={`Draw the ${welds} weld${welds === 1 ? "" : "s"} of ${joint} labelled and in the weld colour, as the Connections panel's Inspect tab draws a joint`}
            data-weld-highlight={joint}
        >
            <input type="checkbox" checked={on} onChange={(e) => highlight(file, joint, e.target.checked)} />
            <span>Highlight welds</span>
        </label>
    );
};

export default WeldHighlightToggle;
