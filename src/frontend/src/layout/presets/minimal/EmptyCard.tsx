// The frame of the card in the middle of an empty view: a title and a close button that stay put
// while the rest scrolls on a low screen, so the button is always in reach and never over the text.

import React from "react";

import {useIsMobile} from "@/utils/useIsMobile";

import {closeEmptyCard} from "./emptyCardStore";
import {useEscapeBelow} from "./escape";
import {CloseIcon} from "./icons";
import {useObjectInfoHere} from "./PropertiesPanel";

/** Mounted only while the card is drawn: Escape is its own no longer than that. */
export function EmptyCard({title, className, children}: {title: string; className: string; children: React.ReactNode}) {
  const ref = React.useRef<HTMLDivElement>(null);
  const close = () => closeEmptyCard(ref.current);
  // The object info panel closes on Escape as well, and is the one opened later: it goes first.
  const infoOpen = useObjectInfoHere(useIsMobile());
  useEscapeBelow(!infoOpen, close);
  return (
    <div ref={ref} className={`${className} pointer-events-auto relative flex max-h-full max-w-full flex-col text-center`}>
      <div className="shrink-0 px-12 pb-2 pt-6 text-lg font-semibold">{title}</div>
      <div className="flex min-h-0 flex-col items-center gap-3 overflow-y-auto px-6 pb-6 pt-1" data-testid="minimal-empty-body">
        {children}
      </div>
      {/* Last, so that Tab reaches the ways to open first. */}
      <button
        type="button"
        className="absolute right-1.5 top-1.5 inline-flex h-8 w-8 items-center justify-center rounded hover:bg-white/10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400 pointer-coarse:h-11 pointer-coarse:w-11"
        data-testid="minimal-empty-close"
        aria-label="Close the opening panel"
        title="Close the opening panel"
        onClick={close}
      >
        <CloseIcon />
      </button>
    </div>
  );
}
