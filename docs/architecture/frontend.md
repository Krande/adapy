# Frontend

`src/frontend` is the viewer: a React 19 + three.js single-page app built with Vite. The same
code ships in four forms:

| Form | Build | Where it runs |
|---|---|---|
| Hosted SPA | `npm run build:serve` (inside `Dockerfile.viewer`) | Served by the REST API, talks to `/api/*` |
| Local viewer | `npm run build` → `embed-script.cjs` inlines JS + CSS into one HTML → `ada/visit/rendering/resources/index.zip` | `obj.show()` from any Python script, `ada view` and `ada desktop`: served by the user's local REST viewer (`ada.visit.local_runtime`), which loads the model from its storage; without the server's packages, served by `ada.comms.web.serve` with the GLB inlined |
| Inline viewer | the same `index.zip` bundle | `obj.show()` in Jupyter: an `<iframe srcdoc>` in the cell output with the GLB inlined (`window.B64GLTF`) |
| Embeddable viewer | `vite.config.embed.ts` | `mountViewer(element, {modelBytes, camera, showControls})` → `{dispose()}`; several per page (`embed/viewerInstances.ts`), used by the paradoc FEA report |

## The committed bundle and its stamp

`resources/index.zip` is committed, and `resources/index.zip.inputs` next to it is a stamp of what it
was built from: one hash over the tracked files under `src/frontend` the build reads (sources,
`index.html`, `public/`, the configs, `package.json` and the lock, the committed plugin registry; not
tests or markdown) and the two adacpp pins in `deploy/Dockerfile.viewer` (`ADACPP_BASE_IMAGE`,
`ADACPP_RENDER_REF`) that decide the WebGPU renderer inlined into it. The stamp also records the sha256 of `index.zip` itself, so a bundle changed from outside (rebuilt from
other sources, replaced by hand, the other side of a merge conflict) fails the check even when the inputs
match, with its own message ("changed without its stamp"). The stamp also lists each input
with its git blob id, so a failing check can name what changed. The package `version` is not an input:
the release bumps it and nothing bundles it.

Only main changes the two files. When pull requests committed their own builds, each merge made the others
conflict in them.

- After a merge, `tag-on-pr-merge.yaml` checks the stamp against main's sources. When they differ it builds
  the bundle from main, without a cached one, checks it, and pushes `chore: rebuild the viewer bundle` to
  main before it tags a release, so the tag holds the viewer of its sources. That takes 4 to 5 minutes, else
  seconds. If the build or a check fails, or main's frontend changed while it ran, there is no commit, no tag
  and no release: the run is red, and "Re-run all jobs" does it again.
- A merge labelled `release-skip` is the exception: no release follows, so nothing is built or committed.
  Git can't store only what changed in a zip, so each version costs its full 2 to 3 MB. The next release
  builds from main's tip and so makes up for everything skipped before it. Without a clear answer (no or
  several pull requests for the push, another release label or none, an error) the bundle is brought up to
  date. If the label is changed to a release after the workflow read it, the push of that release is refused
  while the bundle is out of date; "Re-run all jobs" then builds it and releases.
- What is published doesn't use the committed bundle: see [The viewer in a release](#the-viewer-in-a-release).

After a skipped merge that changed the frontend, `check` on main lists the inputs that moved since the bundle
was built, and fails. That is no fault to repair. Whoever uses such a viewer is told:

- In a checkout `show()` compares the bundle's stamp with `src/frontend` and logs one warning per process
  (`ada/visit/rendering/viewer_age.py`). It names `pixi run -e frontend wbuild`.
- A package built from such a tree (`pip install` of a checkout or a git URL, an sdist and the wheel built from
  it) gets the note `index.zip.outdated` beside the viewer from `setup.py`, and `show()` logs a warning with
  it. The build itself never fails for it.

A wheel or an sdist can't be built without `index.zip`: the build stops and names
`pixi run -e frontend wbuild`. `ADA_BUILD_WITHOUT_VIEWER=1` in the environment builds one all the same, in which
`show()` fails; a wheel built from such an sdist needs it again. An editable install needs no viewer.

A viewer that fits, as in every release, gives neither. A bundle its stamp doesn't describe, because it was
built with another command or replaced on purpose, has an unknown age and gives none either.

So a pull request, Dependabot's and the adacpp bump's too, needs no rebuild. Its checkout has main's viewer,
which is older than its own `src/frontend`, until you run `pixi run -e frontend wbuild`. Don't commit the
result: the CI job "Viewer bundle is up to date" fails when a pull request changes either file against its
merge base. Use that task, not `npm run build`: it writes the stamp after the build.

A pull request that already changed the two files drops them once. The failing job prints the command; it is

```sh
git checkout "$(git merge-base origin/main HEAD)" -- \
    src/ada/visit/rendering/resources/index.zip src/ada/visit/rendering/resources/index.zip.inputs
git commit -m "chore: leave the viewer bundle to main"
```

If merging main already conflicts in them, take main's side during the merge: `git checkout origin/main --`
and the two files.

The check is `python scripts/packaging/bundle_inputs.py check` (also `pixi run -e frontend
check-bundle-inputs`). On a branch, a HEAD with commits that `origin/main` doesn't have, it is the rule for
pull requests. On main, on a release tag, and where git doesn't know `origin/main`, it compares the stamp
with the sources and fails when the bundle is stale. `check --built` always does the latter.

To try a change of the release workflow, start "Create Tag on PR Merge" by hand: by default it builds, checks
and commits in its own checkout, prints the next version, and pushes and tags nothing. A pull request that
changes the workflow or its scripts runs that trial too.

### The viewer in a release

A pushed tag starts `release-on-new-tag.yaml`. Its jobs:

| Job | Does | May write to |
|---|---|---|
| `viewer` | builds the bundle from the tag's sources with `.github/actions/viewer-from-sources`, from no cache, and checks it | nothing |
| `packages` | builds the wheel, the sdist and the source archive with it, then opens the finished files (`scripts/packaging/release_packages.py check`) | nothing |
| `archive` | attaches the source archive to the GitHub release (`scripts/packaging/attach_archive.py`) | the repository's contents |
| `macos` | runs the tests on macOS | issues |
| `pypi` | waits for `macos` and `packages`, publishes the wheel and the sdist | PyPI, with its token |

`packages` passes only if each file holds the bundle whose stamp fits the tag's sources, whose page names the
tag's commit, and which has the WebGPU renderer. Otherwise nothing is published. "Re-run all jobs" builds it all
again; if that fails too, the fix goes to main and into a new release, and the tag stays as it is.

The source archive, `adapy-<version>-with-viewer.tar.gz`, holds the files of the tag as GitHub's own archive does,
with the bundle just built in place of the committed one. The same commit and bundle give the same bytes. Its
sha256 is in the log of `packages` and in the file `adapy-<version>-with-viewer.tar.gz.sha256` beside it. It is
attached a few minutes after the tag, without waiting for macOS. Once attached it never changes: a second run finds
the same bytes and leaves them, or stops. That needs the repository's setting for immutable releases to be off, as
it forbids to attach anything to a release that is out.

The release tool makes the GitHub release just after it pushed the tag. `archive` waits up to five minutes for it.
If it stays away, because the tool failed in between, make it with
`gh release create <tag> --verify-tag --generate-notes` and use "Re-run failed jobs"; running the release tool again
makes none.

A manual start of the workflow on a branch builds and checks all of it and publishes nothing. `publish-image.yaml`
builds the bundle for the docs image in the same way.

#### What the conda-forge recipe needs

The recipe in `conda-forge/ada-py-feedstock` builds from GitHub's automatic archive of the tag, and so with the
committed bundle. To build from the attached archive, its `source` becomes, from the first release that has one:

```yaml
source:
  url: https://github.com/Krande/adapy/releases/download/v${{ version }}/adapy-${{ version }}-with-viewer.tar.gz
  sha256: <the hash in adapy-<version>-with-viewer.tar.gz.sha256 of that release>
```

Nothing else changes: both archives have one folder at the top, with the same files in it. The check
"Conda package (feedstock recipe)" of a pull request already builds the recipe this way, from an archive of the
pull request made by the same script (`scripts/packaging/feedstock_build.sh`).

### The viewer in CI

CI doesn't use the committed bundle, apart from the checks above. In each workflow that needs the
viewer (`pr-tests.yml`, `test.yml`, `macos-tests.yml`, `ci-pages.yml`), one `viewer` job puts the bundle
of the checked-out sources in place with `.github/actions/viewer-build`:

- it restores the bundle from the Actions cache by the hash of its inputs (`bundle_inputs.py hash`), and
  only by exactly that hash, or builds it with `pixi run wbuild`;
- in both cases it checks the inputs, the bundle's own hash, that every string in it comes from this
  repository, and that the WebGPU renderer is inside;
- it uploads the bundle and its stamp as the artifact `viewer-bundle`.

`test.yml` saves the bundle on main, where pull requests find it; a bundle a pull request saves is
visible to that pull request alone. So the viewer is built only when its inputs changed.

A job that needs the viewer has `needs: viewer`, `if: ${{ !cancelled() }}` and the step
`.github/actions/viewer-bundle`, which removes the committed copy, downloads the artifact and checks it
against the checkout. If the `viewer` job failed there is nothing to download and the job fails; without
the `if` it would be skipped, which a required check counts as passed.

Two builds of one commit in one checkout give the same `index.zip`: the page's build id and the time in
the zip are the commit's.

## Structure

```mermaid
flowchart TB
    subgraph ui["UI"]
        COMP["components/<br/>viewer · tree_view · asset_browser · info_box_scene<br/>simulation · admin · options · auth"]
        SHELL["plugins/uiShells.ts · UiShellHost.tsx<br/>alternative UI shells"]
    end
    subgraph state["State (zustand, ~50 stores)"]
        ST["state/*Store.ts<br/>model · selection · tree · assets · clash · groups · admin …"]
        MW["state/model_worker/<br/>modelCache.worker.ts (Dexie/IndexedDB via Comlink)"]
    end
    subgraph services["Services"]
        API["services/api/*.ts<br/>typed REST client"]
        WS["utils/comms/rest_comms.ts<br/>services/capabilities/"]
        FB["flatbuffers/ (generated)"]
    end
    subgraph scene["Scene (three.js)"]
        CORE["viewer-core/<br/>stable surface for shells and plugins"]
        LOAD["components/viewer/sceneHelpers/setupModelLoader"]
        HANDLERS["utils/scene/handlers/<br/>view_file_object_from_server · upload_source_file<br/>overlay_file_in_scene · side_by_side · load_fea_streaming"]
        FEA["utils/scene/fea/streaming/<br/>session · manifestStores · paintNodeField<br/>paintElemField · warp · beamSolids (worker)"]
        PICK["utils/mesh_select/<br/>CustomBatchedMesh · GpuMeshPicker · edge workers"]
    end
    subgraph conv["In-browser conversion"]
        PYO["utils/pyodide/pyodide_worker.js<br/>Pyodide + ifcopenshell wasm + trimesh<br/>+ adacpp wasm wheel"]
        NAT["utils/nativeConvert/<br/>emscripten workers"]
    end
    PLUG["plugins/registry.ts<br/>registerPlugin (coreApiRange semver gate)<br/>packages/plugins/*"]

    COMP --> ST
    COMP --> CORE
    SHELL --> CORE
    PLUG --> CORE
    ST --> API & WS
    WS --> FB
    HANDLERS --> LOAD --> CORE
    HANDLERS --> FEA
    ST --> MW
    LOAD --> PICK
    HANDLERS --> PYO & NAT

    click COMP href "https://github.com/Krande/adapy/tree/main/src/frontend/src/components" "React components"
    click SHELL href "https://github.com/Krande/adapy/blob/main/src/frontend/src/plugins/uiShells.ts" "UI shells"
    click ST href "https://github.com/Krande/adapy/tree/main/src/frontend/src/state" "zustand stores"
    click MW href "https://github.com/Krande/adapy/blob/main/src/frontend/src/state/model_worker/modelCache.worker.ts" "IndexedDB model cache worker"
    click API href "https://github.com/Krande/adapy/tree/main/src/frontend/src/services/api" "Typed REST client"
    click WS href "https://github.com/Krande/adapy/tree/main/src/frontend/src/utils/comms" "REST comms"
    click FB href "https://github.com/Krande/adapy/tree/main/src/frontend/src/flatbuffers" "Generated FlatBuffers bindings"
    click CORE href "https://github.com/Krande/adapy/tree/main/src/frontend/src/viewer-core" "Stable viewer API"
    click LOAD href "https://github.com/Krande/adapy/tree/main/src/frontend/src/components/viewer/sceneHelpers" "Model loading"
    click HANDLERS href "https://github.com/Krande/adapy/tree/main/src/frontend/src/utils/scene/handlers" "Scene handlers"
    click FEA href "https://github.com/Krande/adapy/tree/main/src/frontend/src/utils/scene/fea/streaming" "FEA streaming"
    click PICK href "https://github.com/Krande/adapy/tree/main/src/frontend/src/utils/mesh_select" "Batched meshes and GPU picking"
    click PYO href "https://github.com/Krande/adapy/tree/main/src/frontend/src/utils/pyodide" "Pyodide conversion worker"
    click NAT href "https://github.com/Krande/adapy/tree/main/src/frontend/src/utils/nativeConvert" "Emscripten conversion workers"
    click PLUG href "https://github.com/Krande/adapy/blob/main/src/frontend/src/plugins/registry.ts" "Plugin registry"
```

Main libraries: three.js, camera-controls, zustand, Comlink, Dexie, flatbuffers,
meshoptimizer, react-arborist (trees). Styling uses
Tailwind 4. Plugins live in npm workspaces under `packages/plugins/*`, and
`npm run gen:plugins` generates `registry.generated.ts`.

## Loading a model

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant H as scene handler
    participant A as REST API
    participant E as engine<br/>(native wasm / Pyodide / worker)
    participant S as Object storage
    participant L as setupModelLoader
    participant C as model cache worker (IndexedDB)
    participant V as three.js scene

    U->>H: open source (tree / asset browser / upload)
    opt the policy lists a browser engine
        H->>A: GET /derived: is a stored GLB still good?
    end
    alt a good one is stored
        H->>S: GET GLB (presigned URL, else through the API)
    else the policy's first engine is in the browser
        H->>E: convert here
        E-->>H: GLB bytes, shown at once
        H-->>A: store the GLB in the background
    else it is the worker
        H->>A: POST /convert, then poll the job (none if the stored GLB is still good)
        A->>E: convert job
        E->>S: write the GLB
        H->>S: GET GLB (presigned URL, else through the API)
    end
    H->>L: GLB bytes
    L->>L: parse glTF + ADA_EXT_data
    L->>C: cache hierarchy · draw ranges · face ranges
    L->>V: batched meshes + picking ranges
```

When an engine fails, the next one of the policy tries (`services/conversion/index.ts::ensureConverted`). The model
cache is for the open page only: the next page to start deletes what closed pages left, so what saves a second visitor
the conversion is the stored GLB. [One file, from upload to the picture on the screen](../explain/file_to_screen.html) shows the
whole way with a recorded model.

A stored model, from the Files tab or from Sources, is read by a presigned link first and through the
API server when that does not work: no link, a store this browser cannot reach, a link that ends or
breaks off (`utils/scene/storedBlob.ts`; the bulk load downloads ahead by the same function). What the
store must allow for it is in [the platform page](platform.md#the-object-store-and-the-browser-cors). A
model a live provider hands out by an absolute URL is fetched from that URL as given, with the
provider's own headers.

`ADA_EXT_data` provides the object hierarchy and per-object draw ranges, so one merged mesh
can still be picked, hidden and coloured object by object (`utils/mesh_select`).

## Loading FEA results

```mermaid
sequenceDiagram
    autonumber
    participant H as load_fea_streaming.ts
    participant A as REST /fea/*
    participant S as Object storage
    participant F as fea/streaming/*
    H->>A: fea/manifest (poll until the bake job is done)
    A-->>H: fea.manifest.json
    H->>S: fea.mesh.glb (+ edges, elements, beam solids)
    H->>F: build session: mesh + manifest stores
    loop on step / field change
        F->>S: range GET of one step from fea.FIELD.bin
        F->>F: paintNodeField / paintElemField (fixed colour range from the manifest)
        F->>F: warp (deformed shape) · beamSolids worker
    end
```

Because each field blob is step-major with a fixed header, one step is one HTTP range
request. Colour ranges come pre-computed from the manifest, so the legend stays fixed while
scrubbing through steps.

A `transient` result (a time history, for example an OpenCourant `.radanim`) opens on its last
frame. The step slider becomes a timeline, and Play steps through it at true time scale
(`utils/scene/fea/timeHistory.ts`). Step loads run one at a time, and the latest request wins.
Any result can be exported as a video (`utils/scene/fea/animationExport/`): MP4 through
WebCodecs and mediabunny, or GIF through gifenc. You choose resolution, aspect, frame rate, and
whether to include the legend and orientation gizmo. The encoders load only when used. The frames
are drawn by whichever viewport is on screen (`ViewportApi.beginFrameCapture`), so the export works
on the WebGPU viewport without three.js too.

## In-browser conversion

Which engine converts is the execution policy's choice
([where work runs](platform.md#where-work-runs-and-what-stays-on-a-worker)). By default a hosted server
puts the browser first and a worker last; a user's own machine puts its installed Python first.

- **Native** (`utils/nativeConvert`): adacpp as a plain WebAssembly module, without Python. STEP and
  IFC → GLB, STEP → IFC and IFC → STEP.
- **Pyodide**: `pyodide_converter.ts` lazily starts `pyodide_worker.js`, which runs adapy itself with
  ifcopenshell (wasm) and trimesh, and the adacpp wasm wheel. It covers the other formats, and takes
  over where the native module fails.

The worker is recycled above ~1.4 GB of heap. The browser
can also run the FEA bake and upload the artefacts through the REST API.
