// The page's scripts are plain ASCII.
//
// A browser keeps a script's text at one byte a character while every character fits, and the whole of it
// at two as soon as one does not: a single arrow or ellipsis in a tooltip doubles what the file takes in
// memory. esbuild writes such characters in strings, templates and names as escapes (`charset: "ascii"`;
// Vite asks for utf8 by itself). It leaves regular expressions as they are; `asciiScripts()` escapes those.
// A tagged template (`String.raw`) can read its own source text, so it cannot be escaped: pass such text
// in as a `${"value"}`.
//
// `asciiScripts()` then looks at the finished files, so that nothing added after the minifier (another
// plugin, a worker, a comment that is kept) undoes it, and fails the build.

/** The setting itself, for `esbuild` in a Vite config. */
export const ASCII_OUTPUT = {charset: 'ascii'};

/**
 * What `code` holds above character 127: null for nothing, else how many and the first, as a line for a log.
 * @param {string} code
 * @returns {string | null}
 */
export function nonAscii(code) {
    const found = code.match(/[^\x00-\x7f]/g);
    if (!found) return null;
    const at = code.search(/[^\x00-\x7f]/);
    const char = `U+${found[0].charCodeAt(0).toString(16).toUpperCase().padStart(4, '0')}`;
    return `${found.length} characters above 127, the first ${char} in ${JSON.stringify(code.slice(Math.max(0, at - 40), at + 20))}`;
}

/**
 * The text of the scripts inside an HTML page (not of those it links to).
 * @param {string} html
 * @returns {string[]}
 */
export function inlineScripts(html) {
    // As a browser reads it: a script ends at the first closing tag, and comments hold none.
    return [...html.matchAll(/<!--[\s\S]*?-->|<script\b[^>]*>([\s\S]*?)<\/script\s*>/gi)].map((m) => m[1] ?? '').filter(Boolean);
}

/**
 * The scripts among `files` (name -> text) that are not plain ASCII, one line each.
 * @param {Iterable<[string, string]>} files
 * @returns {string[]}
 */
export function nonAsciiScripts(files) {
    const bad = [];
    for (const [name, text] of files) {
        const scripts = /\.html$/.test(name) ? inlineScripts(text) : /\.[cm]?js$/.test(name) ? [text] : [];
        for (const script of scripts) {
            const what = nonAscii(script);
            if (what) bad.push(`${name}: ${what}`);
        }
    }
    return bad;
}

const unit = (code) => `\\u${code.toString(16).toUpperCase().padStart(4, '0')}`;

/**
 * The regular expression literal `raw` in ASCII, matching the same.
 * @param {string} raw
 * @returns {string}
 */
export function escapeRegex(raw) {
    const byCodePoint = /[uv]/.test(raw.slice(raw.lastIndexOf('/') + 1));
    // An escaped pair first, so that the backslash of `\\` is not taken for the next character's. A character
    // that was escaped for no reason (`\…`) loses its backslash to the escape.
    return raw.replace(/\\([\x00-\x7f])|\\?([^\x00-\x7f])/gu, (all, _ascii, char) => {
        if (!char) return all;
        if (char.length === 1) return unit(char.charCodeAt(0));
        return byCodePoint ? `\\u{${char.codePointAt(0).toString(16).toUpperCase()}}` : unit(char.charCodeAt(0)) + unit(char.charCodeAt(1));
    });
}

/**
 * `code` with its regular expressions in ASCII; `parse` gives its syntax tree (ESTree with offsets).
 * @param {string} code
 * @param {(code: string) => object} parse
 * @returns {string}
 */
export function escapeRegexes(code, parse) {
    const found = [];
    const visit = (node) => {
        if (Array.isArray(node)) return node.forEach(visit);
        if (!node || typeof node.type !== 'string') return;
        if (node.regex) {
            if (nonAscii(code.slice(node.start, node.end))) found.push(node);
        } else for (const key in node) if (node[key] && typeof node[key] === 'object') visit(node[key]);
    };
    visit(parse(code));
    for (const {start, end} of found.sort((a, b) => b.start - a.start)) code = code.slice(0, start) + escapeRegex(code.slice(start, end)) + code.slice(end);
    return code;
}

/** The error for `bad`, what `nonAsciiScripts` found. */
export const asciiError = (bad) =>
    `scripts of the page must be plain ASCII (a tagged template? see ascii-scripts.mjs):\n  ${bad.join('\n  ')}`;

/** @returns {import('vite').Plugin} */
export function asciiScripts() {
    return {
        name: 'adapy-ascii-scripts',
        apply: 'build',
        transform: {
            // After TypeScript is gone. One module at a time: a chunk's syntax tree is much larger.
            order: 'post',
            handler(code, id) {
                if (!/\.[cm]?[jt]sx?($|\?)/.test(id) || !nonAscii(code)) return null;
                const escaped = escapeRegexes(code, (c) => this.parse(c));
                return escaped === code ? null : {code: escaped, map: null};
            },
        },
        // Written: after every plugin's last change to a chunk, a worker or the page.
        writeBundle(_options, bundle) {
            const text = (f) => (f.type === 'chunk' ? f.code : typeof f.source === 'string' ? f.source : Buffer.from(f.source).toString('utf8'));
            const scripts = Object.values(bundle).filter((f) => /\.(html|[cm]?js)$/.test(f.fileName));
            const bad = nonAsciiScripts(scripts.map((f) => [f.fileName, text(f)]));
            if (bad.length) this.error(asciiError(bad));
        },
    };
}
