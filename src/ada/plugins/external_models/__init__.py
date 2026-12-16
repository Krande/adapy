"""External models — core's API for listing and retrieving models stored
somewhere adapy does not manage, plus the built-in ``demo`` provider.

TWO THINGS LIVE HERE, and keeping them apart is the design:

1. **The API** (:mod:`.providers`). A registry of providers behind one
   interface. Core owns this and has no opinion about where models come from.
   Any plugin — in-tree or out — registers with
   :func:`register_external_model_provider` and gets no special treatment.

2. **The built-in ``object-store`` provider** (:mod:`.catalog`). An object-store
   catalogue, two levels deep: a bucket prefix is a collection, each object
   under it is a loadable model. Opt-in: :func:`register` adds it only when
   ``ADA_EXTERNAL_MODELS_CATALOG`` is set (``stub`` for the no-network fixture,
   ``s3`` for a bucket), so a plain install lists no providers.

Why the split matters: a consumer — a models dropdown, or another plugin's
panel — asks for a provider by id and calls the same three methods either way.
Swapping one catalogue for another is a deployment change, not a code change at
the call site. If a consumer ever needs to know which provider it is talking to
in order to work, this abstraction has failed.

Discovery: the package declares an ``ada.plugins`` entry point
(``external-models = "ada.plugins.external_models:register"``), so
:func:`ada.plugins.discover_plugins` registers the plugin backend at worker / API
startup with nothing preloaded -- and the built-in provider only where
``ADA_EXTERNAL_MODELS_CATALOG`` asks for it. Calling :func:`register` yourself (from a preload module) is
still fine: it is idempotent. Importing this module does NOT auto-register — an
import side effect that mutates a global registry is exactly the surprise the
explicit register() exists to avoid.
"""

from __future__ import annotations

import os

from ada.plugins import register_plugin_backend
from ada.plugins.external_models.catalog import (
    Collection,
    ExternalModel,
    ExternalModelCatalog,
    ModelRevision,
    S3ExternalModelCatalog,
    StubExternalModelCatalog,
    demo_catalog_from_env,
)
from ada.plugins.external_models.providers import (
    external_model_provider_ids,
    external_model_providers,
    get_external_model_provider,
    register_external_model_provider,
    reset_providers,
    unregister_external_model_provider,
)

__all__ = [
    "PLUGIN_ID",
    "WORKER_CAPABILITY",
    "OBJECT_STORE_PROVIDER_ID",
    "register",
    "register_demo_provider",
    # the API
    "register_external_model_provider",
    "unregister_external_model_provider",
    "get_external_model_provider",
    "external_model_providers",
    "external_model_provider_ids",
    "reset_providers",
    # the seam a provider implements
    "ExternalModelCatalog",
    "Collection",
    "ExternalModel",
    "ModelRevision",
    # the built-in provider's pieces
    "StubExternalModelCatalog",
    "S3ExternalModelCatalog",
    "demo_catalog_from_env",
]

PLUGIN_ID = "external-models"
WORKER_CAPABILITY = "external-models"
#: The deployment's OWN object store, as an external-model provider.
#:
#: It was `"demo"`, and that was a misnomer with consequences: an admin choosing
#: where a scope's external models come from was offered "Demo (object store)"
#: for the thing that serves the deployment's real bucket -- the same S3 bucket
#: or Azure container the viewer is configured with. The fixture it is named
#: after is only what it falls back to when no catalogue is configured at all.
OBJECT_STORE_PROVIDER_ID = "object-store"


def register_demo_provider() -> None:
    """Register only the built-in object-store provider.

    Separate from :func:`register` so a deployment can host the vendor provider
    alone — the API is useful with zero built-in providers. Calling it directly
    registers the provider unconditionally (``ADA_EXTERNAL_MODELS_CATALOG``
    unset then means the no-network stub catalogue).

    Idempotent, and never replaces a provider a deployment registered under the
    same id itself: :func:`register` runs from the ``ada.plugins`` entry point
    after any preload, and must not undo what the preload chose.
    """
    from ada.plugins.external_models.providers import _PROVIDERS

    existing = _PROVIDERS.get(OBJECT_STORE_PROVIDER_ID)
    if existing is not None and existing[1] is not demo_catalog_from_env:
        return
    register_external_model_provider(
        OBJECT_STORE_PROVIDER_ID,
        demo_catalog_from_env,
        label="Object store (this deployment)",
    )


def register() -> None:
    """Register the backend plugin spec, and the built-in object-store provider when
    ``ADA_EXTERNAL_MODELS_CATALOG`` is set (any non-empty value, ``stub`` included).

    The provider is opt-in so a plain install (a local ``ada serve`` with no
    configuration) offers no fixture catalogue as if it were real models. With no
    provider the plugin still works: ``list_providers`` returns ``[]`` and any
    other action names the (empty) set of registered providers in its error.

    Registers through :func:`ada.plugins.register_plugin_backend` like any
    third-party plugin rather than being special-cased. If that ever stops being
    true, the plugin contract has grown a shortcut core should not have.

    Idempotent: it is the ``ada.plugins`` entry point, and deployments also call
    it from their preload, so it routinely runs twice in one process. The spec is
    replaced by an identical one and the provider registration is a no-op.
    """
    register_plugin_backend(
        PLUGIN_ID,
        name="External models",
        description="List and load models from external providers (object store, vendor catalogues).",
        version="1.0.0",
        worker_capability=WORKER_CAPABILITY,
        job_entrypoint="ada.plugins.external_models.adapy_plugin:run_job",
    )
    if (os.environ.get("ADA_EXTERNAL_MODELS_CATALOG") or "").strip():
        register_demo_provider()
