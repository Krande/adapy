import React, {useId, useRef, useState} from "react";

// A longer explanation of one control: always there for a screen reader (`aria-describedby`), shown
// under the control on hover and on keyboard focus. Fixed, so the dialog's scroll area does not cut it.

const WIDTH = 272;

export const Tip: React.FC<{text: string; children: (describedBy: string) => React.ReactNode}> = ({text, children}) => {
    const id = useId();
    const ref = useRef<HTMLSpanElement>(null);
    const [at, setAt] = useState<React.CSSProperties | null>(null);
    const show = () => {
        const r = ref.current?.getBoundingClientRect();
        if (!r) return;
        const left = Math.max(8, Math.min(r.left, window.innerWidth - WIDTH - 8));
        // Above the control where there is little room below it.
        setAt(r.bottom > window.innerHeight - 140 ? {left, bottom: window.innerHeight - r.top + 4} : {left, top: r.bottom + 4});
    };
    const hide = () => setAt(null);
    return (
        <span
            ref={ref}
            className="inline-flex"
            onMouseEnter={show}
            onMouseLeave={hide}
            onFocus={(e) => {
                if (e.target.matches(":focus-visible")) show();
            }}
            onBlur={hide}
        >
            {children(id)}
            <span
                id={id}
                role="tooltip"
                style={at ? {...at, width: WIDTH} : undefined}
                className={at ? "pointer-events-none fixed z-10 rounded-sm border border-gray-600 bg-gray-900 px-2 py-1 text-xs text-gray-100 shadow-lg" : "sr-only"}
            >
                {text}
            </span>
        </span>
    );
};
