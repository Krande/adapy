// The weight on each side of the active section plane: whether it is on, how what the plane cuts is counted,
// and the numbers. This is the small part, there from the start; what works the numbers out is
// `./sectionMassSession`, loaded when it is first switched on.
//
// None of it is remembered: a session starts with it off, and split, as the overview's own switch starts off.

import {create} from "zustand";

import {useSectionStore, type SectionPlane} from "@/state/sectionStore";
import type {MassSides} from "@/utils/scene/massSweep";
import type {MassCategoryKey, MassTakeoffResult, Vec3} from "@/utils/scene/massTakeoff";

/** How what the plane cuts is counted: "precise" splits it at the plane; "within" leaves it out of both
 *  sides, on a line of its own; "partly" counts it whole on the side `partlySide` names. */
export type SectionMassWay = "precise" | "within" | "partly";

export interface SectionMassResult {
    planeId: string;
    /** The plane's upper direction, and where the plane is along it in model coordinates. */
    upper: Vec3;
    position: number;
    /** The side the section leaves on screen; null while the plane is off and cuts nothing away. */
    shown: "above" | "below" | null;
    /** How many other planes cut the model now; they are not looked at. */
    otherPlanes: number;
    way: SectionMassWay;
    partlySide: "upper" | "lower";
    sides: MassSides;
    /** The mass overview: what the two sides, and what is not counted, add up to. */
    overview: MassTakeoffResult;
    /** The categories the whole model has a mass in, whatever is selected or ticked. */
    present: readonly MassCategoryKey[];
    /** Drawn objects in scope that have no mass, and so are in none of the numbers. */
    withoutMass: number;
}

interface SectionMassState {
    enabled: boolean;
    way: SectionMassWay;
    partlySide: "upper" | "lower";
    /** Null while it is off, while no plane is active (`massPlane`) and while no model is on screen. */
    result: SectionMassResult | null;
    /** Why there are no numbers though there should be, in the words of what went wrong. */
    failed: string | null;
    setEnabled(on: boolean): void;
    setWay(way: SectionMassWay): void;
    setPartlySide(side: "upper" | "lower"): void;
}

/** Ends what `setEnabled(true)` started. */
let stop: (() => void) | null = null;

export const useSectionMassStore = create<SectionMassState>((set, get) => ({
    enabled: false,
    way: "precise",
    partlySide: "upper",
    result: null,
    failed: null,
    setEnabled: (enabled) => {
        if (enabled === get().enabled) return;
        set({enabled, result: null, failed: null});
        if (enabled) {
            void start();
        } else {
            stop?.();
            stop = null;
        }
    },
    setWay: (way) => set({way}),
    setPartlySide: (partlySide) => set({partlySide}),
}));

async function start(): Promise<void> {
    try {
        const {startSectionMass} = await import("./sectionMassSession");
        // Switched off, or off and on again, while it was loading.
        if (useSectionMassStore.getState().enabled && !stop) stop = startSectionMass();
    } catch (e) {
        console.error("section mass: could not be loaded", e);
        if (useSectionMassStore.getState().enabled) useSectionMassStore.setState({failed: e instanceof Error ? e.message : String(e)});
    }
}

/** The plane that counts: the active one, on or off. Undefined when none is. */
export function massPlane(): SectionPlane | undefined {
    const {planes, activeId} = useSectionStore.getState();
    return planes.find((p) => p.id === activeId);
}
