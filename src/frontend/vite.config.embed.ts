import {defineConfig, type Plugin} from 'vite';
import react from '@vitejs/plugin-react';

// @ts-ignore
import path from 'path';
// @ts-ignore
import fs from 'fs';
import {versionInjectPlugin} from './version-plugin';
import {adapyPluginsResolver} from './vite.plugin-resolver.mjs';

// Embed bundle — produces a single self-contained ESM that exports
// `mountViewer` for paradoc to consume from its `vendor/ada-viewer/`.
// Bundles three.js + React + adapy's selection-tree / info panels
// inline (no externals) so paradoc drops the artifact in without
// coordinating dep versions. CSS (the @tailwind base scanned across
// src/**/*.tsx) is inlined into the JS via the `inlineCssAtRuntime`
// plugin below — keeps the embed strictly single-file.
//
// Output: src/frontend/dist-embed/index.js + index.d.ts. The build checks no
// types: `tsc --noEmit -p tsconfig.embed.json` does.

// Vite's library build extracts imported CSS to a sibling style.css.
// paradoc wants one file, so collect every emitted .css asset, fold
// the contents into an IIFE that injects a <style> tag on module
// load, and prepend that IIFE to the JS bundle. The data-* sentinel
// makes re-loading idempotent: a second mountViewer() doesn't pile
// on duplicate styles.
function inlineCssAtRuntime(): Plugin {
    // Vite in library mode with `cssCodeSplit:false` emits the CSS
    // through a side-channel that doesn't show up in Rollup's
    // `bundle` map at `generateBundle` time. Easiest reliable hook
    // is `writeBundle`: read the freshly-written .css files off
    // disk, prepend a style-injection IIFE to index.js, and rm the
    // sidecar so paradoc consumes a single artifact.
    return {
        name: 'inline-css-at-runtime',
        writeBundle(options) {
            const outDir = options.dir || path.resolve(__dirname, 'dist-embed');
            const entries = fs.readdirSync(outDir);
            const cssFiles = entries.filter((f: string) => f.endsWith('.css'));
            if (cssFiles.length === 0) return;
            const css = cssFiles
                .map((f: string) => fs.readFileSync(path.join(outDir, f), 'utf8'))
                .join('\n');
            // Lazy CSS injector — exposed on `globalThis` so embed/index.ts
            // calls it the first time `mountViewer` runs. We can't IIFE-inject
            // at module-load: when the host (paradoc) bundles the embed and
            // configures `inlineDynamicImports: true`, the module is evaluated
            // eagerly even though the *consumer* imports it dynamically — so
            // an IIFE would dump 40+ KB of Tailwind utilities into the host
            // document at app boot. Paradoc's own Tailwind classes (`.hidden`,
            // `.md:flex`, …) then lose the cascade to our later-injected ones,
            // breaking the desktop sidebar toggle and other display utilities.
            //
            // CSS scoping: we wrap the entire injected stylesheet in
            // `@scope (.ada-viewer-scope) { ... }`. Without this the embed's
            // Tailwind reset (`body{...}`, `html,:host{...}`, `*,::before{...}`,
            // `code,kbd,samp,pre{...}`) leaks into the host page on first
            // mount and clobbers the host's own typography / dark mode
            // (paradoc bug: inline `<code>` styles flipped after a 3D viewer
            // was loaded because the vendor's later-declared utility classes
            // beat paradoc's `:where()`-wrapped dark variants on cascade
            // order). `@scope` constrains every selector inside to descendants
            // of `.ada-viewer-scope`, which mountViewer applies to its mount
            // element — so the embed still styles itself but the host page
            // is unaffected. Browser support: Chrome 118+, Safari 17.4+,
            // Firefox 128+ (all current as of 2025).
            const scopedCss =
                `@scope (.ada-viewer-scope) {\n${css}\n}\n`;
            const injection =
                `;globalThis.__adaViewerEmbedInjectCss=function(){` +
                `if(typeof document==='undefined')return;` +
                `if(document.querySelector('style[data-ada-viewer-embed]'))return;` +
                `var s=document.createElement('style');` +
                `s.setAttribute('data-ada-viewer-embed','');` +
                `s.textContent=${JSON.stringify(scopedCss)};` +
                `document.head.appendChild(s);` +
                `};\n`;
            const jsPath = path.join(outDir, 'index.js');
            const js = fs.readFileSync(jsPath, 'utf8');
            fs.writeFileSync(jsPath, injection + js);
            for (const f of cssFiles) {
                try {
                    fs.unlinkSync(path.join(outDir, f));
                } catch {
                    /* already gone */
                }
            }

            // Copy the hand-maintained `embed/index.d.ts` (public
            // type contract paradoc consumes) next to `index.js`.
            // Hand-written because tsc would otherwise emit a tree
            // mirroring every imported src file or trip on `rootDir`.
            const dtsSrc = path.resolve(__dirname, 'embed/index.d.ts');
            const dtsDst = path.join(outDir, 'index.d.ts');
            try {
                fs.copyFileSync(dtsSrc, dtsDst);
            } catch (err) {
                console.warn('[inline-css-at-runtime] failed to copy index.d.ts:', err);
            }
        },
    };
}

// The embed inlines every dynamic import (`inlineDynamicImports`: paradoc wants one file), so the
// lazy chunks the full app only loads on demand would all land in it: the classic shell (`@/app`)
// and its panels (admin, storage, asset search, convert -- loaded by the panel catalogue), and the
// MP4 animation export (mediabunny). The embed opens none of them; this resolves those dynamic
// imports to an empty module instead. Static imports are untouched (a missing export there would
// fail the build), and the stub is inert: evaluating it does nothing, a loader that gets it finds
// no default export.
const EMBED_STUB = '\0ada-embed-stub';
function stubAppOnlyDynamicImports(): Plugin {
    const fromImporter = [/src\/layout\/corePanels\.ts$/, /src\/layout\/classicBodies\.ts$/];
    const target = [/animationExport\/exportAnimation$/];
    return {
        name: 'stub-app-only-dynamic-imports',
        resolveDynamicImport(specifier, importer) {
            if (typeof specifier !== 'string' || !importer) return null;
            if (fromImporter.some((r) => r.test(importer)) || target.some((r) => r.test(specifier))) return EMBED_STUB;
            return null;
        },
        load(id) {
            return id === EMBED_STUB ? 'export default undefined;\n' : null;
        },
    };
}

// `new Worker(new URL("./x.worker.ts", import.meta.url), ...)` makes Vite emit the worker as a file of its
// own, addressed from the server's root (`/assets/...`), where a page that embeds the viewer has nothing.
// This inlines such a worker, as `?worker&inline` does for the others.
const WORKER_FILE =
    /new Worker\(\s*new URL\(\s*(["'])(\.{1,2}\/[^"']+)\1\s*,\s*import\.meta\.url\s*,?\s*\)\s*(?:,\s*\{[^{}]*\}\s*)?,?\s*\)/g;
function inlineWorkerFiles(): Plugin {
    return {
        name: 'inline-worker-files',
        enforce: 'pre',
        transform(code, id) {
            if (id.includes('/node_modules/') || !/\.tsx?$/.test(id)) return null;
            const imports: string[] = [];
            const out = code.replace(WORKER_FILE, (_match, _quote, file) => {
                const name = `__adaInlineWorker${imports.length}`;
                imports.push(`import ${name} from ${JSON.stringify(`${file}?worker&inline`)};\n`);
                return `new ${name}()`;
            });
            return imports.length ? {code: imports.join('') + out, map: null} : null;
        },
    };
}

// Fails the build when it makes more than the one file, or when the Pyodide module itself gets in
// instead of its stub: the alias below only knows the `@/` spelling of its path.
function checkSingleFile(): Plugin {
    return {
        name: 'check-single-file',
        generateBundle(_options, bundle) {
            for (const file of Object.values(bundle)) {
                const real = file.type === 'chunk' && file.moduleIds.find((id) => /\/src\/utils\/pyodide\/pyodide_(converter|worker)\b/.test(id));
                if (real) this.error(`The embed must not hold Pyodide: ${real} is in ${file.fileName}, not embed/stubs/pyodide_converter.ts.`);
            }
        },
        // The worker files and the CSS (folded into index.js by inlineCssAtRuntime) are only listed here.
        writeBundle(_options, bundle) {
            const extra = Object.keys(bundle).filter((name) => name !== 'index.js' && !name.endsWith('.css'));
            if (extra.length) this.error(`The embed must be one file, but the build also made: ${extra.join(', ')}.`);
        },
    };
}

export default defineConfig({
    publicDir: false,
    plugins: [react(), inlineCssAtRuntime(), versionInjectPlugin(), adapyPluginsResolver(), stubAppOnlyDynamicImports(), inlineWorkerFiles(), checkSingleFile()],
    define: {
        // Library mode leaves `process.env.NODE_ENV` alone, so React shipped its development
        // build (react-dom.development: ~0.8 MB against ~0.13 MB) and its dev-only checks.
        'process.env.NODE_ENV': JSON.stringify('production'),
        // src/runtime/embedBuild.ts: embed-only UI choices, e.g. no MP4 export button (its
        // encoder is stubbed above).
        __ADA_EMBED__: 'true',
    },
    resolve: {
        // Array form so the exact-match pyodide stub is checked BEFORE the
        // broad "@" prefix alias. The embed never runs an in-browser Pyodide
        // conversion, but `@/utils/pyodide/pyodide_converter` is still reachable
        // through overlay_file_in_scene → services/conversion; its
        // `new Worker(new URL(...))` would otherwise emit a separate
        // pyodide_worker chunk and break paradoc's single-file embed. Aliasing
        // it to a worker-free stub keeps pyodide out of the embed bundle.
        alias: [
            {
                find: /^@\/utils\/pyodide\/pyodide_converter$/,
                replacement: path.resolve(__dirname, 'embed/stubs/pyodide_converter.ts'),
            },
            {find: '@', replacement: path.resolve(__dirname, 'src')},
        ],
    },
    build: {
        outDir: path.resolve(__dirname, 'dist-embed'),
        emptyOutDir: true,
        sourcemap: false,
        target: 'es2022',
        // We inline CSS into JS via the plugin above; this just keeps
        // any sidecar that slips through under one predictable name.
        cssCodeSplit: false,
        lib: {
            entry: path.resolve(__dirname, 'embed/index.ts'),
            formats: ['es'],
            fileName: () => 'index.js',
        },
        rollupOptions: {
            // Bundle everything — no externals. paradoc just imports a
            // single file with no peer-dep choreography.
            external: [],
            output: {
                inlineDynamicImports: true,
            },
        },
    },
});
