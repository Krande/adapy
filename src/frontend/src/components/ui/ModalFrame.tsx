import React, {useEffect, useId, useRef} from "react";

// A modal card over the page, styled as core's confirm / prompt dialogs (`./AppDialogs`): a title,
// a body, a row of buttons. Escape or a click outside closes it; focus starts inside and returns
// where it was.
//
// The card is never taller than the window: the title, the optional rows and the buttons keep their
// height, and the body between them is the one part that scrolls. Content should not add a scroll box
// of its own for its whole height.

const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])";

const isRadio = (el: Element | null): el is HTMLInputElement => el?.tagName === "INPUT" && (el as HTMLInputElement).type === "radio";
const sameStop = (a: Element | null, b: Element): boolean =>
    a === b || (isRadio(a) && isRadio(b) && !!a.name && a.name === b.name && a.form === b.form);

/** The elements Tab stops at: a group of radio buttons is one stop, its checked button. */
function tabStops(els: readonly HTMLElement[]): HTMLElement[] {
    return els.filter((el) => !isRadio(el) || el.checked || !els.some((o) => isRadio(o) && o.checked && sameStop(o, el)));
}

export interface ModalFrameProps {
    title: string;
    onClose: () => void;
    /** A row between the title and the body that stays in view (tabs, say). */
    header?: React.ReactNode;
    /** A row between the body and the buttons that stays in view (what to know before pressing one). */
    notice?: React.ReactNode;
    /** The buttons under the body; a Close button when omitted. */
    footer?: React.ReactNode;
    /** Tailwind max-width class of the card. */
    width?: string;
    children: React.ReactNode;
    testId?: string;
}

export const ModalFrame: React.FC<ModalFrameProps> = ({title, onClose, header, notice, footer, width = "max-w-md", children, testId}) => {
    const titleId = useId();
    const cardRef = useRef<HTMLDivElement>(null);

    useEffect(() => {
        const before = document.activeElement as HTMLElement | null;
        cardRef.current?.querySelector<HTMLElement>(FOCUSABLE)?.focus();
        return () => before?.focus?.();
    }, []);

    const onKeyDown = (e: React.KeyboardEvent) => {
        if (e.key === "Escape") {
            e.preventDefault();
            e.stopPropagation();
            onClose();
            return;
        }
        if (e.key !== "Tab") return;
        const els = tabStops(Array.from(cardRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []));
        if (els.length === 0) return;
        const first = els[0];
        const last = els[els.length - 1];
        if (e.shiftKey && (document.activeElement === cardRef.current || sameStop(document.activeElement, first))) {
            e.preventDefault();
            last.focus();
        } else if (!e.shiftKey && sameStop(document.activeElement, last)) {
            e.preventDefault();
            first.focus();
        }
    };

    return (
        <div
            // Over the floating panels (z-[60]); under the dropdowns and pickers (z-[70]) and core's
            // confirm / alert (z-[80]), which the content may open.
            className="fixed inset-0 z-[65] flex items-center justify-center bg-black/40 p-4"
            onMouseDown={(e) => {
                if (e.target === e.currentTarget) onClose();
            }}
        >
            <div
                ref={cardRef}
                role="dialog"
                aria-modal="true"
                aria-labelledby={titleId}
                data-testid={testId}
                // A click on the card's text leaves the focus on the card, not on the page behind it,
                // where neither Escape nor Tab would reach the dialog.
                tabIndex={-1}
                onKeyDown={onKeyDown}
                // dvh: what a phone's address bar leaves; 2rem: the overlay's padding. The card is dark in
                // every theme, so the browser's own parts (scrollbars, a select's list) are too.
                className={`flex max-h-[calc(100dvh-2rem)] w-full outline-none flex-col ${width} [color-scheme:dark] rounded-sm border border-gray-700 bg-gray-800 text-gray-100 shadow-xl`}
            >
                <div id={titleId} className="shrink-0 px-4 py-3 border-b border-gray-700 text-sm font-semibold">
                    {title}
                </div>
                {header && (
                    <div className="shrink-0 px-4 pt-3 text-sm" data-modal-header="">
                        {header}
                    </div>
                )}
                <div className="scrollbar min-h-0 max-h-[70vh] overflow-y-auto px-4 py-3 text-sm" data-modal-body="">
                    {children}
                </div>
                {notice && (
                    <div className="shrink-0 border-t border-gray-700 px-4 py-2 text-sm" data-modal-notice="">
                        {notice}
                    </div>
                )}
                <div className="shrink-0 px-4 py-3 border-t border-gray-700 flex items-center justify-end gap-2">
                    {footer ?? <ModalButton onClick={onClose}>Close</ModalButton>}
                </div>
            </div>
        </div>
    );
};

export const ModalButton: React.FC<{
    onClick: () => void;
    primary?: boolean;
    disabled?: boolean;
    title?: string;
    /** Working: looks disabled and does nothing, but keeps the focus. */
    busy?: boolean;
    ref?: React.Ref<HTMLButtonElement>;
    children: React.ReactNode;
}> = ({onClick, primary, disabled, title, busy, ref, children}) => (
    <button
        ref={ref}
        type="button"
        onClick={busy ? undefined : onClick}
        disabled={disabled}
        aria-disabled={busy || undefined}
        title={title}
        className={
            "px-3 py-1 rounded-sm text-xs disabled:opacity-50 " +
            (busy ? "opacity-50 " : "") +
            (primary ? "bg-blue-700 hover:bg-blue-600 text-white" : "bg-gray-700 hover:bg-gray-600")
        }
    >
        {children}
    </button>
);
