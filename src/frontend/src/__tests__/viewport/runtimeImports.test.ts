import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import {transformSync} from "esbuild";
import {runtimeImports} from "./runtimeImports";

const COUNTS: [string, string][] = [
    ["a namespace", `import * as M from "./m";`],
    ["a default", `import M from "./m";`],
    ["a default beside a type", `import M, {type A} from "./m";`],
    ["several lines, with a comment that holds a semicolon", `import {\n    A, // first; then\n    B,\n} from "./m";`],
    ["a type and a value", `import {type A, B} from "./m";`],
    ["a side effect", `import "./m";`],
    ["not first on its line", `const a = 1; import {B} from "./m";`],
    ["no spaces", `import{B}from"./m"`],
    ["a re-export", `export {B} from "./m";`],
    ["a re-export of all", `export * from "./m";`],
    ["a re-export as a namespace", `export * as m from "./m";`],
    ["import()", `const lazy = () => import("./m");`],
    ["import() with a comment", `const lazy = () => import(/* @vite-ignore */ "./m");`],
    ["import() over several lines", `const lazy = () => import(\n    "./m",\n);`],
];

for (const [name, source] of COUNTS) {
    test(`counts once: ${name}`, () => {
        assert.deepEqual(runtimeImports(source), ["./m"]);
    });
}

const TYPES_ONLY: [string, string][] = [
    ["import type", `import type {A} from "./m";`],
    ["import type of a namespace", `import type * as M from "./m";`],
    ["an import of types only", `import {type A, type B} from "./m";`],
    ["export type", `export type {A} from "./m";`],
    ["a re-export of types only", `export {type A} from "./m";`],
    ["the type of a module", `export let a: import("./m").A; export type M = typeof import("./m");`],
    ["a comment", `// import("./m")\n/*\nimport "./m";\n*/`],
];

const tsconfigRaw = readFileSync(join(process.cwd(), "tsconfig.json"), "utf-8");

for (const [name, source] of TYPES_ONLY) {
    test(`does not count, and is not in what the build makes of it: ${name}`, () => {
        assert.deepEqual(runtimeImports(source), []);
        const built = transformSync(source, {loader: "ts", tsconfigRaw}).code;
        assert.deepEqual(runtimeImports(built, "module.js"), []);
    });
}

test("reads .tsx", () => {
    assert.deepEqual(runtimeImports(`const a = <p>it's</p>;\nconst b = () => import("./m");`, "module.tsx"), ["./m"]);
});
