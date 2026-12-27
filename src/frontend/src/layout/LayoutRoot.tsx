// The layout engine's root: the classic preset, once the saved prefs are loaded.
// The preset loads as a chunk of its own. With the opt-in flag (`?preset=minimal`,
// `./presets/presetFlag`), the Minimal preset is drawn instead; without it,
// nothing here differs from the classic UI.

import React, {Suspense, useEffect} from "react";
import {useStore} from "zustand";

import {layoutStore} from "./layoutStore";
import {startupPreset} from "./presets/presetFlag";
import {viewerLayoutPersistence} from "./viewerPersistence";

const ClassicLayout = React.lazy(() => import("./presets/classic"));
const MinimalLayout = React.lazy(() => import("./presets/minimal/MinimalLayout"));

export default function LayoutRoot() {
  const hydrated = useStore(layoutStore, (s) => s.hydrated);
  useEffect(() => {
    if (!layoutStore.getState().hydrated) void layoutStore.getState().hydrate(viewerLayoutPersistence());
  }, []);
  if (!hydrated) return null;
  return <Suspense fallback={null}>{startupPreset() === "minimal" ? <MinimalLayout /> : <ClassicLayout />}</Suspense>;
}
