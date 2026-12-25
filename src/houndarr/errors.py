"""Houndarr's exception hierarchy.

A single root (:class:`HoundarrError`) plus four layer-specific
branches (:class:`ClientError`, :class:`EngineError`,
:class:`ServiceError`, :class:`RouteError`) let call sites catch
Houndarr-originated failures by layer without rewrapping third-party
exceptions.  Each concrete subclass documents the surface it covers so
callers pick the narrowest useful base.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

_URL_CREDENTIAL = re.compile(r"//([^/?#\s:]*):[^/?#\s]*@")


def redact_url_credentials(text: str) -> str:
    """Return *text* with any ``//user:password@`` password replaced.

    An operator fronting an \\*arr with basic auth puts the credential in
    the instance URL, and any message built from that URL carries it into
    a log.  ``httpx`` builds its ``HTTPStatusError`` message from
    ``str(request.url)``, which keeps userinfo where the URL's ``repr``
    redacts it.

    The username is left alone; only the secret is masked, following
    httpx's own ``repr`` convention.  The username may hold an ``@``
    (``me@example.com``), so a host followed by ``:`` and a later ``@``
    reads as a credential too: ``//user@host:8989,x@y`` comes out as
    ``//user@host:[secure]@y``.  Text carrying no such credential is
    returned byte-identical, and masking masked text changes nothing.
    """
    return _URL_CREDENTIAL.sub(r"//\1:[secure]@", text)


def redact_url_password(url: str) -> str:
    """Return the single URL *url* with its userinfo password replaced.

    Free text cannot show where a password with a space in it ends, so
    :func:`redact_url_credentials` misses one; a lone URL can, because
    its userinfo runs to the authority's last ``@``.  Mask the instance
    URL with this before it goes into a log line, a ``search_log`` row
    or a page.  A URL with no password comes back unchanged.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return redact_url_credentials(url)
    userinfo, at, hostport = parts.netloc.rpartition("@")
    if not at or ":" not in userinfo:
        return url
    masked = f"{userinfo.partition(':')[0]}:[secure]@{hostport}"
    if parts.netloc in url:
        return url.replace(parts.netloc, masked, 1)
    # urlsplit drops tabs and newlines, so the netloc may not appear verbatim.
    return parts._replace(netloc=masked).geturl()


class HoundarrError(Exception):
    """Root of every Houndarr-specific exception.

    Callers that want to distinguish Houndarr-originated errors from
    third-party exceptions (e.g. ``httpx.HTTPError``, ``aiosqlite.Error``)
    should catch this base.
    """


# Client-layer errors (clients/*.py)


class ClientError(HoundarrError):
    """Any failure raised from a ``*arr`` HTTP client."""


class ClientHTTPError(ClientError):
    """Non-2xx response from an ``*arr`` instance.

    Replaces ``httpx.HTTPStatusError`` bubble-ups at call sites that
    want to distinguish HTTP status failures from network errors.
    """


class ClientRedirectError(ClientHTTPError):
    """The *arr response redirected to a target blocked by SSRF rules.

    Raised by the ArrClient response event_hook when a 3xx response
    carries a ``Location`` header that resolves to a loopback,
    link-local, or unspecified address range.  Subclass of
    :class:`ClientHTTPError` so callers that handle broader HTTP
    status failures still catch redirects; callers that want redirect-
    specific telemetry can catch this class directly.
    """


class ClientTransportError(ClientError):
    """TCP / DNS / TLS failure talking to an ``*arr`` instance.

    Replaces ``httpx.TransportError`` bubble-ups at call sites that
    want to distinguish network failures from HTTP status failures.
    """


class ClientValidationError(ClientError):
    """The wire payload failed Pydantic validation.

    Replaces bare ``pydantic.ValidationError`` bubble-ups at call
    sites that want to attribute the failure to the wire boundary.
    """


class ClientUnreachableError(ClientError):
    """Catch-all for ``ArrClient.ping`` swallow-all failures.

    Currently ``ping()`` collapses four distinct errors
    (``httpx.HTTPError``, ``httpx.InvalidURL``, ``ValueError``,
    ``ValidationError``) to ``None``.  This class gives callers a
    typed way to re-raise the unreachable-state, for example from
    the supervisor's reconnect loop.
    """


# Engine-layer errors (engine/*.py)


class EngineError(HoundarrError):
    """Any failure raised inside the search engine pipeline."""


class EngineDispatchError(EngineError):
    """A search dispatch (adapter.dispatch_search) raised.

    Replaces ``except Exception`` at ``engine/search_loop.py:400-420``
    and ``:477-500`` (release-timing-retry and normal dispatch paths).
    """


class EnginePoolFetchError(EngineError):
    """fetch_upgrade_pool raised while building the upgrade candidate pool.

    Replaces ``except Exception`` at ``engine/search_loop.py:576``.
    """


class EngineOffsetPersistError(EngineError):
    """Writing a ``*_page_offset`` or ``upgrade_*_offset`` back failed.

    Raised by the search loop's four offset writes.  Non-fatal (the next
    cycle retries); we log + continue.  A write skipped because the row
    no longer matches the cycle is not a failure and does not raise.
    """


class EngineQueueProbeError(EngineError):
    """The queue-backpressure probe (``get_queue_status``) failed."""


# Service-layer errors (services/*.py, routes/admin.py)


class ServiceError(HoundarrError):
    """Any failure raised inside a Houndarr service."""


class InstanceValidationError(ServiceError):
    """An instance config failed service-level validation.

    Distinct from the form-level validators in
    ``routes/settings/_helpers.py``; those run before the service is
    called.
    """

    @property
    def public_message(self) -> str:
        """Return the curated user-facing string safe to surface in HTTP responses.

        Every raise site in this codebase constructs the exception with
        a single literal string argument (e.g. ``raise
        InstanceValidationError("Invalid instance type.")``).  Reading
        ``args[0]`` returns that literal verbatim regardless of how
        many positional args were passed; ``str(exc)`` only matches
        ``args[0]`` for the single-arg case and otherwise coerces the
        whole tuple to ``repr(args)`` (e.g. ``"('a', 'b')"``).  Routes
        use this accessor so the guard banner shows the curated
        message even if a future raise site forgets the convention
        and passes multiple positional args.

        Returns:
            ``str(args[0])`` when the exception was constructed with
            at least one argument; the empty string otherwise.
        """
        if not self.args:
            return ""
        return str(self.args[0])


class CooldownStateError(ServiceError):
    """Cooldown state is inconsistent (e.g. negative days).

    Defensive: the service should never raise this today.  Keeping
    the class lets the service-wide ``except Exception`` guard narrow
    to a named subclass without losing coverage.
    """


class TimeWindowSpecError(ServiceError):
    """``allowed_time_window`` spec could not be parsed by the service.

    Mirrors ``parse_time_window`` raising ``ValueError``; wrapping
    into a typed service error lets callers distinguish it from
    other validation paths.
    """


# Route-layer errors (routes/*.py, auth.py)


class RouteError(HoundarrError):
    """Any failure raised inside a FastAPI route handler."""


class CsrfValidationError(RouteError):
    """CSRF validation failed for a mutating request."""


class AuthRejectedError(RouteError):
    """Authentication check rejected the current request."""


def describe_exception(exc: BaseException) -> str:
    """Return an exception's message, or its type name when it has none.

    ``httpx`` maps transport timeouts from a bare ``TimeoutError()``, so
    ``httpx.ReadTimeout`` and ``httpx.ConnectTimeout`` stringify to the
    empty string.  Interpolating one leaves a log line that stops at the
    colon, exactly when an operator needs to know whether the \\*arr timed
    out, refused the connection, or answered with something unparseable.

    A credential embedded in a URL is redacted, since the message is
    stored in ``search_log`` and rendered on the Logs page.  Messages
    carrying no such credential are returned byte-identical.
    """
    return redact_url_credentials(str(exc)) or type(exc).__name__


def failure_reason(exc: Exception) -> str:
    """Return one line saying why a request to an \\*arr failed.

    An ``httpx`` status error gives its status and path only.  A body
    that did not parse says so in plain words: its own message (a JSON
    parser position, or every field pydantic rejected) means nothing to
    an operator, and the body itself may hold whatever a proxy put there.
    Anything else gives the first line of :func:`describe_exception`.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code} from {exc.request.url.path}"
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return "answer was not JSON, such as a login page"
    if isinstance(exc, ValidationError):
        return "answer did not have the expected shape"
    lines = describe_exception(exc).splitlines()
    return next((line for line in lines if line.strip()), type(exc).__name__)
