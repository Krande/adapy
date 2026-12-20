"""Every /api route outside the few public ones carries the user check first, every /api/admin route
the admin check first.

The public routes (the runtime config, the viewer and local-bridge websockets and pairing, the worker
bootstrap and the job-scoped storage) are registered on the app itself; everything else is mounted
under ``/api`` with ``current_user`` or under ``/api/admin`` with ``require_admin``. A change to how
the routers are mounted must not drop either check from a single route.
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-route-auth-"))

from fastapi.routing import APIRoute, APIWebSocketRoute  # noqa: E402

from ada.comms.rest import auth, local_shutdown  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.routes.job_storage import router as job_storage_router  # noqa: E402
from ada.comms.rest.routes.local_bridge import (  # noqa: E402
    public_router as local_bridge_public_router,
)
from ada.comms.rest.routes.runtime_config import (  # noqa: E402
    router as runtime_config_router,
)
from ada.comms.rest.routes.viewer_control import (  # noqa: E402
    ws_router as viewer_control_ws_router,
)
from ada.comms.rest.routes.worker_bootstrap import (  # noqa: E402
    router as worker_bootstrap_router,
)

_PUBLIC_ROUTERS = (
    runtime_config_router,
    viewer_control_ws_router,
    local_bridge_public_router,
    worker_bootstrap_router,
    job_storage_router,
)


def _settings(tmp_path) -> Settings:
    store = tmp_path / "store"
    store.mkdir()
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(store), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None,
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="ada-viewer-jobs",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


def _first_dependency(route: APIRoute | APIWebSocketRoute):
    deps = route.dependencies
    return deps[0].dependency if deps else None


def test_every_api_route_requires_a_user_and_every_admin_route_an_admin(tmp_path):
    app = create_app(_settings(tmp_path))
    public = {r.endpoint for router in _PUBLIC_ROUTERS for r in router.routes}

    checked_api = checked_admin = 0
    missing: list[str] = []
    for route in app.routes:
        if not isinstance(route, (APIRoute, APIWebSocketRoute)) or not route.path.startswith("/api/"):
            continue
        if route.endpoint in public or route.path == local_shutdown.ROUTE:
            continue
        if route.path.startswith("/api/admin/"):
            expected = auth.require_admin
            checked_admin += 1
        else:
            expected = auth.current_user
            checked_api += 1
        if _first_dependency(route) is not expected:
            missing.append(f"{sorted(getattr(route, 'methods', None) or ['WS'])} {route.path}")

    assert not missing, f"routes without their auth check first: {missing}"
    # The walk saw both blocks: a mounting change that moved them off /api would pass vacuously.
    assert checked_api > 100
    assert checked_admin > 50


def test_the_public_routes_carry_no_user_check(tmp_path):
    """The routes on the app itself stay reachable without a user token (a remote worker, a socket)."""
    app = create_app(_settings(tmp_path))
    public = {r.endpoint for router in _PUBLIC_ROUTERS for r in router.routes}
    routes = [r for r in app.routes if isinstance(r, (APIRoute, APIWebSocketRoute)) and r.endpoint in public]

    assert routes
    for route in routes:
        assert _first_dependency(route) not in (auth.current_user, auth.require_admin), route.path
