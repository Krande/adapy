// Every part on the way to the first picture loads here as it does in a page, with the real 3D canvas and
// its controls: a module among them that a test cannot load would fail in whichever test is running when a
// layout has asked for it.

import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { test } from "node:test";

await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const Parts = await import("@/layout/firstPictureParts");

for (const [name, part] of Object.entries(Parts)) {
  test(`${name} loads`, async () => {
    await part.load();
    assert.equal(part.isLoaded(), true);
  });
}

/** The modules `entry` brings along without an `import()`: what is there when it is. */
function broughtBy(entry: string): Set<string> {
  const src = join(process.cwd(), "src");
  const seen = new Set<string>();
  const queue = [join(src, entry)];
  while (queue.length) {
    const file = queue.pop()!;
    if (seen.has(file)) continue;
    seen.add(file);
    for (const [, type, from] of readFileSync(file, "utf-8").matchAll(/^\s*(?:import|export)\s+(type\s+)?(?:[^;"']*?\s+from\s+)?["']([^"']+)["']/gm)) {
      const base = type ? null : from.startsWith("@/") ? join(src, from.slice(2)) : from.startsWith(".") ? resolve(dirname(file), from) : null;
      const found = base && [base, `${base}.ts`, `${base}.tsx`, join(base, "index.ts"), join(base, "index.tsx")].find((f) => /\.tsx?$/.test(f) && existsSync(f));
      if (found) queue.push(found);
    }
  }
  return new Set([...seen].map((f) => f.slice(src.length + 1)));
}

test("the first picture brings the switch of the weight on each side of a plane, and none of what works it out", () => {
  for (const entry of ["layout/viewerPageMinimal.ts", "layout/viewerPage.ts", "viewport/native/NativeViewport.tsx"]) {
    const brought = broughtBy(entry);
    assert.ok(brought.size > 50, `${entry}: only ${brought.size} modules walked`);
    const late = ["components/info_box_scene/SectionMassDetails.tsx", "state/sectionMassSession.ts", "utils/scene/massSweep.ts", "utils/scene/massSplit.ts", "utils/scene/drawnMass.ts", "utils/scene/sectionMassText.ts", "utils/scene/sectionMassMarkers.ts"];
    for (const module of late) {
      assert.ok(existsSync(join(process.cwd(), "src", module)), module);
      assert.ok(!brought.has(module), `${entry} brings ${module}`);
    }
  }
});
