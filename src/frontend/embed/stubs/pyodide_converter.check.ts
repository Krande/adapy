// Compares the stub's exports with the real module's, for `tsc -p tsconfig.embed.json`. Types only:
// nothing imports this file, so it is in no bundle.
//
// The callers are type checked against the real module, and only the build puts the stub in its place.
// Without this, an export the stub lacks is an error of the build alone where it is imported by name, and
// an "is not a function" in the finished embed where it is read off `await import(...)`.

import type * as Real from "@/utils/pyodide/pyodide_converter";
import type * as Stub from "./pyodide_converter";

/** What the unit tests use, and no code of the viewer. */
type ForTests = "__pyodideTesting" | "BUILD_LANE_IDLE_MS";

type Needed = Omit<typeof Real, ForTests>;

/** "Property 'x' is missing": add x to the stub. "Types of property 'x' are incompatible": its signature changed. */
export const stubHasEveryExport = (stub: typeof Stub): Needed => stub;

/** "Type '"x"' is not assignable to type 'never'": the real module no longer has x; remove it from the stub. */
export const stubHasNoOther = (name: Exclude<keyof typeof Stub, keyof Needed>): never => name;
