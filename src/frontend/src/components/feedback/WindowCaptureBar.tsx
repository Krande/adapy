import React from "react";

import {cancelWindowCapture, takeWindowPicture} from "@/utils/feedback/windowCapture";
import {useWindowCapture} from "@/utils/feedback/windowCaptureState";

// While the Feedback panel's "Capture window" waits for the moment: a small bar at the foot of the viewer, clear of the top bar. It
// leaves the screen before the picture is taken.

/** Time to open a menu that closes when something else is pressed. */
export const CAPTURE_DELAY_S = 5;

const BUTTON = "rounded-full px-2 py-0.5 text-white focus-visible:outline-2 focus-visible:outline-blue-400";

export const WindowCaptureBar: React.FC = () => {
    const {active, countdown, taking} = useWindowCapture();
    if (!active || taking) return null;
    const counting = countdown !== null;
    return (
        <div
            className="fixed bottom-4 left-1/2 z-[66] flex max-w-[95vw] -translate-x-1/2 flex-wrap items-center justify-center gap-2 rounded-2xl bg-gray-900/95 px-3 py-1.5 text-xs text-gray-100 shadow-lg ring-1 ring-sky-600"
            data-feedback-window-bar=""
        >
            <span role="status">{counting ? `Picture in ${countdown} s. Open what you want to show.` : "Open the menu or panel you want to show."}</span>
            {!counting && (
                <>
                    <button type="button" className={`${BUTTON} bg-sky-700 hover:bg-sky-600`} onClick={() => takeWindowPicture()}>
                        Take picture
                    </button>
                    <button
                        type="button"
                        className={`${BUTTON} bg-gray-700 hover:bg-gray-600`}
                        title="For a menu that closes when you press something else"
                        onClick={() => takeWindowPicture(CAPTURE_DELAY_S)}
                    >
                        In {CAPTURE_DELAY_S} seconds
                    </button>
                </>
            )}
            <button type="button" className={`${BUTTON} bg-gray-700 hover:bg-gray-600`} onClick={cancelWindowCapture}>
                Cancel
            </button>
        </div>
    );
};
