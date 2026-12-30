// Every part on the way to the first picture loads here as it does in a page, with the real 3D canvas and
// its controls: a module among them that a test cannot load would fail in whichever test is running when a
// layout has asked for it.

import assert from "node:assert/strict";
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
