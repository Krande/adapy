import React from "react";

/** A value lookup's state beside the value box: loading, failed (its title says why), or an
 *  incomplete list -- instead of staying silent (assets/valueSuggestions.ts). */
const SuggestionStatus: React.FC<{loading: boolean; error: string | null; note: string | null}> = ({loading, error, note}) => {
    if (loading) {
        return (
            <span className="w-4 shrink-0 text-center text-[10px] text-gray-400" title="Loading value suggestions" data-suggestions-loading>
                …
            </span>
        );
    }
    if (error) {
        return (
            <span className="w-4 shrink-0 text-center text-[10px] text-red-300" title={`Value suggestions unavailable: ${error}`} data-suggestions-error>
                !
            </span>
        );
    }
    if (note) {
        return (
            <span className="w-4 shrink-0 text-center text-[10px] text-amber-300" title={note} data-suggestions-note>
                ~
            </span>
        );
    }
    return null;
};

export default SuggestionStatus;
