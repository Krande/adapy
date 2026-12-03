// T3: Topology Output's "Transparent" view, as both viewports take it: everything of some
// models but the few kept (a beam, a stiffener, a girder) drawn translucent, in ITS OWN colour
// (never a fixed de-emphasising tint, unlike `./objectFade.ts`'s fade) -- so the few stay fully
// opaque while the rest reads as see-through, not greyed out. No three.js here.

/** What to put in Transparent view, as `ViewportApi.setTransparentView` takes it. Same shape as
 *  `ObjectFade` (`./objectFade.ts`) on purpose -- the two features overlay the same way, just
 *  with a different look and a different reason core never has to know. */
export interface TransparentView {
    /** By the source a model was loaded from (as `sourceOrigin` names it): the ids of that
     *  model's objects (a Scene tree row's `rangeId`) that stay fully opaque. Every other object
     *  of the model is drawn translucent; an empty set makes the model whole translucent. A
     *  model not named is left as it is. */
    readonly keep: ReadonlyMap<string, ReadonlySet<string>>;
    /** How opaque a translucent object is drawn, 0..1; 0 does not draw it at all. */
    readonly opacity: number;
}

export interface ViewportTransparentView {
    /** Put Transparent view over the objects `view` names, in place of what the last call put;
     *  null turns it off. A viewport without it leaves every model as it is. */
    setTransparentView?(view: TransparentView | null): void;
}
