"""``ada files`` — list, download, and upload blobs in a scope.

All commands talk to adapy-viewer via the same ``ADAPY_VIEWER_URL`` /
``ADAPY_VIEWER_TOKEN`` env pair the existing ``ada build upload`` uses;
the scope is supplied per invocation (``--scope project:<slug>`` or
``ADAPY_VIEWER_SCOPE``) since cli/bot tokens can address multiple
scopes.

``download`` and ``upload`` try the presigned-URL flow first so large
files go S3-direct without pinning an API worker for the duration of
the transfer. Local-storage deployments respond 503 to the presign
request, in which case we fall back to streaming through the
``/blobs/{key}`` API route (subject to its direct-upload size cap).
"""

from __future__ import annotations

import argparse
import os
import pathlib
import sys
from urllib.parse import quote

# 30-minute ceiling matches ada-build's upload timeout; both directions
# can take a while on modest connections for sub-GB artefacts.
_TRANSFER_TIMEOUT_SECONDS = 30 * 60

# Extensions worth gzipping at rest. The presigned PUT goes STRAIGHT to object storage, bypassing the
# API's server-side gzip — so without a client-side pass these land uncompressed and every download
# pays full size. Includes .glb/.gltf to match the worker's gzip-at-rest for derived GLBs (a meshopt
# large-assembly GLB still gzips ~0.46x). Safe because the viewer loads geometry WHOLE-FILE (no Range) and the
# browser decompresses transparently; the blob GET advertises `Accept-Ranges: none` for gzip objects so
# nothing Range-fetches them, and the download-progress overshoot is capped viewer-side. (Field `.bin`
# artefacts stay raw precisely because they ARE Range-fetched per step — see the FEA field-blob note.)
_GZIP_UPLOAD_EXTS = frozenset(
    {".ifc", ".step", ".stp", ".xml", ".inp", ".fem", ".sat", ".acis", ".sif", ".glb", ".gltf"}
)


def _should_gzip_upload(key: str) -> bool:
    return pathlib.PurePosixPath(key).suffix.lower() in _GZIP_UPLOAD_EXTS


def _config(args: argparse.Namespace) -> tuple[str, str, str]:
    from ada_cli import resolve_remote_config

    base_url, token, scope = resolve_remote_config(
        getattr(args, "url", None),
        getattr(args, "token", None),
        getattr(args, "scope", None),
    )
    missing = []
    if not base_url:
        missing.append("ADAPY_API_BASE (or --url)")
    if not token:
        missing.append("ADAPY_API_TOKEN (or --token)")
    if not scope:
        missing.append("--scope (or ADAPY_API_SCOPE), e.g. project:my-slug or user:me")
    if missing:
        for m in missing:
            print(f"missing: {m}", file=sys.stderr)
        sys.exit(2)
    return base_url, token, scope


def _scope_path(scope: str) -> str:
    """``scope`` as one URL path segment (``project:x`` keeps its colon; ``/``, ``?``, ``#``, ``%`` are encoded)."""
    return quote(scope, safe=":")


def _bad_key(key: str) -> str | None:
    """Why ``key`` can't be addressed, or None: a ``.`` / ``..`` segment would be resolved away by the
    URL (or a proxy in front of it) and could reach another key."""
    if any(seg in (".", "..") for seg in key.split("/")):
        return f"invalid key (no '.' or '..' path segments): {key}"
    return None


def _key_path(key: str) -> str:
    """``key`` as URL path segments: each one percent-encoded, the ``/`` between them kept."""
    bad = _bad_key(key)
    if bad:
        raise ValueError(bad)
    return quote(key, safe="/")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def cmd_list(args: argparse.Namespace) -> int:
    from ada_cli._http import Client

    base_url, token, scope = _config(args)
    url = f"{base_url}/api/scopes/{_scope_path(scope)}/files"
    with Client(timeout=60) as client:
        resp = client.get(url, headers=_auth(token))
    if resp.status_code >= 400:
        print(f"list failed: {resp.status_code} {resp.text}", file=sys.stderr)
        return 1
    files = resp.json().get("files", [])
    if args.prefix:
        files = [f for f in files if f["key"].startswith(args.prefix)]
    files.sort(key=lambda f: f["key"])
    if args.long:
        for f in files:
            print(f"{f['size']:>12}  {f['key']}")
    else:
        for f in files:
            print(f["key"])
    if not files:
        print("(no files)", file=sys.stderr)
    return 0


def cmd_delete(args: argparse.Namespace) -> int:
    keys = [k.strip().lstrip("/") for k in (args.keys or []) if k.strip()]
    if not keys and not args.prefix:
        print("nothing to delete (give one or more keys and/or --prefix)", file=sys.stderr)
        return 2
    for k in keys:
        if bad := _bad_key(k):
            print(bad, file=sys.stderr)
            return 2

    from ada_cli._http import Client

    base_url, token, scope = _config(args)
    with Client(timeout=120) as client:
        if args.prefix:
            resp = client.get(f"{base_url}/api/scopes/{_scope_path(scope)}/files", headers=_auth(token))
            if resp.status_code >= 400:
                print(f"list failed: {resp.status_code} {resp.text}", file=sys.stderr)
                return 1
            keys += [f["key"] for f in resp.json().get("files", []) if f["key"].startswith(args.prefix)]
        keys = sorted(set(keys))
        if not keys:
            print("nothing to delete (give one or more keys and/or --prefix)", file=sys.stderr)
            return 1
        if not args.yes:
            print(f"about to delete {len(keys)} blob(s) from scope {scope}:", file=sys.stderr)
            for k in keys:
                print(f"  {k}", file=sys.stderr)
            if input("proceed? [y/N] ").strip().lower() not in ("y", "yes"):
                print("aborted", file=sys.stderr)
                return 1
        rc = 0
        for k in keys:
            if bad := _bad_key(k):  # a listed key (--prefix) the URL can't address safely
                print(f"delete skipped: {bad}", file=sys.stderr)
                rc = 1
                continue
            resp = client.delete(
                f"{base_url}/api/scopes/{_scope_path(scope)}/blobs/{_key_path(k)}", headers=_auth(token)
            )
            if resp.status_code >= 400:
                print(f"delete failed: {k}: {resp.status_code} {resp.text}", file=sys.stderr)
                rc = 1
            else:
                print(f"deleted {k}")
        return rc


def cmd_download(args: argparse.Namespace) -> int:
    from ada_cli._http import Client

    base_url, token, scope = _config(args)
    key = args.key.strip().lstrip("/")
    if bad := _bad_key(key):
        print(bad, file=sys.stderr)
        return 2
    dest = pathlib.Path(args.dest) if args.dest else pathlib.Path(key.rsplit("/", 1)[-1])
    if dest.is_dir():
        dest = dest / key.rsplit("/", 1)[-1]
    if dest.parent and str(dest.parent) not in ("", "."):
        dest.parent.mkdir(parents=True, exist_ok=True)

    with Client(timeout=_TRANSFER_TIMEOUT_SECONDS) as client:
        if args.via_api:
            return _download_via_api(client, base_url, token, scope, key, dest)

        url_resp = client.post(
            f"{base_url}/api/scopes/{_scope_path(scope)}/download-url",
            json={"key": key},
            headers={**_auth(token), "Content-Type": "application/json"},
        )
        if url_resp.status_code == 503:
            # Local-storage backend can't presign — fall through.
            return _download_via_api(client, base_url, token, scope, key, dest)
        if url_resp.status_code == 404:
            print(f"not found: {key}", file=sys.stderr)
            return 1
        if url_resp.status_code >= 400:
            print(
                f"download-url failed: {url_resp.status_code} {url_resp.text}",
                file=sys.stderr,
            )
            return 1
        payload = url_resp.json()
        signed_url = payload["url"]
        expected = payload.get("size")
        return _download_via_url(client, signed_url, dest, expected)


def _download_via_url(
    client,
    url: str,
    dest: pathlib.Path,
    expected_size: int | None,
) -> int:
    # No Authorization on the signed URL — SigV4 only signs a fixed
    # header set, and an unsigned Authorization breaks the signature
    # check ("SignatureDoesNotMatch").
    with client.stream("GET", url) as resp:
        if resp.status_code >= 400:
            body = resp.read()
            print(
                f"presigned GET failed: {resp.status_code} {body[:200]!r}",
                file=sys.stderr,
            )
            return 1
        _write_stream(resp, dest)
    _print_done(dest, expected_size)
    return 0


def _download_via_api(
    client,
    base_url: str,
    token: str,
    scope: str,
    key: str,
    dest: pathlib.Path,
) -> int:
    url = f"{base_url}/api/scopes/{_scope_path(scope)}/blobs/{_key_path(key)}"
    with client.stream("GET", url, headers=_auth(token)) as resp:
        if resp.status_code == 404:
            print(f"not found: {key}", file=sys.stderr)
            return 1
        if resp.status_code >= 400:
            body = resp.read()
            print(
                f"download failed: {resp.status_code} {body[:200]!r}",
                file=sys.stderr,
            )
            return 1
        _write_stream(resp, dest)
    _print_done(dest, None)
    return 0


def cmd_upload(args: argparse.Namespace) -> int:
    src = pathlib.Path(args.src)
    if not src.is_file():
        print(f"not a file: {src}", file=sys.stderr)
        return 2

    from ada_cli._http import Client, error_text

    base_url, token, scope = _config(args)
    key = (args.key or src.name).strip().lstrip("/")
    if bad := _bad_key(key):
        print(bad, file=sys.stderr)
        return 2
    size = src.stat().st_size

    with Client(timeout=_TRANSFER_TIMEOUT_SECONDS) as client:
        if not args.via_api:
            url_resp = client.post(
                f"{base_url}/api/scopes/{_scope_path(scope)}/upload-url",
                json={"key": key},
                headers={**_auth(token), "Content-Type": "application/json"},
            )
            if url_resp.status_code != 503:  # 503 = local backend can't presign; fall through
                if url_resp.status_code >= 400:
                    print(
                        f"upload-url failed: {url_resp.status_code} {error_text(url_resp.text)}",
                        file=sys.stderr,
                    )
                    return 1
                # gzip-at-rest for compressible types: the presigned PUT lands directly in object
                # storage, so the API's server-side gzip never runs — compress here and attach an
                # (unsigned, allowed) Content-Encoding: gzip so the stored object is compressed and the
                # viewer's presigned GET serves it gzipped. Streamed via a temp file (bounded memory).
                gz_tmp: pathlib.Path | None = None
                if _should_gzip_upload(key):
                    import gzip as _gzip
                    import shutil
                    import tempfile

                    fd, name = tempfile.mkstemp(suffix=".gz")
                    os.close(fd)
                    gz_tmp = pathlib.Path(name)
                    with src.open("rb") as fi, _gzip.open(gz_tmp, "wb", compresslevel=6) as fo:
                        shutil.copyfileobj(fi, fo, 1024 * 1024)
                put_path = gz_tmp or src
                put_size = put_path.stat().st_size
                put_headers = {"Content-Length": str(put_size)}
                if gz_tmp is not None:
                    put_headers["Content-Encoding"] = "gzip"
                # No Authorization on the signed URL (same SigV4 constraint as download).
                try:
                    with put_path.open("rb") as fh:
                        put = client.put(url_resp.json()["url"], content=fh, headers=put_headers)
                finally:
                    if gz_tmp is not None:
                        gz_tmp.unlink(missing_ok=True)
                if put.status_code >= 400:
                    print(
                        f"presigned PUT failed: {put.status_code} {put.text[:200]}",
                        file=sys.stderr,
                    )
                    return 1
                if gz_tmp is not None:
                    print(f"  gzip-at-rest: {size} -> {put_size} bytes ({put_size / max(1, size):.2f}x)")
                # Finalise: audit row + auto-conversion enqueue happen server-side here.
                done = client.post(
                    f"{base_url}/api/scopes/{_scope_path(scope)}/upload-complete",
                    json={"key": key},
                    headers={**_auth(token), "Content-Type": "application/json"},
                )
                if done.status_code >= 400:
                    print(
                        f"upload-complete failed: {done.status_code} {error_text(done.text)}",
                        file=sys.stderr,
                    )
                    if done.status_code == 409:
                        print("Run it again with another KEY; the file is then sent again.", file=sys.stderr)
                    return 1
                print(f"  uploaded {src} -> {scope}/{key} ({done.json().get('size', size)} bytes)")
                return 0

        with src.open("rb") as fh:
            resp = client.put(
                f"{base_url}/api/scopes/{_scope_path(scope)}/blobs/{_key_path(key)}",
                content=fh,
                headers={**_auth(token), "Content-Length": str(size)},
            )
        if resp.status_code >= 400:
            print(f"upload failed: {resp.status_code} {error_text(resp.text)[:500]}", file=sys.stderr)
            return 1
        print(f"  uploaded {src} -> {scope}/{key} ({size} bytes)")
        return 0


def _write_stream(resp, dest: pathlib.Path) -> None:
    with dest.open("wb") as fh:
        for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
            fh.write(chunk)


def _print_done(dest: pathlib.Path, expected_size: int | None) -> None:
    size = dest.stat().st_size
    if expected_size is not None and size != expected_size:
        print(
            f"  warning: wrote {size} bytes, expected {expected_size}",
            file=sys.stderr,
        )
    print(f"  wrote {dest} ({size} bytes)")
