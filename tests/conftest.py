"""Shared pytest fixtures for Houndarr tests."""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import tempfile
import time
from collections.abc import AsyncGenerator, Generator, Iterator
from pathlib import Path
from typing import Any

import aiosqlite
import httpx
import pytest
import pytest_asyncio
import respx
from aiosqlitepool import SQLiteConnectionPool
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from houndarr import database
from houndarr.auth import CSRF_COOKIE_NAME
from houndarr.config import AppSettings, bootstrap_settings
from houndarr.database import init_db, set_db_path

# ---------------------------------------------------------------------------
# Build-artefact fixture
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _ensure_css_bundle_for_tests() -> None:
    """Stub `app.built.css` so the lifespan preflight passes in tests.

    The real bundle is produced by `pnpm run build-css` (run by the
    Docker `css-build` stage) and is gitignored.  CI runs pytest
    against the checked-out source without the build step, so the
    file is absent.  The lifespan preflight added with #582 refuses
    to start without it, which would otherwise fail every TestClient
    fixture in the suite.

    Function-scoped on purpose: under ``pytest-xdist`` the workers each
    own their own session, and a session-scope teardown that deleted
    the stub raced with sibling workers still running tests, sporadically
    breaking unrelated TestClient fixtures.  No teardown here: the file
    is gitignored, the next CI run starts clean, and local dev runs that
    already produced the real bundle still see theirs.
    """
    from houndarr import app as app_module

    css_bundle = Path(app_module.__file__).parent / "static" / "css" / "app.built.css"
    if not css_bundle.is_file():
        css_bundle.write_text("/* pytest stub */\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Global speed fixture
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _zero_inter_search_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero the inter-search delay constant so tests run at full speed.

    The real delay exists to spread downstream indexer fan-out; tests do not
    hit live indexers, so 3-second waits between dispatched items would make
    the suite unusably slow.
    """
    import houndarr.engine.search_loop as _sl

    monkeypatch.setattr(_sl, "_INTER_SEARCH_DELAY_SECONDS", 0.0)


@pytest.fixture(autouse=True)
def _no_real_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Know no host name but this machine's.

    Saving an instance looks its host up and refuses it after a time limit,
    so a slow DNS server would fail every test that adds one.
    """
    real_lookup = socket.getaddrinfo

    def lookup(
        host: str | None,
        port: object,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        if host != "localhost":
            flags |= socket.AI_NUMERICHOST
        return real_lookup(host, port, family, type, proto, flags)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)


@pytest.fixture(autouse=True)
def _forget_chronological_walks() -> Iterator[None]:
    """Start every test with no held Chronological walk.

    Walks are kept per instance id in module state, and the engine, route
    and client tests all reuse ids from 1, so a walk one test leaves would
    make another test's cycle skip items.
    """
    from houndarr.engine.search_loop import forget_chronological_walks

    forget_chronological_walks()
    yield
    forget_chronological_walks()


@pytest.fixture(autouse=True)
def _disable_dashboard_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force the dashboard aggregate cache off in the default fixture.

    The legacy tests in ``tests/test_routes/test_status.py`` and
    sibling files seed ``search_log`` directly via SQL between
    ``/api/status`` calls; the production cache would serve the
    pre-seed snapshot back to the second call and break their
    assertions.  Setting ``ttl=0`` makes
    :func:`build_aggregate_cache` return ``None`` so every request
    hits the database, matching the v1.10.x behaviour the tests were
    written against.

    Cache-specific tests opt back in by re-monkeypatching
    ``DASHBOARD_CACHE_TTL_SECONDS`` to a non-zero value before
    constructing their own app, or by calling
    :func:`build_aggregate_cache(ttl_seconds=20)` directly.
    """
    import houndarr.services.metrics as _metrics

    monkeypatch.setattr(_metrics, "DASHBOARD_CACHE_TTL_SECONDS", 0)


class _OwnConnection:
    """Stand in for a pool, opening one connection per borrow and closing it after."""

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncGenerator[aiosqlite.Connection]:
        conn = await database._connection_factory()
        try:
            yield conn
        finally:
            await conn.close()


@pytest.fixture(autouse=True)
def _keep_each_pool_to_one_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give a test its own connections while the app it drives runs in another loop.

    ``TestClient`` runs the app in one event loop; ``asyncio.run`` and async
    tests use the database from another.  A pool's lock works in one loop
    only, so sharing it could raise ``bound to a different event loop`` or
    hang when one side had to wait for the other (issue #1047).
    """
    get_pool = database._get_or_create_pool
    owners: dict[SQLiteConnectionPool, asyncio.AbstractEventLoop] = {}

    def get_pool_of_this_loop() -> SQLiteConnectionPool | _OwnConnection:
        pool, loop = get_pool(), asyncio.get_running_loop()
        return pool if owners.setdefault(pool, loop) is loop else _OwnConnection()

    monkeypatch.setattr(database, "_get_or_create_pool", get_pool_of_this_loop)


@pytest.fixture()
def tmp_data_dir() -> Generator[str]:
    """Provide a temporary data directory for each test."""
    with tempfile.TemporaryDirectory() as d:
        yield d


@pytest_asyncio.fixture()
async def db(tmp_data_dir: str) -> AsyncGenerator[None]:
    """Initialize a fresh in-memory-style SQLite DB for each test.

    Also resets the auth-package caches so tests that request only
    ``db`` (not ``test_settings``) cannot see a ``_setup_complete`` /
    ``_serializer`` / ``_login_attempts`` state from a prior test.

    Yields, then closes any aiosqlite connection pools created against
    the temp file so the per-test ``tmp_data_dir`` cleanup can release
    the SQLite handle.  Without the close-on-exit step the pool would
    keep one or more aiosqlite reader threads alive until process exit
    and the OS would refuse to delete the temp directory on Windows
    runners.
    """
    from houndarr.auth import reset_auth_caches
    from houndarr.database import close_all_pools

    db_path = os.path.join(tmp_data_dir, "test.db")
    set_db_path(db_path)
    await init_db()
    reset_auth_caches()
    try:
        yield
    finally:
        await close_all_pools()


@pytest.fixture()
def test_settings(tmp_data_dir: str) -> AppSettings:
    """Return AppSettings pointing at tmp data dir."""
    settings = bootstrap_settings(data_dir=tmp_data_dir)
    # Reset every auth-package cache so each test starts clean.  Covers
    # the session serializer (re-keyed on next ``_get_serializer()``),
    # the setup-complete flag, and the in-memory rate-limit buckets.
    from houndarr.auth import reset_auth_caches

    reset_auth_caches()
    return settings


@pytest.fixture()
def app(test_settings: AppSettings) -> Generator[TestClient]:
    """Create a TestClient for the FastAPI app."""
    from houndarr.app import create_app

    application = create_app()
    with TestClient(application, raise_server_exceptions=True) as client:
        yield client


@pytest_asyncio.fixture()
async def async_client(
    test_settings: AppSettings,
) -> AsyncGenerator[AsyncClient]:
    """Async HTTPX client for testing async endpoints."""
    from houndarr.app import create_app

    application = create_app()
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        yield client


# ---------------------------------------------------------------------------
# Timezone helper
# ---------------------------------------------------------------------------


def _apply_libc_tz(value: str | None) -> None:
    """Point the C library at *value*, or at its default when ``None``."""
    if value is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = value
    if hasattr(time, "tzset"):
        time.tzset()


@contextlib.contextmanager
def libc_timezone(value: str | None) -> Generator[None]:
    """Set TZ for the duration of the block, restoring the C library after.

    monkeypatch.setenv is not enough on glibc, whose ``localtime_r`` keeps
    using the zone it parsed at first use until ``tzset`` runs.  A test that
    only sets the variable reads the host's real zone instead of the one it
    asked for, and passes on macOS and on UTC runners while failing anywhere
    else.  The restore needs the second ``tzset`` for the same reason.
    """
    previous = os.environ.get("TZ")
    _apply_libc_tz(value)
    try:
        yield
    finally:
        _apply_libc_tz(previous)


# ---------------------------------------------------------------------------
# CSRF helpers
# ---------------------------------------------------------------------------


def get_csrf_token(client: TestClient) -> str:
    """Extract the CSRF token from the client's cookie jar.

    After a successful login, the server sets a readable ``houndarr_csrf``
    cookie containing the per-session token.  Call this after logging in to
    obtain the token needed for mutating requests in tests.

    Args:
        client: An authenticated :class:`TestClient` with a live session.

    Returns:
        The CSRF token string (empty string if not found).
    """
    return client.cookies.get(CSRF_COOKIE_NAME) or ""


def csrf_headers(client: TestClient) -> dict[str, str]:
    """Return an ``X-CSRF-Token`` header dict for use in mutating requests.

    Convenience wrapper around :func:`get_csrf_token` for passing to the
    ``headers`` parameter of ``client.post`` / ``client.delete`` calls.

    Args:
        client: An authenticated :class:`TestClient` with a live session.

    Returns:
        Dict with the ``X-CSRF-Token`` header set to the current token.
    """
    return {"X-CSRF-Token": get_csrf_token(client)}


# ---------------------------------------------------------------------------
# *arr download-queue mock helpers (issue #765)
# ---------------------------------------------------------------------------

QUEUE_DETAILS_ROUTE = "queue_details"
QUEUE_DETAILS_PATTERN = r"/api/v[13]/queue/details"


def serve_download_queue(records: list[dict[str, Any]]) -> respx.Route:
    """Point the shared ``/queue/details`` route at *records* for one test.

    Reusing the route name replaces the autouse empty-queue route in place;
    a new route with a different pattern would never match because respx
    tries routes in registration order.
    """
    return respx.get(url__regex=QUEUE_DETAILS_PATTERN, name=QUEUE_DETAILS_ROUTE).mock(
        return_value=httpx.Response(200, json=records),
    )


def empty_download_queue() -> Iterator[None]:
    """Serve an empty *arr queue for the duration of one test.

    Body of the autouse fixtures in the engine and e2e conftests.  Any
    dispatching cycle fetches ``/queue/details``; without a route respx
    raises ``AllMockedAssertionError`` (an ``AssertionError``, not an
    ``httpx`` error), which the engine's fail-open catch does not cover.
    """
    serve_download_queue([])
    yield
    respx.routes.pop(QUEUE_DETAILS_ROUTE, None)
