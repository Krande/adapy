// Centralised, typed access to the `window.*` globals that the SPA
// depends on. These are injected at build/serve time:

// Per-job knob declared at the @converter decorator site on the
// worker (one schema entry per name). Wire-shape lives in the
// matrix entry's ``options[<target>]`` array.
export interface ConversionOption {
    name: string;
    type: "bool" | "string" | "int" | "enum";
    default?: boolean | string | number | null;
    description?: string;
    enum?: readonly string[];
    // Data-driven extras carried by dependent enum options (serializer /
    // tessellator dropdowns). The backend is the single source of this
    // vocabulary; the frontend renders straight from these fields and never
    // hardcodes the choices:
    //   labels    — human label per enum value.
    //   depends_on — name of the option this one's choices depend on.
    //   enum_by   — for each value of the depends_on option, the subset of
    //               THIS option's enum that applies (drives the dependent
    //               dropdown; empty/absent = static enum).
    //   runtime   — per enum value, "client" (runs in the browser: WASM /
    //               Pyodide) vs "server" (worker). Lets the SPA route + gate.
    labels?: Readonly<Record<string, string>>;
    depends_on?: string;
    enum_by?: Readonly<Record<string, readonly string[]>>;
    runtime?: Readonly<Record<string, "client" | "server">>;
    //   supported_by — for a bool option that only SOME values of depends_on can honour: the
    //                  values that can. Absent = every value can. A capability the backend can't
    //                  deliver must render disabled, not silently do nothing.
    supported_by?: readonly string[];
    // Human display name for the axis this option represents (distinct from the
    // per-value `labels`). Lets the backend name the 2nd path-dropdown per target
    // — "Tessellator" for mesh targets, "Writer" for B-rep targets — without the
    // frontend hardcoding it.
    title?: string;
}

//
//   - /config.js (REST mode)        : COMMS_MODE, API_BASE, CONVERT_ENABLED
//   - embedded index.html           : WEBSOCKET_ID, WEBSOCKET_PORT, B64GLTF,
//                                     DEACTIVATE_WS,
//                                     UNIQUE_VERSION_ID, TARGET_INSTANCE_ID
//
// Read everything through `runtime.*` so we can change the source of
// truth (env, query string, postMessage, etc.) in one place.

declare global {
    interface Window {
        COMMS_MODE?: "rest" | "ws" | string;
        API_BASE?: string;
        CONVERT_ENABLED?: boolean;
        // A queue-less server: it runs every job itself, through a queue whose limits the user sets.
        LOCAL_JOBS?: boolean;
        // Whose worker "worker" is (ADA_VIEWER_WORKER_SCOPE): absent = "shared" (a hosted pool),
        // "own" = the user's own machine (ada desktop, ada serve api). For the engine's label only:
        // the order the engines run in comes from the server's policy (/api/me).
        ADA_WORKER_SCOPE?: string;
        // OIDC bootstrap (REST mode). When AUTH_ENABLED is false the
        // others are unused; the SPA renders without an auth gate.
        AUTH_ENABLED?: boolean;
        AUTH_ISSUER?: string;
        AUTH_CLIENT_ID?: string;
        AUTH_AUDIENCE?: string;
        // Extra scope(s) appended to the base OIDC request. Empty for
        // providers that issue an API-audienced token from the base
        // scopes (Authentik); set to a resource scope (e.g. Azure AD's
        // `api://<client-id>/access_as_user`) so the access token's
        // `aud` matches the API. Space-separated.
        AUTH_SCOPE?: string;
        // Image tags reported by the viewer pod (env-baked at image
        // build) and the worker pod (published to NATS KV on
        // startup, surfaced here via /config.js). Either may be null
        // for dev builds — Options panel hides the row when both are
        // empty so the offline / desktop bundle stays clean.
        VIEWER_IMAGE_TAG?: string | null;
        WORKER_IMAGE_TAG?: string | null;
        // The adapy git ref this viewer image was BUILT FROM, baked in
        // at image build. Neither of the two tags above can carry it:
        // VIEWER_IMAGE_TAG is the assembling repo's commit, and
        // ADAPY_VERSION is stamped from adapy's last release tag — so a
        // branch cut from a release with no version bump renders exactly
        // like the release itself. Null for a build that was not told.
        ADAPY_BUILD_REF?: string | null;
        // Union of source-file extensions every currently-registered
        // worker advertises on top of adapy's base set. The upload
        // picker merges this with its built-in list so capability
        // workers' formats show up automatically without anything in
        // adapy needing to know what those formats are.
        EXTRA_SOURCE_EXTS?: readonly string[];
        // Subset of stream-readable extensions that the legacy /convert
        // pipeline cannot handle. Computed server-side as
        // EXTRA_SOURCE_EXTS minus the legacy-convertable set (.sif is
        // both, and falls out of this subset so it keeps its eager
        // GLB-preview path). Drives the picker between /convert and
        // /fea/manifest on upload.
        STREAMING_ONLY_EXTS?: readonly string[];
        // Merged conversion matrix advertised by every live worker.
        // Each entry says "source extension `from` can be converted
        // to any of the `to` targets". The /convert page reads this
        // to populate the target dropdown per uploaded file. Empty
        // when the queue is disabled (dev / desktop mode) or no
        // worker has registered yet.
        //
        // `options` is the per-(from, target) per-job knob schema —
        // one list of {name, type, default, description, ...} per
        // target. Empty list when the pair has no per-job knobs;
        // the field is always present so callers can render
        // unconditionally without a key check.
        CONVERSION_MATRIX?: readonly {
            from: string;
            to: readonly string[];
            options?: Readonly<Record<string, readonly ConversionOption[]>>;
        }[];
        // Default UI shell id for THIS deployment (see
        // src/plugins/uiShells.ts). Absent when the server configures
        // none, which means the build-time default still applies —
        // read it through `resolveUiShell`, not from here.
        ADA_UI_DEFAULT?: string;
        // True only on a local viewer started with a shutdown token (see the
        // REST server's local_shutdown.py): the page may offer to stop it.
        // Never set on a deployment. The token itself is not here — /config.js
        // is a script any page can include — but in /api/config.
        ADA_LOCAL_SHUTDOWN?: boolean;
        // True only on a local viewer `ada dev connections` started: it serves a
        // connection library live (/api/dev/connections), and the page opens the
        // connection builder on it.
        ADA_DEV_CONNECTIONS?: boolean;
        // How a server lets an agent drive a viewer over /api/viewer (ADA_VIEWER_CONTROL): "opt-in" (each
        // tab turns "External controls" on) or "auto" (every tab takes part unless switched off). Absent
        // (the default) = off. `true`, from a server before the modes, reads as "opt-in".
        ADA_VIEWER_CONTROL?: boolean | string;
        // True on a server without a database (a local / desktop viewer): the
        // admin and audit routes answer 503, so the page does not ask them.
        ADA_NO_DATABASE?: boolean;
        // True on a server with a local store: it mints no presigned URLs, so
        // the page reads blobs through /blobs without asking for one first.
        ADA_NO_PRESIGNED_URLS?: boolean;
        // Where the in-browser Python engine loads Pyodide from (its "full/" directory),
        // for a deployment that serves Pyodide from its own origin or a mirror. Absent =
        // a runtime staged next to the wheels, else jsDelivr (utils/pyodide/pluginWheels.ts).
        PYODIDE_INDEX_URL?: string;
        WEBSOCKET_ID?: number | string;
        WEBSOCKET_PORT?: number | string;
        TARGET_INSTANCE_ID?: number | string;
        UNIQUE_VERSION_ID?: number;
        // adapy package version (server-injected via config.js) + the frontend bundle's git
        // sha (build-time, embed-script.cjs). Shown in the Options panel.
        ADAPY_VERSION?: string;
        FRONTEND_SHA?: string;
        DEACTIVATE_WS?: boolean;
        B64GLTF?: string;
    }
}

// Safe with no `window` at all (a panel's `available()`, say, called from a plain `node --test`
// with no DOM shim): every `runtime.*` reads a config flag that is simply absent there, not an
// error -- the empty fallback answers exactly as a real page with none of these globals set would.
const w = (): Window => (typeof window !== "undefined" ? window : ({} as Window));

/** ADA_VIEWER_CONTROL's modes, as /config.js tells them. */
export type ViewerControlMode = "off" | "opt-in" | "auto";

export type WorkerScope = "shared" | "own";

/** `window.ADA_WORKER_SCOPE` as a scope: anything but "own" is the shared default. */
export function workerScopeOf(raw: unknown): WorkerScope {
    return raw === "own" ? "own" : "shared";
}

export function viewerControlModeOf(raw: unknown): ViewerControlMode {
    if (raw === "auto") return "auto";
    if (raw === "opt-in" || raw === true) return "opt-in";
    return "off";
}

export const runtime = {
    // Transport
    commsMode: (): string | undefined => w().COMMS_MODE,
    isRestMode: (): boolean => w().COMMS_MODE === "rest",
    apiBase: (): string => (w().API_BASE || "/api").replace(/\/+$/, ""),

    // REST conversion pipeline
    convertEnabled: (): boolean => Boolean(w().CONVERT_ENABLED),

    // A local viewer this page may stop (see services/localViewer.ts).
    localShutdownAvailable: (): boolean => w().ADA_LOCAL_SHUTDOWN === true,

    // A server with no job queue, which runs jobs itself (see services/api/localJobs.ts).
    localJobs: (): boolean => w().LOCAL_JOBS === true,

    // Whose worker "worker" is: a hosted pool ("shared") or the user's own machine ("own").
    workerScope: (): WorkerScope => workerScopeOf(w().ADA_WORKER_SCOPE),

    // A connection library served live by `ada dev connections` (see services/devConnections).
    devConnections: (): boolean => w().ADA_DEV_CONNECTIONS === true,

    // Whether, and how, the server lets an agent drive a viewer (see services/viewerControl).
    viewerControlMode: (): ViewerControlMode => viewerControlModeOf(w().ADA_VIEWER_CONTROL),
    viewerControl: (): boolean => viewerControlModeOf(w().ADA_VIEWER_CONTROL) !== "off",

    // What the server offers. Absent (an older server) = offered.
    hasDatabase: (): boolean => w().ADA_NO_DATABASE !== true,
    presignedUrls: (): boolean => w().ADA_NO_PRESIGNED_URLS !== true,

    // The Pyodide index the deployment configured; "" = not configured.
    pyodideIndexUrl: (): string => (typeof window === "undefined" ? "" : (w().PYODIDE_INDEX_URL || "").trim()),

    // Image identity (REST mode only). Either may be empty in dev or
    // when the worker hasn't reported in yet.
    viewerImageTag: (): string => (w().VIEWER_IMAGE_TAG || "").trim(),
    workerImageTag: (): string => (w().WORKER_IMAGE_TAG || "").trim(),
    adapyBuildRef: (): string => (w().ADAPY_BUILD_REF || "").trim(),
    extraSourceExts: (): readonly string[] => w().EXTRA_SOURCE_EXTS ?? [],
    streamingOnlyExts: (): readonly string[] => w().STREAMING_ONLY_EXTS ?? [],
    conversionMatrix: () => w().CONVERSION_MATRIX ?? [],
    /** Targets advertised for a given source extension. Lower-cases
     * and dot-normalises the input so callers don't have to. Empty
     * array when the source extension isn't in the matrix (either
     * because no worker advertises it or the queue is disabled). */
    conversionTargetsFor: (ext: string): readonly string[] => {
        const normFrom = (ext.startsWith(".") ? ext : `.${ext}`).toLowerCase();
        const matrix = w().CONVERSION_MATRIX ?? [];
        for (const entry of matrix) {
            if ((entry.from || "").toLowerCase() === normFrom) {
                return entry.to || [];
            }
        }
        return [];
    },
    /** Option schema for a given (source extension, target format)
     * pair. Empty array when the pair has no per-job knobs. Frontend
     * uses this to render one widget per option on the /convert
     * page row (checkbox / input / select depending on `type`). */
    conversionOptionsFor: (ext: string, target: string): readonly ConversionOption[] => {
        const normFrom = (ext.startsWith(".") ? ext : `.${ext}`).toLowerCase();
        const normTo = target.replace(/^\./, "").toLowerCase();
        const matrix = w().CONVERSION_MATRIX ?? [];
        for (const entry of matrix) {
            if ((entry.from || "").toLowerCase() !== normFrom) continue;
            const opts = entry.options;
            if (opts && opts[normTo]) return opts[normTo];
            return [];
        }
        return [];
    },

    // OIDC bootstrap. authEnabled() drives whether the SPA puts up an
    // auth gate at all; in dev / desktop it's false and the rest of
    // these go unread.
    authEnabled: (): boolean => Boolean(w().AUTH_ENABLED),
    authIssuer: (): string => (w().AUTH_ISSUER || "").replace(/\/+$/, ""),
    authClientId: (): string => w().AUTH_CLIENT_ID || "",
    authAudience: (): string => w().AUTH_AUDIENCE || w().AUTH_CLIENT_ID || "",
    // Extra scope(s) to append to the base OIDC scope request. Empty
    // unless the provider needs a resource scope to issue an
    // API-audienced access token (see oidc.signIn).
    authScope: (): string => (w().AUTH_SCOPE || "").trim(),

    // WebSocket / desktop bundle
    websocketPort: (): number => Number(w().WEBSOCKET_PORT ?? 8765),
    websocketId: (): number | string | undefined => w().WEBSOCKET_ID,
    websocketDeactivated: (): boolean => w().DEACTIVATE_WS === true,
    targetInstanceId: (): number | string | undefined => w().TARGET_INSTANCE_ID,

    // Embedded payloads
    b64Gltf: (): string | undefined => w().B64GLTF,
    clearB64Gltf: (): void => {
        try {
            delete w().B64GLTF;
        } catch {
            w().B64GLTF = undefined;
        }
    },

    // Build / host metadata
    uniqueVersionId: (): number => Number(w().UNIQUE_VERSION_ID ?? 0),
    adapyVersion: (): string => (w().ADAPY_VERSION || "").trim(),
    frontendSha: (): string => (w().FRONTEND_SHA || "").trim(),

    // True when this tab was opened as a local file (assembly.show()'s plain
    // file:// path). Every `file:` document is its own unique browser origin, so
    // same-origin mechanisms that work over http(s) — window.open()-ing "this
    // page's URL plus query params" to signal a follower tab, BroadcastChannel
    // between tabs — cannot work here at all: window.open() is refused outright
    // ("Unsafe attempt to load URL X from frame with URL X", since the query
    // string isn't enough to make the target a different origin), and even a
    // navigation that somehow succeeded would not share a BroadcastChannel with
    // this tab. Gate any such cross-tab feature on this rather than let it fail
    // silently or throw a console error the user can't act on.
    isFileOrigin: (): boolean => typeof window !== "undefined" && window.location.protocol === "file:",
};

export type Runtime = typeof runtime;
