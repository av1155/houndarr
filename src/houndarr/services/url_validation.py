"""Instance URL validation: guards against SSRF and obviously unsafe targets.

Self-hosted context notes
--------------------------
Houndarr is designed to talk to Radarr, Sonarr, Lidarr, Readarr, and Whisparr
instances that commonly run
on the same Docker network or LAN as Houndarr itself.  Private IP ranges are
therefore *legitimate and expected* targets.  This module does **not** block
RFC-1918 ranges wholesale; instead it only rejects the most obviously dangerous
targets (loopback and link-local metadata service addresses) while accepting
private network ranges needed for Docker / LAN setups.

Both literal IPs and resolved hostname addresses are checked against blocked
targets, so aliases that resolve to loopback/link-local ranges are rejected.

Exemption: the container-to-host bridge hostnames ``host.docker.internal``
and ``host.containers.internal`` are accepted despite resolving to
link-local addresses.  Docker and Podman inject these names into the
container's ``/etc/hosts`` as the documented way to reach services running
on the container host; external DNS cannot forge them, and they do not
match any cloud metadata service name or IP.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import threading
from concurrent.futures import Future
from typing import Any
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_ALLOWED_SCHEMES = frozenset(["http", "https"])

# Loopback ranges blocked by default.  Private ranges (10/8, 172.16/12,
# 192.168/16) are NOT blocked because Docker / LAN setups legitimately use them.
# Hostnames that should never be used directly; operators must use container
# names or FQDNs instead.
_BLOCKED_HOSTNAMES: frozenset[str] = frozenset(["localhost"])

# Container-to-host bridge hostnames provided by Docker and Podman.  These
# names are injected into the container's /etc/hosts by the runtime and
# commonly resolve to link-local addresses (e.g. 169.254.1.2 on Podman).
# They are the documented way to reach services running on the container
# host, so they must bypass the generic link-local block that otherwise
# exists to defend against cloud metadata SSRF.
_TRUSTED_CONTAINER_HOST_ALIASES: frozenset[str] = frozenset(
    ["host.docker.internal", "host.containers.internal"]
)

# Valid hostname pattern: RFC 1123 relaxed to allow underscores in label
# interiors so that Docker container names (e.g. radarr_hd) work without
# relaxing the start/end alphanumeric anchors or the SSRF IP checks.
# Consecutive separators (e.g. radarr__hd) are permitted; Docker itself
# allows them (Moby: ^[a-zA-Z0-9][a-zA-Z0-9_.-]+$). Dots are treated as
# DNS label separators, not ordinary name characters.
_HOSTNAME_PATTERN = re.compile(
    r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9_\-]{0,61}[a-zA-Z0-9])?\.)*"
    r"[a-zA-Z0-9](?:[a-zA-Z0-9_\-]{0,61}[a-zA-Z0-9])?$"
)


# A resolver asks its second server only after 5 seconds without an answer.
_LOOKUP_TIMEOUT_SECONDS = 10.0


def is_blocked_address(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return whether *addr* falls into a blocked network range."""
    return addr.is_loopback or addr.is_link_local or addr.is_unspecified


def _start_lookup(host: str) -> Future[list[Any]]:
    """Look *host* up in a thread of its own.

    A daemon thread, because Python waits for the loop's own threads at exit
    and nothing can stop a lookup that hangs.
    """
    future: Future[list[Any]] = Future()
    future.set_running_or_notify_cancel()

    def lookup() -> None:
        try:
            future.set_result(socket.getaddrinfo(host, None, type=socket.SOCK_STREAM))
        except Exception as exc:  # noqa: BLE001
            future.set_exception(exc)

    threading.Thread(target=lookup, name="name-lookup", daemon=True).start()
    return future


async def _resolve_hostname_ips(host: str) -> set[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve *host* to concrete IP addresses for SSRF safety checks.

    Returns:
        Set of resolved IP addresses. If the hostname cannot be resolved at
        validation time, an empty set is returned and connectivity checks can
        surface the operator-facing error.

    Raises:
        ValueError: If hostname is malformed.
        TimeoutError: If the lookup takes longer than the limit.
    """
    if _HOSTNAME_PATTERN.fullmatch(host) is None:
        raise ValueError(f"Instance URL host '{host}' is invalid.")

    try:
        async with asyncio.timeout(_LOOKUP_TIMEOUT_SECONDS):
            infos = await asyncio.wrap_future(_start_lookup(host))
    except socket.gaierror:
        return set()

    resolved: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for family, _socktype, _proto, _canonname, sockaddr in infos:
        if family == socket.AF_INET:
            resolved.add(ipaddress.IPv4Address(sockaddr[0]))
        elif family == socket.AF_INET6:
            resolved.add(ipaddress.IPv6Address(sockaddr[0]))

    return resolved


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def validate_instance_url(url: str) -> str | None:
    """Return an error message if *url* is unsafe or malformed, else ``None``.

    Checks performed:
    - Scheme must be ``http`` or ``https``
    - Host must be present and non-empty
    - Host must not be a blocked hostname (``localhost``)
    - If the host is a numeric IP address, it must not be in a blocked class
      (loopback, link-local, unspecified)

    Private IP ranges (RFC-1918) are intentionally allowed so that Docker /
    LAN deployments work without restriction.  The hostnames
    ``host.docker.internal`` and ``host.containers.internal`` are accepted
    even though they resolve to link-local addresses; see the module
    docstring for rationale.

    Args:
        url: The URL to validate (e.g. ``http://sonarr:8989``).

    Returns:
        A human-readable error string, or ``None`` if the URL is acceptable.
    """
    if not url or not url.strip():
        return "Instance URL is required."

    try:
        parsed = urlparse(url.strip())
    except Exception:
        return "Instance URL could not be parsed. Use http:// or https://."

    # Scheme check
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        return f"Instance URL scheme '{scheme}' is not allowed. Use http:// or https://."

    # Host check
    host = parsed.hostname or ""
    if not host:
        return "Instance URL must include a host (e.g. http://sonarr:8989)."

    # Blocked hostname check
    if host.lower() in _BLOCKED_HOSTNAMES:
        return (
            f"Instance URL host '{host}' is not allowed. "
            "Use the container name or network hostname instead of 'localhost'."
        )

    # Container-to-host bridge aliases are exempt from the IP-range check.
    # They resolve to link-local addresses that would otherwise be blocked.
    if host.lower() in _TRUSTED_CONTAINER_HOST_ALIASES:
        return None

    # IP address range check (literal IP host)
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        # Hostname: resolve and apply the same blocked-network rules to avoid
        # aliases/bypass (e.g. a hostname resolving to 127.0.0.1).
        try:
            resolved_ips = await _resolve_hostname_ips(host)
        except ValueError:
            return f"Instance URL host '{host}' is invalid."
        except TimeoutError:
            return (
                f"Instance URL host '{host}' could not be looked up within "
                f"{_LOOKUP_TIMEOUT_SECONDS:g} seconds. Check the name and the DNS server."
            )

        for resolved in resolved_ips:
            if is_blocked_address(resolved):
                return (
                    f"Instance URL host '{host}' points to a blocked address range ({resolved}). "
                    "Use the app's container name or its address on your network."
                )

        # If hostname does not currently resolve, defer the operator-facing
        # failure to the explicit connection test.
        return None

    if is_blocked_address(addr):
        return (
            f"Instance URL points to a blocked address range ({addr}). "
            "Use the app's container name or its address on your network."
        )

    return None
