// Takes a model's names out of captured text (console lines, the action trail, a recorded trace): its
// path, its file name, the name without its extension, in any letter case and URL-encoded too. Pure.
// The server does the same to what the user typed, on the way to the issue tracker
// (`ada.comms.rest.report_model.hide_models`).

export const MODEL_WORD = "[model]";
/** A name without its extension counts from this length on: a shorter one is a common word. */
const STEM_MIN = 5;
const ENDS_ADDRESS = /[\s'"<>()[\]`|,;]/;

interface Folded {
    text: string;
    start: number[];
    end: number[];
}

type Unit = [char: string, start: number, end: number];

/** `%xx` runs as the characters they stand for; what is no UTF-8 stays as it is. */
function decoded(units: Unit[]): Unit[] {
    const out: Unit[] = [];
    const byte = (i: number): number | null => {
        const hex = units[i]?.[0] === "%" ? (units[i + 1]?.[0] ?? "") + (units[i + 2]?.[0] ?? "") : "";
        return /^[0-9a-f]{2}$/i.test(hex) ? parseInt(hex, 16) : null;
    };
    for (let i = 0; i < units.length; ) {
        const first = byte(i);
        const length = first === null ? 0 : first < 0x80 ? 1 : first >= 0xf0 ? 4 : first >= 0xe0 ? 3 : first >= 0xc2 ? 2 : 0;
        const bytes = Array.from({length}, (_, k) => byte(i + 3 * k));
        let char = "";
        if (length && !bytes.includes(null)) char = new TextDecoder().decode(new Uint8Array(bytes as number[]));
        if (char && !char.includes("\ufffd")) {
            out.push([char, units[i][1], units[i + 3 * length - 1][2]]);
            i += 3 * length;
        } else out.push(units[i++]);
    }
    return out;
}

/** `text` as names are compared, and where each character of it came from. */
function fold(text: string): Folded {
    let units: Unit[] = [];
    for (let i = 0; i < text.length; ) {
        const char = String.fromCodePoint(text.codePointAt(i)!);
        units.push([char, i, i + char.length]);
        i += char.length;
    }
    for (let pass = 0; pass < 3; pass++) {
        const before = units.length;
        units = decoded(units);
        if (units.length === before) break;
    }
    const out: Folded = {text: "", start: [], end: []};
    for (const [raw, start, end] of units) {
        const char = raw === "\\" ? "/" : raw === "+" ? " " : raw.normalize("NFD").toLowerCase().normalize("NFD");
        out.text += char;
        for (let i = 0; i < char.length; i++) {
            out.start.push(start);
            out.end.push(end);
        }
    }
    return out;
}

/** The words that name `paths`. */
export function namesOf(paths: Iterable<string>): string[] {
    const words = new Set<string>();
    for (const path of paths) {
        const name = path.replace(/[/\\]+$/, "").split(/[/\\]/).pop() ?? "";
        words.add(path).add(name);
        for (let stem = name; stem.lastIndexOf(".") > 0; ) {
            stem = stem.slice(0, stem.lastIndexOf("."));
            if (stem.length >= STEM_MIN) words.add(stem);
        }
    }
    return [...words].filter((w) => w.trim());
}

const wordChar = (c: string | undefined) => !!c && /[\p{L}\p{N}]/u.test(c);

/** What replaces `words` in a text, ready to be used on many texts. */
export function hider(words: readonly string[]): (text: string) => string {
    const folded = [...new Set(words.map((w) => fold(w).text))].filter(Boolean);
    if (!folded.length) return (text) => text;
    return (text) => {
        const t = fold(text);
        const spans: [number, number][] = [];
        for (const word of folded) {
            // A very short name without an extension counts only as a word of its own.
            const alone = word.length < STEM_MIN && !word.includes(".");
            for (let i = t.text.indexOf(word); i >= 0; i = t.text.indexOf(word, i + word.length)) {
                const last = i + word.length;
                if (alone && (wordChar(t.text[i - 1]) || wordChar(t.text[last]))) continue;
                let [start, end] = [t.start[i], t.end[last - 1]];
                if (t.text[i - 1] === "/") {
                    // Inside an address or a longer path: all of that names the model.
                    while (start > 0 && !ENDS_ADDRESS.test(text[start - 1])) start--;
                    while (end < text.length && !ENDS_ADDRESS.test(text[end])) end++;
                }
                spans.push([start, end]);
            }
        }
        spans.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
        let out = "";
        let at = 0;
        for (const [start, end] of spans) {
            if (end <= at) continue;
            if (start >= at) out += text.slice(at, start) + MODEL_WORD;
            at = end;
        }
        return out + text.slice(at);
    };
}
