import {useEffect, useRef, useState} from "react";

/** How long a value that changed at `now` is still held back, when one was last let through at
 *  `lastShownAt`: nothing once `everyMs` has passed since. */
export function holdDelay(now: number, lastShownAt: number, everyMs: number): number {
    return Math.max(0, Math.min(everyMs, lastShownAt + everyMs - now));
}

const realNow = () => performance.now();

/** `value`, but while `hold` is true let through at most once every `everyMs`: the latest value
 *  always arrives, at the end of the interval or the moment `hold` ends. Without `hold` it is
 *  `value` itself, with no render of its own.
 *
 *  For a consumer whose work per change grows with everything it shows (a tree that rebuilds every
 *  row object), fed by a producer that changes once per item of a long batch: per-item work that
 *  grows with the batch is quadratic, a few rebuilds during it are not.
 *
 *  `now` is the clock the interval is measured on, in ms; a test supplies its own. */
export function useValueHeldWhile<T>(value: T, hold: boolean, everyMs: number, now: () => number = realNow): T {
    const shown = useRef(value);
    const latest = useRef(value);
    const shownAt = useRef(0);
    const [, redraw] = useState(0);
    latest.current = value;
    if (!hold) shown.current = value;
    useEffect(() => {
        if (!hold || shown.current === value) return;
        const timer = setTimeout(() => {
            shownAt.current = now();
            shown.current = latest.current;
            redraw((n) => n + 1);
        }, holdDelay(now(), shownAt.current, everyMs));
        return () => clearTimeout(timer);
    }, [value, hold, everyMs, now]);
    return shown.current;
}
