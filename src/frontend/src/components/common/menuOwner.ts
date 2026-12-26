// A context menu belongs to the panel (or view) it was opened from: when that element leaves the
// page or is hidden (zero size: display:none on it or a parent, a collapsed drawer), the menu is
// left pointing at nothing and closes. Watched with a ResizeObserver, which reports both, so
// nothing runs while the owner stays as it is.

/** Whether ``el`` is gone from the page or drawn at no size. */
export function ownerGone(el: {isConnected?: boolean; getClientRects?: () => {length: number}}): boolean {
    if (el.isConnected === false) return true;
    if (typeof el.getClientRects === "function" && el.getClientRects().length === 0) return true;
    return false;
}

type ObserverCtor = new (cb: () => void) => {observe(el: Element): void; disconnect(): void};

/** Call ``onGone`` once when ``owner`` goes; returns the stop. A no-op without a ResizeObserver. */
export function watchMenuOwner(
    owner: Element | null | undefined,
    onGone: () => void,
    Observer: ObserverCtor | undefined = typeof ResizeObserver !== "undefined" ? (ResizeObserver as unknown as ObserverCtor) : undefined,
    gone: (el: Element) => boolean = ownerGone,
): () => void {
    if (!owner || !Observer) return () => {};
    let done = false;
    const ro = new Observer(() => {
        if (done || !gone(owner)) return;
        done = true;
        ro.disconnect();
        onGone();
    });
    ro.observe(owner);
    return () => {
        done = true;
        ro.disconnect();
    };
}
