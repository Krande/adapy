// What happens to files dropped on the window. Core's own answer is the "Store dropped files"
// dialog (`components/fileDrop`); a UI shell can take the drop itself or turn the layer off, so the
// drop stays that UI's choice. Light, so a plugin imports it without the dialog.

/** Called with the files of a drop that no inner drop zone claimed. */
export type FileDropHandler = (files: File[]) => void | Promise<void>;

/** `null`: core's dialog (the default). `false`: no app-wide drop at all (no overlay, a drop is left
 *  to the browser). A function: that is called with the files instead of the dialog. */
export type FileDropSetting = FileDropHandler | false | null;

let setting: FileDropSetting = null;
const listeners = new Set<() => void>();

/** Replace what a file drop does; returns the function that restores the previous setting. Pass
 *  `null` to go back to core's dialog. */
export function setFileDropHandler(next: FileDropSetting): () => void {
    const previous = setting;
    setting = next;
    listeners.forEach((l) => l());
    return () => {
        if (setting === next) {
            setting = previous;
            listeners.forEach((l) => l());
        }
    };
}

export function getFileDropSetting(): FileDropSetting {
    return setting;
}

export function subscribeFileDropSetting(l: () => void): () => void {
    listeners.add(l);
    return () => void listeners.delete(l);
}
