// The orientation gizmo of the three.js-free viewport: the world's axes as the camera sees them, in the
// corner where the three.js viewport has its own. Clicking an axis end looks at the model from there.
import React from "react";

import type {NativeScene} from "./nativeScene";
import {axisEnds, type AxisEnd} from "./orientationGizmo";

/** As the three.js viewport's gizmo: X red, Y green, Z blue. */
const COLOURS = ["#e5484d", "#7ac231", "#2f8fe8"] as const;
const SIZE = 112;
const REACH = 38;
const DOT = 10;

export const NativeOrientationGizmo: React.FC<{scene: NativeScene}> = ({scene}) => {
    const [ends, setEnds] = React.useState<AxisEnd[]>([]);
    React.useEffect(() => {
        // Quantized last-seen camera basis (right, up, back) so a pan or zoom triggers zero React
        // renders and zero temporary string/array allocations per frame.
        let hasLast = false;
        const last = new Int32Array(9);
        const read = () => {
            const {right, up, back} = scene.cameraAxes();
            const q0 = Math.round(right[0] * 1000), q1 = Math.round(right[1] * 1000), q2 = Math.round(right[2] * 1000);
            const q3 = Math.round(up[0] * 1000), q4 = Math.round(up[1] * 1000), q5 = Math.round(up[2] * 1000);
            const q6 = Math.round(back[0] * 1000), q7 = Math.round(back[1] * 1000), q8 = Math.round(back[2] * 1000);
            if (
                hasLast &&
                last[0] === q0 && last[1] === q1 && last[2] === q2 &&
                last[3] === q3 && last[4] === q4 && last[5] === q5 &&
                last[6] === q6 && last[7] === q7 && last[8] === q8
            ) {
                return;
            }
            hasLast = true;
            last[0] = q0; last[1] = q1; last[2] = q2;
            last[3] = q3; last[4] = q4; last[5] = q5;
            last[6] = q6; last[7] = q7; last[8] = q8;
            setEnds(axisEnds(right, up, back));
        };
        read();
        scene.onFrame.add(read);
        return () => void scene.onFrame.delete(read);
    }, [scene]);

    const centre = SIZE / 2;
    return (
        <svg
            width={SIZE} height={SIZE} viewBox={`0 0 ${SIZE} ${SIZE}`} role="group" aria-label="View orientation"
            className="absolute right-3 bottom-3 z-10 select-none" data-native-orientation-gizmo="true" data-view-bottom-overlay=""
        >
            {ends.filter((e) => e.positive).map((e) => (
                <line key={`l${e.label}`} x1={centre} y1={centre} x2={centre + e.x * REACH} y2={centre + e.y * REACH} stroke={COLOURS[e.axis]} strokeWidth={2}/>
            ))}
            {ends.map((e) => (
                <g
                    key={e.label} role="button" aria-label={`View from ${e.label}`} style={{cursor: "pointer"}}
                    // The viewport's input surface is under the gizmo: the press must not start a camera drag.
                    onPointerDown={(ev) => ev.stopPropagation()}
                    onClick={() => scene.viewFrom(e.direction)}
                >
                    <circle cx={centre + e.x * REACH} cy={centre + e.y * REACH} r={DOT} fill={COLOURS[e.axis]} fillOpacity={e.positive ? 1 : 0.45}/>
                    <text x={centre + e.x * REACH} y={centre + e.y * REACH + 3.5} textAnchor="middle" fontSize={9} fontWeight={700} fill="#111">{e.label}</text>
                </g>
            ))}
        </svg>
    );
};
