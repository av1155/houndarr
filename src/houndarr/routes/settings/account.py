"""Account routes under /settings/account/*.

Currently hosts only the admin password change endpoint; lives in its
own module so future account-scoped routes (signed-in-as preview,
proxy identity display) have a natural home without bloating instances.py.
"""

from __future__ import annotations

import logging
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from houndarr.auth import (
    PASSWORD_MAX_BYTES,
    _client_ip,
    check_login_rate_limit,
    check_password,
    clear_login_attempts,
    create_session,
    is_password_too_long,
    record_failed_login,
    rotate_session_secret,
    set_password,
)
from houndarr.base_path import app_url
from houndarr.routes._htmx import hx_refresh_response, is_hx_request, swappable_error_response
from houndarr.routes.settings._helpers import render_settings_page

router = APIRouter()

logger = logging.getLogger(__name__)


def _new_password_error(current: str, new: str, confirm: str) -> str | None:
    """Return why *new* can't replace the *current* password, or ``None``."""
    if len(new) < 8:
        return "New password must be at least 8 characters."
    if is_password_too_long(new):
        return (
            f"New password must be at most {PASSWORD_MAX_BYTES} characters. "
            "Accented letters and emoji count as more than one."
        )
    if new != confirm:
        return "New passwords do not match."
    if new == current:
        return "New password must be different from current password."
    return None


@router.post("/settings/account/password", response_class=HTMLResponse)
async def account_password_update(
    request: Request,
    current_password: Annotated[str, Form()],
    new_password: Annotated[str, Form()],
    new_password_confirm: Annotated[str, Form()],
) -> Response:
    """Update admin password from the settings page."""
    # Rate limit: the same IP-scoped bucket that guards /login, so a stolen
    # session cannot brute-force the current password through this endpoint.
    if not check_login_rate_limit(request):
        return swappable_error_response(
            await render_settings_page(
                request,
                status_code=429,
                account_error="Too many password attempts. Try again in a minute.",
            )
        )

    if not await check_password(current_password):
        record_failed_login(request)
        logger.warning(
            "Password change rejected: incorrect current_password from %s",
            _client_ip(request),
        )
        return await render_settings_page(
            request,
            status_code=422,
            account_error="Current password is incorrect.",
        )

    error = _new_password_error(current_password, new_password, new_password_confirm)
    if error is not None:
        return await render_settings_page(request, status_code=422, account_error=error)

    # Clear the failed-attempt bucket on a successful credential check
    # before the persistence step so a transient DB error in set_password
    # doesn't leave the counter inflated against the admin who just
    # entered the right password.
    clear_login_attempts(request)
    await set_password(new_password)
    # Rotate the session-signing secret so any previously issued cookie
    # (stolen or otherwise) stops validating. The current admin still
    # expects to stay signed in on the tab they made the change from, so
    # re-issue a session cookie on the outgoing response.
    await rotate_session_secret()
    response: Response
    if is_hx_request(request):
        response = await render_settings_page(
            request,
            account_success="Password updated successfully.",
        )
    else:
        # Without htmx nothing reads HX-Refresh below, and a page rendered
        # now would carry the old token: let the browser ask for a new one.
        response = RedirectResponse(app_url(request, "/settings"), status_code=303)
    await create_session(response)
    # Short-lived flash cookie the reloaded page reads and surfaces as a
    # toast.  Plain cookie (not httponly) because app.js is the only
    # consumer and it clears the cookie immediately after reading.
    # URL-encode the value so http.cookies.SimpleCookie does not wrap
    # the cookie in double quotes for spaces; the client decodes with
    # decodeURIComponent before rendering.
    response.set_cookie(
        "houndarr_flash",
        quote("Password updated successfully."),
        max_age=10,
        path="/",
        httponly=False,
        samesite="lax",
    )
    # The htmx body was rendered from the incoming (pre-rotation)
    # cookies, so every hidden csrf_token input and the body-level
    # hx-headers attribute stamped by app.js at initial page load are
    # stale relative to the cookies we just issued. Force a full reload so
    # HTMX re-stamps hx-headers from the fresh cookie and every form
    # renders with the new csrf_token; without this, the next mutating
    # HTMX request from the tab would 403 until the admin manually
    # refreshed.
    return hx_refresh_response(response)
