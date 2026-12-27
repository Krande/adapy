// The Minimal preset's icons, by the element list's names (`./elements`): core's command glyphs
// and the classic top bar's panel icons, plus a gear and a question mark of the same stroke.

import React from "react";

import TreeViewIcon from "@/components/icons/TreeViewIcon";
import StorageIcon from "@/components/icons/StorageIcon";
import SimulationRunsIcon from "@/components/icons/SimulationRunsIcon";

import {
  ClearSelectionIcon,
  FitSelectionIcon,
  HideIcon,
  InfoIcon,
  IsolateIcon,
  MeasureIcon,
  OpenIcon,
  SectionIcon,
  ShowAllIcon,
} from "../../commandIcons";
import type {MinimalIcon} from "./elements";

const stroke = (body: React.ReactNode, name: string): React.FC => {
  const Icon: React.FC = () => (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      {body}
    </svg>
  );
  Icon.displayName = `${name}Icon`;
  return Icon;
};

export const SettingsIcon = stroke(
  <>
    <circle cx="12" cy="12" r="3" />
    <path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1" />
  </>,
  "Settings",
);
export const HelpIcon = stroke(
  <>
    <circle cx="12" cy="12" r="9" />
    <path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6V14M12 17.5h0" />
  </>,
  "Help",
);
export const MoreIcon = stroke(<path d="M5 12h0M12 12h0M19 12h0" strokeWidth="3" />, "More");
export const HideRailIcon = stroke(<path d="m12 6-6 6 6 6M19 6l-6 6 6 6" />, "HideRail");
export const ShowRailIcon = stroke(<path d="m9 5 7 7-7 7" />, "ShowRail");
export const CloseIcon = stroke(<path d="m6 6 12 12M18 6 6 18" />, "Close");

/** The classic top bar's icons are sized by their own SVGs; these boxes keep them in step with the glyphs. */
const sized = (C: React.FC, name: string): React.FC => {
  const Icon: React.FC = () => (
    <span className="inline-flex h-4 w-4 items-center justify-center [&>svg]:h-4 [&>svg]:w-4" aria-hidden="true">
      <C />
    </span>
  );
  Icon.displayName = `${name}Icon`;
  return Icon;
};

export const MINIMAL_ICONS: Readonly<Record<MinimalIcon, React.FC>> = {
  open: OpenIcon,
  tree: sized(TreeViewIcon, "Tree"),
  properties: InfoIcon,
  section: SectionIcon,
  measure: MeasureIcon,
  "show-all": ShowAllIcon,
  storage: sized(StorageIcon, "Storage"),
  simulations: sized(SimulationRunsIcon, "Simulation runs"),
  settings: SettingsIcon,
  help: HelpIcon,
  "fit-selection": FitSelectionIcon,
  hide: HideIcon,
  isolate: IsolateIcon,
  clear: ClearSelectionIcon,
};
