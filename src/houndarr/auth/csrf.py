"""CSRF validation for the built-in-auth middleware path.

Double-submit style: the session cookie carries a signed CSRF token
(see :mod:`houndarr.auth.session`); HTMX (or a plain form submission)
must echo the same token back via ``X-CSRF-Token`` or the
``csrf_token`` form field.  This module owns the comparison.

Proxy-auth mode uses a different shape (cookie + header double-submit,
no session cookie) and lives in :mod:`houndarr.auth.proxy_auth`.
"""

from __future__ import annotations

from hmac import compare_digest

from fastapi import Request

from houndarr.auth.session import get_session_csrf_token

__all__ = ["_CSRF_PROTECTED_METHODS", "submits_csrf_token", "validate_csrf"]

# HTTP methods that mutate state and require CSRF protection.
_CSRF_PROTECTED_METHODS = frozenset(["POST", "PUT", "PATCH", "DELETE"])


def _is_body_too_large(exc: Exception) -> bool:
    """Return True for the error of the size limit, which has a 413 of its own.

    The middlewares around this one read the body in tasks, so it can come
    inside an exception group.
    """
    group = ExceptionGroup("", [exc])
    return group.subgroup(lambda e: getattr(e, "status_code", None) == 413) is not None


async def submits_csrf_token(request: Request, expected: str) -> bool:
    """Return True if the request submits *expected* as its CSRF token.

    Reads the ``X-CSRF-Token`` header first (HTMX), then the
    ``csrf_token`` form field.  A body over the size limit raises.
    """
    submitted: object = request.headers.get("X-CSRF-Token")
    if not submitted:
        try:
            # The middleware hands the route a body only if body() read it;
            # after form() alone the route would get an empty form.
            await request.body()
            async with request.form() as form:
                submitted = form.get("csrf_token")
        except Exception as exc:
            if _is_body_too_large(exc):
                raise
            return False

    # compare_digest takes text only when it is ASCII, so compare bytes.
    return isinstance(submitted, str) and compare_digest(submitted.encode(), expected.encode())


async def validate_csrf(request: Request) -> bool:
    """Return True if the request carries a valid CSRF token.

    Accepts the token from either:
    - ``X-CSRF-Token`` request header (HTMX sends this when configured via
      ``hx-headers``), or
    - ``csrf_token`` form field (plain HTML form submissions).

    The token is compared against the one embedded in the signed session
    cookie using a constant-time comparison to prevent timing attacks.

    Args:
        request: The incoming HTTP request.

    Returns:
        ``True`` if the CSRF token is present and valid; ``False`` otherwise.
    """
    expected = await get_session_csrf_token(request)
    if not expected:
        return False
    return await submits_csrf_token(request, expected)
