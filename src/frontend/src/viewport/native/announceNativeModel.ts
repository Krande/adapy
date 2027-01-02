// Telling the panels of the model this viewport has just put on screen. No three.js.
import {glbBufferViews} from "@/utils/glb/glbBufferView";
import {tellObjectsNotListed} from "@/utils/scene/objectsNotListed";
import {notifyModelLoaded, type LoadedModelInfo} from "@/viewport/api/viewportApi";
import type {NativeModel} from "./nativeModel";
import type {NativeScene} from "./nativeScene";

/** The Scene tree and the object info list and name `model` from here on. When what it holds cannot be read, it is
 *  announced without: the panels then let go of the model it replaced, whose rows would stand for objects that are
 *  gone. The user is told of that, and of a panel that fails. */
export function announceNativeModel(
    scene: Pick<NativeScene, "parsedExtras" | "sceneExtras" | "adaExtData">,
    model: Pick<NativeModel, "bytes" | "sourceName" | "displayName">,
    key: string,
    added: boolean,
): void {
    const named = {added, model: key, sourceName: model.sourceName, displayName: model.displayName};
    let info: LoadedModelInfo;
    try {
        // The scene read the file's JSON to find the objects without a colour: its extras are
        // handed on parsed, so the panels' side does not parse them a second time.
        const extras = scene.parsedExtras;
        info = {
            ...named,
            sceneExtras: extras ? "" : scene.sceneExtras, ...(extras ? {extras} : {}),
            adaExtData: scene.adaExtData, bufferView: glbBufferViews(model.bytes),
        };
    } catch (err) {
        tellObjectsNotListed(err);
        info = {...named, sceneExtras: "", adaExtData: ""};
    }
    try {
        notifyModelLoaded(info);
    } catch (err) {
        tellObjectsNotListed(err);
    }
}
