import {FileObject, FileType} from "@/flatbuffers/base";
import * as flatbuffers from "flatbuffers";
import {Message} from "@/flatbuffers/wsock/message";
import {comms} from "@/utils/comms";
import {CommandType} from "@/flatbuffers/commands";
import {TargetType} from "@/flatbuffers/commands/target-type";
import {Server} from "@/flatbuffers/server/server";
import {runtime} from "@/runtime/config";
import {capabilities} from "@/services/capabilities";
// NOTE: the conversion service and the conversionStore are imported
// lazily inside the REST branch below. In WS / desktop mode (the
// embedded zip shipped with the Python package) they're never
// reached, and dynamic-import keeps them out of the main bundle that
// gets inlined into index.html — Vite emits them as separate chunks
// instead.

async function start_file_in_local_app(fileobject: FileObject) {
    console.log("start_file_in_local_app" + fileobject.name());
    let builder = new flatbuffers.Builder(1024);

    let file_name = builder.createString(fileobject.name());
    let file_path = builder.createString(fileobject.filepath());

    FileObject.startFileObject(builder);
    FileObject.addName(builder, file_name);
    FileObject.addFilepath(builder, file_path);
    let file_object = FileObject.endFileObject(builder);

    Server.startServer(builder);
    Server.addStartFileInLocalApp(builder, file_object);
    let serverStore = Server.endServer(builder);

    Message.startMessage(builder);
    Message.addInstanceId(builder, comms.getInstanceId());
    Message.addCommandType(builder, CommandType.START_FILE_IN_LOCAL_APP);
    Message.addTargetGroup(builder, TargetType.SERVER);
    Message.addClientType(builder, TargetType.WEB);
    Message.addServer(builder, serverStore);
    builder.finish(Message.endMessage(builder));

    await comms.sendCommand(builder.asUint8Array());
}

async function send_view_request(name: string) {
    let builder = new flatbuffers.Builder(1024);
    let get_file_name = builder.createString(name);

    Server.startServer(builder);
    Server.addGetFileObjectByName(builder, get_file_name);
    let serverStore = Server.endServer(builder);

    Message.startMessage(builder);
    Message.addInstanceId(builder, comms.getInstanceId());
    Message.addCommandType(builder, CommandType.VIEW_FILE_OBJECT);
    Message.addTargetGroup(builder, TargetType.SERVER);
    Message.addClientType(builder, TargetType.WEB);
    Message.addServer(builder, serverStore);
    builder.finish(Message.endMessage(builder));

    await comms.sendCommand(builder.asUint8Array());
}

/** REST-mode GLB load: fetch the model from its object-store URL and stream it into the
 * scene, instead of round-tripping the bytes through a VIEW_FILE_OBJECT /rpc response.
 *
 * Tries a presigned, server-relay-free, Range-capable URL first; on any failure (local
 * backends 503 the presign, or the object lacks the Content-Encoding metadata the browser
 * needs to auto-decompress) it falls back to the authed streaming ``/blobs/{key}`` GET,
 * where the server reliably forwards ``Content-Encoding: gzip``. Either way GLTFLoader
 * streams + the browser decompresses natively — no whole-file server buffer, no pako. */
export async function load_glb_by_url_rest(
    scope: string,
    glbKey: string,
    sourceName: string,
    // Override the post-load auto-fit. Procedural result loads pass false so a
    // compile/recompile never moves the camera; normal file views omit it.
    autoFitOverride?: boolean,
    // Reuse the scene's current translation instead of recentring on this load's own box. A
    // compile/recompile result passes true so the model does not shift under the still camera
    // `autoFitOverride=false` already keeps in place; omitted (undefined), a replace derives its
    // own translation as before (loadModel's own default).
    translate?: boolean,
    // "replaceSource" (a compile/recompile showing its own result) keeps every other loaded
    // source; omitted, this is a plain "replace" (a model open, e.g. from the storage browser).
    placement?: "replace" | "replaceSource",
) {
    const {loadModel} = await import("@/components/viewer/sceneHelpers/loadModel");
    await loadModel({
        sourceName,
        bytes: {from: "storage", scope, glbKey},
        autoFitOverride,
        translate,
        placement,
        presignFallbackWarning:
            "view: presigned GLB load failed, falling back to authed streaming GET",
    });
}

// Load a GLB straight from in-memory bytes (e.g. an in-browser procedural
// compile) — no storage round-trip.
//
// This has exactly one caller, the in-browser compile preview (jobsSlice.ts's
// `runBrowserCompile`), so unlike `load_glb_by_url_rest` it takes no `translate`
// parameter of its own — `translate: true` is always what that caller needs, for
// the same reason `load_glb_by_url_rest`'s own caller (`viewResult`, the server
// compile path) always passes it explicitly: reuse the scene's current
// translation instead of recentring on THIS load's own box.
//
// Missing this, a browser-compiled preview's FIRST load in a session (nothing
// else loaded yet, so `loadModel`'s own default recentres on the result's own
// box rather than reusing the open topology's) recentred on ITS OWN geometry
// instead of the topology's — the two then diverge by however far the result's
// own box happens to sit from the topology's, which is nearly always nonzero
// (the compiled result is rarely an exact copy of the nominal cell boxes:
// plate thickness, boundary framing and the like all shift its own measured
// box a little, and a structure with more than one cell shifts it a lot, since
// the compiled result's "own centre" is then nothing like the topology's own
// origin-anchored layout). Every SUBSEQUENT load of the same session took the
// safe "reuse" default anyway (`loadModel`'s `isReplaceSource` branch), which is
// why only the FIRST preview of a fresh session ever showed the drift.
export async function load_glb_from_bytes(
    bytes: Uint8Array,
    sourceName: string,
    autoFitOverride?: boolean,
    // "replaceSource": see load_glb_by_url_rest.
    placement?: "replace" | "replaceSource",
) {
    const {loadModel} = await import("@/components/viewer/sceneHelpers/loadModel");
    await loadModel({sourceName, bytes: {from: "bytes", bytes}, autoFitOverride, placement, translate: true});
}

export async function view_file_object_from_server(fileobject: FileObject) {
    const sourceName = fileobject.name() || "";
    console.log("get_file_object_from_server" + sourceName);

    // REST (hosted) mode: load the GLB straight from its object-store URL instead of
    // embedding the bytes in the VIEW_FILE_OBJECT /rpc response. This streams from storage
    // (presigned-direct when available), lets the browser decompress Content-Encoding: gzip
    // natively (no main-thread pako), and never buffers the whole model server-side.
    // Non-GLB sources are converted server-side first (the derived blob lands at
    // derivedKeyForGlb(source)). The branch is on the verb this path needs -- a
    // transport that can hand out a streamable URL for a stored key -- rather
    // than on the transport's name.
    if (capabilities.files.supports("blobUrl")) {
        const {scopeUrlPart, useScopeStore} = await import("@/state/scopeStore");
        const {derivedKeyForGlb} = await import("./overlay_file_in_scene");
        const scope = scopeUrlPart(useScopeStore.getState().current);
        const isGlb = sourceName.toLowerCase().endsWith(".glb");
        try {
            if (!isGlb) {
                if (!runtime.convertEnabled()) {
                    console.warn("non-GLB file but conversion is disabled on this deployment");
                    return;
                }
                const {ensureConvertedGlb} = await import("@/services/conversion");
                await ensureConvertedGlb(scope, sourceName);
            }
            await load_glb_by_url_rest(scope, derivedKeyForGlb(sourceName), sourceName);
        } catch (err) {
            console.error("conversion/load failed", err);
            const {useConversionStore} = await import("../../../state/conversionStore");
            useConversionStore.getState().setJob(`${sourceName}::glb`, {
                sourceKey: `${sourceName}::glb`,
                jobId: "",
                derivedKey: "",
                status: "error",
                progress: 0,
                stage: "error",
                error: err instanceof Error ? err.message : String(err),
                startedAt: Date.now(),
            });
        }
        return;
    }

    // Desktop (WS) mode: legacy flow — IFC has a sub-GLB attached;
    // anything else opens in the desktop app.
    if (fileobject.fileType() !== FileType.IFC) {
        await start_file_in_local_app(fileobject);
        return;
    }

    const glb_file = fileobject.glbFile();
    if (!glb_file) {
        console.log("No GLB file found in the file object");
        return;
    }
    await send_view_request(glb_file.name() || "");
}
