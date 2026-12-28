// `ctx.presentation` (1.53.0): the model shown as a picture -- a sea, a sun with shadows, painted and
// weathered steel -- for as long as a plugin asks for it (viewport/api/viewportPresentation.ts).
//
// What each plugin applies is kept here and handed to whichever viewport is on screen
// (`ViewportApi.applyPresentation`): again when another one comes on screen. A viewport shows one
// presentation at a time, the one that came last; when that is cleared, the one before it is back.
//
// Only the native (WebGPU) viewport draws it. `drawn()` says whether the one on screen does, and
// `subscribe` tells when that may have changed, so a plugin can offer to change viewport. `save` (1.54.0)
// makes a picture or a film of the view.

import { activeViewport, followActiveViewport, onActiveViewportChange, type ViewportApi } from "@/viewport/api/viewportApi";
import type { PresentationDescription, ViewportPresentation } from "@/viewport/api/viewportPresentation";
import type { PresentationFile } from "@/utils/scene/presentationExport";

export type {
  PresentationAppearance, PresentationDescription, PresentationFloating, PresentationMaterial, PresentationObjects,
  PresentationOcean,
} from "@/viewport/api/viewportPresentation";
export type { PresentationFile } from "@/utils/scene/presentationExport";

/** `ctx.presentation`. */
export interface PluginPresentation {
  /** Show `spec`, in place of what this plugin showed. Cheap to call again while a slider is dragged: only
   *  what differs is sent on (keep the same `objects` array as long as they have not changed). */
  apply: (spec: PresentationDescription) => void;
  /** Back to the plain view, or to what another plugin still shows. */
  clear: () => void;
  /** Whether the viewport on screen can show one: the native one, with a renderer that has the mode. */
  drawn: () => boolean;
  /** Called with `drawn()` when another viewport has come on screen. Returns an unsubscribe function. */
  subscribe: (cb: (drawn: boolean) => void) => () => void;
  /** Save the view as a PNG picture, or with `seconds` what is shown as an MP4 film of that length, as a
   *  download. Rejects when it cannot, saying why. 1.54.0, absent on an older core. */
  save?: (file?: PresentationFile) => Promise<void>;
}

/** By plugin id, the one that came last at the end. */
const applied = new Map<string, PresentationDescription>();
let viewport: ViewportApi | null = null;
let shown: ViewportPresentation | null = null;
let unfollow: (() => void) | null = null;

/** The viewport shows what came last, or nothing. */
function show(): void {
  const spec = [...applied.values()].at(-1);
  if (spec && shown) shown.update(spec);
  else if (spec) shown = viewport?.applyPresentation?.(spec) ?? null;
  else {
    shown?.remove();
    shown = null;
  }
}

function follow(): void {
  unfollow ??= followActiveViewport((next) => {
    viewport = next;
    show();
    return () => {
      shown?.remove();
      shown = null;
      viewport = null;
    };
  });
}

const drawn = (): boolean => activeViewport()?.drawsPresentation?.() ?? false;

export function makePluginPresentation(pluginId: string): PluginPresentation {
  return {
    apply(spec) {
      applied.set(pluginId, spec);
      if (unfollow) show();
      else follow();
    },
    clear() {
      if (!applied.delete(pluginId)) return;
      show();
      if (applied.size) return;
      unfollow?.();
      unfollow = null;
    },
    drawn,
    subscribe: (cb) => onActiveViewportChange(() => cb(drawn())),
    save: async (file = {}) => (await import("@/utils/scene/presentationExport")).savePresentation(shown, file),
  };
}

/** For tests: forget everything applied. */
export function resetPluginPresentation(): void {
  applied.clear();
  show();
  unfollow?.();
  unfollow = null;
}
