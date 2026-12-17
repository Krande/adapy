"""Build an external procedural-engine wheel from a repository's source archive.

The engine-build worker downloads ``repo_url@ref`` as a ``.tar.gz`` over HTTPS
(optionally with an access token for a private repository; no ``git`` is run),
builds a **pure-python** wheel with pip, and hands back the wheel filename
+ bytes for upload under the hidden ``_engines/`` prefix. Pure-python
(``py3-none-any``) wheels are what the browser micropip-installs; a package with
compiled extensions won't be pyodide-compatible (the engine contract is an
OCC-free pure-python ``compile(doc) -> bytes``).

Kept dependency-light (httpx, which the REST stack already has, and pip via
subprocess) so it needs nothing beyond the worker image's toolchain.
"""

from __future__ import annotations

import importlib.util
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse

__all__ = ["archive_url", "fetch_repo_archive", "build_wheel_from_source", "build_engine_wheel"]


def _pip_base_cmd() -> list[str]:
    """The pip invocation to use — ``python -m pip`` when pip is importable in
    this interpreter (the normal worker image), else the ``pip`` executable on
    PATH. Raises when neither is available."""
    if importlib.util.find_spec("pip") is not None:
        return [sys.executable, "-m", "pip"]
    pip_exe = shutil.which("pip")
    if pip_exe:
        return [pip_exe]
    raise RuntimeError("no pip available to build the engine wheel")


_ARCHIVE_SUFFIXES = (".tar.gz", ".tgz")
# A source archive for a pure-python engine is small; refuse anything absurd
# rather than fill the worker's disk.
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
_FETCH_TIMEOUT_SECONDS = 120


def archive_url(repo_url: str, ref: str) -> str:
    """The HTTPS URL of a ``.tar.gz`` of ``repo_url`` at ``ref``.

    * A ``repo_url`` that already ends in ``.tar.gz`` / ``.tgz`` is used as is,
      with ``{ref}`` substituted when present (any forge, e.g. GitLab's
      ``/-/archive/{ref}/name-{ref}.tar.gz``).
    * ``https://github.com/<owner>/<repo>`` maps to the REST API tarball
      endpoint, which also serves private repositories to a token.
    * Any other ``https://<host>/<owner>/<repo>`` is taken as Gitea/Forgejo:
      ``/api/v1/repos/<owner>/<repo>/archive/<ref>.tar.gz``.

    SSH / ``git@`` URLs and URLs carrying credentials are refused.
    """
    url = (repo_url or "").strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(
            f"engine repo_url must be an https:// URL (SSH and git URLs are not supported), got {repo_url!r}"
        )
    if parts.username or parts.password:
        raise ValueError("engine repo_url must not carry credentials; use deploy_key_secret for a token")
    if not ref or ref.startswith("-") or any(c.isspace() for c in ref) or ".." in ref:
        raise ValueError(f"invalid engine ref {ref!r}")
    quoted_ref = urllib.parse.quote(ref, safe="")
    if parts.path.endswith(_ARCHIVE_SUFFIXES):
        return url.replace("{ref}", quoted_ref)
    segments = [seg for seg in parts.path.split("/") if seg]
    if len(segments) != 2:
        raise ValueError(f"engine repo_url must look like https://<host>/<owner>/<repo>, got {repo_url!r}")
    owner, repo = segments
    repo = repo.removesuffix(".git")
    owner_q, repo_q = urllib.parse.quote(owner, safe=""), urllib.parse.quote(repo, safe="")
    host = parts.hostname.lower()
    if host in ("github.com", "www.github.com"):
        return f"https://api.github.com/repos/{owner_q}/{repo_q}/tarball/{quoted_ref}"
    netloc = parts.netloc
    return f"https://{netloc}/api/v1/repos/{owner_q}/{repo_q}/archive/{quoted_ref}.tar.gz"


def fetch_repo_archive(repo_url: str, ref: str, dest: str | pathlib.Path, *, token: str | None = None) -> pathlib.Path:
    """Download ``repo_url@ref`` as a tarball over HTTPS and unpack it under
    ``dest``. Returns the source root (the archive's single top-level directory,
    or ``dest`` itself when there is none). ``token`` authenticates against a
    private repository; it is sent only to the archive URL's own origin (httpx
    drops ``Authorization`` on a redirect to another host)."""
    import httpx

    url = archive_url(repo_url, ref)
    headers = {"Accept": "application/octet-stream, application/x-gzip, */*"}
    if token:
        headers["Authorization"] = f"token {token}"
    dest = pathlib.Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="engine_archive_") as tmp:
        archive = pathlib.Path(tmp) / "src.tar.gz"
        with httpx.Client(follow_redirects=True, timeout=_FETCH_TIMEOUT_SECONDS) as client:
            with client.stream("GET", url, headers=headers) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(f"engine source download failed: HTTP {resp.status_code} for {ref!r}")
                size = 0
                with archive.open("wb") as fh:
                    for chunk in resp.iter_bytes():
                        size += len(chunk)
                        if size > MAX_ARCHIVE_BYTES:
                            raise RuntimeError(f"engine source archive exceeds {MAX_ARCHIVE_BYTES} bytes")
                        fh.write(chunk)
        try:
            with tarfile.open(archive, "r:gz") as tf:
                # ``data`` refuses absolute paths, ``..``, links out of the tree and
                # device files: the archive is third-party content.
                tf.extractall(dest, filter="data")
        except tarfile.TarError as exc:
            raise RuntimeError(f"engine source archive is not a valid .tar.gz: {exc}") from None
    entries = list(dest.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return dest


def build_wheel_from_source(src_dir: str | pathlib.Path) -> tuple[str, bytes]:
    """Build a wheel from the source tree at ``src_dir`` with ``pip wheel
    --no-deps`` and return ``(filename, bytes)``. Raises ``RuntimeError`` if the
    build produces no wheel; the underlying ``CalledProcessError`` (with pip's
    output) propagates on a build failure."""
    src = pathlib.Path(src_dir)
    with tempfile.TemporaryDirectory(prefix="engine_wheel_") as out:
        proc = subprocess.run(
            [*_pip_base_cmd(), "wheel", "--no-deps", "--no-build-isolation", "-w", out, str(src)],
            check=False,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"pip wheel failed:\n{proc.stdout}\n{proc.stderr}")
        wheels = sorted(pathlib.Path(out).glob("*.whl"))
        if not wheels:
            raise RuntimeError("pip wheel produced no .whl file")
        wheel = wheels[0]
        return wheel.name, wheel.read_bytes()


def build_engine_wheel(repo_url: str, ref: str, *, token: str | None = None) -> tuple[str, bytes]:
    """Fetch ``repo_url@ref`` and build its wheel — the full build step for a
    ``kind: "wheel"`` engine. Returns ``(wheel_filename, wheel_bytes)``."""
    with tempfile.TemporaryDirectory(prefix="engine_src_") as tmp:
        src = fetch_repo_archive(repo_url, ref, pathlib.Path(tmp) / "repo", token=token)
        return build_wheel_from_source(src)
