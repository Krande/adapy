// The look of a text field, a text area or a native list on a dialog's card (`./ModalFrame`,
// gray-800): a lighter surface with an edge, so an empty field is seen, and a ring on keyboard
// focus. `outline-hidden` keeps the outline that forced-colours modes draw instead of the ring.

export const FIELD_CLASS =
    "w-full rounded-sm border border-gray-500 bg-gray-700 px-2 py-1 text-white " +
    "focus-visible:border-blue-400 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-blue-400";
