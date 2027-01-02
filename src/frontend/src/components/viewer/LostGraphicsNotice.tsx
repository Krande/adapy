import React from "react";

import type {GraphicsState} from "./sceneHelpers/watchGraphicsContext";

/** Over an empty view: the browser's 3D graphics stopped. With a reload to offer once they stay away. It can be
 *  closed until they stop the next time. */
const LostGraphicsNotice: React.FC<{state: GraphicsState}> = ({state}) => {
    const [closed, setClosed] = React.useState(false);
    const running = state === "running";
    React.useEffect(() => {
        if (running) setClosed(false);
    }, [running]);
    const shown = !running && !closed;
    return (
        // The region is always there: a screen reader announces what changes in one it knows already.
        // At the top, clear of the toolbars and of the opening card in the middle of an empty view.
        <div role="status" className="absolute inset-0 z-20 flex items-start justify-center px-4 pt-16 pointer-events-none">
            {shown && (
                <div
                    data-testid="lost-graphics"
                    className="pointer-events-auto relative w-full max-w-sm bg-gray-800 text-gray-100 rounded-sm shadow-lg border border-gray-700 px-4 py-3 pr-12 text-sm"
                >
                    <p>
                        {state === "lost"
                            ? "The browser's 3D graphics stopped, so the view is empty. It should be back in a moment."
                            : "The browser's 3D graphics stopped and have not come back. Reload the page to see the view again."}
                    </p>
                    {state === "overdue" && (
                        <button
                            type="button"
                            className="mt-3 min-h-11 px-4 rounded-sm bg-blue-600 hover:bg-blue-500 text-white"
                            onClick={() => window.location.reload()}
                        >
                            Reload page
                        </button>
                    )}
                    <button
                        type="button"
                        aria-label="Dismiss"
                        className="absolute right-0 top-0 h-11 w-11 text-gray-400 hover:text-gray-200"
                        onClick={() => setClosed(true)}
                    >
                        ×
                    </button>
                </div>
            )}
        </div>
    );
};

export default LostGraphicsNotice;
