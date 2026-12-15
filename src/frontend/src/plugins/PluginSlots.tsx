// Core "slot host" components. These iterate the plugin registry and mount
// whatever plugins contributed — core never names a plugin. Every plugin panel
// is wrapped in the shared ErrorBoundary so a panel crash is contained (and the
// plugin is disabled for the session), never white-screening the viewer.

import React from "react";

import ErrorBoundary from "@/components/common/ErrorBoundary";
import { usePlacedElsewhereVersion } from "@/layout/usePlacedElsewhere";
import { useViewerStores } from "@/state/AdaViewerContext";
import { usePluginTheme } from "@/state/themeStore";
import { makePluginContext } from "./context";
import { usePluginUiStore } from "./pluginUiStore";
import {
  disablePlugin,
  getPanelsForRegion,
  type AdaPluginContext,
  type PanelSlot,
  type PluginRegion,
} from "./registry";

/** Render a single plugin panel body inside a per-plugin context. Throwing here
 * is caught by the surrounding ErrorBoundary. */
const PluginPanelBody: React.FC<{ ctx: AdaPluginContext; panel: PanelSlot }> = ({
  ctx,
  panel,
}) => {
  return <>{panel.render(ctx)}</>;
};

/** One plugin panel, in its plugin's context, inside the boundary that disables
 * the plugin when the panel throws. Shared by the region host below and by the
 * panel registry's body for a plugin slot (`@/layout/PluginPanelBody`). */
export const PluginPanelMount: React.FC<{ ctx: AdaPluginContext; panel: PanelSlot }> = ({
  ctx,
  panel,
}) => {
  const pluginId = ctx.pluginId;
  return (
    <ErrorBoundary
      label={`Plugin ${pluginId}`}
      fallback={(error, reset) => {
        disablePlugin(pluginId, `panel render threw: ${error.message}`);
        return (
          <div className="rounded-md border border-red-700/60 bg-gray-800/95 p-2 text-xs text-gray-100">
            <div className="font-semibold text-red-300">
              Plugin “{pluginId}” hit an error
            </div>
            <div className="mt-0.5 mb-1.5 break-words text-gray-400">
              {error.message}
            </div>
            <button
              type="button"
              onClick={reset}
              className="rounded-sm bg-gray-700 px-2 py-1 text-white hover:bg-gray-600"
            >
              Retry
            </button>
          </div>
        );
      }}
    >
      <PluginPanelBody ctx={ctx} panel={panel} />
    </ErrorBoundary>
  );
};

/** Mount every registered panel for a region. Panels with a top-bar button only
 * render while that button toggled them visible; buttonless panels render
 * whenever their activation predicate holds (data-present case).
 *
 * `excludeTabs` drops panels that opted into a Simulation tab (carry `asTab`) so
 * the region can coexist with the tabbed Simulation host without double-rendering
 * them — the tab host mounts those, this mounts the rest. */
export const PluginPanelRegion: React.FC<{
  region: PluginRegion;
  excludeTabs?: boolean;
  /** The host's frame around a panel that has none of its own to be closed by (`toggled`). */
  frame?: (panel: PanelSlot, mounted: React.ReactNode) => React.ReactNode;
  /** The host's place for each panel drawn (framed or not): the classic column's slot, which keeps it from overlapping the others. */
  slot?: (panel: PanelSlot, drawn: React.ReactNode) => React.ReactNode;
}> = ({ region, excludeTabs, frame, slot }) => {
  const stores = useViewerStores();
  // Subscribe to visibility so a top-bar toggle re-renders this region.
  const visible = usePluginUiStore((s) => s.visible);
  // ...and to the theme, so a theme switch repaints plugin panels with core's
  // own chrome rather than a render or two later.
  const theme = usePluginTheme();
  // ...and to the layout moving one of these panels to a group or window of its own.
  usePlacedElsewhereVersion();

  const baseCtx = makePluginContext("", stores, theme);
  const panels = getPanelsForRegion(region, baseCtx).filter(
    ({ panel }) => !excludeTabs || !panel.asTab,
  );
  if (panels.length === 0) return null;

  return (
    <>
      {panels
        // A panel with an open state of its own -- a top-bar button's, or one code opens
        // (`toggled`) -- is drawn while it is open; any other whenever it is active.
        .filter(({ panel }) => !(panel.topBarButton || panel.toggled) || visible[panel.id])
        .map(({ pluginId, panel }) => {
          const mounted = (
            <PluginPanelMount
              key={panel.id}
              ctx={makePluginContext(pluginId, stores, theme)}
              panel={panel}
            />
          );
          const drawn = frame && panel.toggled ? frame(panel, mounted) : mounted;
          if (slot) return <React.Fragment key={panel.id}>{slot(panel, drawn)}</React.Fragment>;
          return frame && panel.toggled ? <React.Fragment key={panel.id}>{drawn}</React.Fragment> : mounted;
        })}
    </>
  );
};

/** Top-bar buttons contributed by plugins (region "top-panel", panels carrying a
 * `topBarButton`). Each toggles its panel's visibility in the plugin UI store.
 * `isShown` leaves out the buttons a host's user turned off (the classic top
 * bar's "Top bar buttons" setting); their panels keep their visibility. */
export const PluginTopBarButtons: React.FC<{
  navBtnClass: (active: boolean) => string;
  isShown?: (panelId: string) => boolean;
}> = ({ navBtnClass, isShown }) => {
  const stores = useViewerStores();
  const visible = usePluginUiStore((s) => s.visible);
  const toggle = usePluginUiStore((s) => s.toggle);
  const theme = usePluginTheme();

  const baseCtx = makePluginContext("", stores, theme);
  // Every button, wherever the layout shows its panel: it is what opens and closes it.
  const panels = getPanelsForRegion("top-panel", baseCtx, { includePlacedElsewhere: true }).filter(
    ({ panel }) => panel.topBarButton && (!isShown || isShown(panel.id)),
  );
  if (panels.length === 0) return null;

  return (
    <>
      {panels.map(({ pluginId, panel }) => {
        const btn = panel.topBarButton!;
        const Icon = btn.icon;
        const active = !!visible[panel.id];
        return (
          <button
            key={panel.id}
            className={navBtnClass(active)}
            onClick={() => {
              toggle(panel.id);
              if (btn.onClick) {
                try {
                  btn.onClick(makePluginContext(pluginId, stores, theme));
                } catch (err) {
                  disablePlugin(pluginId, `top-bar onClick threw: ${String(err)}`);
                }
              }
            }}
            title={btn.label}
            aria-label={btn.label}
            aria-pressed={active}
            data-toolbar-button={panel.id}
          >
            <Icon />
          </button>
        );
      })}
    </>
  );
};
