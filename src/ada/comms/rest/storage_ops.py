"""Shared storage mutation helpers with derived-blob cascade.

Delete / rename / move-to-folder all have to drag the derived-blob zoo
(`_derived/<src>.*` convert outputs, `.fea/` artefact trees, meta caches,
profile dumps) along with their source so the bake cache survives and no
orphans are left behind. The logic originated in the admin-only endpoints;
it lives here so the user-level (personal-scope) endpoints share one
implementation. Handlers own HTTP-body validation and audit logging —
helpers take parsed inputs and return plain dicts, raising HTTPException
only where the admin handlers historically did (empty key, source-delete
failure).
"""

from __future__ import annotations

import re

from fastapi import HTTPException

from ada.config import logger

from .converter import is_derived_key, target_formats
from .converters.keys import (
    RECORD_SUFFIX,
    file_meta_record_key,
    file_sidecar_keys,
    is_file_sidecar_key,
    is_record_key,
    joint_thumb_keys,
)
from .derived_cache import (
    MadeFrom,
    disown_leftovers,
    file_meta_usable,
    is_recorded,
    read_versions,
    record_file_meta,
    record_key,
    result_state,
    version_of,
    warnings_entry,
    write_record,
)
from .replacing import recorded, renamed
from .scope import Scope
from .step_result_check import kept_entry
from .storage import Storage


def owned_file_sidecars(key: str, live_keys: set[str] | list[str]) -> list[str]:
    """The per-file siblings beside ``key`` (``A.meta.json``, ``A.thumb.png`` for ``A.ifc``) that
    exist and belong to it ALONE.

    They are keyed by the file's stem, so an export's ``A.ifc``, ``A.glb`` and ``A.step`` share
    them. Moving or deleting one of those must not take the provenance away from the others: the
    siblings travel only with the last file of that stem."""
    live = set(live_keys)
    siblings = [s for s in file_sidecar_keys(key) if s in live]
    if not siblings:
        return []
    stem_of = file_sidecar_keys(key)[0][: -len(".meta.json")]
    for other in live:
        if other == key or is_derived_key(other) or is_file_sidecar_key(other):
            continue
        if file_sidecar_keys(other)[0][: -len(".meta.json")] == stem_of:
            return []
    # A merged export file's per-hit thumbnails are the file's too.
    return siblings + joint_thumb_keys(key, live)


def derived_source_of(derived_key: str) -> tuple[str, str] | None:
    """Recover (source_key, target_label) from a derived key.

    Handles the full derived-key zoo so storage listings attribute every
    derived artefact to its real source instead of dropping it (silently)
    or surfacing a fake source as an orphan:

    * ``<src>.fea/<file>`` — streaming-viewer artefact tree
      (mesh GLB, manifest, mesh-edges sidecar, per-field blobs).
    * ``<src>.meta.json`` — legacy result-meta cache.
    * ``<src>.<job_id>.prof`` — per-job cProfile dump.
    * ``<src>.s<N>.<field>.<fmt>`` — legacy SIF step/field pick.
    * ``<src>.<fmt>`` — plain legacy convert output.
    * ``<any of these>.madefrom.json`` — what that result was made from: its result's answer.
    """

    if not is_derived_key(derived_key):
        return None
    stripped = derived_key[len("_derived/") :].removesuffix(RECORD_SUFFIX)
    if is_record_key(derived_key) and stripped.endswith(".file-meta"):
        return stripped[: -len(".file-meta")], "file-meta"

    # Streaming-FEA artefact tree: `<src>.fea/<filename>`. The
    # ".fea/" infix is anchored to the source's extension; finding
    # it splits the key cleanly into source + artefact filename.
    fea_idx = stripped.find(".fea/")
    if fea_idx >= 0:
        src_key = stripped[:fea_idx]
        filename = stripped[fea_idx + len(".fea/") :]
        return src_key, f"fea/{filename}"

    # Legacy result-meta cache.
    if stripped.endswith(".meta.json"):
        return stripped[: -len(".meta.json")], "meta.json"

    # Per-job profile blob: `<src>.<job_id>.prof`. job_id is
    # uuid-hex (no dots) so the last dot before .prof bounds it.
    if stripped.endswith(".prof"):
        without_prof = stripped[: -len(".prof")]
        last_dot = without_prof.rfind(".")
        if last_dot > 0:
            return without_prof[:last_dot], "prof"

    # Legacy SIF step/field pick OR bare `<src>.<fmt>`. Try the
    # step/field shape first when the candidate source ends in
    # `.sif`; fall back to the bare match otherwise (avoids
    # mis-attributing a non-SIF source whose name happens to
    # contain `.s<digits>.`).
    for tgt in target_formats():
        suffix = "." + tgt
        if stripped.endswith(suffix):
            without_tgt = stripped[: -len(suffix)]
            m = re.search(r"\.s\d+\.", without_tgt)
            if m:
                candidate_src = without_tgt[: m.start()]
                if candidate_src.lower().endswith(".sif"):
                    return candidate_src, tgt
            return without_tgt, tgt

    return None


def owning_source(derived_key: str, candidates: list[str]) -> str | None:
    """Return the longest source key whose derived prefix matches.

    Derived blobs follow `_derived/<src>.<suffix>` (legacy GLB,
    FEA artefacts, result-meta, etc.). When two source keys share
    a string prefix (e.g. ``wall.rmed`` and ``wall.rmed.bak``),
    naively matching the shorter prefix would steal the longer
    source's derived blobs on rename. Pick the longest source-key
    prefix followed by ``.`` or ``/`` and trust *that*.
    """
    if not derived_key.startswith("_derived/"):
        return None
    inner = derived_key[len("_derived/") :]
    best: str | None = None
    for src in candidates:
        if inner.startswith(src + ".") or inner.startswith(src + "/"):
            if best is None or len(src) > len(best):
                best = src
    return best


async def delete_blob_cascade(storage: Storage, scope_obj: Scope, key: str) -> dict:
    """Delete a blob; sources cascade to their derived siblings.

    Returns ``{"deleted": [...], "errors": [...]}``. Pointing at a derived
    blob deletes only that blob — except streaming-FEA artefacts, where the
    whole ``<src>.fea/`` tree is reaped as a unit (the manifest references
    every other file by name, so a partial delete leaves the picker
    rendering against a stale manifest pointing at missing data).
    """

    clean = key.lstrip("/")
    if not clean:
        raise HTTPException(status_code=400, detail="empty key")

    # If the caller pointed at a derived blob, only that blob goes;
    # don't fan out and delete the source under their feet.
    if is_derived_key(clean):
        parsed = derived_source_of(clean)
        if parsed is not None and parsed[1].startswith("fea/"):
            prefix = f"_derived/{parsed[0]}.fea/"
            scope_keys = [f.key for f in await storage.list(scope_obj)]
            tree_keys = [k for k in scope_keys if k.startswith(prefix)]
            deleted_tree: list[str] = []
            tree_errors: list[str] = []
            for k in tree_keys:
                try:
                    await storage.delete(scope_obj, k)
                    deleted_tree.append(k)
                except FileNotFoundError:
                    continue
                except Exception as exc:
                    msg = str(exc).lower()
                    if "not found" in msg or "no such" in msg:
                        continue
                    logger.warning(
                        "storage-op: failed to delete %s in fea-tree reap: %s",
                        k,
                        exc,
                    )
                    # Report only the failed key to the client; the exception detail is
                    # logged above (avoid leaking backend/stack-trace text in the response).
                    tree_errors.append(k)
            return {"deleted": deleted_tree, "errors": tree_errors}

        # Plain single-blob derived (legacy GLB, meta cache,
        # profile, etc.) — drop just the one file.
        try:
            await storage.delete(scope_obj, clean)
        except Exception as exc:
            logger.exception("storage-op: delete failed for %s", clean)
            raise HTTPException(status_code=500, detail="delete failed") from exc
        try:
            await storage.delete(scope_obj, record_key(clean))
        except Exception:  # noqa: BLE001 - most have none, and one left behind fits no other result
            logger.debug("storage-op: no record removed for %s", clean, exc_info=True)
        return {"deleted": [clean], "errors": []}

    # Source delete: also reap every derived blob keyed off this
    # source. List the scope and filter via derived_source_of so
    # the full derived zoo (FEA artefact tree, result-meta cache,
    # SIF step/field picks, profile blobs, plain converts) lands
    # in the candidate set.
    candidates = [clean]
    scope_keys = [f.key for f in await storage.list(scope_obj)]
    for k in scope_keys:
        if not is_derived_key(k):
            continue
        parsed = derived_source_of(k)
        if parsed is None:
            continue
        derived_src, _label = parsed
        if derived_src == clean:
            candidates.append(k)
    # And the per-file siblings beside it (provenance sidecar, thumbnail), when no other file of
    # the same stem still needs them.
    if not is_file_sidecar_key(clean):
        candidates.extend(owned_file_sidecars(clean, scope_keys))

    deleted: list[str] = []
    errors: list[str] = []
    for k in candidates:
        try:
            await storage.delete(scope_obj, k)
            deleted.append(k)
        except FileNotFoundError:
            # Derived blob just wasn't there — that's fine.
            continue
        except Exception as exc:
            # Some backends raise a generic error for "not found";
            # treat it as benign for derived siblings, but if the
            # source itself can't be deleted, surface the failure.
            msg = str(exc).lower()
            if "not found" in msg or "no such" in msg:
                continue
            if k == clean:
                logger.exception("storage-op: delete failed for source %s", clean)
                raise HTTPException(status_code=500, detail="delete failed") from exc
            # Report only the failed key to the client; log the exception detail server-side
            # (avoid leaking backend/stack-trace text in the response).
            logger.warning("storage-op: failed to delete derived %s: %s", k, exc)
            errors.append(k)

    return {"deleted": deleted, "errors": errors}


async def rename_key_cascade(
    storage: Storage,
    scope_obj: Scope,
    old_key: str,
    new_key: str,
    live_keys: set[str],
    pool=None,
) -> dict:
    """Rename one source key, dragging its derived siblings along.

    ``live_keys`` is the caller's snapshot of the scope's keyset; it is
    mutated as renames happen so batch callers agree on what exists.
    Returns a moved entry ``{"old", "new", "siblings_moved",
    "siblings_failed"}`` on success or ``{"key", "reason"}`` on failure
    (the caller distinguishes via the presence of ``"reason"``).
    ``pool``: the file and the files beside it keep who uploaded them (:mod:`.replacing`).
    """

    if is_derived_key(old_key):
        return {"key": old_key, "reason": "cannot move derived blobs directly"}
    if new_key == old_key:
        return {"key": old_key, "reason": "destination matches source"}
    if new_key in live_keys:
        return {"key": old_key, "reason": f"target already exists: {new_key}"}
    if old_key not in live_keys:
        return {"key": old_key, "reason": "source not found"}

    # The collision guard is the `new_key in live_keys` pre-check above —
    # application layer. Pass overwrite=True because S3-compatible
    # backends raise ``copy-if-not-exists not supported`` for the safer
    # default. The narrow remaining race (two callers renaming into the
    # same key concurrently) would clobber, but the audit log records
    # every move.
    await disown_leftovers(storage, scope_obj, new_key, live_keys)
    # Which results are the file's as it is now, asked while everything is still in place.
    states = {k: await result_state(storage, scope_obj, old_key, k) for k in list(live_keys) if is_recorded(old_key, k)}
    usable = {k: state.usable for k, state in states.items()}
    meta_usable = file_meta_record_key(old_key) in live_keys and await file_meta_usable(storage, scope_obj, old_key)
    # Resolved BEFORE the rename changes the keyset: whether the siblings are the old key's alone.
    file_siblings = owned_file_sidecars(old_key, live_keys) if not is_file_sidecar_key(old_key) else []
    uploaded = await recorded(storage, pool, scope_obj, [old_key, *file_siblings])
    try:
        await storage.rename(scope_obj, old_key, new_key, overwrite=True)
    except Exception:
        # Full detail logged; return a generic reason so backend/stack-trace text isn't
        # exposed in the response (CodeQL py/stack-trace-exposure).
        logger.exception("storage-op: rename failed for %s -> %s", old_key, new_key)
        return {"key": old_key, "reason": "rename failed"}
    await renamed(storage, pool, scope_obj, uploaded, old_key, new_key)

    live_keys.discard(old_key)
    live_keys.add(new_key)

    # Derived siblings: keys under `_derived/<old_key>.*` get the prefix
    # swapped to `_derived/<new_key>.*` so the convert / bake cache stays
    # warm (re-baking a big SIF / RMED is expensive). Candidate set must
    # include old_key — it was just removed from live_keys by the source
    # rename above, but the derived blobs we're looking up still
    # reference its name.
    old_prefix = f"_derived/{old_key}"
    new_prefix = f"_derived/{new_key}"
    candidates = [k for k in live_keys if not is_derived_key(k)] + [old_key]
    sibling_pairs: list[tuple[str, str]] = []
    for k in list(live_keys):
        if not k.startswith(old_prefix):
            continue
        # Pin each derived blob to its longest matching source key —
        # without this, `wall.rmed.bak.glb` would be stolen as a
        # sibling of `wall.rmed`.
        if owning_source(k, candidates) != old_key:
            continue
        rest = k[len(old_prefix) :]
        if k.removesuffix(RECORD_SUFFIX) in usable and is_record_key(k):
            continue  # written anew for the moved result, below
        sibling_pairs.append((k, new_prefix + rest))
    # The per-file siblings beside the file move with it, renamed to the new stem -- unless one
    # is already there (never overwrite another file's provenance).
    new_siblings = dict(zip(file_sidecar_keys(old_key), file_sidecar_keys(new_key)))
    old_base = file_sidecar_keys(old_key)[0][: -len(".meta.json")]
    new_base = file_sidecar_keys(new_key)[0][: -len(".meta.json")]
    for old_sib in file_siblings:
        # A per-hit thumbnail keeps its `.j<n>` part under the new stem.
        new_sib = new_siblings.get(old_sib) or new_base + old_sib[len(old_base) :]
        if new_sib != old_sib and new_sib not in live_keys:
            sibling_pairs.append((old_sib, new_sib))

    sibling_errors: list[str] = []
    for sk_old, sk_new in sibling_pairs:
        # overwrite=True for the same S3 reason as the source rename.
        # Sibling collisions are rare in practice because the
        # destination derived prefix is always new (we just renamed
        # the source to a new key).
        try:
            if sk_old in usable:
                # First a record that vouches for nothing: a store that moves by copying gives the
                # result a new time, and an interrupted move must not make an old one look new.
                await write_record(storage, scope_obj, sk_new, MadeFrom(None), None)
                live_keys.add(record_key(sk_new))
            await storage.rename(scope_obj, sk_old, sk_new, overwrite=True)
            await renamed(storage, pool, scope_obj, uploaded, sk_old, sk_new)
            live_keys.discard(sk_old)
            live_keys.add(sk_new)
            if record_key(sk_old) in live_keys:
                await storage.delete(scope_obj, record_key(sk_old))
                live_keys.discard(record_key(sk_old))
        except Exception as exc:
            logger.warning(
                "storage-op: sibling rename %s -> %s failed: %s",
                sk_old,
                sk_new,
                exc,
            )
            # Report only the failed key to the client; exception detail is logged above.
            sibling_errors.append(sk_old)

    # A copying store may also have given source and results new versions: record those. A combined
    # load case is recorded against the base bake's manifest, so after it.
    moved = [(o, n) for o, n in sibling_pairs if usable.get(o) and o not in sibling_errors]
    for sk_old, sk_new in moved:
        try:
            made_from = await read_versions(storage, scope_obj, new_key, sk_new)
            result = version_of(await storage.head(scope_obj, sk_new))
            if made_from is not None:
                kept = kept_entry(states[sk_old].record) | warnings_entry(states[sk_old].warnings)
                await write_record(storage, scope_obj, sk_new, made_from, result, extra=kept)
        except Exception:  # noqa: BLE001 - the result is then made again, once
            logger.warning("storage-op: %s moved without its record", sk_new, exc_info=True)
    if meta_usable and new_siblings.get(file_sidecar_keys(old_key)[0]) in live_keys:
        await record_file_meta(storage, scope_obj, new_key)

    return {
        "old": old_key,
        "new": new_key,
        "siblings_moved": len(sibling_pairs) - len(sibling_errors),
        "siblings_failed": sibling_errors,
    }


async def move_keys_to_folder(
    storage: Storage,
    scope_obj: Scope,
    raw_keys: list[str],
    folder: str,
    pool=None,
) -> dict:
    """Batch-move source keys to a destination folder prefix.

    Each source key is renamed to ``<folder>/<basename(src_key)>``
    within the same scope. Per-key outcome reporting: failures (target
    exists, rename backend error, etc.) don't abort the batch — the
    caller gets ``{"moved", "failed"}`` and can re-attempt the failures.
    """

    # Dedup while preserving order.
    seen: set[str] = set()
    keys: list[str] = []
    for raw in raw_keys:
        cleaned = raw.strip().lstrip("/")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)

    # Snapshot the scope's keyset so we can detect target collisions
    # and find derived siblings without re-listing per file. The set is
    # mutated as renames happen so multiple moves into the same folder
    # agree on what already exists.
    live_keys = {f.key for f in await storage.list(scope_obj)}

    moved: list[dict] = []
    failed: list[dict] = []
    for old_src in keys:
        basename = old_src.rsplit("/", 1)[-1]
        new_src = f"{folder}/{basename}"
        result = await rename_key_cascade(storage, scope_obj, old_src, new_src, live_keys, pool)
        if "reason" in result:
            failed.append(result)
        else:
            moved.append(result)

    return {"moved": moved, "failed": failed}
