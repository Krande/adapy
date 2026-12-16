"""Debug bundles to a PUBLIC repository on an internal-only forge host (``host_exposure``).

Addresses used here: RFC 1918 / ULA / CGNAT ranges for "internal", RFC 5737 and RFC 3849
documentation ranges for "public". Host names are under ``example.internal`` / ``example.com``.
"""

from __future__ import annotations

import asyncio
import types

import httpx
import pytest

from ada.comms.rest import audit_bundle, audit_issue
from ada.comms.rest import db as db_module
from ada.comms.rest import host_exposure, issue_client
from ada.comms.rest.audit_issue import LocalIssueClaims, issue_body, sync_run_issues
from ada.comms.rest.host_exposure import (
    INTERNAL,
    INTERNET,
    bundle_destination,
    check_host,
    is_internal_address,
)
from ada.comms.rest.issue_client import ForgejoClient
from ada.comms.rest.routes import admin_audit_perf

from .test_audit_bundle import _row, _Storage
from .test_issue_client_forgejo import BASE, PREFIX, REPO, FakeForgejo

HOST = "git.example.internal"


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(audit_issue, "_LOCAL_CLAIMS", LocalIssueClaims())
    host_exposure.clear_cache()
    yield
    host_exposure.clear_cache()


def _resolver(table: dict[str, list[str] | Exception]):
    calls: list[str] = []

    async def resolve(host: str) -> list[str]:
        calls.append(host)
        ans = table[host]
        if isinstance(ans, Exception):
            raise ans
        return list(ans)

    resolve.calls = calls
    return resolve


class _Repo:
    def __init__(self, private: bool | Exception):
        self.private = private

    async def repo_is_private(self) -> bool:
        if isinstance(self.private, Exception):
            raise self.private
        return self.private


def _dest(private, exposure, answer, *, base_url=f"https://{HOST}/api/v1", now=None):
    return asyncio.run(
        bundle_destination(
            _Repo(private),
            repo="o/r",
            base_url=base_url,
            host_exposure=exposure,
            resolver=_resolver({HOST: answer}),
            now=now,
        )
    )


# ── address classification ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "addr",
    [
        "10.1.2.3",
        "172.16.0.1",
        "172.31.255.254",
        "192.168.1.10",
        "127.0.0.1",
        "169.254.10.1",
        "100.64.0.1",
        "100.127.255.254",
        "::1",
        "fd00::1",
        "fd7a:115c:a1e0::1",
        "fe80::1%eth0",
        "::ffff:192.168.1.10",
    ],
)
def test_internal_addresses(addr):
    assert is_internal_address(addr)


@pytest.mark.parametrize(
    "addr",
    [
        "192.0.2.10",
        "198.51.100.7",
        "203.0.113.5",
        "172.32.0.1",
        "100.128.0.1",
        "2001:db8::1",
        "::ffff:203.0.113.5",
        "x",
    ],
)
def test_public_or_bogus_addresses(addr):
    assert not is_internal_address(addr)


# ── the host check ───────────────────────────────────────────────────────────────────────────────


def test_all_private_addresses_pass():
    chk = asyncio.run(check_host(f"https://{HOST}/api/v1", resolver=_resolver({HOST: ["10.0.0.5", "192.168.1.5"]})))
    assert chk.internal and chk.host == HOST and chk.addresses == ("10.0.0.5", "192.168.1.5")


def test_mixed_private_and_public_fails_naming_the_public_one():
    chk = asyncio.run(check_host(f"https://{HOST}", resolver=_resolver({HOST: ["10.0.0.5", "203.0.113.5"]})))
    assert not chk.internal and "203.0.113.5" in chk.reason and "10.0.0.5" not in chk.reason


def test_cgnat_tailscale_passes():
    chk = asyncio.run(check_host(f"https://{HOST}", resolver=_resolver({HOST: ["100.64.12.34"]})))
    assert chk.internal


def test_ipv6_ula_and_tailscale_pass_public_v6_fails():
    ok = asyncio.run(check_host(f"https://{HOST}", resolver=_resolver({HOST: ["fd00::5", "fd7a:115c:a1e0::5"]})))
    assert ok.internal
    host_exposure.clear_cache()
    bad = asyncio.run(check_host(f"https://{HOST}", resolver=_resolver({HOST: ["fd00::5", "2001:db8::5"]})))
    assert not bad.internal and "2001:db8::5" in bad.reason


def test_resolution_failure_fails_closed():
    chk = asyncio.run(check_host(f"https://{HOST}", resolver=_resolver({HOST: OSError("Name or service not known")})))
    assert not chk.internal and "could not resolve" in chk.reason


def test_no_addresses_fails_closed():
    chk = asyncio.run(check_host(f"https://{HOST}", resolver=_resolver({HOST: []})))
    assert not chk.internal


def test_no_base_url_fails_closed():
    assert not asyncio.run(check_host(None)).internal


def test_ip_literal_base_url_needs_no_dns():
    resolve = _resolver({})
    private = asyncio.run(check_host("https://10.0.0.5:3000/api/v1", resolver=resolve))
    v6 = asyncio.run(check_host("https://[fd7a:115c:a1e0::9]/api/v1", resolver=resolve))
    public = asyncio.run(check_host("https://203.0.113.9/api/v1", resolver=resolve))
    assert private.internal and v6.internal
    assert not public.internal and "public IP address 203.0.113.9" in public.reason
    assert resolve.calls == []


def test_ttl_recheck_notices_a_host_that_turned_public():
    table = {HOST: ["10.0.0.5"]}
    resolve = _resolver(table)
    url = f"https://{HOST}"
    assert asyncio.run(check_host(url, resolver=resolve, now=1000.0)).internal
    table[HOST] = ["198.51.100.20"]
    # Inside the TTL: the cached pass is reused, no lookup.
    assert asyncio.run(check_host(url, resolver=resolve, now=1000.0 + host_exposure.CACHE_TTL_S - 1)).internal
    assert len(resolve.calls) == 1
    # Past the TTL: re-resolved, now public.
    chk = asyncio.run(check_host(url, resolver=resolve, now=1000.0 + host_exposure.CACHE_TTL_S + 1))
    assert not chk.internal and "198.51.100.20" in chk.reason
    assert len(resolve.calls) == 2


def test_failures_are_not_cached():
    table: dict = {HOST: OSError("timeout")}
    resolve = _resolver(table)
    assert not asyncio.run(check_host(f"https://{HOST}", resolver=resolve, now=0.0)).internal
    table[HOST] = ["10.0.0.5"]
    assert asyncio.run(check_host(f"https://{HOST}", resolver=resolve, now=1.0)).internal


# ── the decision: four distinct outcomes ─────────────────────────────────────────────────────────


def test_private_repo_attaches_without_a_host_check():
    dest = _dest(True, INTERNET, OSError("must not be asked"))
    assert dest.allowed and dest.via == "private" and "private" in dest.reason and dest.host_check is None


def test_public_repo_not_asserted_is_skipped():
    dest = _dest(False, INTERNET, ["10.0.0.5"])
    assert not dest.allowed and "not marked internal-only" in dest.reason and dest.host_check is None


def test_unknown_exposure_value_means_internet():
    assert not _dest(False, "yes please", ["10.0.0.5"]).allowed


def test_public_repo_asserted_and_verified_attaches_as_internal_host():
    dest = _dest(False, INTERNAL, ["100.64.1.2"])
    assert dest.allowed and dest.via == "internal_host"
    assert "internal host git.example.internal" in dest.reason and "100.64.1.2" in dest.reason
    assert "split-horizon" in dest.reason


def test_public_repo_asserted_but_check_fails_names_the_address():
    dest = _dest(False, INTERNAL, ["10.0.0.5", "192.0.2.44"])
    assert not dest.allowed and "check failed" in dest.reason and "192.0.2.44" in dest.reason


def test_unknown_visibility_is_skipped_even_on_an_internal_host():
    dest = _dest(RuntimeError("502"), INTERNAL, ["10.0.0.5"])
    assert not dest.allowed and "could not tell whether o/r is private" in dest.reason


def test_github_public_repo_on_the_default_host_never_passes():
    """GitHub's default API host resolves to public addresses; a stub stands in for real DNS."""
    resolve = _resolver({"api.github.com": ["192.0.2.1"]})
    dest = asyncio.run(
        bundle_destination(
            _Repo(False), repo="o/r", base_url="https://api.github.com", host_exposure=INTERNAL, resolver=resolve
        )
    )
    assert not dest.allowed


# ── the sync hook (API side) ─────────────────────────────────────────────────────────────────────


class _Jobs:
    def __init__(self):
        self.submitted = []

    def supports(self, feature):
        return True

    async def submit(self, req):
        self.submitted.append(req)
        return types.SimpleNamespace(job_id=f"job-{len(self.submitted)}")


def _cfg(exposure):
    return {
        "kind": "forgejo",
        "repo": REPO,
        "base_url": BASE.replace("git.example", HOST),
        "token": "t",
        "token_env": "ADA_TEST_ISSUE_TOKEN",
        "bundle_max_mb": 3,
        "attach_bundle": True,
        "host_exposure": exposure,
    }


@pytest.mark.parametrize(
    "exposure,answer,expect",
    [
        (INTERNET, ["10.0.0.5"], "not marked internal-only"),
        (INTERNAL, ["203.0.113.5"], "check failed: git.example.internal resolves to public address 203.0.113.5"),
        (INTERNAL, OSError("NXDOMAIN"), "could not resolve"),
    ],
)
def test_attacher_skips_public_repo_with_a_clear_reason(monkeypatch, exposure, answer, expect):
    monkeypatch.setattr(host_exposure, "resolve_host", _resolver({HOST: answer}))
    hook, note = asyncio.run(admin_audit_perf.bundle_attacher(_cfg(exposure), _Repo(False), _Jobs()))
    assert hook is None and note.startswith("debug bundles skipped:") and expect in note


def test_attacher_allows_public_repo_on_verified_internal_host(monkeypatch):
    monkeypatch.setattr(host_exposure, "resolve_host", _resolver({HOST: ["192.168.10.4"]}))
    hook, note = asyncio.run(admin_audit_perf.bundle_attacher(_cfg(INTERNAL), _Repo(False), _Jobs()))
    assert hook is not None and note is None


# ── end to end on a fake Forgejo: sync queues the job, the worker uploads ────────────────────────


class _BundleForgejo(FakeForgejo):
    """The fake Forgejo plus ``GET /repos/{repo}`` (visibility) and issue attachments."""

    def __init__(self, *, private: bool):
        super().__init__()
        self.private = private
        self.assets: list[tuple[int, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.rstrip("/") == PREFIX:
            return httpx.Response(200, json={"full_name": REPO, "private": self.private})
        if request.method == "POST" and path.endswith("/assets"):
            number = int(path[len(PREFIX) :].strip("/").split("/")[1])
            name = request.url.params["name"]
            self.assets.append((number, name))
            return httpx.Response(201, json={"browser_download_url": f"https://{HOST}/attachments/{name}"})
        return super().__call__(request)


def _run_flow(monkeypatch, *, private: bool, exposure: str, sync_answer, upload_answer=None):
    """Sync one failure (queueing a bundle job when allowed), then run the queued job as the worker
    would, with the DNS answer at upload time. Returns ``(fake, sync note, worker error or None)``."""
    from ada.comms.rest import db as db_module

    fake = _BundleForgejo(private=private)

    def client():
        return ForgejoClient(repo=REPO, token="t", base_url=BASE, transport=httpx.MockTransport(fake))

    cfg = dict(_cfg(exposure), base_url=f"https://{HOST}/api/v1")
    jobs = _Jobs()
    monkeypatch.setattr(host_exposure, "resolve_host", _resolver({HOST: sync_answer}))
    hook, note = asyncio.run(admin_audit_perf.bundle_attacher(cfg, client(), jobs))
    run = {"id": "r1", "started_at": "2026-12-01T00:00:00Z"}
    summary = asyncio.run(sync_run_issues(client(), run=run, failed_jobs=[_row(1)], attach_bundle=hook))
    assert summary["opened"] == 1 and summary["errors"] == []
    if not jobs.submitted:
        return fake, note, None

    # The worker: the live setting, the DNS answer now, the fake forge.
    rows = [_row(1)]

    async def rows_for(pool, ids):
        return [r for r in rows if r["id"] in ids]

    async def none(*a, **k):
        return []

    async def setting(pool, key):
        assert key == host_exposure.HOST_EXPOSURE_SETTING
        return exposure

    monkeypatch.setattr(db_module, "audit_rows_for_bundle", rows_for)
    monkeypatch.setattr(db_module, "audit_log_steps_before", none)
    monkeypatch.setattr(db_module, "audit_log_history_for_cell", none)
    monkeypatch.setattr(db_module, "get_setting", setting)
    monkeypatch.setattr(issue_client, "build_client", lambda *a, **k: client())
    host_exposure.clear_cache()
    monkeypatch.setattr(
        host_exposure, "resolve_host", _resolver({HOST: sync_answer if upload_answer is None else upload_answer})
    )
    opts = jobs.submitted[0].conversion_options
    try:
        asyncio.run(
            audit_bundle.run_bundle_job(opts, storage=_Storage({}), db_pool=object(), env={"ADA_TEST_ISSUE_TOKEN": "t"})
        )
    except audit_bundle.BundleJobError as exc:
        return fake, note, str(exc)
    return fake, note, None


def test_public_repo_on_internal_host_gets_the_bundle(monkeypatch):
    fake, note, err = _run_flow(monkeypatch, private=False, exposure=INTERNAL, sync_answer=["100.64.5.6"])
    assert note is None and err is None
    assert [n for n, _ in fake.assets] == [1]
    assert "Debug bundles" in fake.issues[0]["body"]
    assert "**Worker image:** `worker:1.2.3`" in fake.issues[0]["body"]


def test_public_repo_on_exposed_host_gets_no_bundle(monkeypatch):
    fake, note, err = _run_flow(monkeypatch, private=False, exposure=INTERNAL, sync_answer=["198.51.100.3"])
    assert "198.51.100.3" in note and err is None
    assert fake.assets == []


def test_public_repo_not_asserted_gets_no_bundle(monkeypatch):
    fake, note, _err = _run_flow(monkeypatch, private=False, exposure=INTERNET, sync_answer=["10.0.0.5"])
    assert "not marked internal-only" in note and fake.assets == []


def test_host_turning_public_before_upload_stops_the_worker(monkeypatch):
    fake, note, err = _run_flow(
        monkeypatch, private=False, exposure=INTERNAL, sync_answer=["10.0.0.5"], upload_answer=["203.0.113.80"]
    )
    assert note is None and err and "203.0.113.80" in err and "no bundle uploaded" in err
    assert fake.assets == []


def test_private_repo_still_gets_the_bundle(monkeypatch):
    fake, note, err = _run_flow(monkeypatch, private=True, exposure=INTERNET, sync_answer=OSError("not asked"))
    assert note is None and err is None and len(fake.assets) == 1


def test_worker_refuses_when_the_live_assertion_was_switched_off(monkeypatch):
    from ada.comms.rest import db as db_module

    forge = _Repo(False)
    forge.base_url = f"https://{HOST}/api/v1"
    monkeypatch.setattr(issue_client, "build_client", lambda *a, **k: forge)
    monkeypatch.setattr(host_exposure, "resolve_host", _resolver({HOST: ["10.0.0.5"]}))

    async def setting(pool, key):
        return INTERNET

    monkeypatch.setattr(db_module, "get_setting", setting)
    opts = audit_bundle.job_options(cfg=_cfg(INTERNAL), number=1, fp="f" * 16, ctx={"jobs": [_row(1)]}, run={"id": "r"})
    assert opts["forge"]["host_exposure"] == INTERNAL
    with pytest.raises(audit_bundle.BundleJobError, match="not marked internal-only"):
        asyncio.run(
            audit_bundle.run_bundle_job(opts, storage=_Storage({}), db_pool=object(), env={"ADA_TEST_ISSUE_TOKEN": "t"})
        )


# ── the issue body names the worker build ────────────────────────────────────────────────────────


def test_issue_body_carries_the_worker_image():
    body = issue_body(
        fp="f" * 16,
        source_ext=".step",
        target_format="glb",
        sanitized_source="a.step",
        error_msg="boom",
        traceback=None,
        run_id="r1",
        run_started_at=None,
        worker_image="registry.example.internal/worker:2.0.1",
    )
    assert "**Worker image:** `registry.example.internal/worker:2.0.1`" in body
    assert "Worker image" not in issue_body(
        fp="f" * 16,
        source_ext=".step",
        target_format="glb",
        sanitized_source="a.step",
        error_msg="boom",
        traceback=None,
        run_id="r1",
        run_started_at=None,
    )


# ── the admin panel's preview ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "exposure,answer,allowed,via",
    [
        (INTERNAL, ["10.0.0.5"], True, "internal_host"),
        (INTERNAL, ["203.0.113.5"], False, None),
        (INTERNET, ["10.0.0.5"], False, None),
    ],
)
def test_panel_reports_whether_bundles_will_upload(monkeypatch, exposure, answer, allowed, via):
    forge = _Repo(False)
    forge.base_url = f"https://{HOST}/api/v1"
    monkeypatch.setattr(issue_client, "build_client", lambda *a, **k: forge)
    monkeypatch.setattr(host_exposure, "resolve_host", _resolver({HOST: answer}))
    monkeypatch.setenv("ADA_TEST_ISSUE_TOKEN", "t")
    out = asyncio.run(
        admin_audit_perf._repo_privacy(
            "forgejo", REPO, f"https://{HOST}/api/v1", "ADA_TEST_ISSUE_TOKEN", True, exposure
        )
    )
    assert out["repo_visibility"] == "public"
    assert out["bundle_allowed"] is allowed and out["bundle_via"] == via
    assert "split-horizon" in out["host_exposure_caveat"]
    if exposure == INTERNAL:
        assert out["host_addresses"] == answer and out["host_internal"] is allowed


def test_panel_visibility_error_is_a_fixed_message_with_an_error_id(monkeypatch):
    """A failing visibility check shows a message chosen by HTTP status plus an error id; the
    exception's text (URLs, response bodies) goes to the log only."""

    class _Failing:
        base_url = f"https://{HOST}/api/v1"

        async def repo_is_private(self):
            raise issue_client.IssueClientError(
                f"GET https://{HOST}/api/v1/repos/o/r → 401", status=401, body="secret body"
            )

    monkeypatch.setattr(issue_client, "build_client", lambda *a, **k: _Failing())
    monkeypatch.setenv("ADA_TEST_ISSUE_TOKEN", "t")
    out = asyncio.run(
        admin_audit_perf._repo_privacy(
            "forgejo", REPO, f"https://{HOST}/api/v1", "ADA_TEST_ISSUE_TOKEN", True, INTERNET
        )
    )
    assert out["repo_visibility"] == "unknown" and out["bundle_allowed"] is False
    assert out["repo_visibility_error"].startswith("the forge refused the token (HTTP 401) (error id ")
    assert HOST not in out["repo_visibility_error"] and "secret" not in out["repo_visibility_error"]


@pytest.mark.parametrize(
    "body,detail",
    [
        ({"base_url": "https://user:pw@git.example.internal/api/v1"}, "base_url must be scheme://host"),
        ({"base_url": "http://forge.example.com/api/v1"}, "base_url must use https"),
        ({"base_url": "https://git.example.internal/api/v1#x"}, "base_url must be scheme://host"),
        ({"repo": "o/r/../x"}, "repo must be 'owner/name'"),
    ],
)
def test_issue_target_put_refuses_what_the_client_would_refuse(monkeypatch, body, detail):
    from types import SimpleNamespace

    from fastapi import HTTPException

    written = []

    async def set_setting(pool, key, value, updated_by=None):
        written.append(key)

    monkeypatch.setattr(db_module, "set_setting", set_setting)
    payload = {
        "kind": "forgejo",
        "repo": REPO,
        "base_url": f"https://{HOST}/api/v1",
        "token_env_name": "ADA_TEST_ISSUE_TOKEN",
        **body,
    }

    class _Req:
        app = SimpleNamespace(state=SimpleNamespace(db_pool=object()))

        async def body(self):
            return b"x"

        async def json(self):
            return payload

    with pytest.raises(HTTPException) as e:
        asyncio.run(admin_audit_perf.admin_issue_target_set(_Req(), SimpleNamespace(sub="admin")))
    assert e.value.status_code == 400 and e.value.detail.startswith(detail)
    assert written == [], "nothing is saved"
