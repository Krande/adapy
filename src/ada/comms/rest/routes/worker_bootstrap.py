"""``GET /api/workers/bootstrap``: what a remote worker needs to know to join, given only the URL.

Public, and non-secret by construction: the NATS URL a worker connects to, how it asks for job
grants (subject prefix, the private inbox rule, the grant lifetime, upload part size and limit),
the oldest ada-py the deployment accepts, and a per-capability block of the deployment's own
settings, served as configured and never interpreted here. A worker's setup reads this from the
host URL instead of being handed a file of settings; the credential it still needs (its NATS key)
is the one thing it creates itself.

The capability block is PUBLIC: anyone who can reach the URL reads it, signed in or not. Keep nothing
secret in it. As a backstop, any key whose name looks like a secret (``token``, ``password``,
``passwd``, ``secret``, ``credential`` or ``key``, see ``looks_secret``, at any depth) is dropped from what is served, with a WARNING naming it.
"""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ada.config import logger

router = APIRouter()

#: The app_settings key a deployment may keep the capability block in instead of the environment.
BOOTSTRAP_EXTRA_SETTING = "worker_bootstrap_extra"
BOOTSTRAP_SCHEMA = "ada.viewer/worker-bootstrap@1"


# Substrings that mark a name as secret wherever they sit in it (``authToken``, ``db_passwd``, ``credentials``).
_SECRET_PARTS = ("token", "password", "passwd", "secret", "credential")
# ``key`` is matched as a word only, so ``keyboard`` and ``monkey`` stay; the run-together spellings
# of the usual key names are listed because a word split cannot see them (``apikey``).
_KEY_WORDS = frozenset({"key", "keys"})
_KEY_SUFFIXES = ("apikey", "accesskey", "privatekey", "signingkey", "authkey")
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_WARNED: set[str] = set()


def looks_secret(name: object) -> bool:
    """Whether a key's name looks like a secret, in any case and with any separator or camel-case.

    True when it contains ``token``, ``password``, ``passwd``, ``secret`` or ``credential`` anywhere
    (so ``tokenizer`` is dropped too), has ``key`` or ``keys`` as a word (``api_key``, ``apiKey``,
    ``keys_supported``), or ends in a run-together key name (``apikey``). ``keyboard`` and ``monkey`` pass."""
    text = str(name).lower()
    if any(p in text for p in _SECRET_PARTS):
        return True
    if any(w.lower() in _KEY_WORDS for w in _WORD.findall(str(name))):
        return True
    return text.endswith(_KEY_SUFFIXES)


def without_secrets(value, path: str = ""):
    """``value`` with every dict key that looks like a secret removed, at any nesting level (lists
    included). Each drop is logged once per process at WARNING, naming the key's path and never its value."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            where = f"{path}.{k}" if path else str(k)
            if looks_secret(k):
                if where not in _WARNED:
                    _WARNED.add(where)
                    logger.warning(
                        "worker bootstrap: %r in the public capability block looks like a secret; not served", where
                    )
                continue
            out[k] = without_secrets(v, where)
        return out
    if isinstance(value, list):
        return [without_secrets(v, f"{path}[]") for v in value]
    return value


def _version() -> str | None:
    try:
        from importlib.metadata import version

        return version("ada-py")
    except Exception:  # noqa: BLE001 - not installed as a distribution (a source checkout)
        return None


async def _capabilities(request: Request, configured: dict) -> dict:
    """The capability block: the environment's when set, else the app_settings key's."""
    if configured:
        return configured
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        return {}
    from .. import db as db_module

    try:
        raw = await db_module.get_setting(pool, BOOTSTRAP_EXTRA_SETTING)
        value = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001 - a broken setting serves nothing, not a 500
        logger.warning("worker bootstrap: app setting %s is not a JSON object; not served", BOOTSTRAP_EXTRA_SETTING)
        return {}
    return value if isinstance(value, dict) else {}


def bootstrap_document(settings, capabilities: dict) -> dict:
    cfg = settings.worker_grants
    return {
        "schema": BOOTSTRAP_SCHEMA,
        "api_version": _version(),
        "nats": {"url": cfg.nats_public_url or None},
        "grants": {
            "enabled": cfg.enabled,
            "subject_prefix": cfg.subject_prefix,
            "subject": f"{cfg.subject_prefix}.<capability>.<worker name>",
            "inbox_prefix": "_INBOX_<worker name>",
            "ttl_s": cfg.ttl_s,
            "refresh_after_s": int(cfg.ttl_s * 2 / 3),
            "probe_job_id": "probe",
            "storage_path": "/api/jobs/<job id>/storage",
            "small_object_max": cfg.small_object_max,
            "multipart": {"part_size": cfg.part_size, "max_size": cfg.max_size},
        },
        "worker": {"min_ada_py": cfg.min_ada_py or None},
        "capabilities": without_secrets(capabilities),
    }


@router.get("/api/workers/bootstrap")
async def worker_bootstrap(request: Request) -> JSONResponse:
    settings = request.app.state.rest.settings
    capabilities = await _capabilities(request, settings.worker_grants.bootstrap_extra)
    return JSONResponse(bootstrap_document(settings, capabilities), headers={"Cache-Control": "no-cache"})
