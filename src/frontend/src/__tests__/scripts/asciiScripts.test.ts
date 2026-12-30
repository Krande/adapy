// The check that keeps the built page's scripts plain ASCII (ascii-scripts.mjs), and that the escapes the
// build writes instead mean the same: in a string, a template, a regular expression, a property's name.

import assert from "node:assert/strict";
import { test } from "node:test";

import { transform } from "esbuild";

import { parseAst } from "vite";

// @ts-ignore: plain JavaScript, as the Vite configs' other helpers
import { ASCII_OUTPUT, asciiScripts, escapeRegex, escapeRegexes, inlineScripts, nonAsciiScripts } from "../../../ascii-scripts.mjs";

test("a script with one character above 127 is named; other files and the page's own text are not", () => {
  const files: [string, string][] = [
    ["assets/plain.js", 'const a = "\\u2192";'],
    ["assets/arrow.js", 'const a = "→";'],
    ["assets/latin.mjs", "/* © */"],
    ["assets/style.css", 'a::after { content: "→" }'],
    ["index.html", '<title>é</title><!-- — <script>"→"</script> --><script>ok()</script>'],
    ["other.html", '<script src="a.js"></script><script type="module">x("…")</script>'],
  ];
  const bad = nonAsciiScripts(files);
  assert.deepEqual(
    bad.map((line: string) => line.split(":")[0]),
    ["assets/arrow.js", "assets/latin.mjs", "other.html"],
  );
  assert.match(bad[0], /1 characters above 127, the first U\+2192/);
  assert.deepEqual(inlineScripts(files[4][1]), ["ok()"]);
});

test("the build fails on the finished files, whatever wrote them", () => {
  const run = (bundle: object) => {
    const plugin = asciiScripts() as unknown as { writeBundle(this: { error(m: string): never }, o: object, b: object): void };
    const context = {
      error(m: string): never {
        throw new Error(m);
      },
    };
    plugin.writeBundle.call(context, {}, bundle);
  };
  const chunk = { type: "chunk", fileName: "assets/a.js", code: "a()" };
  const worker = { type: "asset", fileName: "assets/w.js", source: new TextEncoder().encode('w("…")') };
  run({ chunk, font: { type: "asset", fileName: "f.woff2", source: new Uint8Array([200, 201]) } });
  assert.throws(() => run({ chunk, worker }), /plain ASCII[\s\S]*assets\/w\.js/);
});

const OPTIONS = { charset: ASCII_OUTPUT.charset as "ascii", minify: true, format: "esm", target: "esnext" } as const;

test("what the build writes for such characters is ASCII and means the same", async () => {
  const source = `
    export const all = {
      text: "→ … é 🎉 \u200d \uffff",
      template: \`\${1}·\${2}\`,
      ends: "Loading …".replace(/\\s*(…|\\.\\.\\.)\\s*$/, ""),
      close: "a … b )".replace(/\\s+([…).,])/g, "$1"),
      emoji: "x🎉y".replace(/🎉/u, "-"),
      range: "aéz".match(/[à-ÿ]/)[0],
      "clé": 1,
    };`;
  const load = async (code: string) => (await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"))).all;
  const { code } = await transform(escapeRegexes(source, parseAst), OPTIONS);
  assert.deepEqual(nonAsciiScripts([["a.js", code]]), []);
  assert.deepEqual(await load(code), await load(source));
});

test("a regular expression in ASCII matches what it did", () => {
  assert.equal(escapeRegex("/^(.)–(.)$/"), "/^(.)\\u2013(.)$/");
  assert.equal(escapeRegex("/\\…\\\\…/g"), "/\\u2026\\\\\\u2026/g", "an escaped character, then an escaped backslash before one");
  const texts = ["…", "\\…", "a🎉b", "🎉", "\ud83c", "é", "x\uffffy", "/→/"];
  for (const re of [/[…).,]/g, /🎉/, /^🎉$/u, /[🎉é]/g, /[🎉é]/gu, /[à-ÿ]/i, /[^\uffff…]+/, /\/→\//, /(?<é>…)/, /\\…/]) {
    const escaped = escapeRegex(String(re));
    assert.match(escaped, /^[\x00-\x7f]+$/);
    const again = (0, eval)(escaped) as RegExp;
    for (const text of texts) assert.deepEqual(text.match(again), text.match(re), `${re} on ${text}`);
  }
});

test("a tagged template keeps its characters, which it may read as they are written, and is refused", async () => {
  const tagged = await transform("export const a = String.raw`\\d→`;", OPTIONS);
  assert.match(tagged.code, /→/);
  assert.equal(nonAsciiScripts([["a.js", tagged.code]]).length, 1);
  const passed = await transform('export const a = String.raw`\\d${"→"}`;', OPTIONS);
  assert.deepEqual(nonAsciiScripts([["a.js", passed.code]]), []);
});
