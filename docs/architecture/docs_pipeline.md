# Docs pipeline

This site is built with [Zensical](https://zensical.org), the static site generator from
the Material for MkDocs team. It is configured by `zensical.toml` at the repository root.
The pages are Markdown in `docs/`.

```mermaid
flowchart TB
    subgraph src["Sources"]
        MD["docs/**/*.md"]
        NB["docs/**/*.ipynb"]
        VER["verification/<br/>paradoc project"]
        PYSRC["src/ada<br/>docstrings"]
        STATIC["docs/_static/<br/>figures · extra.css"]
    end

    subgraph steps["pixi run -e docs docs"]
        FEADOC["fea-doc<br/>paradoc build verification"]
        NBCONV["docs-notebooks<br/>scripts/docs/docs_notebooks.py --execute"]
        ZEN["docs-site<br/>zensical build --clean"]
    end

    REPORT["docs/_static/fea-report/<br/>(gitignored)"]
    NBMD["NAME.md + NAME_files/viewer-N.html<br/>beside each notebook (gitignored)"]
    BUNDLE["docs/_static/notebook-viewer/<br/>viewer-HASH.js / .css (gitignored)"]
    SITE[("site/")]

    VER --> FEADOC --> REPORT
    NB --> NBCONV --> NBMD
    NBCONV --> BUNDLE
    MD & NBMD & STATIC & REPORT & BUNDLE --> ZEN
    PYSRC -- "mkdocstrings (::: ada)" --> ZEN
    ZEN --> SITE
    SITE --> GH["GitHub Pages<br/>ci-pages.yml"]
    SITE --> IMG["docs image (nginx)<br/>deploy/Dockerfile.docs"]

    click VER href "https://github.com/Krande/adapy/tree/main/verification" "The paradoc report project"
    click FEADOC href "fea/verification/" "The FEA verification report"
    click NBCONV href "https://github.com/Krande/adapy/blob/main/scripts/docs/docs_notebooks.py" "Notebook execution and conversion"
    click ZEN href "https://github.com/Krande/adapy/blob/main/zensical.toml" "Site configuration"
    click GH href "https://github.com/Krande/adapy/blob/main/.github/workflows/ci-pages.yml" "GitHub Pages workflow"
    click IMG href "https://github.com/Krande/adapy/blob/main/deploy/Dockerfile.docs" "Docs image"
```

## Tasks

| Task (`pixi run -e docs …`) | Does |
|---|---|
| `docs` | Everything: `fea-doc`, then `docs-site`. |
| `docs-site` | `docs-notebooks`, then `zensical build --clean` into `site/`. Reuses whatever `docs/_static/fea-report/` already holds. |
| `docs-notebooks` | Executes and converts the notebooks (below). Skipped by pixi while its inputs are unchanged. |
| `docs-serve` | `docs-notebooks` and `fea-doc-cached`, then `zensical serve`: live-reloading preview on <http://localhost:8000>. |
| `serve` | Builds everything, then serves `site/` with `scripts/docs/docs_serve.py` on :8080. |
| `fea-doc`, `fea-doc-cached`, `fea-doc-{docx,odt,pdf}` | The FEA verification report and its downloadable files. |

Only `fea-doc` runs the licensed solvers (Abaqus, Sesam), by setting `ADAPY_VERIFICATION_RUN_LICENSED=1`.
Every other build skips them even where they are installed and replays their committed snapshots, so a
preview never spends the shared licence pools. Calculix and Code_Aster always run, and their figures are
baked from that run.

## Notebooks

Zensical runs no MkDocs plugins, so there is no nbsphinx or mkdocs-jupyter step.
`scripts/docs/docs_notebooks.py` fills the gap:

```mermaid
sequenceDiagram
    autonumber
    participant S as docs_notebooks.py
    participant K as Jupyter kernel (nbclient)
    participant X as nbconvert MarkdownExporter
    participant D as docs/

    loop each docs/**/*.ipynb
        S->>K: execute (cwd = notebook folder)
        K-->>S: outputs, where obj.show() gives a text/html iframe srcdoc (viewer + GLB)
        S->>S: unescape each srcdoc
        S->>D: _static/notebook-viewer/viewer-HASH.js / .css (shared, once)
        S->>D: NAME_files/viewer-N.html (model + reference to the shared bundle)
        S->>S: replace the output with a lazy iframe src=NAME_files/viewer-N.html
        S->>X: export Markdown
        S->>D: NAME.md (generated marker, download link to NAME.ipynb)
    end
```

- **The 3D viewers stay fully interactive.** A `.show()` output is plain HTML, not an
  ipywidget, so it needs no kernel or widget state after the build.
- **Pages stay light.** Each viewer is a separate, lazily loaded page of a few KB plus the
  model. The ~3 MB viewer app is one content-hashed file shared by all of them and cached
  by the browser.
- **The source notebook is published next to its page** and linked for download.
- A cell that raises fails the build. `--no-execute` converts stored outputs only, and
  `--clean` removes everything the script generated.
- **3D figures on ordinary pages** use the same viewer. `FIGURES` in the script maps a name to
  `script.py:function`, a function that returns a model. A full run renders it to
  `_static/viewer-figures/<name>.html`, and the page embeds it with
  `<iframe class="ada-viewer" src="_static/viewer-figures/<name>.html" loading="lazy">`
  (from a page at the top of `docs/`).
  The procedural modelling page does this with `examples/penetration_detail.py:figure`.
  Its code block is included from the same file
  (`--8<-- "examples/penetration_detail.py:model"`), so the figure always shows the code above it.

## Configuration notes

- **URLs:** pages are served as directories: `docs/cli.md` is `/cli/`, and
  `docs/architecture/fea.md` is `/architecture/fea/`. Static files keep their paths, so
  `/_static/fea-report/index.html` is unchanged. The Sphinx-era `documents/*.html` URLs are not
  redirected.
- **Relative links**, whether Markdown (`[text](other.md)`) or raw HTML (`<iframe src>`,
  `<link href>`, `<script src>`), are written relative to the page's **source file**, and the
  site generator rewrites them for the page's URL. From `docs/x.md` the static folder is
  `_static/`, and from `docs/fea/x.md` it is `../_static/`. Mermaid `click` links are the
  exception (see [Diagrams](#diagrams)).
- **Mermaid diagrams** are `pymdownx.superfences` custom fences: write a ```` ```mermaid ````
  block. GitHub renders the same blocks when you read the Markdown in the repository.
- **The API reference** (`code.md`) uses mkdocstrings with the Python handler
  (`paths = ["src"]`, Sphinx-style docstrings).

## Diagrams

The fence is emitted as `<div class="ada-diagram">`, not the theme's `mermaid` class, and
rendered by `docs/_static/diagrams.js`. The theme's own renderer draws into a closed shadow
root, which leaves no way to make a diagram interactive. The script adds:

| Feature | How it works |
|---|---|
| Enlarge | An **Enlarge** button on hover, or a click on empty diagram space, opens a full-screen view: wheel or pinch to zoom, drag to pan, **+ / − / Fit**, Esc to close. |
| Trace connections | Hovering a box in a flowchart or class diagram dims everything except that box, its edges and its direct neighbours. Clicking a box pins the trace (useful on touch screens); clicking empty space releases it. |
| Links and tooltips | A `click NODE href "url" "tooltip"` line makes the box a link (underlined) with a native tooltip. Architecture diagrams link boxes to the page that covers them or to the code on GitHub. |
| Layout | Flowcharts use the ELK layout engine (`@mermaid-js/layout-elk`), which handles nested subgraphs much better than the default dagre. If ELK cannot load, dagre is used. |
| Theme | Diagrams re-render when the light/dark palette is switched. |

When you add a diagram:

- Give boxes short ids (`FEM`, `REG`). Tracing parses edge ids of the form `L_SRC_DST_n`, and
  ids containing `_` still work.
- Add `click` lines for boxes that correspond to a module or a page. Write page links relative
  to the **site root**, whatever page the diagram is on: `click FEM href "architecture/fea/#viewer-bake"`.
  `diagrams.js` prefixes the page's own path to the root (`base` in the theme's `#__config`).
  Code links are `https://github.com/Krande/adapy/blob|tree/main/...`.
- Keep labels to two or three short lines. Detail belongs in the table under the diagram.

## Interactive pages

`docs/explain/` holds pages that explain a system interactively, such as
[One file, from upload to the picture on the screen](../explain/file_to_screen.html). The site build copies the folder
as it is. Text pages like this one link to them.

Each page is **one HTML file with everything inside**: styles, script, data and icons. It loads nothing, so it also
opens from the disk with a double click, and it is at most 3 MB. Links that are followed, such as those to the source on
GitHub, are fine. The file is the source, edited by hand; there is no build step. Give it a content security policy like
the first page's, and the browser refuses whatever is not in the file.

`docs/explain/index.json` is a list with one object per page:

| Key | Holds |
|---|---|
| `id` | A short name of `a-z`, `0-9` and `_`. |
| `title` | The page's title. |
| `summary` | One plain sentence. |
| `file` | `<id>.html`, relative to `docs/explain`. |
| `system` | The system the page explains. |
| `sources` | The files and symbols it rests on: `[{"path": "src/ada/…", "symbols": ["name", "Class.method"]}]`. `symbols` may be empty. |

**Data and proofs.** A page keeps its data in JSON blocks, `<script type="application/json" id="…">`. Any object in them
may have a `proof`: a list of places in the code, each a `path`, `path::symbol` or `path::METHOD /route`. A string that
is only `METHOD /route` is checked too. `sources` and the proofs must name the same files.

```bash
python scripts/docs/explain_pages.py            # what no longer holds
python scripts/docs/explain_pages.py --proofs   # each statement with the file and line behind it

# file_to_screen.html: record again when the service answers differently
pixi run -e viewer-api-tests python scripts/docs/record_file_to_screen.py
```

**What the tests catch.** `tests/core/test_docs_explain.py` checks every page: the form of the index, a page that is
missing, unlisted or too large, anything loaded from outside, and a file, symbol or route that is gone. For
`file_to_screen.html` it also checks the engine order, the upload limit and that each `{value}` in a text exists.
`tests/comms/rest/test_file_to_screen_recording.py` records again and fails when steps, formats or keys differ, or a
size by more than its margin. It compares with a copy of the recording beside it, because its CI job does not run for a
change in `docs/`; the first test holds the page to that copy. No test can tell whether a sentence is still true, so
read a part's texts when the code behind it changes.
