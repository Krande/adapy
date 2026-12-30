// The late parts between the page's root and its first picture, one inside the other. The entry loads
// those of the page and the layout in use together, before it renders (`@/firstPicture`); what draws
// them takes them from here. The rest (dialogs, panels, the canvas-less pages) load when first drawn.
//
// Only loaders: this module is in the entry's chunk, so it must import none of the parts.
// `PURE`: a build that draws none of them (the embeds) leaves them, and their chunks, out.

import {latePart} from "@/utils/latePart";

const viewerPage = () => import("./viewerPage");

/** Core's root. From its own module: the canvas-less pages under it need no layout. */
export const CoreShellRootPart = /* @__PURE__ */ latePart(() => import("@/app").then((m) => ({default: m.CoreShellRoot})));
export const AppRootPart = /* @__PURE__ */ latePart(() => import("@/app").then((m) => ({default: m.AppRoot})));
/** Hosted mode's gate around the viewer: it draws the viewer when the user is signed in. */
export const AuthGatePart = /* @__PURE__ */ latePart(() => import("@/components/auth/AuthGate"));
export const ComposedLayoutPart = /* @__PURE__ */ latePart(() => viewerPage().then((m) => ({default: m.ComposedLayout})));
export const ClassicLayoutPart = /* @__PURE__ */ latePart(() => viewerPage().then((m) => ({default: m.ClassicLayout})));
export const MinimalLayoutPart = /* @__PURE__ */ latePart(() => import("./viewerPageMinimal").then((m) => ({default: m.MinimalLayout})));
/** Which loaded models the active mode draws. */
export const ModeSceneScopePart = /* @__PURE__ */ latePart(() => viewerPage().then((m) => ({default: m.ModeSceneScope})));
/** The status bar loads when a shell composes one (`UiShellChrome.statusItems`). */
export const StatusBarPart = /* @__PURE__ */ latePart(() => viewerPage().then((m) => m.loadStatusBar()));
/** The three.js-free viewport. */
export const NativeViewportPart = /* @__PURE__ */ latePart(() => viewerPage().then((m) => m.loadNativeViewport()));
