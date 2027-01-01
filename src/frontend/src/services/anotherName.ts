// Storing under a name that holds somebody else's file: the server refuses it (`isNotYours`), and the
// user is told why and asked for another name.

import {promptDialog} from "@/plugins/dialogs";
import {isNotYours} from "@/services/api/client";

/** `part.ifc` -> `part-2.ifc` -> `part-3.ifc`: what the question offers. */
export function nextName(name: string): string {
    const ext = /.(\.[A-Za-z][A-Za-z0-9]*)$/.exec(name)?.[1] ?? "";
    const stem = name.slice(0, name.length - ext.length);
    const counted = /^(.*)-(\d+)$/.exec(stem);
    return counted ? `${counted[1]}-${Number(counted[2]) + 1}${ext}` : `${stem}-2${ext}`;
}

/** `store(name)`, asked again with another name for as long as the server refuses the name and the user
 *  gives a new one. Declined: the refusal is thrown, as any other failure of `store` is.
 *  `accept`: makes an entered name one that can be stored (an extension kept, say). */
export async function storeAskingName<T>(
    name: string,
    store: (name: string) => Promise<T>,
    accept: (entered: string) => string = (entered) => entered,
): Promise<T> {
    for (;;) {
        try {
            return await store(name);
        } catch (error) {
            if (!isNotYours(error)) throw error;
            const entered = await promptDialog({
                title: "Store it under another name?",
                body: error.message,
                label: "Name",
                initial: nextName(name),
                confirmLabel: "Store",
            });
            if (!entered?.trim()) throw error;
            name = accept(entered.trim());
        }
    }
}
