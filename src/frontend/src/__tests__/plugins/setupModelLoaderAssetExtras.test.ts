// setupModelLoaderAsync records the whole glTF `asset.extras` object per source name, so a
// procedural engine's own extras (an engine's `generated_grid`) reach `getAssetExtras`
// without core having to know the key. A real end-to-end load needs a live scene + a working
// GLTFLoader (setupModelLoaderAsync returns early with no scene under `node --test`, same as
// the embedded-stats/embedded-doc reads just above it), so this pins the wiring at the source,
// the way loadModelFromUrlPath.test.ts pins loadModel.ts's routing.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const src = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const read = (rel: string) => readFileSync(join(src, rel), "utf8").replace(/\r\n/g, "\n");

test("setupModelLoaderAsync stores asset.extras per source name, after the stats/doc reads and guarded on sourceName", () => {
  const loader = read("components/viewer/sceneHelpers/setupModelLoader.ts");
  const docAt = loader.indexOf("capabilities.procedural.adoptEmbeddedModel(embedded_doc)");
  const extrasAt = loader.indexOf("modelStore.setAssetExtras(");
  const rawJsonAt = loader.indexOf("const ada_ext_data =");
  assert.ok(docAt > 0 && extrasAt > docAt, "the extras read comes after the procedural-doc read");
  assert.ok(extrasAt > 0 && extrasAt < rawJsonAt, "...and before the ADA_EXT_data read");
  const block = loader.slice(loader.lastIndexOf("if (sourceName)", extrasAt), loader.indexOf("\n    }", extrasAt) + "\n    }".length);
  assert.match(block, /if \(sourceName\) \{/, "guarded: nothing to key the extras by without a source name");
  assert.match(block, /\(gltf as any\)\.parser\.json\.asset\?\.extras \?\? null/);
});
