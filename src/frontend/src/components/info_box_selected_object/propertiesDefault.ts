// Whether the selected-object box's Properties section starts unfolded. Folded by default (the
// classic UI: most clicks are for selecting, hiding or jumping); a layout whose Properties button
// is how one reads them (the Minimal preset) unfolds it while it is mounted. Dependency-free.

let openByDefault = false;

/** Unfold the Properties section of every info box opened from now on (`on`), or fold it again. */
export function setPropertiesOpenByDefault(on: boolean): void {
    openByDefault = on;
}

/** Whether an info box opened now starts with its Properties section unfolded. */
export function propertiesOpenByDefault(): boolean {
    return openByDefault;
}
