"""HTTP uploader for the ada-build CLI.

Pushes ``(artefact, build.json)`` pairs to adapy-viewer over the
existing ``PUT /api/scopes/project:<id>/blobs/<key>`` endpoint, using a
project-scoped CI bearer token. The relative key (
``versions/<branch>/<commit>/<filename>``) is the **stable contract**;
adapy resolves it to its full S3 layout server-side.

Environment (either the ADAPY_API_* names the admin panel suggests or the legacy
ADAPY_VIEWER_* pair — see ``ada_cli.resolve_remote_config``):
    ADAPY_API_BASE / ADAPY_VIEWER_URL    — base URL, e.g. https://example/.../viewer
    ADAPY_API_TOKEN / ADAPY_VIEWER_TOKEN — 30-day CI bearer minted by the
                                           POST /api/admin/projects/{id}/ci-bot endpoint
"""

from __future__ import annotations

import json
import logging
import pathlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ada.build import _provenance

if TYPE_CHECKING:
    from ada_cli._http import Client

logger = logging.getLogger(__name__)

# Direct PUT works up to the API server's buffered-upload cap (200 MB
# at the time of writing). Stay below it with margin; above the
# threshold the API rejects the request with 413 and we fall back to
# the presigned-URL flow that talks directly to the object store.
_DIRECT_PUT_THRESHOLD_BYTES = 150 * 1024 * 1024

# Generous ceiling for the direct-PUT path and for the S3 PUT in the
# presigned flow. CI runners often have modest upload bandwidth and a
# multi-hundred-MB blob can take a few minutes; a 5 s default timeout
# and the previous 120 s value are both too tight.
_UPLOAD_TIMEOUT_SECONDS = 30 * 60


@dataclass
class UploadConfig:
    base_url: str
    token: str

    @classmethod
    def from_env(cls) -> "UploadConfig | None":
        # Accept the admin-panel ADAPY_API_* names as well as the legacy ADAPY_VIEWER_* pair
        # (shared resolver, same as `ada files`), so a copy-paste from the CLI-token dialog works here.
        from ada_cli import resolve_remote_config

        url, token, _ = resolve_remote_config()
        if not url or not token:
            return None
        return cls(base_url=url, token=token)


def _encode_branch(branch: str) -> str:
    """URL-safe branch segment. Slashes flatten to ``__`` for readable
    S3 listings; everything else is left alone (commit SHA segments
    are already safe). The raw branch stays in the build.json sidecar.
    """
    return branch.replace("/", "__")


def _relative_key(branch: str, commit: str, filename: str) -> str:
    return f"versions/{_encode_branch(branch)}/{commit}/{filename}"


def _scope_path(project_slug: str) -> str:
    """``/api/scopes/<scope>`` with the scope percent-encoded (``:`` kept).

    Same encoding as ``ada files`` (``ada_cli.files``), so both clients address
    a scope identically.
    """
    from ada_cli.files import _scope_path as _quote_scope

    return "/api/scopes/" + _quote_scope(f"project:{project_slug}")


def _blob_url(cfg: UploadConfig, project_slug: str, rel_key: str) -> str:
    """The ``/blobs/<key>`` URL with the key percent-encoded (``/`` kept).

    A branch or artefact name may hold characters that mean something in a URL
    (`` ``, ``#``, ``?``, ``%``); unquoted they would cut the key short or send it
    somewhere else. ``.`` / ``..`` segments raise ``ValueError``: a client or proxy
    may normalise them away and so write outside ``versions/<branch>/<commit>/``.
    """
    from ada_cli.files import _key_path

    return f"{cfg.base_url}{_scope_path(project_slug)}/blobs/{_key_path(rel_key)}"


def _said(body: str) -> str:
    """What an error answer says."""
    from ada_cli._http import error_text

    return error_text(body)


def _put_blob_direct(
    client: Client,
    cfg: UploadConfig,
    project_slug: str,
    rel_key: str,
    file_path: pathlib.Path,
    content_type: str,
) -> None:
    url = _blob_url(cfg, project_slug, rel_key)
    size = file_path.stat().st_size
    with file_path.open("rb") as fh:
        # Streamed from the file with an explicit Content-Length: never held in memory whole.
        resp = client.put(
            url,
            content=fh,
            headers={
                "Authorization": f"Bearer {cfg.token}",
                "Content-Type": content_type,
                "Content-Length": str(size),
            },
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"upload failed for {rel_key}: {resp.status_code} {_said(resp.text)}")


def _put_blob_presigned(
    client: Client,
    cfg: UploadConfig,
    project_slug: str,
    rel_key: str,
    file_path: pathlib.Path,
) -> None:
    # Three-step flow that mirrors the frontend's large-file path
    # (`uploadFile` in upload_source_file.ts):
    #   1. POST /upload-url to mint a one-shot signed URL.
    #   2. PUT the bytes straight at the object store. Critically, no
    #      auth or extra headers — S3 SigV4 signs a fixed header set,
    #      and any unsigned header (e.g. Authorization) breaks the
    #      signature with SignatureDoesNotMatch.
    #   3. POST /upload-complete so the server can audit-log the write
    #      and trigger any downstream conversion. Without this the
    #      object lands but the server never notices.
    scope_path = _scope_path(project_slug)
    presign_resp = client.post(
        f"{cfg.base_url}{scope_path}/upload-url",
        headers={
            "Authorization": f"Bearer {cfg.token}",
            "Content-Type": "application/json",
        },
        json={"key": rel_key},
    )
    if presign_resp.status_code >= 400:
        raise RuntimeError(f"presign failed for {rel_key}: {presign_resp.status_code} {_said(presign_resp.text)}")
    presigned_url = presign_resp.json()["url"]

    size = file_path.stat().st_size
    with file_path.open("rb") as fh:
        # Streamed from the file object with an explicit Content-Length:
        # S3 rejects chunked transfer encoding in this signed-PUT mode,
        # and a multi-hundred-MB blob is never loaded into memory.
        put_resp = client.put(
            presigned_url,
            content=fh,
            headers={"Content-Length": str(size)},
        )
    if put_resp.status_code >= 400:
        raise RuntimeError(f"presigned PUT failed for {rel_key}: " f"{put_resp.status_code} {put_resp.text}")

    complete_resp = client.post(
        f"{cfg.base_url}{scope_path}/upload-complete",
        headers={
            "Authorization": f"Bearer {cfg.token}",
            "Content-Type": "application/json",
        },
        json={"key": rel_key},
    )
    if complete_resp.status_code >= 400:
        raise RuntimeError(
            f"upload-complete failed for {rel_key}: {complete_resp.status_code} {_said(complete_resp.text)}"
        )


def _put_blob(
    client: Client,
    cfg: UploadConfig,
    project_slug: str,
    rel_key: str,
    file_path: pathlib.Path,
    content_type: str,
) -> None:
    size = file_path.stat().st_size
    if size > _DIRECT_PUT_THRESHOLD_BYTES:
        _put_blob_presigned(client, cfg, project_slug, rel_key, file_path)
    else:
        _put_blob_direct(client, cfg, project_slug, rel_key, file_path, content_type)


def _put_json_direct(
    client: Client,
    cfg: UploadConfig,
    project_slug: str,
    rel_key: str,
    payload: bytes,
) -> None:
    url = _blob_url(cfg, project_slug, rel_key)
    resp = client.put(
        url,
        content=payload,
        headers={
            "Authorization": f"Bearer {cfg.token}",
            "Content-Type": "application/json",
        },
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"upload failed for {rel_key}: {resp.status_code} {_said(resp.text)}")


_SIDECAR_SUFFIX = ".build.json"


def artefact_pairs(output_dir: pathlib.Path) -> list[tuple[pathlib.Path, pathlib.Path, dict]]:
    """The ``(artefact, sidecar, sidecar contents)`` of every artefact under ``output_dir`` that has both files."""
    pairs: list[tuple[pathlib.Path, pathlib.Path, dict]] = []
    for sidecar in sorted(output_dir.rglob("*" + _SIDECAR_SUFFIX)):
        artefact = sidecar.parent / sidecar.name[: -len(_SIDECAR_SUFFIX)]
        if not artefact.exists():
            logger.warning("orphan sidecar %s — no matching artefact", sidecar)
            continue
        meta = json.loads(sidecar.read_text())
        pairs.append((artefact, sidecar, meta))
    return pairs


def upload_output_dir(
    output_dir: pathlib.Path,
    project_slug: str,
    cfg: UploadConfig,
) -> int:
    """Walk ``output_dir`` for ``(artefact, .build.json)`` pairs, PUT both.

    Returns the number of artefact pairs uploaded. Each sidecar names
    the relative key components (branch, commit, artefact name) so
    upload is self-contained — no need to re-read ada_config.toml here.
    """
    sidecar_suffix = _SIDECAR_SUFFIX
    pairs = artefact_pairs(output_dir)

    if not pairs:
        logger.info("no artefacts to upload under %s", output_dir)
        return 0

    from ada_cli._http import Client

    count = 0
    with Client(timeout=_UPLOAD_TIMEOUT_SECONDS) as client:
        for artefact, sidecar, meta in pairs:
            artefact_name = meta["artefact"]
            branch, commit = _provenance.branch_and_commit(meta)
            if not branch or not commit:
                raise RuntimeError(
                    f"sidecar {sidecar} missing branch or commit; pass "
                    "--branch/--commit to `ada build run`, or set "
                    "ADA_BUILD_BRANCH/ADA_BUILD_COMMIT (GITHUB_REF_NAME/"
                    "GITHUB_SHA and their Forgejo/GitLab equivalents work too)"
                )

            blob_key = _relative_key(branch, commit, artefact_name)
            sidecar_key = blob_key + sidecar_suffix

            content_type = "model/gltf-binary" if artefact.suffix.lower() == ".glb" else "application/octet-stream"
            _put_blob(client, cfg, project_slug, blob_key, artefact, content_type)
            # Uploaded from a sanitised copy, not the file: sidecars written
            # by older adapy versions carried the clone's remote URL, which
            # can embed credentials.
            _put_json_direct(
                client,
                cfg,
                project_slug,
                sidecar_key,
                json.dumps(_provenance.sanitize_sidecar(meta), indent=2).encode("utf-8"),
            )
            print(f"  uploaded {blob_key}")
            print(f"  uploaded {sidecar_key}")
            count += 1
    return count
