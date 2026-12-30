"""Application configuration and runtime settings.

Houndarr keeps two config surfaces and this module owns one of them.

Ops config lives on :class:`AppSettings` and is resolved from environment
variables at boot.  The CLI in :mod:`houndarr.__main__` propagates its
flags into ``HOUNDARR_*`` env vars before :func:`bootstrap_settings` pins
an :class:`AppSettings`, so uvicorn reload children that re-import the
module pick up the same values via :func:`get_settings`.  Once pinned,
every field is fixed for the life of the process: the operator changes
it by editing ``docker-compose.yml`` (or the systemd unit env) and
restarting the container.  ``HOUNDARR_AUTH_MODE`` is the canonical
example.  Switching from ``builtin`` to ``proxy`` rewires the auth
middleware, which only happens at app construction time;
``HOUNDARR_DATA_DIR``, ``HOUNDARR_TRUSTED_PROXIES``, and
``HOUNDARR_SECURE_COOKIES`` behave the same way for the same reason.

User config lives in SQLite and is editable at runtime through the web
UI without any restart.  The key-value ``settings`` table holds
singletons read and written through
:mod:`houndarr.repositories.settings`; canonical examples are the
authenticated ``username`` and bcrypt ``password_hash`` (changed from
the admin account UI), the boolean ``update_check_enabled`` flag
(Settings > Maintenance), and the ``schema_version`` migration cursor.
The ``instances`` table holds per-instance policy (``batch_size``,
``sleep_interval_mins``, ``hourly_cap``, ``cooldown_days``, the per-app
search-mode columns) read through
:mod:`houndarr.repositories.instances`; the engine picks up new values
on the next supervisor cycle, so the operator can retune the search rate
from ``/settings/instances/<id>`` and see it take effect within minutes.

The two surfaces never overlap.  Anything that needs a process boot to
take effect (network bind, cookie attributes, auth wiring, log level)
lives here as an :class:`AppSettings` field.  Anything an operator
should be able to retune without redeploying lives in the database.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import struct
import zoneinfo
from dataclasses import dataclass, field
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from pathlib import Path
from typing import Literal, TypedDict, Unpack
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

# The characters HTTP allows in a header name (RFC 9110, section 5.6.2).
_HEADER_NAME_RE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")

# Header names that must never be used as a proxy auth header because they
# carry protocol-level or framework-level semantics that would conflict.
_RESERVED_HEADERS: frozenset[str] = frozenset(
    {
        "host",
        "content-type",
        "content-length",
        "cookie",
        "authorization",
        "x-csrf-token",
        "hx-request",
        "hx-target",
        "hx-trigger",
        "x-forwarded-for",
        "x-forwarded-proto",
        "x-forwarded-host",
        "connection",
        "upgrade",
    }
)


def parse_address(text: str) -> IPv4Address | IPv6Address:
    """Return the IP address in *text*, or raise :class:`ValueError`.

    A proxy that listens on IPv6 and IPv4 at once writes ``::ffff:10.0.0.9``
    for an IPv4 address, which is returned as that IPv4 address.  The zone
    after the ``%`` of an IPv6 address is dropped: the web server leaves it
    out, and in a header it can be made up.
    """
    address = ipaddress.ip_address(text)
    if isinstance(address, IPv6Address):
        return address.ipv4_mapped or IPv6Address(int(address))
    return address


def _parse_network(text: str) -> IPv4Network | IPv6Network:
    """Return the subnet in *text*, in IPv4 form when it is written as IPv6."""
    network = ipaddress.ip_network(text, strict=False)
    if isinstance(network, IPv6Network) and network.prefixlen >= 96:
        mapped = network.network_address.ipv4_mapped
        if mapped is not None:
            return IPv4Network((mapped, network.prefixlen - 96))
    return network


class TrustedProxies:
    """Parsed trusted proxy IPs and CIDR subnets with membership testing."""

    __slots__ = ("_addresses", "_networks")

    def __init__(
        self,
        addresses: frozenset[IPv4Address | IPv6Address],
        networks: tuple[IPv4Network | IPv6Network, ...],
    ) -> None:
        self._addresses = addresses
        self._networks = networks

    def __bool__(self) -> bool:
        return bool(self._addresses) or bool(self._networks)

    def __contains__(self, ip_str: object) -> bool:
        if not isinstance(ip_str, str):
            return False
        try:
            addr = parse_address(ip_str)
        except ValueError:
            return False
        if addr in self._addresses:
            return True
        return any(addr in net for net in self._networks)


def _parse_trusted_proxies(raw: str) -> TrustedProxies:
    """Parse comma-separated IPs and CIDR subnets into a ``TrustedProxies``."""
    if not raw.strip():
        return TrustedProxies(frozenset(), ())
    addresses: set[IPv4Address | IPv6Address] = set()
    networks: list[IPv4Network | IPv6Network] = []
    for position, entry in enumerate(raw.split(","), start=1):
        entry = entry.strip()
        if not entry:
            continue
        try:
            if "/" in entry:
                networks.append(_parse_network(entry))
            else:
                addresses.add(parse_address(entry))
        except ValueError:
            # The position, because code scanning takes the entry itself for a secret.
            logger.warning(
                "HOUNDARR_TRUSTED_PROXIES: entry %d is not an IP address or subnet; skipping it",
                position,
            )
    return TrustedProxies(frozenset(addresses), tuple(networks))


# ---------------------------------------------------------------------------
# Runtime settings: set by CLI before the app factory is called
# ---------------------------------------------------------------------------

_runtime_settings: AppSettings | None = None


SameSitePolicy = Literal["lax", "strict"]

_VALID_SAMESITE: frozenset[str] = frozenset({"lax", "strict"})


def _parse_samesite(raw: str) -> SameSitePolicy:
    """Normalise a SameSite env/CLI value, defaulting to ``lax``."""
    value = raw.strip().lower()
    if value in _VALID_SAMESITE:
        return value  # type: ignore[return-value]
    return "lax"


def _parse_bool_env(name: str, default: bool = False) -> bool:
    """Parse a boolean environment variable."""
    raw = os.environ.get(name, "").lower()
    if raw in ("1", "true", "yes"):
        return True
    if raw in ("0", "false", "no"):
        return False
    return default


# A POSIX TZ spec is "<abbr><offset>[...]": three or more letters, or a
# <...>-quoted abbreviation, followed by an optional sign and a digit.  IANA
# keys never have that shape, so a match is left alone rather than reported.
# This is deliberately looser than the C library, which also wants any DST
# abbreviation to be three characters: a value like "Nope9X" matches here and
# is still rejected there, so it goes unreported.  Tightening it would start
# reporting working specs, which is the worse trade for a diagnostic.
_POSIX_TZ_RE = re.compile(r"(?:<[A-Za-z0-9+-]{3,}>|[A-Za-z]{3,})[+-]?\d")

# Malformed zone data surfaces as struct.error, which subclasses neither
# OSError nor ValueError.  This check runs before the app has started, so
# letting one escape would turn a clock that reads UTC into a container that
# never boots: strictly worse than the condition being reported.
_UNREADABLE_ZONE = (OSError, ValueError, ZoneInfoNotFoundError, struct.error)


def _tzdir_redirects_off_tzpath() -> bool:
    """Whether TZDIR sends the C library somewhere zoneinfo does not read.

    Only a genuine redirect makes the two resolvers describe different
    databases.  NixOS and some base images export a TZDIR that names a
    directory zoneinfo already reads, and silently dropping the check there
    would cost those installs the diagnostic for nothing.
    """
    tzdir = os.environ.get("TZDIR")
    if not tzdir:
        return False
    searched = {os.path.realpath(path) for path in zoneinfo.TZPATH}
    return os.path.realpath(tzdir) not in searched


def unresolved_timezone(tz: str | None) -> str | None:
    """Return *tz* when the C library could not load it and fell back to UTC.

    Debian ships the backward-compatible zone names (``US/Eastern``, ``Japan``,
    ``GB``, ``Asia/Calcutta``) in a separate ``tzdata-legacy`` package.  Where
    that package is absent the C library opens no zone file and silently uses
    UTC, which shifts every allowed-search-window decision by the operator's
    real offset without emitting a single diagnostic.

    Returns ``None`` when local time is trustworthy, otherwise the offending
    value for the caller to name in a startup warning.
    """
    if not tz:
        return None  # unset means UTC per POSIX: a choice, not a failure

    key = tz.removeprefix(":")  # the C library ignores one leading colon
    try:
        if key.startswith("/"):
            # An explicit zone-file path.  Parsing it rather than stat-ing it
            # matters: a readable non-TZif file passes an existence check but
            # still leaves the C library on UTC.  The regular-file guard keeps
            # a FIFO from blocking the open, and startup with it.
            if not Path(key).is_file():
                return tz
            with Path(key).open("rb") as handle:
                zone = ZoneInfo.from_file(handle)
        elif _tzdir_redirects_off_tzpath():
            # Only a bare key is looked up by name, so only a bare key can be
            # thrown off by TZDIR.  The C library opens an absolute path
            # directly and ignores TZDIR entirely.
            logger.debug(
                "TZDIR=%s is outside the paths zoneinfo reads, so TZ=%s was not checked",
                os.environ.get("TZDIR"),
                tz,
            )
            return None
        else:
            zone = ZoneInfo(key)
    except _UNREADABLE_ZONE:
        return None if _POSIX_TZ_RE.match(key) else tz

    # The zone loaded here, but zoneinfo and the C library search different
    # paths, so one can find a zone the other cannot.  Two instants six months
    # apart are compared because a single reading cannot separate a working
    # zone from a silent UTC fallback while that zone sits at UTC+0 anyway,
    # which every winter does to Europe/London and its neighbours.
    year = datetime.now(UTC).year
    for instant in (datetime(year, 1, 15, tzinfo=UTC), datetime(year, 7, 15, tzinfo=UTC)):
        if instant.astimezone().utcoffset() != instant.astimezone(zone).utcoffset():
            return tz
    return None


_DEFAULT_UPDATE_CHECK_REPO = "av1155/houndarr"
_UPDATE_CHECK_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


_LOG_RETENTION_MIN_DAYS = 7
_LOG_RETENTION_MAX_DAYS = 365
_LOG_RETENTION_DEFAULT_DAYS = 30


def _parse_log_retention_days(raw: str) -> int:
    """Validate HOUNDARR_LOG_RETENTION_DAYS, falling back to the default on junk.

    Accepts ``0`` to disable automatic purges (operator opts out of
    Houndarr's retention entirely), or a value in
    ``[7, 365]`` days to override the default.  Anything else logs a
    warning and falls back to :data:`_LOG_RETENTION_DEFAULT_DAYS`; the
    bound matches what self-hosted peers expose (Pi-hole's ``maxDBdays``
    range) and protects the dashboard polling path from a misconfigured
    one-day window that would purge rows the metric queries still need.
    """
    value = raw.strip()
    if not value:
        return _LOG_RETENTION_DEFAULT_DAYS
    try:
        parsed = int(value)
    except ValueError:
        logger.warning(
            "HOUNDARR_LOG_RETENTION_DAYS=%r is not an integer; falling back to %d days",
            value,
            _LOG_RETENTION_DEFAULT_DAYS,
        )
        return _LOG_RETENTION_DEFAULT_DAYS
    if parsed == 0:
        return 0
    if parsed < _LOG_RETENTION_MIN_DAYS or parsed > _LOG_RETENTION_MAX_DAYS:
        logger.warning(
            "HOUNDARR_LOG_RETENTION_DAYS=%d is outside the allowed range "
            "(0 disables, otherwise %d-%d); falling back to %d days",
            parsed,
            _LOG_RETENTION_MIN_DAYS,
            _LOG_RETENTION_MAX_DAYS,
            _LOG_RETENTION_DEFAULT_DAYS,
        )
        return _LOG_RETENTION_DEFAULT_DAYS
    return parsed


# The value lands in HTML, JS, and Location headers, so only plain path segments pass.
_URL_BASE_RE = re.compile(r"(?:/[A-Za-z0-9._~-]+)+")

# Unprefixed requests (healthcheck, widget) still route, so a base whose first
# segment is one of the app's own would swallow them.
_URL_BASE_RESERVED_SEGMENTS = frozenset(
    {"api", "docs", "login", "logout", "logs", "openapi.json", "settings", "setup", "static"}
)


def _parse_url_base(raw: str) -> str:
    """Normalise HOUNDARR_URL_BASE to ``/houndarr`` form, or ``""`` for the root.

    Adds a missing leading ``/`` and drops one trailing ``/``; anything
    else invalid is left for :meth:`AppSettings.validate_auth_config` to
    reject, so the env-var fallback in :func:`get_settings` never raises.
    """
    if not raw:
        return ""
    value = raw if raw.startswith("/") else f"/{raw}"
    return value.removesuffix("/")


def _url_base_error(value: str) -> str | None:
    """Return why *value* cannot serve as the URL base, or ``None`` if it can."""
    if not value:
        return None
    segments = value.split("/")[1:]
    if not _URL_BASE_RE.fullmatch(value) or any(seg in (".", "..") for seg in segments):
        return (
            "HOUNDARR_URL_BASE must be a path such as '/houndarr' whose segments use "
            f"only letters, digits, '.', '_', '~' and '-', got {value!r}"
        )
    if segments[0].lower() in _URL_BASE_RESERVED_SEGMENTS:
        return (
            f"HOUNDARR_URL_BASE {value!r} starts with '/{segments[0]}', which Houndarr "
            "already serves; use another prefix such as '/houndarr'"
        )
    return None


def _parse_update_check_repo(raw: str) -> str:
    """Validate HOUNDARR_UPDATE_CHECK_REPO; fall back to the default on junk.

    The value is interpolated into ``https://api.github.com/repos/{repo}/...``
    so the GitHub URL parser already keeps the host pinned. This guard is
    defence in depth: every :func:`get_settings` call that reads env
    (the no-pin fallback, including the no-override branch of
    :func:`bootstrap_settings`) flows through here, so a typo (missing
    slash, accidental query string, absolute URL) is caught before a
    garbled request hits the GitHub API. CLI overrides bypass this path
    entirely because :func:`bootstrap_settings` constructs ``AppSettings``
    from kwargs directly; ``HOUNDARR_UPDATE_CHECK_REPO`` only affects
    the env-fallback callers (scripts, tests, and any caller that
    invokes :func:`bootstrap_settings` with no overrides).
    """
    value = raw.strip()
    if not value:
        return _DEFAULT_UPDATE_CHECK_REPO
    if not _UPDATE_CHECK_REPO_RE.match(value):
        logger.warning(
            "HOUNDARR_UPDATE_CHECK_REPO=%r is not a valid owner/repo slug; falling back to %r",
            value,
            _DEFAULT_UPDATE_CHECK_REPO,
        )
        return _DEFAULT_UPDATE_CHECK_REPO
    return value


def get_settings() -> AppSettings:
    """Return current runtime settings, falling back to defaults."""
    if _runtime_settings is not None:
        return _runtime_settings
    return AppSettings(
        data_dir=os.environ.get("HOUNDARR_DATA_DIR", "/data"),
        host=os.environ.get("HOUNDARR_HOST", "0.0.0.0"),
        port=int(os.environ.get("HOUNDARR_PORT", "8877")),
        dev=_parse_bool_env("HOUNDARR_DEV"),
        log_level=os.environ.get("HOUNDARR_LOG_LEVEL", "info").lower(),
        secure_cookies=_parse_bool_env("HOUNDARR_SECURE_COOKIES"),
        cookie_samesite=_parse_samesite(os.environ.get("HOUNDARR_COOKIE_SAMESITE", "lax")),
        trusted_proxies=os.environ.get("HOUNDARR_TRUSTED_PROXIES", ""),
        auth_mode=os.environ.get("HOUNDARR_AUTH_MODE", "builtin").lower(),
        auth_proxy_header=os.environ.get("HOUNDARR_AUTH_PROXY_HEADER", ""),
        update_check_repo=_parse_update_check_repo(
            os.environ.get("HOUNDARR_UPDATE_CHECK_REPO", "")
        ),
        log_retention_days=_parse_log_retention_days(
            os.environ.get("HOUNDARR_LOG_RETENTION_DAYS", "")
        ),
        url_base=_parse_url_base(os.environ.get("HOUNDARR_URL_BASE", "")),
    )


class BootstrapOverrides(TypedDict, total=False):
    """Optional :class:`AppSettings` field overrides accepted by ``bootstrap_settings``.

    Every key is optional. Supplied keys are forwarded directly to the
    :class:`AppSettings` constructor; unsupplied keys take whatever default
    the dataclass declares (the env-var fallback in :func:`get_settings`
    is only consulted on the no-override branch, never on the explicit
    override path).
    """

    data_dir: str
    host: str
    port: int
    dev: bool
    log_level: str
    secure_cookies: bool
    cookie_samesite: SameSitePolicy
    trusted_proxies: str
    auth_mode: str
    auth_proxy_header: str
    update_check_repo: str
    log_retention_days: int
    url_base: str


def bootstrap_settings(**overrides: Unpack[BootstrapOverrides]) -> AppSettings:
    """Resolve, pin, and return the runtime ``AppSettings`` honouring overrides.

    This is the single entry point for installing :class:`AppSettings` into
    the module-level singleton. CLI boot, scripts, and tests all funnel
    through it instead of reaching into ``_runtime_settings`` directly,
    so the pin lifecycle is observable in one place.

    With at least one override supplied, an :class:`AppSettings` is
    constructed from the kwargs and pinned. Subsequent
    :func:`get_settings` calls return the same instance until the next
    ``bootstrap_settings`` call (or process restart). Any prior pin is
    replaced; any env var for an *unsupplied* key is ignored (the kwarg
    path builds :class:`AppSettings` from overrides alone, so missing
    fields take the dataclass default rather than the env value).

    With no overrides supplied, any prior pin is cleared and the result of
    :func:`get_settings` (env-var resolved) is returned *without* pinning.
    Callers that subsequently change env vars therefore still see those
    changes through :func:`get_settings`.

    Args:
        **overrides: Optional :class:`AppSettings` field values.

    Returns:
        The :class:`AppSettings` now visible to subsequent
        :func:`get_settings` calls. With overrides this is the freshly
        pinned instance; without overrides this is an unpinned
        env-resolved instance.
    """
    global _runtime_settings

    if not overrides:
        _runtime_settings = None
        return get_settings()

    settings = AppSettings(**overrides)
    _runtime_settings = settings
    return settings


@dataclass
class AppSettings:
    """Startup configuration resolved from CLI flags and environment variables.

    Attributes:
        data_dir: Directory for persistent data (SQLite DB and master key).
        host: Host address to bind the web server to.
        port: Port to bind the web server to.
        dev: Run in development mode (auto-reload, API docs enabled).
        log_level: Log verbosity level.
        secure_cookies: Set the ``Secure`` flag on session cookies.
            Enable when Houndarr is served over HTTPS via a reverse proxy.
            Corresponds to ``HOUNDARR_SECURE_COOKIES`` env var.
        cookie_samesite: ``SameSite`` attribute for session and CSRF cookies.
            ``lax`` (default) allows cookies on top-level navigations from
            external links (e.g. dashboard apps) while blocking cross-site
            form submissions.  ``strict`` withholds cookies on all
            cross-site requests, which prevents access via external links
            but provides an extra layer of isolation.
            Corresponds to ``HOUNDARR_COOKIE_SAMESITE`` env var.
        trusted_proxies: Comma-separated list of trusted reverse-proxy IP
            addresses or CIDR subnets (e.g. ``10.1.1.0/24``).  When set,
            ``X-Forwarded-For`` is honoured for client-IP detection (rate
            limiting).  When empty, only the direct connection IP is used.
            Corresponds to ``HOUNDARR_TRUSTED_PROXIES`` env var.
        auth_mode: Authentication mode. ``builtin`` (default) uses local
            session-based auth; ``proxy`` delegates authentication to a
            reverse proxy via a trusted header.
            Corresponds to ``HOUNDARR_AUTH_MODE`` env var.
        auth_proxy_header: HTTP header name carrying the authenticated
            username from the reverse proxy (e.g. ``Remote-User``).
            Required when ``auth_mode`` is ``proxy``.
            Corresponds to ``HOUNDARR_AUTH_PROXY_HEADER`` env var.
        update_check_repo: ``owner/repo`` slug the update-check service
            polls for the latest stable release. Defaults to the upstream
            Houndarr repository; forks override via
            ``HOUNDARR_UPDATE_CHECK_REPO`` so no code change is needed to
            redirect the check at their own release stream.
        log_retention_days: Number of days of ``search_log`` rows to keep
            during the periodic retention sweep.  ``0`` disables automatic
            purges; ``7`` to ``365`` overrides the default of ``30``
            (which matches the value shipped through v1.10.x).
            Corresponds to ``HOUNDARR_LOG_RETENTION_DAYS`` env var.
        url_base: URL prefix when a reverse proxy serves Houndarr under a
            sub-path (e.g. ``/houndarr``); empty for the root.
            Corresponds to ``HOUNDARR_URL_BASE`` env var.
    """

    data_dir: str = "/data"
    host: str = "0.0.0.0"
    port: int = 8877
    dev: bool = False
    log_level: str = "info"
    secure_cookies: bool = False
    cookie_samesite: Literal["lax", "strict"] = "lax"
    trusted_proxies: str = ""
    auth_mode: str = "builtin"
    auth_proxy_header: str = ""
    update_check_repo: str = _DEFAULT_UPDATE_CHECK_REPO
    log_retention_days: int = _LOG_RETENTION_DEFAULT_DAYS
    url_base: str = ""

    # Derived paths (computed from data_dir)
    db_path: Path = field(init=False)
    master_key_path: Path = field(init=False)
    _trusted_proxy_cache: TrustedProxies | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        base = Path(self.data_dir)
        self.db_path = base / "houndarr.db"
        self.master_key_path = base / "houndarr.masterkey"
        self.auth_proxy_header = self.auth_proxy_header.strip()

    def trusted_proxy_set(self) -> TrustedProxies:
        """Return parsed trusted proxy IPs and subnets (empty = none trusted)."""
        if self._trusted_proxy_cache is not None:
            return self._trusted_proxy_cache
        self._trusted_proxy_cache = _parse_trusted_proxies(self.trusted_proxies)
        return self._trusted_proxy_cache

    def validate_auth_config(self) -> list[str]:
        """Return fatal configuration errors for authentication and URL settings.

        Returns:
            List of error messages.  Empty means the configuration is valid.
        """
        errors: list[str] = []
        # Reports an entry that can't be used now, not at the first sign-in.
        self.trusted_proxy_set()
        url_base_error = _url_base_error(self.url_base)
        if url_base_error:
            errors.append(url_base_error)
        if self.cookie_samesite not in ("lax", "strict"):
            errors.append(
                f"HOUNDARR_COOKIE_SAMESITE must be 'lax' or 'strict', got '{self.cookie_samesite}'"
            )
        if self.auth_mode not in ("builtin", "proxy"):
            errors.append(
                f"HOUNDARR_AUTH_MODE must be 'builtin' or 'proxy', got '{self.auth_mode}'"
            )
            return errors
        if self.auth_mode == "proxy":
            if not self.auth_proxy_header:
                errors.append(
                    "HOUNDARR_AUTH_PROXY_HEADER is required when HOUNDARR_AUTH_MODE=proxy"
                )
            elif not _HEADER_NAME_RE.fullmatch(self.auth_proxy_header):
                errors.append(
                    f"HOUNDARR_AUTH_PROXY_HEADER {self.auth_proxy_header!r} is not a valid "
                    "header name; use one such as Remote-User, without spaces or a colon"
                )
            elif self.auth_proxy_header.lower() in _RESERVED_HEADERS:
                errors.append(
                    f"HOUNDARR_AUTH_PROXY_HEADER '{self.auth_proxy_header}' "
                    f"conflicts with a reserved HTTP header"
                )
            if not self.trusted_proxies.strip():
                errors.append(
                    "HOUNDARR_TRUSTED_PROXIES is required when HOUNDARR_AUTH_MODE=proxy "
                    "(without trusted proxies, any client can forge the auth header)"
                )
            elif not self.trusted_proxy_set():
                errors.append(
                    "HOUNDARR_TRUSTED_PROXIES has no entry that can be used; list the proxy's IP "
                    "address, such as 172.18.0.5, not its name"
                )
        return errors


# ---------------------------------------------------------------------------
# Per-instance defaults (used when creating new instances via the UI)
# ---------------------------------------------------------------------------

DEFAULT_BATCH_SIZE: int = 2
DEFAULT_SLEEP_INTERVAL_MINUTES: int = 30
DEFAULT_HOURLY_CAP: int = 4
DEFAULT_COOLDOWN_DAYS: int = 14
DEFAULT_POST_RELEASE_GRACE_HOURS: int = 6
DEFAULT_MISSING_HOT_RETRY_WINDOW_HOURS: int = 0
DEFAULT_MISSING_HOT_RETRY_INTERVAL_HOURS: int = 2
DEFAULT_CUTOFF_BATCH_SIZE: int = 1
DEFAULT_CUTOFF_COOLDOWN_DAYS: int = 21
DEFAULT_CUTOFF_HOURLY_CAP: int = 1
DEFAULT_CUTOFF_SONARR_SEARCH_MODE: str = "episode"
DEFAULT_CUTOFF_LIDARR_SEARCH_MODE: str = "album"
DEFAULT_CUTOFF_READARR_SEARCH_MODE: str = "book"
DEFAULT_SONARR_SEARCH_MODE: str = "episode"
DEFAULT_LIDARR_SEARCH_MODE: str = "album"
DEFAULT_READARR_SEARCH_MODE: str = "book"
DEFAULT_WHISPARR_V2_SEARCH_MODE: str = "episode"
DEFAULT_QUEUE_LIMIT: int = 0
DEFAULT_ALLOWED_TIME_WINDOW: str = ""
DEFAULT_SEARCH_ORDER: str = "random"
DEFAULT_LOG_RETENTION_DAYS: int = 30

# Upgrade search defaults (third, opt-in pass; very conservative)
DEFAULT_UPGRADE_BATCH_SIZE: int = 1
DEFAULT_UPGRADE_COOLDOWN_DAYS: int = 90
DEFAULT_UPGRADE_HOURLY_CAP: int = 1
DEFAULT_UPGRADE_SONARR_SEARCH_MODE: str = "episode"
DEFAULT_UPGRADE_LIDARR_SEARCH_MODE: str = "album"
DEFAULT_UPGRADE_READARR_SEARCH_MODE: str = "book"
DEFAULT_UPGRADE_WHISPARR_V2_SEARCH_MODE: str = "episode"
# Series window size for the Sonarr / Whisparr v2 upgrade-pool fetch.  A
# cycle samples up to this many monitored series, advancing the series
# offset each cycle so the whole library rotates.  Default of 5 stays
# polite per cycle: full coverage of a large library still scales as
# ``ceil(monitored_series / window) * batch_size`` per upgrade-eligible
# item, so users with very large Sonarr libraries can raise the window
# (and accept higher per-cycle *arr load) to drive coverage faster.
DEFAULT_UPGRADE_SERIES_WINDOW_SIZE: int = 5
