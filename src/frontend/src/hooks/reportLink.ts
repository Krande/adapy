// The viewer opened on a stored report (`/?report=<id>`, from Admin > Reports): the address carries the
// report's id and nothing of its models. Read once, when the page loads, and then out of the address.

export const REPORT_PARAM = "report";

/** The report `search` names, or null. */
export function reportIdOf(search: string): string | null {
    const id = new URLSearchParams(search).get(REPORT_PARAM);
    return id && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id) ? id : null;
}

/** The viewer's address that opens report `id` as it was. */
export const reportViewerUrl = (id: string): string => `/?${new URLSearchParams({[REPORT_PARAM]: id})}`;

const PRESSED_KEY = "ada:report-pressed";

/** "Open as reported" was pressed for `id` on a page without a viewer: the page it leads to may open a
 *  shared copy, which is recorded, without asking. For this tab and the next page alone. */
export function notePressed(id: string): void {
    try {
        sessionStorage.setItem(PRESSED_KEY, id);
    } catch {
        // The viewer asks instead.
    }
}

/** Whether this page comes from that press; true once. */
export function takePressed(id: string): boolean {
    try {
        const pressed = sessionStorage.getItem(PRESSED_KEY) === id;
        sessionStorage.removeItem(PRESSED_KEY);
        return pressed;
    } catch {
        return false;
    }
}

const opened = typeof window === "undefined" ? null : reportIdOf(window.location?.search ?? "");

/** The report this page was opened on, or null. */
export const pageReport = (): string | null => opened;
