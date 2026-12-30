// The stylesheet belongs to the ENTRY, not to core's UI.
//
// It used to be imported by app.tsx. Since app.tsx became the built-in UI SHELL it is
// lazy-loaded, so an image whose default shell is a plugin-contributed UI never
// evaluated it — and with it went Tailwind's preflight, every utility class and the
// html/body/#root sizing rules. The alternative UI rendered unstyled, and `?ui=core`
// was the only way to see a styled viewer.
import "./app.css";
// Before anything that could strip the deep-link params: whether a run's link opened this page.
import "./utils/openedByRunLink";
import { createRoot } from "react-dom/client";
import React from "react";
import { runtime } from "@/runtime/config";
import ErrorBoundary from "./components/common/ErrorBoundary";
import { UiShellHost, loadPlugins } from "@/plugins";
import { loadFirstPicture } from "./firstPicture";
import { installConsoleCapture } from "@/utils/consoleCapture";

// First: the Console panel shows what the page logs from here on, start-up included.
installConsoleCapture();

// A page loaded before a deploy asks for lazy chunks the deploy removed. Reload once to pick up the
// new build rather than leaving a broken panel; the guard stops a loop if the chunk is really broken.
window.addEventListener("vite:preloadError", (event) => {
  const key = "ada:preloadReloadAt";
  try {
    if (Date.now() - Number(sessionStorage.getItem(key) ?? 0) < 30_000) return;
    sessionStorage.setItem(key, String(Date.now()));
  } catch {
    return; // no sessionStorage to guard a reload loop with: leave the error to the page
  }
  event.preventDefault();
  window.location.reload();
});

// Register built-in (build-time) plugins into the core registry before the UI
// mounts, so the slot hosts see a populated registry on first render. Plugins
// ship dormant (activation-gated), so this is a no-op for existing users.
// This also registers the built-in UI shell that `UiShellHost` mounts below.
loadPlugins();

// Start the REST transport lazily so flatbuffer/message handlers stay off the critical startup path.
// A page with no server (the static page with the model inlined, or a bare index.html) has nothing to connect to.
if (runtime.isRestMode() && !runtime.websocketDeactivated()) {
  void import("./utils/websocket/initWebSocket").then((m) => m.initWebSocket());
}

if (runtime.b64Gltf()) {
  void import("./utils/scene/handlers/update_scene_from_message").then((m) => m.load_base64_model());
} else {
  console.log("B64GLTF not attached.");
}
const container = document.getElementById("root");
// @ts-ignore
const root = createRoot(container); // create a root
// Last-resort boundary: a throw that escapes every inner panel boundary shows a
// reload card instead of a blank page.
// The root is the UI-SHELL HOST, not core's `App`: which UI mounts is resolved
// from the shell registry (`?ui=` > localStorage > build-time default > core).
// A stock build has exactly one shell registered and mounts the same `App` as
// before; an image built with an alternative UI overlaid boots into that one.
const render = () =>
  root.render(
    <ErrorBoundary variant="fullscreen" label="Viewer">
      <UiShellHost />
    </ErrorBoundary>,
  );
// The first picture's modules, loaded all together and there when the page is drawn.
const firstPicture = loadFirstPicture();
// A main window settles its dashboard session first (a duplicated tab must not
// share its original's); that asks other windows over a channel and waits a
// moment, only when the tab kept a session from before (a reload or a duplicate).
let hasSession = false;
try {
  hasSession = sessionStorage.length > 0 && Object.keys(sessionStorage).some((k) => k.startsWith("ada:dashboard-session:"));
} catch {
  // No sessionStorage: nothing to settle.
}
if (hasSession) {
  import("@/layout/windows")
    .then((m) => m.ensureDashboardSession())
    .catch(() => undefined)
    .then(() => firstPicture)
    .then(render);
} else {
  void firstPicture.then(render);
}
