"""ASGI middleware that composes every auth seam.

Three dispatch buckets share the same middleware: API-key-only routes,
``_dispatch_builtin`` for session-cookie mode (the default), and
``_dispatch_proxy`` for reverse-proxy / SSO mode.  Each bucket delegates
trust, identity, and CSRF decisions to the appropriate seam submodule.

Helpers are called through their owning modules (for example
``proxy_auth._is_trusted_proxy(request)`` instead of a direct
``from .proxy_auth import _is_trusted_proxy`` binding) so tests that
monkeypatch the module attribute propagate the patch into the
middleware without also having to update the import site.
"""

from __future__ import annotations

import logging

from fastapi import Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

from houndarr.auth import houndarr_api_key as _houndarr_api_key
from houndarr.auth import proxy_auth as _proxy_auth
from houndarr.auth import rate_limit as _rate_limit
from houndarr.auth.csrf import _CSRF_PROTECTED_METHODS, validate_csrf
from houndarr.auth.session import CSRF_COOKIE_NAME, validate_session
from houndarr.auth.setup import is_setup_complete
from houndarr.base_path import app_url, route_path
from houndarr.config import get_settings
from houndarr.repositories import widget_api_key as _widget_api_key_repo
from houndarr.routes._htmx import hx_redirect_response, is_hx_request

logger = logging.getLogger(__name__)

_HEALTH_PATH = "/api/health"
_STATIC_PATH = "/static"

# Routes that don't require authentication, matched exactly; static files
# are public through _is_static_path.
_PUBLIC_PATHS = frozenset(
    [
        "/setup",
        "/login",
        _HEALTH_PATH,
    ]
)

_API_KEY_PATHS = frozenset(["/api/v1/widget"])

# Logout is a safe, destructive-free action (session invalidation only).
# We allow it without CSRF/session validation so stale legacy sessions
# can always be cleared after upgrades.
_LOGOUT_PATH = "/logout"


def _is_static_path(path: str) -> bool:
    """Return True for the static mount, bounded so ``/staticx`` stays protected."""
    return path == _STATIC_PATH or path.startswith(f"{_STATIC_PATH}/")


def _redirect_page(request: Request, path: str) -> Response:
    """Send the browser to *path*, also when htmx made the request.

    The browser follows a 302 before htmx sees it, and htmx would swap
    the page found there into the current one, so it gets ``HX-Redirect``
    instead.  A history restore keeps the 302: htmx ignores the header
    there and swaps the answer into the whole body.
    """
    url = app_url(request, path)
    if is_hx_request(request):
        empty = Response(status_code=204, headers={"Cache-Control": "no-store"})
        return hx_redirect_response(empty, url)
    return RedirectResponse(url=url, status_code=302)


class AuthMiddleware(BaseHTTPMiddleware):
    """Enforce authentication and CSRF protection on all non-public routes.

    Supports two mutually exclusive authentication modes:

    **Builtin mode** (default):
        Session-based authentication.  Redirects unauthenticated requests to
        ``/login`` (or ``/setup`` if first-run setup has not been completed).

    **Proxy mode** (``HOUNDARR_AUTH_MODE=proxy``):
        Delegates authentication to a reverse proxy.  Requests are
        authenticated by a trusted header from a trusted proxy IP.  Requests
        from untrusted IPs receive ``403``; requests from trusted proxies
        without the auth header receive ``401``.

    CSRF protection is enforced in both modes.  State-changing requests
    (POST, PUT, PATCH, DELETE) must carry a valid CSRF token in either the
    ``X-CSRF-Token`` header or the ``csrf_token`` form field.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        """Route each request to the proxy-auth or built-in auth path.

        Per-request dispatch keeps the middleware thin and lets each
        branch handle its own public-path and CSRF rules.
        """
        path = route_path(request)

        if path in _API_KEY_PATHS:
            return await self._dispatch_api_key(request, call_next)
        if _proxy_auth._is_proxy_auth_mode():
            return await self._dispatch_proxy(request, call_next, path)
        return await self._dispatch_builtin(request, call_next, path)

    # ------------------------------------------------------------------
    # API key auth path
    # ------------------------------------------------------------------

    async def _dispatch_api_key(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        """Require a valid Houndarr API key for external widget routes."""
        submitted = request.headers.get("X-Api-Key")
        stored = await _widget_api_key_repo.get()
        if (
            submitted is not None
            and stored is not None
            and _houndarr_api_key.verify_api_key(
                submitted,
                stored.hash,
            )
        ):
            _rate_limit.clear_widget_key_attempts(request)
            await _widget_api_key_repo.touch_last_used()
            return await call_next(request)

        if not _rate_limit.check_widget_key_rate_limit(request):
            return JSONResponse(
                {"detail": "Too many API key attempts."},
                status_code=429,
                headers={"Retry-After": "60"},
            )

        _rate_limit.record_failed_widget_key_attempt(request)
        return JSONResponse(
            {"detail": "Invalid API key."},
            status_code=401,
            headers={"WWW-Authenticate": "ApiKey"},
        )

    # ------------------------------------------------------------------
    # Builtin auth path
    # ------------------------------------------------------------------

    async def _dispatch_builtin(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
        path: str,
    ) -> Response:
        # Always allow logout so stale/broken sessions can be cleared
        if path == _LOGOUT_PATH and request.method == "POST":
            return await call_next(request)

        # Always allow public paths and static files
        if path in _PUBLIC_PATHS or _is_static_path(path):
            return await call_next(request)

        setup_done = await is_setup_complete()
        if not setup_done:
            return _redirect_page(request, "/setup")

        if not await validate_session(request):
            return _redirect_page(request, "/login")

        # CSRF check on state-changing methods
        if request.method in _CSRF_PROTECTED_METHODS and not await validate_csrf(request):
            logger.warning(
                "CSRF validation failed for %s %r from %s",
                request.method,
                path,
                _rate_limit._client_ip(request),
            )
            return HTMLResponse(
                content="<h1>403 Forbidden</h1><p>CSRF token invalid or missing.</p>",
                status_code=403,
            )

        return await call_next(request)

    # ------------------------------------------------------------------
    # Proxy auth path
    # ------------------------------------------------------------------

    async def _dispatch_proxy(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
        path: str,
    ) -> Response:
        # Health check and static assets remain public
        if path == _HEALTH_PATH or _is_static_path(path):
            return await call_next(request)

        # Setup, login, and logout serve no purpose in proxy mode
        if path in _proxy_auth._PROXY_DEAD_PATHS:
            return RedirectResponse(url=app_url(request, "/"), status_code=302)
        if path == _LOGOUT_PATH and request.method == "POST":
            logout_response = RedirectResponse(url=app_url(request, "/"), status_code=302)
            logout_response.delete_cookie(CSRF_COOKIE_NAME)
            return logout_response

        # --- IP trust gate ---
        if not _proxy_auth._is_trusted_proxy(request):
            direct_ip = request.client.host if request.client else "unknown"
            logger.warning(
                "Proxy auth: blocked request from untrusted IP %s to %r. "
                "If this is your proxy, add it to HOUNDARR_TRUSTED_PROXIES.",
                direct_ip,
                path,
            )
            return HTMLResponse(
                content=(
                    "<h1>403 Forbidden</h1>"
                    "<p>Houndarr only lets you in through your sign-in proxy. "
                    "If you came through it, its IP address may be missing from "
                    "HOUNDARR_TRUSTED_PROXIES. The container log shows which address "
                    "was refused.</p>"
                ),
                status_code=403,
            )

        # --- Auth header gate ---
        username = _proxy_auth._extract_proxy_username(request)
        if username is None:
            direct_ip = request.client.host if request.client else "unknown"
            logger.warning(
                "Proxy auth: missing header '%s' from trusted proxy %s for %r",
                get_settings().auth_proxy_header,
                direct_ip,
                path,
            )
            return HTMLResponse(
                content=(
                    "<h1>401 Unauthorized</h1>"
                    "<p>Authentication header missing. "
                    "Check your reverse proxy configuration.</p>"
                ),
                status_code=401,
            )

        # Authenticated: store username on request state for downstream use
        request.state.proxy_auth_user = username

        # CSRF check on state-changing methods
        if request.method in _CSRF_PROTECTED_METHODS and not await _proxy_auth._validate_proxy_csrf(
            request
        ):
            logger.warning(
                "CSRF validation failed (proxy mode) for %s %r from user %r",
                request.method,
                path,
                username,
            )
            return HTMLResponse(
                content="<h1>403 Forbidden</h1><p>CSRF token invalid or missing.</p>",
                status_code=403,
            )

        response = await call_next(request)

        # Ensure the CSRF cookie exists on every authenticated response
        _proxy_auth._ensure_proxy_csrf_cookie(request, response)

        return response
