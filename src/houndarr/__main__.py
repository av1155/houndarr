"""Entry point: python -m houndarr."""

from __future__ import annotations

import sys

# Mirrors ``pyproject.toml``'s ``requires-python``.  Tuple form lets
# ``sys.version_info[:2] < _REQUIRED_PYTHON`` stay a plain tuple
# comparison without parse-time string surgery.
_REQUIRED_PYTHON: tuple[int, int] = (3, 13)


def _check_python_version(version_info: tuple[int, int] | None = None) -> None:
    """Refuse to start on a Python older than :data:`_REQUIRED_PYTHON`.

    Writes a short stderr message naming the version requirement and a
    handful of common installer paths, then exits with code 2.  The
    package metadata gate in ``pyproject.toml`` handles the normal
    install path; this function is the safety net for forced-install
    or stale-venv scenarios where the import below would otherwise
    crash with a bare ``SyntaxError`` from a 3.13-only feature with no
    context for the operator.

    Args:
        version_info: Optional ``(major, minor)`` tuple, used by tests
            to inject a synthetic Python version.  Defaults to
            ``sys.version_info[:2]`` for the real runtime path.

    Raises:
        SystemExit: Code 2 when the running interpreter is older than
            :data:`_REQUIRED_PYTHON`.
    """
    actual = version_info if version_info is not None else sys.version_info[:2]
    if actual < _REQUIRED_PYTHON:
        required = ".".join(str(p) for p in _REQUIRED_PYTHON)
        running = ".".join(str(p) for p in actual)
        sys.stderr.write(
            f"Houndarr requires Python {required} or newer; running Python {running}.\n"
            f"Install a newer Python (`uv python install 3.13`, `pyenv install 3.13`, "
            f"or your distro's `python3.13` package) and re-run.\n"
        )
        raise SystemExit(2)


_check_python_version()

import os  # noqa: E402
import signal  # noqa: E402

import click  # noqa: E402

from houndarr import __version__  # noqa: E402


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, "-V", "--version", prog_name="houndarr")
@click.option(
    "--data-dir",
    default="/data",
    show_default=True,
    envvar="HOUNDARR_DATA_DIR",
    help="Directory for persistent data (SQLite DB and master key).",
)
@click.option(
    "--host",
    default="0.0.0.0",
    show_default=True,
    envvar="HOUNDARR_HOST",
    help="Host address to bind the web server to.",
)
@click.option(
    "--port",
    default=8877,
    show_default=True,
    envvar="HOUNDARR_PORT",
    type=int,
    help="Port to bind the web server to.",
)
@click.option(
    "--dev",
    is_flag=True,
    default=False,
    help="Run in development mode with auto-reload.",
)
@click.option(
    "--log-level",
    default="info",
    show_default=True,
    type=click.Choice(["debug", "info", "warning", "error"], case_sensitive=False),
    envvar="HOUNDARR_LOG_LEVEL",
    help="Log level for the web server.",
)
@click.option(
    "--secure-cookies",
    is_flag=True,
    default=False,
    envvar="HOUNDARR_SECURE_COOKIES",
    help=(
        "Set the Secure flag on session cookies. "
        "Enable when serving Houndarr over HTTPS via a reverse proxy."
    ),
)
@click.option(
    "--cookie-samesite",
    default="lax",
    show_default=True,
    type=click.Choice(["lax", "strict"], case_sensitive=False),
    envvar="HOUNDARR_COOKIE_SAMESITE",
    help=(
        "SameSite attribute for session and CSRF cookies. "
        "'lax' (default) allows cookies on top-level navigations from "
        "external links (e.g. dashboard apps). 'strict' withholds cookies "
        "on all cross-site requests."
    ),
)
@click.option(
    "--trusted-proxies",
    default="",
    show_default=False,
    envvar="HOUNDARR_TRUSTED_PROXIES",
    help=(
        "Comma-separated list of trusted reverse-proxy IP addresses or "
        "CIDR subnets.  When set, X-Forwarded-For is honoured for "
        "client-IP detection (used for login rate limiting).  "
        "Example: '10.0.0.1,172.18.0.5'."
    ),
)
@click.option(
    "--auth-mode",
    default="builtin",
    show_default=True,
    type=click.Choice(["builtin", "proxy"], case_sensitive=False),
    envvar="HOUNDARR_AUTH_MODE",
    help=(
        "Authentication mode.  'builtin' uses local session-based auth.  "
        "'proxy' delegates authentication to a reverse proxy via a trusted "
        "header (requires --auth-proxy-header and --trusted-proxies)."
    ),
)
@click.option(
    "--auth-proxy-header",
    default="",
    show_default=False,
    envvar="HOUNDARR_AUTH_PROXY_HEADER",
    help=(
        "HTTP header carrying the authenticated username from the reverse "
        "proxy.  Required when --auth-mode=proxy.  "
        "Common values: 'Remote-User' (Authelia), 'X-authentik-username' "
        "(Authentik), 'X-Auth-Request-User' (oauth2-proxy)."
    ),
)
@click.option(
    "--log-retention-days",
    default="",
    show_default=False,
    envvar="HOUNDARR_LOG_RETENTION_DAYS",
    help=(
        "Number of days of search log rows to keep during the daily "
        "retention sweep.  '0' disables automatic purges; '7' to '365' "
        "overrides the default of 30 days.  Operators on small storage "
        "lower this to keep the dashboard responsive on long-lived "
        "instances; large libraries can extend it.  See issue #586."
    ),
)
@click.option(
    "--url-base",
    default="",
    show_default=False,
    envvar="HOUNDARR_URL_BASE",
    help=(
        "URL path prefix when a reverse proxy serves Houndarr under a "
        "sub-path, e.g. '/houndarr'.  Leave empty to serve from the root."
    ),
)
def cli(
    data_dir: str,
    host: str,
    port: int,
    dev: bool,
    log_level: str,
    secure_cookies: bool,
    cookie_samesite: str,
    trusted_proxies: str,
    auth_mode: str,
    auth_proxy_header: str,
    log_retention_days: str,
    url_base: str,
) -> None:
    """Houndarr: search for missing media in your *arr stack, politely.

    A focused self-hosted companion that automatically triggers searches for
    missing and cutoff-unmet media in controlled batches, keeping your
    indexers happy.
    """
    import logging.config

    import uvicorn

    from houndarr.bootstrap import bootstrap_non_web
    from houndarr.config import _parse_log_retention_days, _parse_samesite, _parse_url_base
    from houndarr.crypto import MasterKeyError
    from houndarr.log_redaction import uvicorn_log_config

    # Configure the root logger so that application loggers (houndarr.*)
    # respect --log-level.  Without this, only uvicorn's own loggers are
    # configured and all houndarr.* INFO messages are silently dropped
    # (Python's root logger defaults to WARNING).
    logging.config.dictConfig(uvicorn_log_config(log_level))

    # Shared non-web bootstrap: pin AppSettings with CLI overrides, ensure
    # the data dir, load the Fernet master key, and run init_db. The
    # FastAPI lifespan re-runs the same idempotent primitives once uvicorn
    # spawns (or reloads) the ASGI child, so running them here is safe.
    try:
        settings, _db_path, _master_key = bootstrap_non_web(
            data_dir=data_dir,
            host=host,
            port=port,
            dev=dev,
            log_level=log_level.lower(),
            secure_cookies=secure_cookies,
            cookie_samesite=_parse_samesite(cookie_samesite),
            trusted_proxies=trusted_proxies,
            auth_mode=auth_mode.lower(),
            auth_proxy_header=auth_proxy_header,
            log_retention_days=_parse_log_retention_days(log_retention_days),
            url_base=_parse_url_base(url_base),
        )
    except MasterKeyError as exc:
        logging.critical("%s", exc)
        raise SystemExit(1) from None

    # Validate authentication configuration before starting
    auth_errors = settings.validate_auth_config()
    if auth_errors:
        for err in auth_errors:
            logging.critical("Configuration error: %s", err)
        raise SystemExit(1)

    if settings.auth_mode == "proxy":
        logging.info("Auth mode: proxy (trusted proxies configured)")
    else:
        logging.info("Auth mode: builtin")
    if settings.url_base:
        logging.info("URL base: %s", settings.url_base)

    web_concurrency = os.environ.get("WEB_CONCURRENCY", "").strip()
    if web_concurrency not in ("", "1"):
        logging.warning(
            "WEB_CONCURRENCY=%s is ignored; Houndarr always runs a single worker", web_concurrency
        )

    # Propagate the remaining resolved CLI values to env vars so that
    # uvicorn's reload child process (which reimports modules fresh,
    # losing _runtime_settings) gets the correct values from
    # get_settings()'s env-var fallback. bootstrap_non_web already
    # exports HOUNDARR_DATA_DIR.
    os.environ["HOUNDARR_DEV"] = "1" if dev else ""
    os.environ["HOUNDARR_LOG_LEVEL"] = log_level.lower()
    os.environ["HOUNDARR_SECURE_COOKIES"] = "1" if secure_cookies else ""
    os.environ["HOUNDARR_COOKIE_SAMESITE"] = cookie_samesite.lower()
    os.environ["HOUNDARR_TRUSTED_PROXIES"] = trusted_proxies
    os.environ["HOUNDARR_AUTH_MODE"] = auth_mode.lower()
    os.environ["HOUNDARR_AUTH_PROXY_HEADER"] = auth_proxy_header
    os.environ["HOUNDARR_LOG_RETENTION_DAYS"] = log_retention_days
    os.environ["HOUNDARR_URL_BASE"] = url_base

    # In --dev, narrow the WatchFiles reload watcher to the running
    # Python source.  The default watches the whole cwd, which on macOS
    # FSEvents drains slowly on Ctrl-C when the repo has high event
    # volume (test edits, ruff/mypy hook writes, __pycache__, .venv
    # churn).  Restricting the scope cuts the event volume to just the
    # source the server actually loads and lets the reloader exit
    # cleanly.  Templates auto-reload through Jinja2's own env-level
    # ``auto_reload``; static CSS/JS load per request, so neither
    # needs server-restart coverage.
    reload_dirs = ["src/houndarr"] if dev else None

    # uvloop looks up even 0.0.0.0 in libuv's thread pool, whose 4 threads run two
    # lookups at a time.  Instances whose DNS server is silent would fill it first,
    # and the port would open only after their lookups gave up.
    os.environ.setdefault("UV_THREADPOOL_SIZE", "32")
    uvicorn.run(
        "houndarr.app:create_app",
        factory=True,
        host=host,
        port=port,
        # Every worker runs the lifespan, so a second one would search each
        # instance twice.  Naming the count stops uvicorn reading WEB_CONCURRENCY.
        workers=1,
        # Without a limit one open request holds the stop until docker kills the
        # container after 10 s.  The rest of the shutdown can take 5 s of those.
        timeout_graceful_shutdown=3,
        # uvicorn would believe X-Forwarded-For from 127.0.0.1, whatever
        # HOUNDARR_TRUSTED_PROXIES says, and hide the proxy's own address.
        proxy_headers=False,
        reload=dev,
        reload_dirs=reload_dirs,
        log_config=uvicorn_log_config(log_level),
        log_level=log_level.lower(),
        access_log=dev,
    )


def _end_at_once(_signum: int, _frame: object) -> None:
    """End process 1 of a container on SIGTERM.

    uvicorn repeats the signal after a complete shutdown.  Linux ignores it for
    process 1 when nothing handles it, and the event loop then waits for every
    open name lookup before it closes.
    """
    os._exit(0)


if __name__ == "__main__":
    # Any other process dies of the signal, also while the event loop closes,
    # when Python can't run a handler.
    if os.getpid() == 1:
        signal.signal(signal.SIGTERM, _end_at_once)
    cli()
