// Inlines the vite-emitted entry JS and stylesheet into dist/index.html so
// the Python package's offline viewer can ship a single self-contained file
// (zipped to ../ada/visit/rendering/resources/index.zip).
//
// The entry JS and CSS file names come from the *HTML itself* — vite can
// emit several `index-*.js` chunks (e.g. a worker bootstrap alongside the
// app entry), so picking the alphabetically-first one off the filesystem
// would silently inline the wrong file.

const fs = require('fs');
const path = require('path');

const distPath = 'dist';
const assetsPath = path.join(distPath, 'assets');
const htmlFilePath = path.join(distPath, 'index.html');
const outputDir = '../ada/visit/rendering/resources';

// vite emits absolute URLs (`/assets/...`) when build.base = '/' and
// relative URLs (`./assets/...`) when base is empty/relative — accept both.
const SCRIPT_TAG_REGEX = /<script type="module" crossorigin src="(\.?\/assets\/(index-[^"]+\.js))"><\/script>/;
const LINK_TAG_REGEX = /<link rel="stylesheet" crossorigin href="(\.?\/assets\/(index-[^"]+\.css))">/;

// NOTE: the <!--UNIQUE_VERSION_PLACEHOLDER--> (build id + frontend sha) is replaced by the
// shared `versionInjectPlugin` during `vite build` (version-plugin.ts), so it's injected for
// every config — including the cloud `build:serve` path that never runs this script. By the
// time we read dist/index.html here it's already substituted; nothing to do for versioning.

let htmlContent = fs.readFileSync(htmlFilePath, 'utf8');

const scriptMatch = htmlContent.match(SCRIPT_TAG_REGEX);
const linkMatch = htmlContent.match(LINK_TAG_REGEX);

if (!scriptMatch || !linkMatch) {
    console.log("Entry script or stylesheet tag not found in dist/index.html — skipping inline.");
    process.exit(0);
}

const jsFileName = scriptMatch[2];   // e.g. index-DNVnpj1A.js
const cssFileName = linkMatch[2];

const jsContent = fs.readFileSync(path.join(assetsPath, jsFileName), 'utf8');
const cssContent = fs.readFileSync(path.join(assetsPath, cssFileName), 'utf8');

// Escape any in-bundle `</script>` / `</style>` substrings — minified
// JS regularly contains them as plain string literals (React's internal
// tag-building code is a known offender). Inlining as-is closes the
// outer <script> tag early, the rest of the JS gets parsed as HTML,
// and stray script-tag literals inside the JS get fetched as real
// `/assets/index-*.js` requests that 404 because we shipped a
// single-file bundle. The `<\/...` form is invisible to the JS parser
// but no longer matches the HTML tokenizer's end-tag rule.
function escapeScriptClosers(content) {
    return content.replace(/<\/(script|style)/gi, '<\\/$1');
}

// Use the function form of replace so `$1`, `$2`, `$&` in the inlined
// JS / CSS aren't interpreted as backreferences to the matched script
// or link tag's capture groups. Minified user code (regex helpers,
// React internals) routinely contains those tokens as plain strings;
// the string-form of replace would expand them and inject literal
// `<script src="/assets/index-XXX.js">` markers into the bundle, which
// the browser then parses as real script tags and 404s on.
const inlinedStyle = `<style>\n${escapeScriptClosers(cssContent)}\n</style>`;
const inlinedScript = `<script type="module" crossorigin>\n${escapeScriptClosers(jsContent)}\n</script>`;
// The WebGPU renderer (viewport/adacpp/rendererModule.ts) imports /wasm/adacpp_render.js, which a page opened from
// file:// cannot reach: inline it as base64 ahead of the app. Absent from public/wasm (no
// `pixi run wasm-adacpp`), the bundle is built without it and the renderer falls back to three.js.
const renderJs = path.join(distPath, 'wasm', 'adacpp_render.js');
const renderWasm = path.join(distPath, 'wasm', 'adacpp_render.wasm');
let inlinedRenderer = '';
if (fs.existsSync(renderJs) && fs.existsSync(renderWasm)) {
    const js = fs.readFileSync(renderJs).toString('base64');
    const wasm = fs.readFileSync(renderWasm).toString('base64');
    inlinedRenderer = `<script>window.ADACPP_RENDER_INLINE = {js: "${js}", wasm: "${wasm}"};</script>\n`;
    console.log(`WebGPU renderer inlined (${js.length + wasm.length} base64 bytes).`);
} else {
    console.warn('WARNING: public/wasm has no adacpp_render.js/.wasm -- this bundle has no WebGPU renderer, and CI rejects it if committed. Run `pixi run wasm-adacpp`.');
}

htmlContent = htmlContent.replace(LINK_TAG_REGEX, () => inlinedStyle);
htmlContent = htmlContent.replace(SCRIPT_TAG_REGEX, () => inlinedRenderer + inlinedScript);

fs.writeFileSync(htmlFilePath, htmlContent);
// The build has checked its own files; this is the page as it ships, with what was put into it above.
const checked = import('./ascii-scripts.mjs').then(({asciiError, nonAsciiScripts}) => {
    const bad = nonAsciiScripts([['index.html', htmlContent]]);
    if (bad.length) throw new Error(asciiError(bad));
});
console.log(`JavaScript (${jsFileName}) and CSS (${cssFileName}) embedded successfully.`);

// The zip entry carries the build id's time (the commit's, version-plugin.ts), so the same page gives the same zip.
const buildId = htmlContent.match(/window\.UNIQUE_VERSION_ID = (\d+);/);
const date = buildId ? new Date(Number(buildId[1])) : new Date();

// archiver 8 is ESM-only; a dynamic import() works from this CommonJS script on any Node >= 18.
checked.then(() => import('archiver')).then(({ZipArchive}) => {
    const output = fs.createWriteStream(path.join(outputDir, 'index.zip'));
    const archive = new ZipArchive({zlib: {level: 9}});

    output.on('close', () => {
        console.log(`index.zip was created: ${archive.pointer()} total bytes`);
    });
    archive.on('error', (err) => { throw err; });
    archive.pipe(output);
    archive.append(htmlContent, {name: 'index.html', date});
    archive.finalize();
}).catch((err) => { console.error(err); process.exit(1); });
