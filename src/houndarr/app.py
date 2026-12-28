"""FastAPI application factory with lifespan, middleware, and route registration."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from houndarr import __version__
from houndarr.auth import AuthMiddleware, periodic_rate_limit_sweep
from houndarr.base_path import BasePathMiddleware
from houndarr.cache_headers import CacheControlMiddleware
from houndarr.config import get_settings, unresolved_timezone
from houndarr.crypto import ensure_master_key
from houndarr.database import (
    close_all_pools,
    get_db,
    init_db_migrations,
    init_db_schema,
    set_db_path,
)
from houndarr.engine.supervisor import Supervisor
from houndarr.repositories.search_log import purge_old_logs
from houndarr.routes._htmx import is_hx_request
from houndarr.services.instances import list_instances
from houndarr.services.metrics import build_aggregate_cache

logger = logging.getLogger(__name__)

# Forms are the largest requests Houndarr reads, and the largest one is about 5 KB.
_MAX_BODY_BYTES = 1024 * 1024

_LOG_RETENTION_INTERVAL_SECONDS = 24 * 60 * 60


async def _periodic_log_retention(retention_days: int) -> None:
    """Periodically purge old search_log rows during app uptime.

    The supervisor task fires once every 24 hours and respects
    ``log_retention_days`` from :class:`AppSettings`.  When the value is
    ``0`` the lifespan never spawns this task (see :func:`_lifespan`).
    """
    while True:
        await asyncio.sleep(_LOG_RETENTION_INTERVAL_SECONDS)
        try:
            purged = await purge_old_logs(retention_days)
            if purged > 0:
                logger.info(
                    "Periodic retention purged %d search_log rows older than %d days",
                    purged,
                    retention_days,
                )
            # Refresh sqlite_stat1 so the planner reflects the post-purge
            # row counts; otherwise dashboard aggregations could regress
            # to a stale plan after a large delete (issue #586).
            async with get_db() as conn:
                await conn.execute("PRAGMA optimize")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Periodic log retention task failed")


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Application lifespan: initialize DB on startup, clean up on shutdown."""
    settings = get_settings()

    # Runs before the fatal checks below so the operator still sees it on a
    # failed boot.  A TZ the C library cannot load leaves local time on UTC,
    # which only the allowed search window reads, and it does so silently.
    bad_tz = unresolved_timezone(os.environ.get("TZ"))
    if bad_tz is not None:
        logger.warning(
            "TZ=%s is not a timezone Houndarr can load; using UTC instead. "
            "Allowed Search Window times will be UTC until TZ names a zone "
            "this install has, such as America/New_York.",
            bad_tz,
        )

    # Defense-in-depth: validate auth config even if __main__ already did.
    # Covers cases where create_app() is called directly (tests, ASGI server).
    auth_errors = settings.validate_auth_config()
    if auth_errors:
        for err in auth_errors:
            logger.critical("Configuration error: %s", err)
        msg = "Invalid auth configuration; see log for details"
        raise RuntimeError(msg)

    # The compiled CSS bundle is produced by the css-build Docker stage
    # (or by `pnpm run build-css` for a from-source install) and is
    # gitignored.  Without it every page renders unstyled and the only
    # signal is a 404 on /static/css/app.built.css, which is what
    # silently broke from-source installs after #481 in v1.10.0.  Fail
    # fast at startup with an actionable message instead.
    css_bundle = Path(__file__).parent / "static" / "css" / "app.built.css"
    if not css_bundle.is_file():
        logger.critical(
            "Compiled CSS bundle not found at %s. Run "
            "`corepack enable && pnpm install --frozen-lockfile && "
            "pnpm run build-css` from the project root before starting "
            "Houndarr, or use the official Docker image which builds "
            "it automatically. See "
            "docs/guides/installation/from-source.md.",
            css_bundle,
        )
        msg = "Compiled CSS bundle missing; refusing to start"
        raise RuntimeError(msg)

    # Ensure data directory exists
    Path(settings.data_dir).mkdir(parents=True, exist_ok=True)

    # Load (or generate) the master encryption key and store on app state
    app.state.master_key = ensure_master_key(settings.data_dir)
    logger.info("Master key loaded from %s", settings.master_key_path)

    # Configure and initialize the database.  Retention runs between the
    # schema DDL and the migration sweep so the v14 cooldown back-fill
    # doesn't grind through 30+ days of unused rows on Kubernetes pods
    # whose liveness probe would otherwise kill the process before any
    # request lands (issue #586).
    set_db_path(str(settings.db_path))
    # Everything below runs under the finally: one open connection keeps the
    # process alive after a failed startup.
    try:
        await init_db_schema()

        retention_days = settings.log_retention_days
        if retention_days > 0:
            purged = await purge_old_logs(retention_days)
            if purged > 0:
                logger.info("Purged %d search_log rows older than %d days", purged, retention_days)
        else:
            logger.info("Search log retention disabled (HOUNDARR_LOG_RETENTION_DAYS=0)")

        await init_db_migrations()
        logger.info("Database ready at %s", settings.db_path)

        instances = await list_instances(master_key=app.state.master_key)
        if not instances:
            logger.warning("No instances configured. Visit the Settings page to add an instance.")
        unreadable = [repr(i.core.name) for i in instances if i.core.api_key_unreadable]
        if unreadable:
            logger.warning(
                "%d instance API key(s) cannot be decrypted with %s: %s. Those instances "
                "do not search until you put the original key file back at that path and "
                "restart, or enter each API key again under Settings > Instances > Edit.",
                len(unreadable),
                settings.master_key_path,
                ", ".join(unreadable),
            )

        # Build the dashboard aggregate cache before the supervisor starts.
        # Order matters: as soon as ``supervisor.start()`` returns, a
        # background cycle can write to ``search_log`` and a request can
        # land on ``/api/status``.  Attaching the cache first guarantees
        # the route's ``getattr(app.state, 'aggregate_cache', None)`` lookup
        # never sees ``None`` after lifespan completion, so the very first
        # post-startup request still benefits from caching.  async-lru
        # clears a cache whenever a different event loop calls it, so the
        # cache lives per-app instead of as a module global: one app per
        # event loop in production, one app per test in pytest-asyncio
        # function scope.
        app.state.aggregate_cache = build_aggregate_cache()

        # Published before start() so the finally also stops a partial start.
        supervisor = Supervisor(master_key=app.state.master_key)
        app.state.supervisor = supervisor
        await supervisor.start()

        if retention_days > 0:
            app.state.retention_task = asyncio.create_task(
                _periodic_log_retention(retention_days), name="log-retention-loop"
            )
        else:
            app.state.retention_task = None

        # Rate-limit buckets need active eviction in addition to the lazy
        # clean-up `_check_rate_limit` does on read: scanners that hit
        # /login once per source IP and never return otherwise leave one
        # entry per IP behind for the lifetime of the process (issue #632).
        app.state.rate_limit_sweep_task = asyncio.create_task(
            periodic_rate_limit_sweep(), name="rate-limit-sweep-loop"
        )

        # A second Ctrl-C makes uvicorn skip the lifespan shutdown, so the event
        # loop cancels the lifespan here at exit; a raised cancel is logged by
        # Starlette and uvicorn as an ERROR traceback (#942).
        with suppress(asyncio.CancelledError):
            yield  # Application runs here

        logger.info("Houndarr shutting down")
    finally:
        try:
            await _stop_background_work(app)
        except Exception:
            logger.exception("Error stopping background work")
        finally:
            await close_all_pools()


async def _stop_background_work(app: FastAPI) -> None:
    """Stop the background work on ``app.state``, which a factory reset replaces."""
    for name in ("retention_task", "rate_limit_sweep_task"):
        task = getattr(app.state, name, None)
        if task is not None and not task.done():
            task.cancel()
            # wait(), unlike suppress(), lets a cancel of this caller propagate.
            await asyncio.wait({task})
    supervisor = getattr(app.state, "supervisor", None)
    if isinstance(supervisor, Supervisor):
        await supervisor.stop()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()

    app = FastAPI(
        title="Houndarr",
        description=(
            "A focused, self-hosted companion for Radarr, Sonarr, Lidarr, Readarr, and Whisparr."
        ),
        version=__version__,
        docs_url="/api/docs" if settings.dev else None,
        redoc_url=None,
        lifespan=_lifespan,
        max_body_size=_MAX_BODY_BYTES,
    )

    # -----------------------------------------------------------------------
    # Static files
    # -----------------------------------------------------------------------
    static_dir = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    # -----------------------------------------------------------------------
    # Exception handlers
    # -----------------------------------------------------------------------
    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> HTMLResponse | JSONResponse:
        """Return a harmless HTML body (never JSON) for HTMX-initiated
        validation errors.

        Base.html opts 422 into the HTMX swap so server-emitted error
        snippets actually render.  FastAPI's default 422 body is JSON
        (``{"detail": [...]}``), which would render as literal text
        inside whatever slot the form targets.  For HTMX requests we
        ship an empty body with ``HX-Reswap: none`` so the swap is
        suppressed (same visible behaviour as before the config flip)
        and log the validation detail server-side for the operator.

        Non-HTMX clients keep FastAPI's default JSON response so API
        consumers and tests are unaffected.
        """
        if is_hx_request(request):
            logger.warning(
                "HTMX validation error on %s %r: %s",
                request.method,
                request.url.path,
                exc.errors(),
            )
            return HTMLResponse(
                content="",
                status_code=422,
                headers={"HX-Reswap": "none"},
            )
        return await request_validation_exception_handler(request, exc)

    # -----------------------------------------------------------------------
    # Middleware (order matters: outermost = first to receive request)
    # -----------------------------------------------------------------------
    # CacheControlMiddleware runs outside auth so its headers land on every
    # response, including AuthMiddleware redirects and error pages.
    # BasePathMiddleware is outermost so every layer sees the normalised path.
    app.add_middleware(AuthMiddleware)
    app.add_middleware(CacheControlMiddleware)
    app.add_middleware(BasePathMiddleware, base_path=settings.url_base)

    # -----------------------------------------------------------------------
    # Routes
    # -----------------------------------------------------------------------
    from houndarr.routes.admin import router as admin_router
    from houndarr.routes.api.logs import router as logs_router
    from houndarr.routes.api.status import router as status_router
    from houndarr.routes.api.widget import router as widget_router
    from houndarr.routes.changelog import router as changelog_router
    from houndarr.routes.health import router as health_router
    from houndarr.routes.pages import router as pages_router
    from houndarr.routes.settings import router as settings_router
    from houndarr.routes.update_check import router as update_check_router

    app.include_router(health_router)
    app.include_router(status_router)
    app.include_router(logs_router)
    app.include_router(widget_router)
    app.include_router(pages_router)
    app.include_router(settings_router)
    app.include_router(changelog_router)
    app.include_router(admin_router)
    app.include_router(update_check_router)

    return app
