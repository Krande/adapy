# Command line interface

The distribution is named `ada-py`, but the console script it installs is
`ada` — there is no `ada-py` command. Install the package with [pixi](https://pixi.sh),
then call `ada`:

```bash
pixi global install ada-py
ada --help
```

In a pixi project (`pixi add ada-py`), run it through the project environment instead:
`pixi run ada --help`.

In a checkout of the adapy repository, `pixi run ada ...` runs the CLI from the
checked-out source (`src/` on `PYTHONPATH`) rather than an installed release. It
defaults to the `fem` environment, the one `pixi run test` uses; pass `-e`
to run it in another environment that carries the `prod` feature, e.g.
`pixi run -e tests ada view model.ifc`.

The entry point lives in its own top-level package (`ada_cli`) so that
`ada --help` does not import the full CAD/FEM surface. Every subcommand
imports its implementation lazily, so an invocation only pays for what it uses.

One global option applies to all of them:

`--log-level`
:   Logging level for the commands that initialise the `ada` package
    (`convert`, `view`, `results`, `audit repro`, `audit parity`). Default `INFO`.

`convert`, `view` and `results` take `--log-file PATH` as well -- a per-command option
rather than a global one, because argparse only accepts the global ones *before*
the subcommand and `ada convert in out --log-file run.log` is how it gets
typed.

Every command exits `0` on success. An argparse error exits `2`, and so does
a bare command with nothing to act on — a bare invocation prints that parser's
*full* help rather than a one-line usage, but to stderr, and still exits `2`,
because a wrong invocation must not look like success to a script. An explicit
`--help` goes to stdout and exits `0`.

Every command uses the same exit codes:

| Code | Meaning |
|------|---------|
| `0`  | Success. |
| `1`  | The command line was fine, but the operation failed or was refused: an HTTP error, a declined request, an aborted prompt, a tool missing from the environment, an uncaught exception. |
| `2`  | The command line was wrong: an argparse error, a bare invocation, or a missing or invalid argument, including a missing URL, token or scope. Printed as `ada <command>: error: <what was wrong>` where the command raises it itself. |
| `3`  | `convert --strict` found an omission or a suspect finding. |

To choose between `1` and `2`: if changing the command line would fix it, it is `2`.

The command groups are `convert`, `view`, `results`, `build`, `files`, `audit`,
`serve`, `desktop` and `viewers`. The first three run entirely locally; the rest of this page notes
where a group talks to a hosted viewer instead.

## `ada convert`

Convert a model to another format. Both ends are inferred from the file
extensions, and `--from` / `--to` override that inference.

| Read (`--from`) | Extensions | Notes |
|----|----|----|
| `ifc` | `.ifc` |  |
| `step` | `.step`, `.stp` |  |
| `xml` | `.xml` | GeniE XML. |
| `gnx` | `.gnx` | GeniE workspace: the same concept XML zipped with its ACIS body, which is what GeniE opens directly. `ada.from_gnx` is the Python entry point. A body GeniE V9.3 saved in binary (`acisGeometry.sab`) reads as its text twin would; one holding a record the reader was not verified on is refused by name. |
| `acis` | `.sat`, `.acis` |  |
| `abaqus` | `.inp` | Also how you read a Calculix deck; they share the keyword syntax. |
| `sesam` | `.fem`, `.sif` |  |
| `code_aster` | `.med`, `.rmed` |  |

| Write (`--to`) | Extensions | Notes |
|----|----|----|
| `ifc` | `.ifc` |  |
| `step` | `.step`, `.stp` |  |
| `gltf` | `.gltf`, `.glb` | `.glb` is the binary flavour. |
| `xml` | `.xml` | GeniE XML. |
| `gnx` | `.gnx` | GeniE workspace. Same model as `xml`, in the container GeniE saves and opens; `Assembly.to_gnx` is the Python entry point. The ACIS body is text unless `--binary-acis` asks for binary. |
| `abaqus` | `.inp` | Default owner of `.inp`. One self-contained deck — the include files the writer uses internally are inlined and removed. |
| `calculix` | `.inp` | Shares `.inp` with Abaqus, so it is reachable only as `--to calculix`. |
| `sesam` | `.fem` | Default owner of `.fem`. The `.FEM` deck alone; `--sestra-inp` adds a `sestra.inp` made from the model's analysis step. |
| `usfos` | `.fem` | Shares `.fem` with Sesam, so it is reachable only as `--to usfos`. |
| `code_aster` | `.med` | The output is the `.med` mesh; the `.comm` command file and two `.json` maps land beside it. |
| `opencourant` | `.rad` | OpenCourant (OpenRadioss) starter deck `<name>_0000.rad`. The engine deck `<name>_0001.rad` is written beside it when the model carries an explicit step. Shell models only for now. |

Two extensions name more than one FEM format — `.inp` is both Abaqus and
Calculix, `.fem` is both Sesam and USFOS — so each has exactly one default
owner, picked to agree with what `ada.from_fem` already infers from a path:
`.inp` means Abaqus, `.fem` means Sesam. The minority dialect is reached with
`--to` and no other way. Inference is not silent about it: resolving a shared
extension is logged at `INFO`, naming the flag that would have chosen the other
one.

`xml` and `gnx` are the inverse case: one model, two containers. A `.gnx` is
the GeniE workspace -- the concept XML plus its ACIS body, zipped the way GeniE
saves one -- so the extension decides which container is written and `--to`
cannot override it. `ada convert in.xml out.gnx --to xml` is a usage error
rather than an override, because the flag selects no conversion there: it can only
put plain XML under a name GeniE will try to unzip, or a zip under a name an XML
parser will try to parse, and neither file opens. Drop the flag and let the
extension pick, or name the output with the extension you meant.

The output argument always names **one file**, never a directory, and that exact
path is what exists when the command exits `0`. This is worth stating because
the FEM writers do not work that way on their own: called through the Python API
they name the deck after the *model* and leave it in a scratch directory
(`<scratch>/<name>/<name>T1.FEM` for Sesam, `ufo_bulk.fem` for USFOS
regardless of the name given). The CLI writes into a temporary directory next to
your output and moves the format's primary deck onto the path you asked for.

Formats that genuinely need more than one file write the rest **beside** it,
under the writer's own names — so point the output at a directory of its own when
the sidecars matter. Every path written is printed to stdout as an absolute path,
one per line, the file you asked for first and the sidecars after it:

```console
$ cd /work && ada convert model.inp analysis/mesh.med
/work/analysis/mesh.med
/work/analysis/mesh.adapy_fem.json
/work/analysis/mesh.comm
/work/analysis/mesh.name_map.json
```

The sidecars are printed sorted by name, so the output is stable between runs.
The temporary directory the deck is built in goes away
even if the writer fails, so a failed conversion does not litter the output
directory; in the rare case it cannot be removed, a warning names it.

Sidecars keep the writer's own names, so converting twice into one directory
replaces the previous run's sidecars -- that is warned about, and giving each
conversion its own output directory avoids the question entirely.

Two consequences of that rule are worth knowing. A Sesam output may be named
either `model.FEM` or `modelT1.FEM` — the `T1` the Sesam writer appends is
recognised, not doubled, so a name that already has it needs no rename
afterwards. And Code_Aster output must be named `*.med`, because the mesh is
the primary file; naming the `.comm` is a usage error rather than a silent
surprise.

```bash
ada convert model.sat model.stp
ada convert model.ifc model.glb
ada convert model.gnx model.ifc                  # GeniE workspace -> IFC
ada convert model.xml model.gnx                  # concept XML -> workspace
ada convert model.xml model.gnx --binary-acis    # same, ACIS body as binary SAB (GeniE V9.3+)
ada convert model.inp model.FEM                  # Abaqus deck -> Sesam deck
ada convert model.inp analysis/modelT1.FEM       # same, named as Sesam names it
ada convert model.inp ufo/model.fem --to usfos
ada convert model.FEM ccx/model.inp --to calculix
ada convert deck.dat model.FEM --from abaqus
ada convert --list-formats
```

`-f`, `--from`
:   Read the input as this format instead of inferring it from the extension.
    Use it for an Abaqus deck that is not named `.inp`, or to read a Calculix
    deck (`--from abaqus`). There is deliberately no `--from calculix`:
    adapy has no Calculix reader, and a `.frd` is a result file, not a model.

`-t`, `--to`
:   Write this format instead of inferring it from the output extension. This is
    the only route to `calculix` and `usfos`. An explicit `--to` always
    wins; if it disagrees with the extension you named, the conversion still runs
    and logs a warning naming the usual extension.

`--list-formats`
:   Print both tables, with the primary file each FEM writer produces, and exit
    `0`. Works without the input and output arguments.

`--split`
:   Split ACIS/SAT bodies into individual faces.

`--limit`
:   Stop after this many geometries. Debugging aid; unset by default.

`--log-file [PATH]`
:   Write adapy's log records to this file, truncating it first, and leave only
    warnings and errors on the console. Given without a path, `convert` writes
    `<OUT stem>.log` beside OUT (put the flag after the positionals, or it takes
    the input file for its path). Useful on large FEM decks, where the
    `INFO` stream is worth keeping but not worth reading as it scrolls past.
    Without the flag nothing changes: every record at `--log-level` goes to
    stderr.

`--superelement`
:   The Sesam super element number, written as the deck's `IDENT` `SELTYP` and
    used to name the file `<prefix>T<N>.FEM`. Without it the `T<N>` in OUT
    decides, then what the input says (a `.SIN`'s superelement, a `.FEM`'s
    `IDENT SELTYP`), then an `R<N>`/`T<N>` in the input's name, then 1.

`--super-element`
:   Sesam `.SIN` only. Converts just this superelement (type number `12`, type
    and instance `12.1`, or Xtract's label `SEL12.IND1`), written to OUT as
    given. Repeat it to convert several, each to `<OUT stem>T<N><OUT suffix>`.
    Without it, a `.SIN` holding an assembly is written as one such file per
    first-level superelement with a mesh, each with its own `SELTYP`, and every
    file written is printed.

`--merge`
:   Sesam `.SIN` assembly only. Writes all first-level superelements as one file
    at OUT, with the top level's `SELTYP`. Each superelement is placed by its
    translation and its node and element numbers are prefixed by its type number
    (type x 10^6 + its own number), so they stay unique. A superelement placed
    with a rotation is refused, since the beam orientations and local systems
    would have to be turned with it. Cannot be combined with `--super-element`.

Without it the `T`-number in the output name decides, so `myPrefixT10.FEM`
is super element 10. With neither, it is 1 -- and the run says so, rather than
leaving you to discover it from Presel. Sesam expects the number in the deck and
the number in the file name to agree, because Presel matches them when it
assembles, so a flag contradicting the name is a usage error rather than a
silent override.

`--sestra-inp`
:   For `sesam` output: also write a Sestra control file, `sestra.inp`, beside
    the deck. adapy makes it from the model's first step (a linear static or
    eigenvalue analysis) and points it at the super element written (`ITOP`). It
    is not read from the input -- not even from a `.SIN`. By default only the
    `.FEM` is written. Any other output format refuses the flag.

`--binary-acis`
:   For `gnx` output: store the ACIS body as binary SAB (`acisGeometry.sab`),
    the way GeniE V9.3 saves a workspace with *Write ACIS files in binary format*
    on, and set that option in the workspace so a re-save in GeniE stays binary
    (`Assembly.to_gnx(..., binary_acis=True)` in Python). The default is text,
    because GeniE before V9.3 opens a binary workspace as an empty model without
    a message; V9.3 reads either. Any other output format refuses the flag.

`--strict`
:   Exit `3` if anything in the input could not be written to the output, or if
    the input itself looks wrong. Approximations on their own do not fail -- a tie
    resolved to the nearest node is always one. The deck and the conversion report
    are written either way; `--strict` reports, it does not withhold.

### What a conversion could not carry across

Every format lacks something another can say, so a conversion can be complete,
approximate, or incomplete. `ada convert` says which, in three places:

- a short summary on **stderr** at the end -- the status, then one line per
  finding. It is printed rather than logged, so `--log-file` cannot hide it,
  and it is on stderr so `ada convert in out > paths.txt` still captures
  nothing but paths;
- `<OUT stem>_conversion_report.json` beside the output, listing every finding
  with counts and measurements, and named among the written paths on stdout. It
  is written **only when there is something to report**: a clean conversion
  leaves the output file alone;
- the exit code, under `--strict`.

A finding is one of four kinds. `omitted` means the construct produced nothing
in the output -- an unsupported constraint type, a keyword the reader has no
handler for. `suspect` means the output is faithful and valid but the *input*
looks like a modelling error, so the result is faithful to a wrong model: two
constraints making one node's degree of freedom dependent is the case it exists
for, because Sesam sums linear dependencies and would quietly add them together.
`approximated` means something was written with different physics, and carries a
measure of the difference (a pairing distance, a dropped weight). `note` means
it was written faithfully and is worth a human's attention, or is plain inventory.

Omissions and suspect input fail `--strict`; approximations and notes do not.

Findings are counted per construct, not per node: a deck that drops ten thousand
springs reports one line saying ten thousand, because a log nobody can scroll
hides an omission just as well as no log at all.

## `ada view`

Open the built-in web viewer on a model or a result file.

The model is read here and shown in your local viewer, as `show()` does: the same server
`ada desktop` runs (local storage, no login), on your fixed port, started in the background if it
is not running yet and left running for the next `ada view` (stop it from its page). The model is
put into the personal scope; a viewer tab already open loads it, otherwise a browser tab opens. A
viewer started this way prefers this machine's Python for its jobs, and only you can use it: it
listens on 127.0.0.1 and wants your access token (see `ada serve api`). Without the server's
packages (`fastapi`, `uvicorn`, `obstore`, `pyjwt`, `httpx`) and with no viewer of yours running, the
viewer page is served with the model inlined instead.

A result file is recognised by its extension and shown with its results, every
field and step selectable in the viewer, as `ada.from_fem_res(path).show()`
would:

| Results | Extensions |
|----|----|
| `sesam` | `.sin`, `.sif` |
| `abaqus` | `.odb` (needs a local Abaqus to export it) |
| `calculix` | `.frd` |
| `code_aster` | `.rmed` |
| `opencourant` | `.radanim` |

```bash
ada view model.ifc
ada view model.ifc --renderer trimesh
ada view deck.dat --from abaqus
ada view run.SIN                                 # the results
ada view run.SIN --super-element SEL12.IND1      # one superelement of the assembly
ada view run.rmed --from code_aster              # the mesh alone
```

`-f`, `--from`
:   Read the input as this model format instead of inferring it from the
    extension. Same names as `ada convert`'s `--from`. On a result file it
    reads the mesh alone, without the results.

`--renderer`
:   `react` (default) or `trimesh`. Results are shown with `react`.

`--runtime`
:   `local` (default), `static` (the viewer page with the model inlined, served from this
    process until Ctrl+C). Default
    `$ADA_VIEWER_RUNTIME`, else `local`. The port of the local viewer is `$ADA_DESKTOP_PORT`, else
    your fixed port, as for `ada desktop`.

`--split`, `--limit`, `--log-file`
:   As for `ada convert`.

`--super-element`
:   Sesam `.SIN` only. A superelement assembly is read whole by default, every
    superelement placed and merged; this reads one superelement instead, given as
    a type number (`12`), type and instance (`12.1`) or Xtract's label
    (`SEL12.IND1`). Repeat the flag to read several, merged like the whole
    assembly.

`--stats`
:   Result files only: print the overview `ada results stats` prints before
    showing the result.

`--viewer`
:   Open an installed viewer bundle instead of the built-in viewer (see
    `ada viewers`). Default: `$ADA_VIEWER_BUNDLE`, else the built-in viewer.

## `ada results`

Read FEA result files -- the extensions `ada view` shows as results -- without
opening a model. Both subcommands take `--super-element` and `--log-file`
as `ada view` does.

`ada results stats`
:   Print an overview of one result file: the software, the steps with their
    names, the mesh contents and one row per field (kind, steps, components,
    shape).

`ada results compare`
:   Compare `OTHER` against `BASE`, two runs of the same model with different
    loads or boundary conditions, and print the fields that differ, worst first.
    Then show the difference `OTHER - BASE` in the viewer: one field per compared
    field, for every load case and combination, each coloured on a scale centred
    on zero, so a model compared with itself is one colour. The two must share a
    mesh -- node and element ids, coordinates and connectivity -- or the command
    exits `2`; `--no-check-mesh` compares anyway. `--fields` limits it to the
    named fields, `--rtol` sets the relative difference above which a field
    counts as differing (default `1e-5`), `--max-rows` caps the table (default
    50, `0` for all), and `--no-show` stops after printing. `--renderer`
    (`react`) is as for `ada view`.

    Steps are paired by their value. Load cases and other whole numbers must be
    equal; times may differ in their last digits (up to 1e-6 of the value, and
    never more than a tenth of the distance to the next step). A step that only
    one of the two has is listed with the side it is on, and so is a field. When
    nothing at all could be compared the command says why and exits `1` without
    opening the viewer, or `2` when neither file has any of the `--fields`.

    A value that is missing (NaN) in both is equal. One that is missing in only
    one of the two cannot be compared: its field counts as differing, a second
    table gives the number of such values and the first place for each field,
    step, component and side, and the command exits `1` after showing the rest.
    A place is a node, or an element and its point (integration point or corner).
    A field of a `.rmed` whose elements the file doesn't tell is listed as not
    compared, with the reason.
    Infinities are equal when they are the same.

```bash
ada results stats run.SIN
ada results compare base.SIN other.SIN
ada results compare base.SIN other.SIN --fields sesam.nodes.displacement --no-show
```

## `ada build`

Run the entrypoints declared in an `ada_config.toml` and push the artefacts
they produce to a viewer. The three subcommands share `--config` (default
`ada_config.toml`), `--entrypoint` (run only the named one) and
`--output-dir` (default `.ada-build`).

`ada build run`
:   Run the entrypoints and stage the artefacts locally.

`ada build upload`
:   Upload the artefacts already under the output dir.

`ada build run-and-upload`
:   Chain the two. This is the one to use in CI.

Each artefact gets a `.build.json` sidecar recording the commit and branch
it was built from; uploads land under `versions/<branch>/<commit>/`. adapy
does not run `git` to find them: pass `--commit` and `--branch` (and
`--dirty` for a build from uncommitted changes), or let them default to the
CI environment: `ADA_BUILD_COMMIT` / `ADA_BUILD_BRANCH` / `ADA_BUILD_DIRTY`
first, then `GITHUB_SHA` / `GITHUB_REF_NAME` (GitHub and Forgejo Actions),
`FORGEJO_SHA` / `FORGEJO_REF_NAME` and `CI_COMMIT_SHA` / `CI_COMMIT_BRANCH`
(GitLab). A build run inside a container needs those variables passed into
it. No remote URL is recorded.

An artefact written outside the output dir (a `script` entrypoint's declared
artefacts are relative to the repository) is linked or copied into
`<output-dir>/<entrypoint>/`, and its sidecar is written there, so `upload`
finds it; the original is left where the script wrote it. `run-and-upload`
exits `1` without uploading if an artefact the run produced is not among
those the upload would send.

Uploading needs a target and a credential, read from `ADAPY_API_BASE` and
`ADAPY_API_TOKEN` (the legacy `ADAPY_BASE_URL` / `ADAPY_VIEWER_URL` and
`ADAPY_VIEWER_TOKEN` are accepted too; the `ADAPY_API_*` names win when both
are set). A `.env` in the working directory is picked up automatically; real
environment variables win over it. Without a target or a credential, `upload`
and `run-and-upload` exit `2` and name the missing variable; `run-and-upload`
checks before it runs anything.

## `ada files`

List and move blobs in a viewer scope. Every subcommand takes `--url`,
`--token` and `--scope`, each defaulting to the matching environment
variable. A scope looks like `project:my-slug` or `user:me`.

`ada files list`
:   List keys in the scope. `--prefix` filters, `-l`/`--long` adds sizes.

`ada files download`
:   Download `KEY` to `DEST` (default: its basename in the working
    directory). Goes S3-direct through a presigned URL where the backend
    supports it; `--via-api` forces the tunneled GET instead.

`ada files upload`
:   Upload `SRC` to `KEY` (default: the basename of `SRC`). `--via-api`
    forces the tunneled PUT, which is subject to the direct-upload size cap.
    In the shared scope and in projects, a file that is there is replaced only by an
    administrator or whoever uploaded it: otherwise the command prints the server's reason
    and exits with 1, and the stored file is as it was. Upload to another `KEY`; the file is
    sent again.

`ada files delete`
:   Delete the given keys, and/or everything under `--prefix`. `-y`/`--yes`
    skips the confirmation prompt.

```bash
ada files list --scope project:my-slug -l
ada files upload model.glb versions/main/abc1234/model.glb
ada files delete --prefix debug/ --yes
```

## `ada audit`

A read-only client over the viewer's audit API, plus two local re-run paths.
Credentials come from `ADAPY_API_TOKEN` with the base URL from
`ADAPY_API_BASE` or `ADAPY_BASE_URL`; a bare host is accepted and gets
`https://` prepended. Every subcommand accepts `--url`, `--token` and
`--json` (raw JSON instead of a table).

`ada audit runs`
:   List recent regression-sweep runs. `--limit` (default 20) and `--before`
    page through them.

`ada audit run`
:   Show one run's per-cell jobs. `--failed` narrows to failures, `--format`
    to a single target format.

`ada audit log`
:   Query the per-conversion audit log, filtered by `--source`, `--target`,
    `--status`, `--key` or `--grep`, and server-side by `--action`
    (`convert`, `view`, `render`, `validate`, …) and `--since` /
    `--until` (a relative duration such as `6h` or an ISO-8601 instant).

`ada audit loads`
:   Per-load browser model-load metrics recorded by the viewer's opt-in
    instrumentation: transport, TTFB, download, parse, prepare and first-render
    times, bytes and triangles. Filter with `--since`, `--until`, `--key`
    and `--device` (a device-id prefix); `--kind render` lists steady-state
    render windows instead. A row is written only once a load completes;
    `transport=relayed` means the server relayed the bytes instead of a direct
    storage fetch, with the reason in `client_metrics.fallback_reason`; and
    `first_render_ms` pauses while the tab is hidden.

`ada audit loads-summary`
:   Per-file p50/p95 load times over `--since-days` (default 1), split into
    network, CPU and GPU time with the dominant bottleneck. `--kind render`
    summarizes render windows (FPS, frame and GPU time).

`ada audit loads-hotspots`
:   Function-level self-time across profiled browser loads (or render windows
    with `--kind render`), optionally for one `--key`.

`ada audit perf`
:   Hot paths across conversions — function-level by default, cell-level when
    `--run`, `--worker-tag` or `--trigger` is given.

`ada audit profile`
:   Function stats for a single audit row's cProfile. `--sort` takes
    `cumtime` (default), `tottime` or `ncalls`.

`ada audit fetch`
:   Download one conversion's source blob under `--out`
    (default `./audit_repro`).

`ada audit logfile`
:   Download a conversion's captured stdout/stderr. Prints to stdout unless
    `--out` names a file.

`ada audit repro`
:   Fetch a conversion's source and run it locally, optionally against a
    different `--target` format.

`ada audit wasm-sweep`
:   Re-run a remote run's cells locally through the in-browser WASM engine
    (node-pyodide) and write a pass/fail report. Writes nothing back to the
    database.

`ada audit parity`
:   Cross-format visual-parity check on a local model: export to each of
    `--formats` (default `ifc,xml,step`), reload, and compare the visualized
    element counts.

    In an audit run the check of an IFC source also reads the STEP file that the
    run converted back with the CAD kernel and compares each solid's volume
    (1e-4) and centre of mass (1 mm) with ifcopenshell's exact shape of the
    source, openings cut out. Solids that are missing, empty, loose faces,
    written twice, or off in size or place fail the cell, and so does one that is
    not in the source when all of the source was compared. So does a file that
    the kernel cannot read. The result, with how
    many solids were compared, is the `step_solids` entry that
    `ada audit parity --run ID` prints. It says `not checked`, never `passed`,
    when nothing could be compared, and for more than 2,000 solids or 100 MB. It
    says so too when the check needs more than 120 s, more than the counts leave
    of the cell's time limit, or more than the cell's memory limit.

```bash
ada audit runs --limit 5
ada audit run 42 --failed
ada audit repro 1234 --target step
ada audit loads --since 2h --device 3f2a9c1e
ada audit loads-summary --since-days 7
```

## `ada serve`

Run one of the long-lived server processes. Both are configured through the
environment; `api` also takes `--viewer`, `--max-jobs` and `--cpu-budget`.

`ada serve api`
:   Run the REST API under uvicorn. `--viewer NAME` serves an installed viewer
    bundle instead of the built-in viewer (see `ada viewers`); an explicit
    `ADA_VIEWER_STATIC_PATH` still wins.
    The server runs as the user's own (`ADA_VIEWER_WORKER_SCOPE=own`, unless
    set otherwise): every operation tries the installed Python before the
    browser's engines.

    It listens on `127.0.0.1` unless `ADA_VIEWER_HOST` says otherwise. With
    auth off (the default) every request is an admin, and without a job queue
    the server runs jobs on this machine, so a wider bind is for a server
    behind a proxy that authenticates every request; one with auth off logs a
    warning at startup. The container images set `ADA_VIEWER_HOST=0.0.0.0`
    themselves.

    On a loopback bind with auth off, the server only answers requests that
    name a loopback `Host` (`127.0.0.1`, `localhost`), and refuses any
    `Origin` except its own and cross-site subresource requests. This keeps
    web pages in your browser (DNS rebinding included) from using it.
    `ADA_VIEWER_LOCAL_ALLOWED_ORIGINS` adds origins (comma-separated, e.g. a
    dev server's `http://localhost:39000`); `ADA_VIEWER_LOCAL_GUARD=off`
    turns the checks off, and `on` keeps them on any bind. With
    `ADA_VIEWER_LOCAL_ACCESS_TOKEN` set, every request must also carry that
    token: programs send it as the `X-Ada-Local-Token` header, and a
    browser gets it as a cookie from a link with `?ada_token=TOKEN`.
    `show()`, `ada view` and `ada desktop` set it up for you, from a per-user
    file only you can read. This keeps other users of the machine out.

`--max-jobs N` / `--cpu-budget CORES`
:   Only without a job queue (`ADA_VIEWER_NATS_URL` unset), where the API runs
    every job itself: how many jobs run at once (1-256; the rest wait in order),
    and the CPU the running jobs share, as cores (`4`), a fraction (`0.5`) or a
    percentage (`50%`). They set `ADA_LOCAL_JOB_PROCESSES` /
    `ADA_LOCAL_JOB_CPU_BUDGET`, win over the value saved under Settings > Local
    jobs, and are saved. Unset: the saved value, else half the cores (at most 4)
    and every core. A value out of range is a usage error (exit 2).

`ada serve worker`
:   Run the conversion worker (a NATS JetStream consumer).

## `ada desktop`

Run the local viewer and open it in a native window instead of a browser tab.
It starts `python -m ada.comms.rest` with local storage, no login and no job
queue, bound to 127.0.0.1, opens the `ada-desktop` window on it, and stops it
when the last window closes. Pop-outs and dashboard windows open as native
windows. The window shell (`ada-desktop`) comes in a separate conda package,
`ada-py-desktop` (Windows only for now);
see `src/desktop/README.md` in the repository for how it is built and what it
allows the page to do.

```bash
ada desktop                      # the viewer, empty
ada desktop model.ifc            # upload model.ifc into the personal scope and open it
ada desktop --no-window          # the viewer only; open the printed URL in a browser
```

`FILE`
:   Optional. Uploaded into the local viewer's personal scope under its file
    name and opened with `?file=`, as if uploaded from the page. A type the
    viewer cannot read is reported and the window opens without it.

`--port N`
:   The viewer port. Default: `$ADA_DESKTOP_PORT`, else a fixed port for the
    current user in 38500-38999 (`ada desktop --help` shows yours). It is
    fixed on purpose: the viewer keeps layouts and settings in browser storage,
    which belongs to the page's origin and so to the port. If another program
    holds the port, this launch uses a free one and warns that it starts
    without those settings. If a viewer started by another `ada desktop`
    already runs there, the command opens one more window on it instead, and
    that viewer stops only when every window is closed.

`--data DIR`
:   Local storage (uploaded files, derived results). Default: a per-user
    directory, `%LOCALAPPDATA%\ada\desktop\data` on Windows.

`--viewer NAME`
:   Serve an installed viewer bundle (see `ada viewers`) instead of the
    built-in viewer.

`--max-jobs N` / `--cpu-budget CORES`
:   The local viewer's job limits, as for `ada serve api`.

`--static DIR` / `--zip FILE`
:   Serve a built viewer directory, or a single-file viewer zip. The default
    is the zip shipped in ada-py, unpacked once per content hash into the user
    cache directory.

`--binary PATH`
:   The `ada-desktop` shell. Default: `$ADA_DESKTOP_BINARY`, else
    `ada-desktop` on `PATH` or in the active environment (`Library\bin` on
    Windows). Without one the command says how to install it.

`--title T`
:   Main window title (default: Ada Studio).

`--no-window`
:   Start the viewer only, print its URL and wait for Ctrl+C.

`--shell-arg ARG`
:   Pass `ARG` to the shell, e.g. `--shell-arg=--no-spacemouse`. Repeatable.

`--timing`
:   Print how long the viewer took to start and stop.

`--dev`
:   For working on adapy itself (a source checkout, Windows only for now;
    `pixi run desktop` does this and builds what it needs). The viewer runs
    under `uvicorn --reload` (Python edits under `src/ada` restart it), the
    frontend runs under Vite with hot module reload, and the window opens on
    Vite, which proxies `/api`, `/config.js` and `/healthz` to the viewer. The
    shell is not reloaded. Vite listens on the viewer port + 500 unless
    `--dev-port N` says otherwise.

`--frontend-url URL`
:   Implies `--dev`, but opens an already running Vite dev server (loopback
    `http` only) instead of starting one. Start it with
    `ADA_DESKTOP_BACKEND=http://127.0.0.1:PORT/` and
    `--config vite.config.desktop.ts`.

### Connecting to a hosted server

`ada desktop` can open a hosted (for example on-premise) deployment instead of
the local viewer, to use its storage, conversions, jobs and sign-in. No local
viewer is started; the window loads the server's own URL, so the page runs on
the server's origin and its normal sign-in works unchanged.

```bash
ada desktop --server https://studio.example.com
ada desktop servers add work https://studio.example.com
ada desktop --server work
ada desktop servers list
ada desktop servers remove work
```

`--server URL|NAME`
:   The deployment to open: an `https` URL, or the name of a saved server.
    Default: `$ADA_DESKTOP_SERVER`. The origin the window will trust is printed
    first. `FILE` and the local-viewer flags (`--port`, `--data`, `--static`,
    `--zip`, `--viewer`, `--max-jobs`, `--cpu-budget`) cannot be combined with it. With `--dev` it means
    `--backend`.

`--local`
:   Start the local viewer even though `$ADA_DESKTOP_SERVER` is set.

`--insecure`
:   Accept plain `http` for a server on a non-loopback host (lab setups only;
    sign-in tokens then cross the network unencrypted). https is required
    otherwise.

`--auth-origin ORIGIN`
:   An extra identity-provider origin the window may sign in at. The provider
    the server advertises (`/api/config`) is allowed automatically; add the
    others a federated sign-in passes through. Repeatable; `servers add` saves
    them with the profile.

`servers list | add NAME URL | remove NAME`
:   Manage saved servers, kept in `%APPDATA%\ada\desktop\servers.json` on
    Windows (`$XDG_CONFIG_HOME/ada/desktop/servers.json` on Linux).

`--backend URL|NAME`
:   Implies `--dev`, against a hosted server (a URL or a saved name) instead of
    a local viewer (source checkout, Windows; `pixi run desktop-backend NAME`).
    Vite serves the local frontend with hot reload on
    `http://localhost:PORT` (the `--dev` port, viewer port + 500, fixed per
    user; `--dev-port N` overrides) and proxies `/api` (websockets included),
    `/config.js` and `/healthz` to the server. The command prints
    `Register this redirect URI for the app's SPA platform:
    http://localhost:PORT/auth/callback`; register it once in the server's
    identity provider. `--dev --server NAME` is the same; a plain `--dev`
    stays local. `pixi run desktop-server NAME` just opens the server.

See `src/desktop/README.md` for the security model (which origins may be shown
and which one is granted native events) and the sign-in details.

## `ada dev`

Develop against the studio, with what you edit reloaded live.

`ada dev connections`
:   Develop a connection library: the joint details registered with
    `@register_connection`. Starts the local viewer (as `ada desktop` does)
    with the library in `--dir` loaded and opens the studio's connection
    builder. Pick a spec from the library, then edit each member: a beam's
    section, a plate's thickness and extent, the angle between them. The joint
    is rebuilt on every change, and again on every saved edit to the library's
    files. A builder that raises, or a module that does not import, shows its
    traceback in the builder until the next save fixes it. It runs on a plain
    ada-py install: the viewer is served by a small standard-library server
    that answers the connection builder alone (the full viewer API, and its
    packages, are only needed for `--sim-remote` and `--dev`).

`ada dev joints`
:   The same as `ada dev connections`.

The library declares itself in `ada_connections.toml` in `--dir` (default
`.`):

```toml
[library]
name = "my-connections"               # shown in the studio (default: the folder name)
package = "my_project.connections"    # imported, with every submodule, to register the specs
# loader = "loader.py:load_all"       # ...or a function that does the importing itself
watch = ["."]                         # what a saved change reloads (default: this folder)
python_path = ["../.."]               # prepended to sys.path, for a library that is not installed
# handler_kwargs = "dev.py:preview_kwargs"  # a function returning extra keyword arguments for the builders
```

Paths are relative to the toml. The library runs in a process of its own
next to the viewer. A reload drops the library's own modules and specs and
imports them again, so the heavy imports stay loaded and a reload takes well
under a second; editing `ada_connections.toml` starts a fresh process. The
preview members come from the spec's roles: a landing beam runs along X
through the joint, an incoming beam starts there at the role's angle, and a
plate stands on the landing member's top face. A spec's `defaults` fill the
form; fields the spec leaves out take a representative value.

Options: `--port N` (default: your `ada desktop` port + 1000, so the two run
side by side), `--data DIR` (with `--sim-remote`; otherwise the previews are
kept in memory), `--static DIR` / `--zip FILE` / `--viewer NAME`
(the viewer build to serve, as for `ada desktop`), `--browser` (open the
default browser rather than the `ada-desktop` window, which is also the
fallback when the shell is not installed), `--no-window`, `--binary PATH`,
`--title`, and `--dev` (run the viewer from the source checkout with
hot reload, as `ada desktop --dev`).

With welds, the detail can be simulated: the Connection tab's **Simulate...**
button offers it as a *weld assembly* subject and opens the **Simulation runs** panel,
where the providers that accept one can run on it. The studio has no simulation
workers of its own, so point it at an Ada Studio that has them with
`--sim-remote URL` (and `--sim-token TOKEN`, or `ADA_SIMULATION_REMOTE_TOKEN`;
`--sim-scope SCOPE` for the remote scope the run lives in, default `user:me`).
That starts the full viewer API instead of the standard-library server, so it
needs the viewer API's packages (uvicorn, FastAPI, obstore and the rest):
the remote's providers are listed beside the local ones, and a run on one
uploads its files to the remote, starts there, and is followed from here (the
replay, live view and console read it through this studio).

```
ada dev connections --dir path/to/my_project/connections
ada dev connections --dir path/to/connections --sim-remote https://studio.example.com --sim-token $TOKEN
```

## `ada viewers`

List the installed viewer bundles. adapy's own viewer carries no plugins; they
join its frontend at build time. A package that ships plugins can build the
viewer with them and install the result as a bundle, so a local viewer can use
it without building anything:

```
<prefix>/share/ada/viewers/<name>/
    bundle.json   name, title, adapy_version, plugins, default_ui
    dist/         the hosted build, served by `ada serve api`
    index.zip     optional: the single-file build `ada view` and show() open
```

`--viewer NAME` on `ada view` and `ada serve api` (or `ADA_VIEWER_BUNDLE=NAME`)
picks one; unset, or `builtin`, is the built-in viewer. `ADA_VIEWER_BUNDLE_PATH`
adds directories to look in. An unknown name is an error naming what is
installed.

```bash
ada viewers
ada serve api --viewer my-shell
```

## `ada viewer`

Drive your open viewer -- focus a clash joint, select, move the camera, load a detail model --
and read what the clash pipeline stored. See the
[viewer control API](architecture/viewer_control.md) for what each command does in the viewer.

**Where it goes.** `--via auto` (the default) uses a hosted viewer's REST API when a viewer URL
is configured (`--url`, or `ADAPY_API_BASE` / `ADAPY_BASE_URL` / `ADAPY_VIEWER_URL`, with the
token from `--token` / `ADAPY_API_TOKEN`), and otherwise your local viewer (the one `ada view`,
`ada desktop` and `show()` run; `--port`, else `$ADA_DESKTOP_PORT`, else your fixed port), with your
access token. `--via remote` or `--via local` forces one. A hosted server must
allow it (`ADA_VIEWER_CONTROL`; the local viewer does), and a tab takes part only with its
*External controls* switch on.

Every command takes `--json` for the raw answer instead of a summary. Those that drive a tab take
`--session` (one tab; locally a viewer's instance id; default every tab) and `--wait` (seconds to
wait for the answers, default 10). Exit code 1 when the server refuses (no viewer open, viewer
control disabled -- its message is printed) or any tab answers an error, has closed or did not
answer in time.

`ada viewer sessions`
:   List your open viewer tabs.

`ada viewer state`
:   What each tab shows: scope, loaded and detail models, selection, camera, clash run and joint.

`ada viewer focus-joint`
:   Focus a clash joint (`JOINT_ID`): select its members and frame them. `--run-key` opens that
    convex-contact run first; `--no-frame` leaves the camera.

`ada viewer select`
:   Select objects by name (`NAMES...`) and frame them; `--file` names the loaded model.

`ada viewer clear-selection`
:   Clear the selection.

`ada viewer camera`
:   One of `--fit selection|all`, `--view top|bottom|front|back|left|right|isometric`,
    `--eye x,y,z --target x,y,z`, `--box xmin,ymin,zmin,xmax,ymax,zmax`.

`ada viewer open-detail`
:   Load a detail model (`DETAIL_ID`); `--joint` shows that joint in it, or in the run it was made
    from when it was not built. `--with-source` also loads the saved group its run was made on, so
    the welds sit in their structure.

`ada viewer load-group`
:   Load a saved group into the scene by name (case-insensitive) or id, as the Scene panel's "Load
    into scene" does. `--id` takes the argument as an id; `--select` keeps its members selected,
    `--frame` fits the camera to them.

`ada viewer find`
:   Look objects up by name: which model, how many, centre and box. Changes nothing.

`ada viewer run`
:   Send a command or a batch from a JSON file (`-` for stdin): one command, a list of commands
    (run in order, stopping at the first that fails), or a `POST /api/viewer/commands` body.

`ada viewer schema`
:   The command vocabulary as JSON schema.

`ada viewer joints`
:   A clash run's joints (hosted only): members with their roles, centre, applicable specs.
    `--run` a run key or `latest` (default), `--ids`, `--member`, `--limit`, `--scope`.

`ada viewer groups`
:   The scope's saved groups (hosted only): id, name, how many members, which models. `--name`
    narrows it.

`ada viewer detail`
:   A detail model per joint (hosted only): built (connections, welds with type, throat and
    length), declined or failed and why, failed welds, and a joint's members from its run.
    `--joints` narrows it.

```bash
ada viewer sessions
ada viewer focus-joint 0123456789ab --run-key _clash/0000/run.json
ada viewer camera --view isometric
ada viewer load-group "Frame A" --frame
ada viewer open-detail 20260101T120000000Z-0123abcd --joint 0123456789ab --with-source
echo '[{"action": "open_detail_model", "detail_id": "20260101T120000000Z-0123abcd"},
       {"action": "focus_joint", "joint_id": "0123456789ab"}]' | ada viewer run -
ada viewer detail 20260101T120000000Z-0123abcd --joints 0123456789ab
```
## `ada client`

The local bridge: ADA Studio in your browser asks this computer to run an action -- for example
"Open in Abaqus CAE" in the partition mode -- and sees its progress and result.

`ada client start` opens an *outbound* websocket to the studio (`--studio URL`, else
`ADAPY_API_BASE`), so it needs no inbound port or firewall rule. It runs in the foreground; Ctrl+C
or `ada client stop` stops it, and it reconnects by itself when the connection drops.

**Only allowlisted actions.** The bridge runs nothing but the actions installed packages register
under the `ada.local_actions` entry-point group, with the params checked against each action's JSON
schema. Every request is printed and waits for a `y` in the terminal, unless `--auto-approve ACTION`
(repeatable) names its action.

**Where it writes.** A request comes from a web page, so the page does not choose where on your
computer an action writes: an output folder it names (`output_dir`, or a param the schema marks
`"format": "local-dir"`) must lie inside the bridge's work root, `--work-root DIR`, else
`ADA_BRIDGE_WORK_ROOT`, else `~/ada-bridge`. A relative folder is taken inside it; one outside it
(`..`, an absolute path elsewhere, a link out) is refused before you are asked. Left empty, the
action uses its own default.

**Whose computer.** On a studio with login the bridge pairs first: it prints a short code to enter
in the viewer's *Local bridge* panel while signed in, and receives a read-only credential for you.
It is kept in the OS keyring when `keyring` is installed (`--no-keyring`: memory only; `--forget`:
pair again), and never printed or written to a file. `--token` / `ADAPY_API_TOKEN` (a CLI token)
skips pairing. A studio without login (local development) needs neither.

`ada client start`
:   Connect and serve requests. `--studio`, `--token`, `--auto-approve`, `--work-root`, `--no-keyring`,
    `--forget`.

`ada client status`
:   Whether a bridge runs here, to which studio, connected or not. `--actions` lists the local
    actions installed here.

`ada client stop`
:   Stop the running bridge (`--timeout`, default 10 s).

```bash
ada client start --studio https://studio.example.com
ada client start --studio http://localhost:8000 --auto-approve mypkg.cae.open_partition
ada client status --actions
ada client stop
```

Writing an action: see `ada.comms.local_bridge` (a `LocalAction` with `name`, `title`,
`description`, `params_schema` and `run(params, ctx)`; `ctx.progress(...)` streams status lines).
