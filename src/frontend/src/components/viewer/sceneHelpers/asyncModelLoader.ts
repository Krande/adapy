// state/sceneHelpers/asyncModelLoader.ts
import {GLTF, GLTFLoader} from "three/examples/jsm/loaders/GLTFLoader";
// Use the meshoptimizer npm decoder (1.1.x), NOT three's bundled meshopt_decoder
// (built from meshoptimizer 0.18, vertex-codec v0 only). adacpp's encoder
// (vendored meshoptimizer 1.1) emits the v1 vertex codec by default, which the
// 0.18 decoder rejects with "malformed buffer". The 1.1 decoder reads both v0/v1.
import {MeshoptDecoder} from "meshoptimizer";
import {LoaderUtils} from "three";
import {dracoLoader} from "./dracoDecoder";
import {takePrefetchedModel} from "@/utils/scene/modelPrefetch";
import {fileNameFromUrl} from "@/utils/fileNameFromUrl";
import {useConversionStore} from "@/state/conversionStore";
import type {LoadMetricsRecorder} from "@/utils/scene/loadMetrics";

// Decode EXT_meshopt_compression in workers. Without this the decoder's async entry point -- the
// one GLTFLoader calls -- still decodes on the main thread, a stall per buffer view on a large
// compressed model. Turned on once, on first load; the decoder spawns them from an inline blob,
// as our own inline workers are.
let meshoptWorkersOn = false;
function enableMeshoptWorkers(): void {
  if (meshoptWorkersOn) return;
  meshoptWorkersOn = true;
  try {
    const cores = globalThis.navigator?.hardwareConcurrency ?? 2;
    MeshoptDecoder.useWorkers(Math.max(1, Math.min(4, cores - 1)));
  } catch {
    // No Worker here (a test runner): the decoder simply stays on this thread.
  }
}

// All model loads share one row in the unified in-progress toast so the user gets
// download (then processing) feedback instead of a seemingly-stuck viewer on large
// models. Keyed constant => one row; the model name is shown as the row label.
const LOAD_KEY = "model-load";

// returns a Promise that resolves with the loaded GLTF, while reporting download
// progress into the conversion store (rendered by the unified ConversionProgress toast).
export function loadGLTF(
  modelUrl: string,
  label?: string,
  // When the model is loaded straight from an authed REST endpoint (the streaming
  // /blobs/{key} GET, which forwards Content-Encoding: gzip so the browser decompresses
  // natively), the loader's FileLoader needs the bearer header. Omitted for blob: URLs
  // and presigned S3 URLs (already signed).
  requestHeaders?: Record<string, string>,
  // Optional admin load-metrics recorder — receives download/parse phase
  // marks so the network vs CPU split can be measured. No-op when absent.
  metrics?: LoadMetricsRecorder | null,
): Promise<GLTF> {
  const loader = new GLTFLoader();
  // EXT_meshopt_compression support. Harmless for uncompressed GLBs (the
  // decoder is only invoked when the file declares the extension), so it's
  // always registered — the backend "glb_compression" toggle decides
  // whether a given GLB uses it. KHR_mesh_quantization (the upload/VRAM
  // win) needs no decoder — three.js core dequantizes on read.
  enableMeshoptWorkers();
  loader.setMeshoptDecoder(MeshoptDecoder);
  // KHR_draco_mesh_compression, decoded by the decoder in the bundle. Registering it costs
  // nothing: the decoder is only started for a file that declares the extension.
  loader.setDRACOLoader(dracoLoader());
  if (requestHeaders && Object.keys(requestHeaders).length > 0) {
    loader.setRequestHeader(requestHeaders);
  }
  metrics?.setUrl(modelUrl);
  const name = label || fileNameFromUrl(modelUrl) || "model";
  const startedAt = Date.now();
  const set = (status: "running" | "error", progress: number, stage: string, error: string | null = null) =>
    useConversionStore.getState().setJob(LOAD_KEY, {
      sourceKey: LOAD_KEY,
      jobId: "load",
      derivedKey: name,
      status,
      progress,
      stage,
      error,
      startedAt,
    });

  set("running", 0, `Loading ${name}`);

  // Bytes that are already in memory (a blob: URL, as a model sent over the websocket or dropped as a
  // file has) are read in one native step and parsed. Going through the loader's fetch would pump
  // them through a JavaScript stream chunk by chunk, to report the progress of a download that is
  // not one: over a hundred milliseconds of main thread on a large model.
  if (modelUrl.startsWith("blob:")) {
    return (async () => {
      try {
        const buffer = await (await fetch(modelUrl)).arrayBuffer();
        metrics?.markDownloadDone();
        set("running", 1, `Processing ${name}…`);
        const gltf = await loader.parseAsync(buffer, "");
        metrics?.markParseDone();
        useConversionStore.getState().clearJob(LOAD_KEY);
        return gltf;
      } catch (err) {
        set("error", 0, "Load failed", String(err));
        throw err;
      }
    })();
  }

  // The toast is told when there is something new to show (another percent, another megabyte, the
  // next stage), not once per chunk the network delivers: each telling re-renders it.
  let shown = "";

  const download = () => new Promise<GLTF>((resolve, reject) => {
    loader.load(
      modelUrl,
      (gltf) => {
        // Download finished + GLB parsed by now. (markDownloadDone may
        // already have fired at the 100%-progress edge below.)
        metrics?.markDownloadDone();
        metrics?.markParseDone();
        useConversionStore.getState().clearJob(LOAD_KEY);
        resolve(gltf);
      },
      (evt) => {
        // A gzip-at-rest GLB (derived blobs are stored gzipped) is decompressed transparently by the
        // browser, so evt.loaded reports DECOMPRESSED bytes while evt.total is the gzipped
        // Content-Length — loaded/total overshoots 1 (e.g. 218% on a 0.46x file). Cap at 1 so the bar
        // never exceeds 100%; the real completion is signalled by the onLoad callback above.
        const computable = evt.lengthComputable && evt.total > 0;
        const frac = computable ? Math.min(1, evt.loaded / evt.total) : 0;
        const mb = (evt.loaded / 1e6).toFixed(0);
        // Progress events arrive during download; once it reaches 100% the loader is
        // parsing the GLB (no further events), so surface a "Processing" stage there.
        if (frac >= 1) metrics?.markDownloadDone();
        const stage =
          frac >= 1
            ? `Processing ${name}…`
            : computable
              ? `Downloading ${name}`
              : `Downloading ${name} (${mb} MB)`;
        const step = `${stage}|${computable ? Math.floor(frac * 100) : mb}`;
        if (step === shown) return;
        shown = step;
        set("running", frac, stage);
      },
      (err) => {
        set("error", 0, "Load failed", String(err));
        reject(err);
      },
    );
  });

  // Downloaded ahead of this load's turn (a bulk load, utils/scene/modelPrefetch.ts): the bytes are
  // here, so only the parse is left. Nothing downloaded ahead, or a download that failed: the
  // loader fetches the URL itself, as before.
  return (async () => {
    const buffer = await takePrefetchedModel(modelUrl);
    if (!buffer) return await download();
    try {
      metrics?.markDownloadDone();
      set("running", 1, `Processing ${name}…`);
      // The path relative resources resolve against, as `loader.load` derives it from the URL.
      const gltf = await loader.parseAsync(buffer, LoaderUtils.extractUrlBase(modelUrl));
      metrics?.markParseDone();
      useConversionStore.getState().clearJob(LOAD_KEY);
      return gltf;
    } catch (err) {
      set("error", 0, "Load failed", String(err));
      throw err;
    }
  })();
}
