import {create} from "zustand";
import {persist} from "zustand/middleware";

import {simTabKey, type RememberedSimTab} from "@/components/simulation/simPanelTabs";
import {CORE_PANEL_IDS} from "@/layout/corePanelIds";
import {bringPhoneSheetForward, openBehindPhoneSheet} from "@/layout/phoneSheets";
import {useAnimationStore} from "./animationStore";
import {useFeaAnimationStore} from "./feaAnimationStore";

// The Simulation panel's last picked tab, kept outside the panel so it survives
// closing it and switching between docked, floating and window. Persisted.
interface SimPanelState {
    remembered: RememberedSimTab | null;
    remember: (tab: string, key: string) => void;
}

export const useSimPanelStore = create<SimPanelState>()(
    persist(
        (set) => ({
            remembered: null,
            remember: (tab, key) => set({remembered: {tab, key}}),
        }),
        {name: "ada-sim-panel-tab", partialize: (s) => ({remembered: s.remembered})},
    ),
);

/** Does the loaded scene have results the results tab can drive? */
export function sceneHasResults(): boolean {
    return useFeaAnimationStore.getState().sessionActive || useAnimationStore.getState().hasAnimation;
}

/** The key the current scene's tab pick is remembered under. */
export function currentSimTabKey(): string {
    return simTabKey(useFeaAnimationStore.getState().sourceName, sceneHasResults());
}

/** Open the Simulation panel on `tab`. `unasked`: it opens by itself, and on a phone goes behind the
 *  sheet the user is in (`@/layout/phoneSheets`). */
export function openSimulationPanel(tab: string, {unasked = false}: {unasked?: boolean} = {}): void {
    useSimPanelStore.getState().remember(tab, currentSimTabKey());
    const anim = useAnimationStore.getState();
    if (!unasked) bringPhoneSheetForward(CORE_PANEL_IDS.simulation);
    else if (!anim.isControlsVisible) openBehindPhoneSheet(CORE_PANEL_IDS.simulation);
    if (!anim.isControlsVisible) anim.setIsControlsVisible(true);
}
