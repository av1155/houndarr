"""Admin routes: bulk destructive operations behind Settings > Admin.

Three POST endpoints back the UI actions that live inside the ``Admin``
collapsible on the Settings page:

* ``/settings/admin/reset-instances``: revert every instance's policy
  columns back to :mod:`houndarr.config` defaults (preserves identity
  + snapshot counts).
* ``/settings/admin/clear-logs``: truncate the ``search_log`` table and
  leave a single audit row.
* ``/settings/admin/factory-reset``: wipe the database and master key
  back to first-run state. Requires typed-phrase + password (builtin)
  or typed-phrase + echoed proxy username (proxy mode).

All three are CSRF-protected and auth-gated by :mod:`houndarr.auth`'s
middleware, so no per-route guard is needed here.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response

from houndarr import __version__
from houndarr.auth import (
    CSRF_COOKIE_NAME,
    _client_ip,
    check_login_rate_limit,
    check_password,
    clear_login_attempts,
    clear_session,
    normalize_username,
    record_failed_login,
)
from houndarr.base_path import app_url
from houndarr.config import get_settings
from houndarr.deps import get_master_key
from houndarr.errors import ServiceError
from houndarr.routes._htmx import hx_redirect_response, swappable_error_response
from houndarr.routes._templates import get_templates
from houndarr.services.admin import (
    clear_all_search_logs,
    factory_reset,
    request_process_exit,
    reset_all_instance_policy,
)
from houndarr.services.instances import active_error_instance_ids, list_instances
from houndarr.services.metrics import invalidate_dashboard_cache

logger = logging.getLogger(__name__)

router = APIRouter()


def _flash_response(
    request: Request,
    *,
    tone: str,
    message: str,
    status_code: int = 200,
    template: str = "partials/admin/flash.html",
    extra_context: dict[str, Any] | None = None,
) -> HTMLResponse:
    """Render the small toast partial swapped into ``#admin-flash``.

    ``tone`` is ``"success"``, ``"danger"``, or ``"info"`` and maps to the
    existing alert palette in ``base.html``. Failures the panel should
    show use status ``422``, which the htmx-config meta in ``base.html``
    swaps, or ``429`` for the rate limit, which ``app.js`` swaps when
    :func:`~houndarr.routes._htmx.swappable_error_response` marks it.
    """
    csrf_token = request.cookies.get(CSRF_COOKIE_NAME, "")
    return get_templates().TemplateResponse(
        request=request,
        name=template,
        context={
            "tone": tone,
            "message": message,
            "csrf_token": csrf_token,
            "version": __version__,
            **(extra_context or {}),
        },
        status_code=status_code,
    )


# ---------------------------------------------------------------------------
# Reset all instance settings
# ---------------------------------------------------------------------------


@router.post("/settings/admin/reset-instances", response_class=HTMLResponse)
async def admin_reset_instances(
    request: Request,
    master_key: Annotated[bytes, Depends(get_master_key)],
) -> HTMLResponse:
    """Revert every instance's policy columns back to :mod:`config` defaults."""
    supervisor = getattr(request.app.state, "supervisor", None)
    try:
        count = await reset_all_instance_policy(master_key=master_key, supervisor=supervisor)
    except ServiceError:
        logger.exception("Policy reset failed; no instance was changed")
        return _flash_response(
            request,
            tone="danger",
            message=(
                "Policy reset failed, so no instance was changed. "
                "See the container logs for details."
            ),
            status_code=422,
        )

    invalidate_dashboard_cache(request.app.state)

    if count == 0:
        return _flash_response(
            request, tone="success", message="No instances configured: nothing to reset."
        )
    message = f"Policy settings reset to defaults for {count} instance{'s' if count != 1 else ''}."
    # The reset has committed, so a failed table refresh must not report the reset as failed.
    try:
        active_error_ids = await active_error_instance_ids()
        # This table replaces every row shown by then, so list the rows last.
        instances = await list_instances(master_key=master_key)
    except Exception:
        logger.exception("Policy reset applied; refreshing the instance table failed")
        instances = []
    if not instances:
        return _flash_response(request, tone="success", message=message)
    return _flash_response(
        request,
        tone="success",
        message=message,
        template="partials/admin/reset_flash.html",
        extra_context={"instances": instances, "active_error_ids": active_error_ids},
    )


# ---------------------------------------------------------------------------
# Clear all logs
# ---------------------------------------------------------------------------


@router.post("/settings/admin/clear-logs", response_class=HTMLResponse)
async def admin_clear_logs(request: Request) -> HTMLResponse:
    """Truncate ``search_log`` and leave a single audit breadcrumb."""
    try:
        removed = await clear_all_search_logs()
    except ServiceError:
        logger.exception("Clearing logs failed; no row was removed")
        return _flash_response(
            request,
            tone="danger",
            message=(
                "Clearing logs failed, so nothing was removed. See the container logs for details."
            ),
            status_code=422,
        )
    invalidate_dashboard_cache(request.app.state)
    if removed == 0:
        message = "Logs were already empty."
    else:
        message = f"Cleared {removed} log row{'s' if removed != 1 else ''}."
    return _flash_response(request, tone="success", message=message)


# ---------------------------------------------------------------------------
# Factory reset
# ---------------------------------------------------------------------------


_FACTORY_RESET_PHRASE = "RESET"


@router.post("/settings/admin/factory-reset")
async def admin_factory_reset(
    request: Request,
    confirm_phrase: Annotated[str, Form()] = "",
    current_password: Annotated[str, Form()] = "",
    confirm_username: Annotated[str, Form()] = "",
) -> Response:
    """Wipe the database and master key; return the client to setup."""
    settings = get_settings()
    is_proxy = settings.auth_mode == "proxy"

    if confirm_phrase.strip() != _FACTORY_RESET_PHRASE:
        return _flash_response(
            request,
            tone="danger",
            message=f"Type {_FACTORY_RESET_PHRASE} to confirm a factory reset.",
            status_code=422,
        )

    effective_user: str
    if is_proxy:
        proxy_user = getattr(request.state, "proxy_auth_user", None)
        if not proxy_user:
            # Defensive: middleware should have populated this for a request
            # that reached the endpoint. Treat as a CSRF/auth failure mode.
            return _flash_response(
                request,
                tone="danger",
                message="Houndarr got no username from your proxy. Reload the page and try again.",
                status_code=422,
            )
        # Bytes, because compare_digest takes text only when it is ASCII.
        if not hmac.compare_digest(
            normalize_username(confirm_username).encode(), normalize_username(proxy_user).encode()
        ):
            return _flash_response(
                request,
                tone="danger",
                message=f"Typed username does not match '{proxy_user}'.",
                status_code=422,
            )
        effective_user = proxy_user
    else:
        # Rate limit: factory reset is a destructive action. Share the IP-
        # scoped bucket with /login so a stolen session cannot brute-force
        # the admin password through this endpoint either.
        if not check_login_rate_limit(request):
            return swappable_error_response(
                _flash_response(
                    request,
                    tone="danger",
                    message="Too many attempts. Try again in a minute.",
                    status_code=429,
                )
            )
        if not current_password or not await check_password(current_password):
            record_failed_login(request)
            logger.warning(
                "Factory reset rejected: incorrect current_password from %s",
                _client_ip(request),
            )
            return _flash_response(
                request,
                tone="danger",
                message="Current password is incorrect.",
                status_code=422,
            )
        clear_login_attempts(request)
        effective_user = "admin"

    logger.warning(
        "Factory reset triggered by %r from %s (auth_mode=%s)",
        effective_user,
        _client_ip(request),
        settings.auth_mode,
    )

    redirect_target = app_url(request, "/" if is_proxy else "/setup")

    response = hx_redirect_response(Response(status_code=200), redirect_target)
    clear_session(response)

    try:
        await factory_reset(app=request.app, data_dir=settings.data_dir)
    except ServiceError:
        # Hybrid fallback: schedule a delayed process exit so this response
        # reaches the client before the container restarts. The orchestrator
        # brings Houndarr back up with a clean data_dir and the redirect
        # target is reachable again.  ServiceError covers every in-process
        # failure the service can surface (file-deletion, init_db, master-
        # key rotation, supervisor start, retention-loop respawn) because
        # factory_reset wraps unhandled exceptions at its public boundary.
        logger.exception("Factory reset: in-process path failed; scheduling process exit")

        async def _delayed_exit() -> None:
            # 1.5s gives the HX-Redirect response time to flush over slow
            # connections (mobile, tunnelled) before the container exits.
            await asyncio.sleep(1.5)
            request_process_exit()

        # Fire-and-forget: RUF006's "keep a reference" rule doesn't apply
        # to the hybrid fallback because the entire event loop dies inside
        # request_process_exit(). There is nothing to keep alive past the
        # os._exit() call.
        asyncio.create_task(_delayed_exit())

    return response
