import {execFileSync} from "child_process";
import type {Plugin} from "vite";

// Replace the <!--UNIQUE_VERSION_PLACEHOLDER--> in index.html with the build id + frontend git
// sha, for EVERY vite config (default / serve / embed). The cloud viewer builds via
// vite.config.serve.ts, which doesn't run embed-script.cjs — so without this the hosted viewer
// showed "Build: 0" and no frontend sha. transformIndexHtml runs on the emitted HTML in all
// build paths, so version info is injected once, consistently.
//
// The build id is the time of the commit, not of the build: two builds of one commit give the same
// page, and embed-script.cjs stamps the zip entry with it too.
const BUNDLE = "src/ada/visit/rendering/resources/index.zip";

function git(...args: string[]): string {
    return execFileSync("git", args, {stdio: ["ignore", "pipe", "ignore"]}).toString().trim();
}

/** Milliseconds: the commit's time, else SOURCE_DATE_EPOCH (seconds), else now. */
function buildTime(): number {
    let seconds = "";
    try {
        seconds = git("log", "-1", "--format=%ct");
    } catch {
        seconds = process.env.SOURCE_DATE_EPOCH ?? "";
    }
    return /^\d+$/.test(seconds) ? Number(seconds) * 1000 : Date.now();
}

export function versionInjectPlugin(): Plugin {
    return {
        name: "adapy-version-inject",
        transformIndexHtml(html) {
            let sha = "";
            try {
                sha = git("rev-parse", "--short", "HEAD");
                // Not counting the bundle and its stamp, which the build itself writes.
                const dirty =
                    git("status", "--porcelain", "--", ":/", `:(top,exclude)${BUNDLE}`, `:(top,exclude)${BUNDLE}.inputs`)
                        .length > 0;
                if (dirty) sha += "-dirty";
            } catch {
                // No git tree (docker/CI building from a copied source). Fall back to the commit
                // the CI runner exposes via env so the hosted bundle still carries a sha.
                const env =
                    process.env.GITHUB_SHA ||
                    process.env.CI_COMMIT_SHA ||
                    process.env.FORGEJO_SHA ||
                    process.env.GIT_SHA ||
                    "";
                sha = env ? env.slice(0, 8) : "";
            }
            const ts = buildTime();
            return html.replace(
                /<!--UNIQUE_VERSION_PLACEHOLDER-->/g,
                `<script>window.UNIQUE_VERSION_ID = ${ts}; window.FRONTEND_SHA = ${JSON.stringify(sha)};</script>`,
            );
        },
    };
}
