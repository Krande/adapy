// Only src/viewport imports three.js: everything else draws through viewport/api, so that it works on
// both viewports. The modules that import it all the same are listed in threeImportList.ts, and the list
// only gets shorter: a module that is not on it fails here, and so does an entry that is no longer needed.
// Type-only imports are erased by the build and do not count.
import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync, readdirSync} from "node:fs";
import {join} from "node:path";
import {runtimeImports} from "./runtimeImports";
import {THREE_IMPORTS} from "./threeImportList";

const SRC = join(process.cwd(), "src");
const VIEWPORT = "viewport/";
const THREE = /^three($|\/)/;
/** "three" or "three/..." in quotes. A file without it can't import three.js, and is not parsed. */
const NAMES_THREE = /["'`]three["'`/]/;

/** The modules under src that are no tests, by their path in it. */
function modules(): string[] {
    return readdirSync(SRC, {recursive: true, encoding: "utf-8"})
        .map((path) => path.replaceAll("\\", "/"))
        .filter((path) => /\.tsx?$/.test(path) && !/\.(d|test)\.tsx?$/.test(path) && !path.startsWith("__tests__/"));
}

function importsThree(path: string, source: string): boolean {
    return NAMES_THREE.test(source) && runtimeImports(source, path).some((specifier) => THREE.test(specifier));
}

/** What is wrong with `listed`, given the `[path, source]` of every module. */
function differences(sources: [string, string][], listed: string[]): string[] {
    const importing = sources.filter(([path, source]) => !path.startsWith(VIEWPORT) && importsThree(path, source)).map(([path]) => path);
    return [
        ...importing
            .filter((path) => !listed.includes(path))
            .map((path) => `${path} imports three.js: draw through viewport/api instead, so that it works on both viewports (for types, write "import type")`),
        ...listed
            .filter((path) => !importing.includes(path))
            .map((path) => `${path} no longer imports three.js, or is gone: take it off the list in threeImportList.ts`),
    ];
}

test("outside src/viewport, only the listed modules import three.js", () => {
    const paths = modules();
    assert.ok(paths.length > 1000, `only ${paths.length} modules found`);
    const found = differences(paths.map((path) => [path, readFileSync(join(SRC, path), "utf-8")]), THREE_IMPORTS);
    assert.ok(found.length === 0, `\n${found.join("\n")}\nThe list only gets shorter.`);
});

test("the list is sorted, and names no module twice", () => {
    assert.deepEqual(THREE_IMPORTS, [...new Set(THREE_IMPORTS)].sort());
});

test("a module that is not on the list and imports three.js is reported", () => {
    const sources: [string, string][] = [
        ["utils/listed.ts", `import * as THREE from "three";`],
        ["utils/new.ts", `import {OrbitControls} from "three/examples/jsm/controls/OrbitControls.js";`],
        ["utils/types.ts", `import type {Scene} from "three";`],
        ["utils/other.ts", `import {a} from "three-other"; import {b} from "./three";`],
        ["viewport/api/drawing.ts", `import * as THREE from "three";`],
    ];
    const found = differences(sources, ["utils/listed.ts"]);
    assert.equal(found.length, 1);
    assert.match(found[0], /^utils\/new\.ts .*draw through viewport\/api instead/);
});

test("a listed module that no longer imports three.js, or is gone, is reported", () => {
    const found = differences([["utils/moved.ts", `import type {Scene} from "three";`]], ["utils/gone.ts", "utils/moved.ts"]);
    assert.equal(found.length, 2);
    assert.match(found[0], /^utils\/gone\.ts .*take it off the list/);
    assert.match(found[1], /^utils\/moved\.ts .*take it off the list/);
});
