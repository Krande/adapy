"""Where a debug bundle may go: a private repository, or a public one on an internal-only host.

A debug bundle (``audit_bundle``) carries the user's failing input file and the job logs, so it
must never land anywhere the internet can read. A private repository is fine wherever it is
hosted. A *public* repository is fine only when its forge itself cannot be reached from the
internet (a LAN or Tailscale-only Forgejo): "public" there means "everyone on the network".

That takes two things, both required (fail closed):

1. **The admin's assertion**: ``audit.issue_target.host_exposure`` = ``"internal"`` (default
   ``"internet"``, which keeps the private-repository-only rule).
2. **An automatic check**: the forge's host, resolved with the system resolver *from this
   process*, must give only private (RFC 1918, ``fc00::/7``), link-local, loopback or CGNAT /
   Tailscale (``100.64.0.0/10``, ``fd7a:115c:a1e0::/48``) addresses. Any public address, a
   resolution failure, or a public IP literal in ``base_url`` counts as exposed. The result is
   cached for :data:`CACHE_TTL_S` only, and re-checked by the worker right before each upload,
   so a DNS change that exposes the host stops the uploads.

**Limitation (split-horizon DNS):** the check sees only what *this server's* resolver answers. A
name that resolves to an internal address here but to a public address on the internet (split
horizon), or a host also reachable through a public reverse proxy under another name, passes the
check. That is why the admin assertion is required as well: the admin vouches for how the forge
is exposed; the check only catches the obvious mistakes (a public address, a name that moved).

No hostname is ever sent to a third-party resolver (DNS-over-HTTPS or the like): only the system
resolver is asked.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Literal
from urllib.parse import urlsplit

from ada.config import logger

#: ``app_settings`` key: how the issue target's forge is exposed, as the admin asserts it.
HOST_EXPOSURE_SETTING = "audit.issue_target.host_exposure"
INTERNET = "internet"
INTERNAL = "internal"
HOST_EXPOSURES: tuple[str, ...] = (INTERNET, INTERNAL)

#: How long a host check is trusted. Short, so a DNS change is noticed within a sync or two.
CACHE_TTL_S = 60.0

#: The split-horizon caveat, for log lines, the admin panel and docs.
SPLIT_HORIZON_CAVEAT = (
    "the check only sees this server's DNS: a split-horizon name that resolves to a public "
    "address on the internet, or a public proxy in front of the forge, is not detected"
)

#: Addresses the internet cannot route to us: RFC 1918, ULA, link-local, loopback, CGNAT/Tailscale.
_INTERNAL_NETS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "100.64.0.0/10",  # CGNAT; Tailscale's IPv4 range
        "::1/128",
        "fc00::/7",  # ULA; includes Tailscale's fd7a:115c:a1e0::/48
        "fe80::/10",
    )
)

Resolver = Callable[[str], Awaitable[list[str]]]


def normalize_exposure(value: str | None) -> str:
    """The stored setting as one of :data:`HOST_EXPOSURES`; anything else means ``"internet"``."""
    v = (value or "").strip().lower()
    return v if v in HOST_EXPOSURES else INTERNET


def is_internal_address(addr: str) -> bool:
    """Whether ``addr`` (an IP string, IPv6 zone allowed) is one the internet cannot reach."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in net for net in _INTERNAL_NETS)


async def system_resolve(host: str) -> list[str]:
    """Every address the system resolver gives for ``host`` (A and AAAA)."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


#: The resolver :func:`check_host` uses when none is given. Tests replace it.
resolve_host: Resolver = system_resolve


@dataclass(frozen=True)
class HostCheck:
    """The automatic half: is the forge host internal-only, as far as this server can see?"""

    host: str
    internal: bool
    addresses: tuple[str, ...]
    #: Why not, naming the address or the error; empty when ``internal``.
    reason: str = ""


_cache: dict[str, tuple[float, HostCheck]] = {}


def clear_cache() -> None:
    _cache.clear()


def host_of(base_url: str | None) -> str:
    """The host part of a forge base URL ('' when there is none)."""
    if not base_url:
        return ""
    raw = base_url if "//" in base_url else f"//{base_url}"
    try:
        return (urlsplit(raw).hostname or "").strip().lower()
    except ValueError:
        return ""


async def check_host(
    base_url: str | None,
    *,
    resolver: Resolver | None = None,
    now: float | None = None,
) -> HostCheck:
    """Check that every address of ``base_url``'s host is internal-only. Fails closed: no host, a
    resolution error, no addresses, or any public address gives ``internal=False``.

    Only passing results are cached, for :data:`CACHE_TTL_S` seconds."""
    host = host_of(base_url)
    if not host:
        return HostCheck(host="", internal=False, addresses=(), reason="no forge base URL to check")
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        literal = True
    except ValueError:
        literal = False
    if literal:
        if is_internal_address(host):
            return HostCheck(host=host, internal=True, addresses=(host,))
        return HostCheck(
            host=host, internal=False, addresses=(host,), reason=f"base URL is the public IP address {host}"
        )

    t = time.monotonic() if now is None else now
    hit = _cache.get(host)
    if hit is not None and hit[0] > t:
        return hit[1]
    _cache.pop(host, None)

    try:
        addrs = tuple(await (resolver or resolve_host)(host))
    except Exception as exc:  # noqa: BLE001 - any failure is "not verified"
        return HostCheck(host=host, internal=False, addresses=(), reason=f"could not resolve {host} ({exc})")
    if not addrs:
        return HostCheck(host=host, internal=False, addresses=(), reason=f"{host} resolves to no address")
    public = [a for a in addrs if not is_internal_address(a)]
    if public:
        return HostCheck(
            host=host,
            internal=False,
            addresses=addrs,
            reason=f"{host} resolves to public address {', '.join(public)}",
        )
    result = HostCheck(host=host, internal=True, addresses=addrs)
    _cache[host] = (t + CACHE_TTL_S, result)
    return result


# ── The decision ─────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class BundleDestination:
    """May a bundle be uploaded to this issue target, and why (or why not)."""

    allowed: bool
    #: ``"private"`` (a private repository) or ``"internal_host"`` (public repository on a
    #: verified internal-only host); ``None`` when not allowed.
    via: Literal["private", "internal_host"] | None
    #: For logs, ``issue_bot_last_error`` and the admin panel.
    reason: str
    host_check: HostCheck | None = None


async def bundle_destination(
    client,
    *,
    repo: str,
    base_url: str | None,
    host_exposure: str | None,
    resolver: Resolver | None = None,
    now: float | None = None,
) -> BundleDestination:
    """Decide whether a debug bundle may go to ``repo`` on the forge at ``base_url``.

    A private repository: yes. A public one: only when the admin asserted the host internal-only
    (``host_exposure == "internal"``) *and* :func:`check_host` verifies it now. An unknown answer
    from the forge about privacy counts as public. ``client.repo_is_private`` errors are not
    raised: they come back as a refusal with the error in the reason."""
    try:
        private = await client.repo_is_private()
    except Exception as exc:  # noqa: BLE001 - unknown visibility = no bundle
        return BundleDestination(False, None, f"could not tell whether {repo} is private ({exc})")
    if private:
        return BundleDestination(True, "private", f"{repo} is a private repository")
    if normalize_exposure(host_exposure) != INTERNAL:
        return BundleDestination(
            False,
            None,
            f"{repo} is not a private repository, and its host is not marked internal-only "
            f"({HOST_EXPOSURE_SETTING} = {INTERNET})",
        )
    check = await check_host(base_url, resolver=resolver, now=now)
    if not check.internal:
        return BundleDestination(
            False,
            None,
            f"{repo} is a public repository and its host is marked internal-only, but the check "
            f"failed: {check.reason}",
            check,
        )
    return BundleDestination(
        True,
        "internal_host",
        f"{repo} is a public repository on internal host {check.host} "
        f"(resolves only to {', '.join(check.addresses)}; caveat: {SPLIT_HORIZON_CAVEAT})",
        check,
    )


def log_destination(where: str, dest: BundleDestination) -> None:
    """One log line per decision, so an upload to a public repository is always on record."""
    if dest.allowed and dest.via == "internal_host":
        logger.info("issue-bot: %s: debug bundles allowed, internal host: %s", where, dest.reason)
    elif dest.allowed:
        logger.info("issue-bot: %s: debug bundles allowed: %s", where, dest.reason)
    else:
        logger.info("issue-bot: %s: debug bundles skipped: %s", where, dest.reason)


__all__ = [
    "BundleDestination",
    "CACHE_TTL_S",
    "HOST_EXPOSURES",
    "HOST_EXPOSURE_SETTING",
    "HostCheck",
    "INTERNAL",
    "INTERNET",
    "SPLIT_HORIZON_CAVEAT",
    "bundle_destination",
    "check_host",
    "clear_cache",
    "host_of",
    "is_internal_address",
    "log_destination",
    "normalize_exposure",
    "system_resolve",
]
