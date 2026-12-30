// The button that says which user interface is on screen and offers the others. It is pinned in the
// classic top bar and sits in the Minimal layout's tool rail; the phone's "More" lists the same rows.

import React from "react";

import {PositionedMenu, type KebabMenuItem} from "@/components/common/PositionedMenu";
import {activeUiShellVersion, subscribeActiveUiShell} from "@/plugins/uiShells";

import {activeUiChoiceKey, listUiChoices, pickUiChoice, uiChoiceReloads, type UiChoice} from "./uiChoices";

/** Two panes in a window: the arrangement of the interface. */
export const UiPickerIcon: React.FC = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    <rect x="3" y="4" width="18" height="16" rx="2" />
    <path d="M9 4v16M9 10h12" />
  </svg>
);

const CheckIcon = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" role="img" aria-label="On screen now:">
    <path d="m5 12 5 5 9-10" />
  </svg>
);

/** The interfaces and the key of the one on screen, followed as it changes. */
export function useUiChoices(): {choices: UiChoice[]; active: string} {
  React.useSyncExternalStore(subscribeActiveUiShell, activeUiShellVersion, activeUiShellVersion);
  return {choices: listUiChoices(), active: activeUiChoiceKey()};
}

/** What a row's tooltip says: the interface, and that picking it reloads the page where it does. */
export function uiChoiceTitle(c: UiChoice): string {
  return [c.description, uiChoiceReloads(c) ? "Reloads the page." : null].filter(Boolean).join(" ");
}

/** The mark in front of a row: a tick for the one on screen, the same room for the others. */
export const UiChoiceMark: React.FC<{active: boolean}> = ({active}) => (
  <span className="inline-flex w-3.5 shrink-0 justify-center">{active && <CheckIcon />}</span>
);

export function uiPickerItems(choices: readonly UiChoice[], active: string): KebabMenuItem[] {
  return choices.map((c) => ({
    key: c.key,
    label: c.label,
    icon: <UiChoiceMark active={c.key === active} />,
    title: uiChoiceTitle(c),
    onClick: () => pickUiChoice(c.key, "switcher"),
  }));
}

interface Props {
  testId: string;
  /** The button's classes, by whether its menu is open. */
  className: (open: boolean) => string;
  /** The button's content for the interface on screen. */
  children: (label: string) => React.ReactNode;
}

export const UiPicker: React.FC<Props> = ({testId, className, children}) => {
  const {choices, active} = useUiChoices();
  const ref = React.useRef<HTMLButtonElement>(null);
  const [open, setOpen] = React.useState(false);
  if (choices.length < 2) return null;
  const label = choices.find((c) => c.key === active)?.label ?? active;
  return (
    <>
      <button
        ref={ref}
        type="button"
        className={className(open)}
        data-testid={testId}
        title={`User interface: ${label}. Press to change it.`}
        aria-label={`User interface: ${label}`}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        {children(label)}
      </button>
      {open && (
        <PositionedMenu
          header="User interface"
          items={uiPickerItems(choices, active)}
          anchor={{kind: "rect", getRect: () => ref.current?.getBoundingClientRect()}}
          ignoreOutsideRef={ref}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
};
