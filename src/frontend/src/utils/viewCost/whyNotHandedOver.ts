// Whether the other viewport would show what this one shows, once it has loaded the same models: what is measured in
// two views has to be one picture, and what a switch would lose is not put at risk for a measurement.
import {loadedModelJournal} from "@/components/viewer/sceneHelpers/loadedModelJournal";
import {useColorByStore} from "@/state/colorByStore";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {useModelState} from "@/state/modelState";
import {playbackClock} from "@/state/playbackClock";
import {modelsReadableAgain} from "@/utils/scene/modelsReadable";
import {posesLostBySwitch} from "@/viewport/api/modelPose";
import {sceneOverlays} from "@/viewport/api/overlayManager";
import type {ViewportApi} from "@/viewport/api/viewportApi";
import type {ViewMeasurer} from "@/viewport/api/viewMeasurer";

/** What the switch would lose, the rest of a sentence for the user, or null. */
export async function lostBySwitch(viewport: ViewportApi, measurer: ViewMeasurer): Promise<string | null> {
    const fea = useFeaAnimationStore.getState();
    if (fea.sessionActive || fea.resultLayer) return "an analysis result can't be handed over to it";
    // Any source, a plugin's too: how it paints is its own, and it would not paint again there.
    if (useColorByStore.getState().activeId !== null) return "\"Colour by\" is on, and its colours can't be handed over to it";
    const lost = measurer.lostBySwitch();
    if (lost) return lost;
    if (sceneOverlays.lostOnReload()) return "objects are highlighted, faded or annotated, and wouldn't be there";
    const {entries} = loadedModelJournal();
    if (entries.some((e) => e.sourceUpAxis === "y")) return "a model was turned upright when it was opened, and wouldn't be there";
    if (posesLostBySwitch((source) => !!entries.find((e) => e.sourceName === source)?.posable)) {
        return "parts of a model were moved, and would be back in their old place there";
    }
    if (playbackClock.state().playing || (viewport.modelAnimation?.() && playbackClock.time() > 0)) {
        return "the timeline isn't at its start, and would go back to it";
    }
    const {sceneAnnotationsToShow} = await import("@/utils/scene/sceneAnnotations");
    if (sceneAnnotationsToShow()) return "lines or labels are drawn that only one of the views shows";
    return null;
}

/** Why a copy shared with a report, if one is open, could not be loaded again, or null. */
export async function whyCopiesLost(): Promise<string | null> {
    const copies = loadedModelJournal().entries.filter((e) => e.sharedCopy);
    if (!copies.length) return null;
    const {whyCopiesUnreadable} = await import("@/utils/feedback/sharedCopy");
    return await whyCopiesUnreadable(copies);
}

/** Why the models on screen would not all come back as they are in another viewport, or null. */
export async function whyNotHandedOver(viewport: ViewportApi, measurer: ViewMeasurer): Promise<string | null> {
    const lost = await lostBySwitch(viewport, measurer);
    if (lost) return lost;
    const {entries} = loadedModelJournal();
    const listed = new Set(entries.map((e) => e.sourceName));
    if (![...useModelState.getState().loadedSourceNames].every((n) => listed.has(n))) return "not every open model can be handed over to it";
    // A model that can't be read again must not leave the screen.
    const lostCopy = await whyCopiesLost();
    if (lostCopy) return lostCopy;
    return (await modelsReadableAgain(entries.filter((e) => !e.sharedCopy))) ? null : "an open model can't be read again";
}
