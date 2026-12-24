// A string inserted as markup is run by the browser as part of the page, so strings from a model or a
// server must not get there. One component inserts markup, of the viewer's own making; this names any
// other place in the source that does.

import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join, sep } from "node:path";
import { test } from "node:test";

const SRC = join(process.cwd(), "src");

const INSERTS = [
  "dangerouslySetInnerHTML",
  "insertAdjacentHTML",
  "\\bsrcdoc\\b",
  // Assigned, not read or compared.
  `(?:\\.(?:inner|outer)HTML|\\[["'\`](?:inner|outer)HTML["'\`]\\])\\s*(?:\\+|\\?\\?|\\|\\||&&)?=(?!=)`,
];
const INSERTS_RE = new RegExp(INSERTS.join("|"), "gi");

const COMPONENT = "components/common/WeldSymbolIcon.tsx";
/** An HTML element that builds its own `<canvas>`, from literals and its size in pixels. */
const GIZMO = "components/viewer/sceneHelpers/OrientationGizmo.ts";

/** Every source file but the tests, as [path under src, text]. */
const sources = (): [string, string][] =>
  readdirSync(SRC, { recursive: true, encoding: "utf-8" })
    .map((p) => p.split(sep).join("/"))
    .filter((p) => /\.[cm]?[jt]sx?$/.test(p) && !p.startsWith("__tests__/"))
    .map((p) => [p, readFileSync(join(SRC, p), "utf-8")]);

test("only the weld symbol component inserts markup", () => {
  const files = sources();
  assert.ok(files.length > 100, `only ${files.length} files read`);
  const found = files.filter(([, text]) => text.match(INSERTS_RE)).map(([path]) => path);
  assert.deepEqual(found.sort(), [COMPONENT, GIZMO].sort(), "draw it with elements, or as an image");
});

test("the orientation gizmo's markup is constants", () => {
  const text = readFileSync(join(SRC, GIZMO), "utf-8");
  assert.equal(text.match(INSERTS_RE)?.length, 1);
  const assigned = /this\.innerHTML\s*=([^;]*);/.exec(text)![1];
  const rest = assigned.replace(/"[^"]*"/g, "").replace(/this\.options\.size/g, "");
  assert.match(rest, /^[\s+]*$/, "nothing but string literals and the size");
});

test("the search finds each way of inserting markup", () => {
  const finds = (s: string) => new RegExp(INSERTS_RE.source, "i").test(s);
  for (const s of [
    "<span dangerouslySetInnerHTML={{__html: a}} />",
    "el.innerHTML = a",
    "el.outerHTML += a",
    'el["innerHTML"] = a',
    'el.insertAdjacentHTML("beforeend", a)',
    "<iframe srcDoc={a} />",
  ])
    assert.ok(finds(s), s);
  for (const s of ['el.innerHTML === ""', "const a = el.innerHTML;", "el.textContent = a"]) assert.ok(!finds(s), s);
});
