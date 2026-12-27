"""Check the interactive pages of docs/explain against the code they explain.

    python scripts/docs/explain_pages.py            say what no longer holds
    python scripts/docs/explain_pages.py --proofs   list every statement with the file and line behind it

``docs/explain/index.json`` lists the pages. Each is one HTML file, edited by hand, that loads nothing from outside.
``docs/architecture/docs_pipeline.md`` describes the list and what the checks read in a page.

Standard library only, and nothing of adapy is imported: the code is read, not run. So the checks also work where
the service's packages are not installed.
"""

from __future__ import annotations

import ast
import functools
import html.parser
import json
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
PAGES = "docs/explain"
INDEX = f"{PAGES}/index.json"
MAX_BYTES = 3 * 1024 * 1024

POLICY = "src/ada/comms/rest/execution_policy.py"
APP = "src/ada/comms/rest/app.py"

ROUTE = re.compile(r"[A-Z]+ /")


class Stale(Exception):
    """Something the page names is not in the code any more. The message says what."""


class Code:
    """What the checks ask of the source tree below ``root``."""

    def __init__(self, root: pathlib.Path = REPO) -> None:
        self.root = root
        self.text = functools.cache(self._text)
        self.tree = functools.cache(lambda path: ast.parse(self.text(path)))
        self.routes = functools.cache(self._routes)

    def _text(self, path: str) -> str:
        file = self.root / path
        if not file.is_file():
            raise Stale(f"the file {path} does not exist")
        return file.read_text(encoding="utf-8")

    def find(self, anchor: str) -> tuple[str, int]:
        """The file and line of ``path``, ``path::symbol`` or ``path::METHOD /route``; :class:`Stale` when gone."""
        path, _, symbol = anchor.partition("::")
        text = self.text(path)
        if not symbol:
            return path, 1
        if ROUTE.match(symbol):
            file, line = self.route(symbol)
            if file != path:
                raise Stale(f"the route {symbol} is in {file}, not in {path}")
            return path, line
        line = self._python(path, symbol) if path.endswith(".py") else self._script(text, path, symbol)
        if line is None:
            raise Stale(f"{path} has no {symbol}")
        return path, line

    def route(self, route: str) -> tuple[str, int]:
        if route not in self.routes():
            raise Stale(f"the route {route} is not one of the application's")
        return self.routes()[route]

    def _python(self, path: str, symbol: str) -> int | None:
        body: list[ast.stmt] = self.tree(path).body
        line = None
        for name in symbol.split("."):
            node = next((n for n in body if name in _names(n)), None)
            if node is None:
                return None
            line, body = node.lineno, getattr(node, "body", [])
        return line

    @staticmethod
    def _script(text: str, path: str, symbol: str) -> int | None:
        # Of a module, only what it exports; a plain worker script exports nothing.
        export = r"export\s+(?:default\s+)?" if path.endswith((".ts", ".tsx")) else r"(?:export\s+)?"
        kinds = r"(?:async\s+)?(?:abstract\s+)?(?:function|class|const|let|interface|type|enum)"
        name = re.escape(symbol)
        found = re.search(rf"^(?:{export}{kinds}|export\s+default)\s+{name}\b", text, re.MULTILINE)
        return text.count("\n", 0, found.start()) + 1 if found else None

    def _routes(self) -> dict[str, tuple[str, int]]:
        """``METHOD /path`` of every route the application includes, with where it is written."""
        package = pathlib.PurePosixPath(APP).parent
        modules: dict[str, tuple[str, str]] = {}  # name in app.py -> (file, router's name there)
        prefixes = {"app": ""}
        included: list[tuple[str, str]] = []
        for node in ast.walk(self.tree(APP)):
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
                for alias in node.names:
                    file = str(package.joinpath(*node.module.split("."))) + ".py"
                    modules[alias.asname or alias.name] = (file, alias.name)
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                prefix = next((k.value for k in node.value.keywords if k.arg == "prefix"), None)
                if isinstance(prefix, ast.Constant):
                    prefixes |= {t.id: prefix.value for t in node.targets if isinstance(t, ast.Name)}
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                target = node.func.value
                if node.func.attr == "include_router" and isinstance(target, ast.Name):
                    if node.args and isinstance(node.args[0], ast.Name):
                        included.append((target.id, node.args[0].id))
        routes = {}
        for mount, name in included:
            if mount not in prefixes or name not in modules:
                continue
            file, router = modules[name]
            made = next((n.value for n in self.tree(file).body if router in _names(n)), None)
            own = next((k.value.value for k in getattr(made, "keywords", []) if k.arg == "prefix"), "")
            for node in ast.walk(self.tree(file)):
                for call in getattr(node, "decorator_list", []):
                    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.args):
                        continue
                    owner, where = call.func.value, call.args[0]
                    if isinstance(owner, ast.Name) and owner.id == router and isinstance(where, ast.Constant):
                        path = re.sub(r":\w+}", "}", f"{prefixes[mount]}{own}{where.value}")  # {key:path} is {key}
                        routes[f"{call.func.attr.upper()} {path}"] = (file, node.lineno)
        return routes

    def _run(self, path: str, names: list[str]) -> dict:
        """The named module-level constants and functions of ``path``, evaluated without the rest of it."""
        nodes = [n for n in self.tree(path).body if set(_names(n)) & set(names)]
        missing = set(names) - {name for n in nodes for name in _names(n)}
        if missing:
            raise Stale(f"{path} has no {', '.join(sorted(missing))}")
        space: dict = {}
        future = ast.parse("from __future__ import annotations").body
        exec(compile(ast.Module(body=[*future, *nodes], type_ignores=[]), path, "exec"), space)
        return space

    def constant(self, path: str, name: str):
        return self._run(path, [name])[name]

    def engine_orders(self, operation: str) -> dict[str, dict[str, list[str]]]:
        """``{"shared": {qualifier: engines}, "own": ...}``: DEFAULT_POLICY, and as an own worker reorders it."""
        space = self._run(POLICY, ["_BROWSER_FIRST", "_NATIVE_FIRST", "DEFAULT_POLICY", "_worker_first"])
        shared = space["DEFAULT_POLICY"][operation]
        return {"shared": shared, "own": {q: space["_worker_first"](engines) for q, engines in shared.items()}}


def _names(node: ast.stmt) -> list[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
    return [t.id for t in targets if isinstance(t, ast.Name)]


# --- a page -----------------------------------------------------------------------------------------

#: Attributes a browser loads an address from. ``href`` too, but not of a link that is followed.
_LOADING = {"src", "srcset", "poster", "data", "background", "href", "xlink:href", "srcdoc", "action", "formaction"}

_IN_STYLE = re.compile(r"""@import\b[^;]*|(?<![\w.])url\(\s*["']?(?!data:|#)[^)]*\)?""", re.IGNORECASE)

_IN_SCRIPT = re.compile(
    r"""\bimport\s*\(|(?:^|[;}])\s*import\b\s*["'{*\w$][^;\n]*|\bexport\s*[*{][^;"']*\bfrom\s*["'][^"']*|\bimportScripts\b|\bfetch\s*\(|\bXMLHttpRequest\b|\bsendBeacon\b"""
    r"""|\bWebSocket\b|\bEventSource\b|\bnew\s+(?:Shared)?Worker\b|\.src(?:set)?\s*=(?!=)(?!\s*["'`]data:)""",
    re.MULTILINE,
)


class Page(html.parser.HTMLParser):
    """What a page holds: ``blocks``, the values of all its JSON blocks, ``data``, the same by their id, and
    ``loads``, what it would load."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[object] = []
        self.data: dict[str, object] = {}
        self._ids: set[str] = set()  # of the JSON blocks, one that cannot be read included
        self.loads: list[str] = []
        self.broken: list[str] = []
        self._raw: tuple[str, dict] | None = None  # the script or style being read
        self._text: list[str] = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        for name, value in given.items():
            followed = name == "href" and tag in ("a", "area")
            if name in _LOADING and not followed and not value.strip().lower().startswith(("data:", "#")):
                self.loads.append(f'<{tag} {name}="{value}">')
        if tag == "meta" and given.get("http-equiv", "").lower() == "refresh":
            self.loads.append('<meta http-equiv="refresh">')
        self.loads += _IN_STYLE.findall(given.get("style", ""))
        if tag in ("script", "style"):
            self._raw, self._text = (tag, given), []

    def handle_data(self, data: str) -> None:
        self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._raw is None or tag != self._raw[0]:
            return
        (_, given), text = self._raw, "".join(self._text)
        self._raw = None
        if given.get("type") == "application/json":
            name = given.get("id", "")
            if not name.strip():
                self.broken.append("a JSON block has no id")
            elif name in self._ids:
                self.broken.append(f"the id {name!r} is given to more than one JSON block")
            self._ids.add(name)
            try:
                value = json.loads(text)
            except ValueError as wrong:
                self.broken.append(f"the JSON block {name!r} cannot be read: {wrong}")
                return
            self.blocks.append(value)
            self.data.setdefault(name, value)  # as getElementById: the first
        else:
            # A script can write styles too.
            self.loads += _IN_STYLE.findall(text) + (_IN_SCRIPT.findall(text) if tag == "script" else [])


def _objects(value):
    """Every object in a JSON value, itself included, from the outside in."""
    if isinstance(value, dict):
        yield value
    for inner in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from _objects(inner)


def proofs(page: Page) -> list[str]:
    """The anchors of a page: what its data gives under ``proof``, in any object of any block."""
    found = [a for block in page.blocks for o in _objects(block) for a in o.get("proof", [])]
    return list(dict.fromkeys(found))


def page_problems(text: str, sources: list[dict], code: Code) -> list[str]:
    """What is wrong with a page, given its text and the ``sources`` the index names for it."""
    page = Page(text)
    found = [*page.broken, *(f"loads from outside: {what}" for what in page.loads)]

    def attempt(check, *args) -> None:
        try:
            check(*args)
        except Stale as gone:
            found.append(str(gone))

    for source in sources:
        for anchor in [f"{source['path']}::{symbol}" for symbol in source["symbols"]] or [source["path"]]:
            attempt(code.find, anchor)
    for anchor in proofs(page):
        attempt(code.find, anchor)
    for block in page.blocks:
        for item in _objects(block):
            for value in item.values():
                if isinstance(value, str) and ROUTE.match(value) and value.count(" ") == 1:
                    attempt(code.route, value)
            if "parts" in item and "connections" in item:
                known = {part["id"] for part in item["parts"]}
                ends = [link[end] for link in item["connections"] for end in ("from", "to")]
                found += [f"a connection names the unknown part {end!r}" for end in ends if end not in known]
    listed, named = {source["path"] for source in sources}, {anchor.partition("::")[0] for anchor in proofs(page)}
    found += [f"its data names {path}, its sources in the index do not" for path in sorted(named - listed)]
    found += [f"its sources in the index name {path}, its data does not" for path in sorted(listed - named)]
    return list(dict.fromkeys(found))


# --- the list of pages ------------------------------------------------------------------------------


def entry_problems(entry) -> list[str]:
    """What is wrong with the form of one entry of the index."""
    texts = ("id", "title", "summary", "file", "system")
    if not isinstance(entry, dict) or set(entry) != {*texts, "sources"}:
        return [f"an entry has exactly the keys {', '.join(texts)} and sources"]
    found = [f"{key} is not a text of one line" for key in texts if not _is_line(entry[key])]
    if found:
        return found
    if not re.fullmatch(r"[a-z0-9_]+", entry["id"]):
        found.append("the id has other characters than a-z, 0-9 and _")
    if entry["file"] != f"{entry['id']}.html":
        found.append(f"the file is not {entry['id']}.html")
    if not re.fullmatch(r"[^.!?]([^.!?]|[.!?](?! ))*[.]", entry["summary"]):
        found.append("the summary is not one sentence that ends with a full stop")
    sources = entry["sources"]
    if not isinstance(sources, list) or not all(
        isinstance(s, dict)
        and set(s) == {"path", "symbols"}
        and _is_line(s["path"])
        and isinstance(s["symbols"], list)
        and all(map(_is_line, s["symbols"]))
        for s in sources
    ):
        found.append('sources is not a list of {"path": "...", "symbols": ["..."]}')
    return found


def _is_line(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\n" not in value


def problems(code: Code) -> list[str]:
    """What no longer holds in docs/explain, one line each. Empty: all is right, as far as this can tell."""
    try:
        index = json.loads(code.text(INDEX))
    except ValueError as wrong:
        return [f"{INDEX} cannot be read: {wrong}"]
    if not isinstance(index, list):
        return [f"{INDEX} is not a list"]
    found, files = [], []
    for place, entry in enumerate(index, 1):
        wrong = entry_problems(entry)
        if wrong:
            found += [f"{INDEX}, entry {place}: {what}" for what in wrong]
            files.append(entry.get("file") if isinstance(entry, dict) else None)
            continue
        if entry["file"] in files:
            found.append(f"{INDEX}, entry {place}: the page {entry['id']} is listed twice")
        files.append(entry["file"])
        path = f"{PAGES}/{entry['file']}"
        try:
            text = code.text(path)
        except Stale as gone:
            found.append(f"{INDEX}, entry {place}: {gone}")
            continue
        bytes_ = (code.root / path).stat().st_size
        if bytes_ > MAX_BYTES:
            found.append(f"{path}: has {bytes_} bytes, more than the {MAX_BYTES} allowed")
        found += [f"{path}: {what}" for what in page_problems(text, entry["sources"], code)]
    folder = code.root / PAGES
    there = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.htm*"))
    return found + [f"{PAGES}/{file} is not in {INDEX}" for file in there if file not in files]


def main(argv: list[str]) -> int:
    code = Code()
    if argv == ["--proofs"]:
        for entry in json.loads(code.text(INDEX)):
            print(f"# {entry['title']}")
            for block in Page(code.text(f"{PAGES}/{entry['file']}")).blocks:
                for item in _objects(block):
                    if "title" in item:
                        print(f"\n## {item['title']}")
                    if "say" in item and "proof" in item:
                        places = ["{}:{}".format(*code.find(anchor)) for anchor in item["proof"]]
                        print(f"{item['say']}\n    " + "\n    ".join(places))
        return 0
    if argv:
        raise SystemExit(__doc__)
    found = problems(code)
    print("\n".join(found) or "every page holds")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
