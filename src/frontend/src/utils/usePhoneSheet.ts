import React from "react";

import {enterPhoneSheet, isPanelBehindPhoneSheet, isPhoneSheetAway, phoneSheets, subscribePhoneSheets, type PhoneSheet} from "@/layout/phoneSheets";
import type {PanelId} from "@/layout/panel";

/**
 * Counts a sheet among a phone's open ones while `open` (`@/layout/phoneSheets`), and answers whether
 * it is put away behind another: its owner then draws it invisible, and keeps it mounted.
 */
export function usePhoneSheet(panelId: PanelId, open: boolean): {away: boolean} {
    const sheet = React.useMemo<PhoneSheet>(() => ({panelId}), [panelId]);
    // Before paint: a sheet that opens never shows together with the one it puts away.
    React.useLayoutEffect(() => (open ? enterPhoneSheet(sheet) : undefined), [sheet, open]);
    const away = React.useSyncExternalStore(subscribePhoneSheets, () => isPhoneSheetAway(sheet), () => false);
    return {away};
}

/** Asks whether a panel is open in a sheet that is put away; re-renders as the sheets change. */
export function usePanelsBehindPhoneSheet(): (id: PanelId) => boolean {
    React.useSyncExternalStore(subscribePhoneSheets, phoneSheets, phoneSheets);
    return isPanelBehindPhoneSheet;
}
