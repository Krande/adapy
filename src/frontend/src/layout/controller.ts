// The panel controller a layout host installs (`setPanelController`, `./reveal`):
// what `reveal(id)` / `hide(id)` mean under the active preset.
//
// A panel with a binding is opened and closed through it -- its existing flag
// stays the truth, so every other opener keeps working. A panel without one is
// opened in its placement zone of the layout document (`./reducers`). Either
// way the panel's exclusive group is honoured: revealing one closes the others,
// and a minimised panel is restored.

import type { StoreApi } from "zustand/vanilla";

import { CLASSIC_PRESET_ID, type ZoneDef } from "./layout";
import type { LayoutStoreState } from "./layoutStore";
import { placementFor, type PanelId, type PresetId, type RegisteredPanel } from "./panel";
import { closePanel, gridOf, isOpenIn, openPanel, raiseFloat, restorePanel, updateGrid } from "./reducers";
import { dockForReveal } from "./presets/classicPlace";
import { getPanel, listPanels } from "./registry";
import type { PanelController } from "./reveal";
import { groupOf, setActiveTab, setGroupCollapsed } from "./splitTree";

export interface LayoutControllerOptions {
  preset: PresetId;
  zones: readonly ZoneDef[];
  store: StoreApi<LayoutStoreState>;
  context?: string;
  /** Whether exclusive groups hold right now. Default: always. */
  exclusive?: () => boolean;
}

export function createLayoutController({ preset, zones, store, context, exclusive }: LayoutControllerOptions): PanelController {
  const doc = () => store.getState().doc(preset, zones, context);
  const update = (fn: Parameters<LayoutStoreState["update"]>[2]) => store.getState().update(preset, zones, fn, context);

  const isOpen = (p: RegisteredPanel): boolean => (p.binding ? p.binding.isOpen() : isOpenIn(doc(), p.id));

  const close = (p: RegisteredPanel): void => {
    if (p.binding) p.binding.setOpen(false);
    else update((d) => closePanel(d, p.id));
  };

  /** The other open panels of `p`'s exclusive group. */
  const rivals = (p: RegisteredPanel): RegisteredPanel[] => {
    const group = p.constraints?.exclusiveGroup;
    if (!group || exclusive?.() === false) return [];
    return listPanels().filter((o) => o.id !== p.id && o.constraints?.exclusiveGroup === group && isOpen(o));
  };

  return {
    isOpen(id: PanelId) {
      const p = getPanel(id);
      return p ? isOpen(p) : false;
    },
    reveal(id: PanelId) {
      const p = getPanel(id);
      if (!p) return false;
      for (const other of rivals(p)) close(other);
      // Revealing a minimised panel brings it back out of the tray.
      if (doc().minimised.includes(p.id)) update((d) => restorePanel(d, p.id));
      // A composed shell's current mode may never have placed this panel anywhere at all --
      // core's own panels, almost always (adoptDockedPanels only ever adopts a PLUGIN panel
      // that names its own dock). Dock it into the document now, so the checks below always
      // have somewhere to find it instead of falling through to no placement at all. A no-op
      // in core's own UI and for any other preset (dockForReveal itself is also a no-op with no
      // composed shell served).
      if (preset === CLASSIC_PRESET_ID) update((d) => dockForReveal(d, p.id));
      // In the grid (freshly docked just above, or already there, BOUND panels included): bring
      // its group to the front -- its tab made active, its group expanded -- never moved out to
      // its own zone. A bound panel's flag is still the truth of whether it is open at all.
      const group = groupOf(gridOf(doc()), p.id);
      if (group) {
        update((d) => updateGrid(d, (g) => setGroupCollapsed(setActiveTab(g, p.id), group.id, false)));
        p.binding?.setOpen(true);
        return true;
      }
      if (doc().floats[p.id]) {
        update((d) => raiseFloat(d, p.id));
        p.binding?.setOpen(true);
        return true;
      }
      if (p.binding) {
        p.binding.setOpen(true);
        return true;
      }
      const placement = placementFor(p, preset);
      if (!placement || placement.parent) return false;
      const def = zones.find((z) => z.id === placement.zone);
      if (!def) return false;
      update((d) =>
        openPanel(d, p.id, {
          zone: def.id,
          float: def.kind === "float",
          rect: placement.float ? { x: 80, y: 80, w: placement.float.w, h: placement.float.h } : undefined,
          order: (other) => {
            const o = getPanel(other);
            return o ? placementFor(o, preset)?.order : undefined;
          },
        }),
      );
      return true;
    },
    hide(id: PanelId) {
      const p = getPanel(id);
      if (!p) return false;
      if (!p.binding && !isOpenIn(doc(), id)) return true;
      close(p);
      return true;
    },
  };
}
