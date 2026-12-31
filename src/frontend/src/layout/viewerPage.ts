// What every viewer page draws on the way to its first picture, as one module: core's root, the
// composed layout and the classic layout (Minimal is built on it). Loaded by one `import()`
// (`./firstPictureParts`): the browser fetches its files together, and the bundler, which sees that
// they are always loaded together, keeps what they share in them. An `import()` of each from the
// entry would split that into some thirty files more.

export {CoreShellRoot} from "@/app";
export {default as ComposedLayout} from "./ComposedLayout";
export {ModeSceneScope} from "./ModeSceneScope";
export {default as ClassicLayout} from "./presets/classic";

// What only some pages draw. Named here, not by the entry, for the same reason.
export const loadStatusBar = () => import("./StatusBar");
/** Its own chunk, which imports no three.js. */
export const loadNativeViewport = () => import("@/viewport/native/NativeViewport");
