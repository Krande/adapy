import {showNotice} from "@/state/noticeToast";

/** A model is on screen and the panels that list its objects cannot be filled: say so. `err` is for the console. */
export function tellObjectsNotListed(err: unknown): void {
    console.error("[viewport] listing the model's objects failed:", err);
    showNotice("The model is shown, but its objects could not be listed. Open it again to fill the lists.", {stay: true});
}
