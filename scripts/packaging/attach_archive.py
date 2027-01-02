"""Attach the source archive of a release to its GitHub release. Run by .github/workflows/release-on-new-tag.yaml.

    python scripts/packaging/attach_archive.py --tag v1.2.3 --sha256 HASH FILE

conda-forge's recipe names the archive by address and checksum, so once attached it never changes:

- the file must have the hash the job that built it reported;
- an archive that is there with the same bytes stays as it is, one with other bytes is an error, and nothing is
  ever replaced. GitHub keeps the name of an upload that broke off, as an asset nobody can download; only that is
  removed, and the upload starts again;
- ``FILE.sha256`` is attached after it, for people and scripts.

The release must exist. The release tool pushes the tag, which starts the workflow, and makes the release a
moment later. So a missing one is waited for, and then an error: when that last step fails, the tag stays without
a release, and running the release tool again makes none.

This is the one script that runs with the right to write to the repository: standard library only, and the token
goes to GitHub's API alone.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import pathlib
import time
import urllib.error
import urllib.parse
import urllib.request

WAIT_ATTEMPTS = 20
WAIT_DELAY_S = 15.0
ATTEMPTS = 4
RETRY_DELAY_S = 10.0


def archive_name(version: str) -> str:
    """Here and not in release_packages.py, which imports it: this script runs with the right to write."""
    return f"adapy-{version}-with-viewer.tar.gz"


class TryAgain(Exception):
    """An answer that may be another one in a moment."""


def _request(url: str, method: str = "GET", data: bytes | None = None, token: bool = True) -> bytes:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"} if token else {}
    if token:
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    if data is not None:
        headers["Content-Type"] = "application/octet-stream"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        # 422: another upload took the name; what is there is looked at again.
        if exc.code >= 500 or exc.code in (408, 422, 429):
            raise TryAgain(f"{method} {url}: {exc}") from exc
        raise
    except (OSError, http.client.HTTPException) as exc:
        raise TryAgain(f"{method} {url}: {exc!r}") from exc


def _release(api: str, tag: str) -> dict:
    for attempt in range(WAIT_ATTEMPTS):
        if attempt:
            time.sleep(WAIT_DELAY_S)
        try:
            return json.loads(_request(f"{api}/releases/tags/{urllib.parse.quote(tag)}"))
        except TryAgain as exc:
            print(f"GitHub did not answer: {exc}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            print(f"{tag} has no release yet")
    raise SystemExit(
        f"::error::{tag} has no GitHub release, so its source archive was not attached. Look at the run of 'Create "
        f"Tag on PR Merge' that made the tag. If it failed after the tag, make the release with `gh release create "
        f"{tag} --verify-tag --generate-notes`, then use 'Re-run failed jobs' here."
    )


def _hash_there(asset: dict) -> str:
    digest = asset.get("digest") or ""
    if digest.startswith("sha256:"):
        return digest.removeprefix("sha256:")
    # As anybody gets it, without the token: the address leads on to another host.
    return hashlib.sha256(_request(asset["browser_download_url"], token=False)).hexdigest()


def _attach(api: str, release: dict, name: str, data: bytes) -> str:
    wanted = hashlib.sha256(data).hexdigest()
    assets = json.loads(_request(f"{api}/releases/{release['id']}/assets?per_page=100"))
    there = next((asset for asset in assets if asset["name"] == name), None)
    if there and there["state"] != "uploaded":
        print(f"removing what is left of an upload of {name} that broke off")
        _request(f"{api}/releases/assets/{there['id']}", "DELETE")
        there = None
    if there:
        have = _hash_there(there)
        if have != wanted:
            raise SystemExit(
                f"::error::{release['tag_name']} already has {name} with other bytes (sha256 {have}, this run's has "
                f"{wanted}). It was not replaced: recipes name it by its checksum. The attached one stays valid; to "
                "publish other bytes, make a new release."
            )
        return f"{name} is already attached, with the same bytes"
    upload = release["upload_url"].split("{")[0]
    asset = json.loads(_request(f"{upload}?name={urllib.parse.quote(name)}", "POST", data))
    if asset["state"] != "uploaded" or _hash_there(asset) != wanted:
        raise TryAgain(f"{name} did not arrive whole")
    return f"attached {name}: {asset['browser_download_url']}"


def attach(tag: str, file: pathlib.Path, sha256: str) -> int:
    data = file.read_bytes()
    have = hashlib.sha256(data).hexdigest()
    if have != sha256:
        raise SystemExit(f"::error::{file.name} has the sha256 {have}, the job that built it reported {sha256!r}")
    if file.name != archive_name(tag.removeprefix("v")):
        raise SystemExit(f"::error::{file.name} is not the archive of {tag}")
    print(f"{file.name}: sha256 {have}")
    api = f"{os.environ['GITHUB_API_URL'].rstrip('/')}/repos/{os.environ['GITHUB_REPOSITORY']}"
    release = _release(api, tag)
    for name, content in ((file.name, data), (f"{file.name}.sha256", f"{have}  {file.name}\n".encode())):
        for attempt in range(ATTEMPTS):
            if attempt:
                time.sleep(RETRY_DELAY_S)
            try:
                print(_attach(api, release, name, content))
                break
            except TryAgain as exc:
                print(f"trying again: {exc}")
        else:
            raise SystemExit(f"::error::{name} could not be attached to {tag}. Use 'Re-run failed jobs'.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file", type=pathlib.Path)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--sha256", required=True, help="what the job that built the file reported")
    args = ap.parse_args(argv)
    return attach(args.tag, args.file, args.sha256)


if __name__ == "__main__":
    raise SystemExit(main())
