"""The container log never prints an *arr URL's password or database statement values."""

from __future__ import annotations

import io
import logging
import logging.config
import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from click.testing import CliRunner
from fastapi.testclient import TestClient
from uvicorn.config import LOGGING_CONFIG

from houndarr.__main__ import cli
from houndarr.clients._wire_models import SystemStatus
from houndarr.clients.base import ArrClient
from houndarr.config import AppSettings
from houndarr.log_redaction import ROOT_LOG_FORMAT, RedactingFormatter, uvicorn_log_config
from tests.conftest import csrf_headers

URL = "http://user:hunter2@sonarr:8989/api/v3/series"
MASKED = "http://user:[secure]@sonarr:8989/api/v3/series"


def _record(msg: str, *args: object, exc: BaseException | None = None) -> logging.LogRecord:
    exc_info = (type(exc), exc, exc.__traceback__) if exc is not None else None
    return logging.LogRecord("httpx", logging.INFO, __file__, 1, msg, args, exc_info)


def test_formatter_masks_httpx_request_line() -> None:
    line = RedactingFormatter(ROOT_LOG_FORMAT).format(
        _record('HTTP Request: %s %s "%s %d %s"', "GET", URL, "HTTP/1.1", 401, "Unauthorized")
    )

    assert "hunter2" not in line
    assert MASKED in line


def test_formatter_masks_a_username_holding_an_at() -> None:
    url = "http://me@example.com:hunter2@sonarr:8989/api/v3/series"
    line = RedactingFormatter(ROOT_LOG_FORMAT).format(_record("HTTP Request: GET %s", url))

    assert "hunter2" not in line
    assert "http://me@example.com:[secure]@sonarr:8989/api/v3/series" in line


def test_formatter_masks_a_traceback() -> None:
    try:
        raise RuntimeError(f"Client error '401 Unauthorized' for url '{URL}'")
    except RuntimeError as exc:
        line = RedactingFormatter(ROOT_LOG_FORMAT).format(_record("cycle failed", exc=exc))

    assert "Traceback" in line
    assert "hunter2" not in line
    assert MASKED in line


@pytest.fixture()
def restore_logging() -> Iterator[None]:
    """Put back the handlers, levels and propagation ``dictConfig`` replaces."""
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "aiosqlite")
    loggers = [logging.getLogger(n) for n in names]
    saved = [(lg, lg.handlers[:], lg.level, lg.propagate) for lg in loggers]
    yield
    for logger, handlers, level, propagate in saved:
        logger.handlers[:] = handlers
        logger.setLevel(level)
        logger.propagate = propagate


@pytest.mark.usefixtures("restore_logging")
@pytest.mark.parametrize("logger_name", ["houndarr.engine.supervisor", "httpx", "uvicorn.error"])
def test_uvicorn_log_config_masks_every_handler(
    logger_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The root handler and uvicorn's own handler both mask, at the chosen level."""
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    logging.config.dictConfig(uvicorn_log_config("info"))

    logging.getLogger(logger_name).info("HTTP Request: GET %s", URL)
    logging.getLogger(logger_name).debug("below the level %s", URL)

    out = stream.getvalue()
    assert "hunter2" not in out
    assert f"HTTP Request: GET {MASKED}" in out
    assert "below the level" not in out


def test_uvicorn_log_config_leaves_uvicorns_default_untouched() -> None:
    before = repr(LOGGING_CONFIG)

    config = uvicorn_log_config("debug")

    assert repr(LOGGING_CONFIG) == before
    assert config["root"]["level"] == "DEBUG"
    assert set(config["formatters"]) >= {"default", "access"}


@pytest.fixture()
def uvicorn_kwargs(
    restore_logging: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> dict[str, Any]:
    """Stub the server and bootstrap under cli(); holds what cli() passed to ``uvicorn.run``."""
    captured: dict[str, Any] = {}

    def fake_run(app: str, **kwargs: Any) -> None:
        captured.update(kwargs, app=app)

    def fake_bootstrap(data_dir: str, **overrides: Any) -> tuple[AppSettings, Path, bytes]:
        return AppSettings(data_dir=data_dir, **overrides), tmp_path / "houndarr.db", b""

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setattr("houndarr.bootstrap.bootstrap_non_web", fake_bootstrap)
    monkeypatch.setattr(os, "environ", dict(os.environ))
    return captured


def test_dev_reload_child_logs_houndarr_debug(
    uvicorn_kwargs: dict[str, Any], tmp_path: Path
) -> None:
    """Under ``--dev`` only uvicorn configures the reload child's logging, from cli()'s config."""
    args = ["--data-dir", str(tmp_path), "--dev", "--log-level", "debug"]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    config = uvicorn.Config(**uvicorn_kwargs)
    assert config.should_reload
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.NOTSET)

    # What uvicorn's spawned reload child runs before serving.
    config.configure_logging()

    assert root.handlers
    assert logging.getLogger("houndarr.engine.supervisor").isEnabledFor(logging.DEBUG)
    assert logging.getLogger("aiosqlite").getEffectiveLevel() == logging.INFO


def test_cli_leaves_the_shutdown_enough_of_dockers_ten_seconds(
    uvicorn_kwargs: dict[str, Any], tmp_path: Path
) -> None:
    """Open requests get their time first, and the rest can take 5 seconds (#1054)."""
    result = CliRunner().invoke(cli, ["--data-dir", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert 0 < uvicorn_kwargs["timeout_graceful_shutdown"] < 10 - 5


@pytest.mark.parametrize(
    ("value", "warns"),
    [
        (None, False),
        ("", False),
        ("1", False),
        (" 1 ", False),
        ("2", True),
        ("0", True),
        ("two", True),
    ],
)
def test_cli_runs_one_worker_whatever_web_concurrency_says(
    value: str | None, warns: bool, uvicorn_kwargs: dict[str, Any], tmp_path: Path
) -> None:
    """uvicorn reads WEB_CONCURRENCY when cli() names no worker count (#991)."""
    os.environ.pop("WEB_CONCURRENCY", None)
    if value is not None:
        os.environ["WEB_CONCURRENCY"] = value

    result = CliRunner().invoke(cli, ["--data-dir", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert uvicorn_kwargs["workers"] == 1
    assert uvicorn.Config(**uvicorn_kwargs).workers == 1
    logged = [line for line in result.output.splitlines() if "WEB_CONCURRENCY" in line]
    warning = (
        f"WARNING:     WEB_CONCURRENCY={value} is ignored; Houndarr always runs a single worker"
    )
    assert logged == ([warning] if warns else [])


@pytest.mark.usefixtures("uvicorn_kwargs")
@pytest.mark.parametrize(("value", "used"), [(None, "32"), ("16", "16")])
def test_cli_leaves_room_for_the_port_beside_slow_name_lookups(
    value: str | None, used: str, tmp_path: Path
) -> None:
    """With libuv's default of 4, a silent DNS server kept the page away for 40 s (#1085)."""
    os.environ.pop("UV_THREADPOOL_SIZE", None)
    if value is not None:
        os.environ["UV_THREADPOOL_SIZE"] = value

    result = CliRunner().invoke(cli, ["--data-dir", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert os.environ["UV_THREADPOOL_SIZE"] == used


@pytest.mark.usefixtures("restore_logging")
@pytest.mark.parametrize(
    ("log_level", "expected"),
    [
        ("debug", logging.INFO),
        ("info", logging.INFO),
        ("warning", logging.WARNING),
        ("error", logging.ERROR),
    ],
)
def test_database_driver_stays_at_info_or_above(log_level: str, expected: int) -> None:
    logging.config.dictConfig(uvicorn_log_config(log_level))

    driver = logging.getLogger("aiosqlite")
    assert driver.getEffectiveLevel() == expected
    assert driver.propagate


class _RecordLevels(logging.Handler):
    """Collect the logger name and level of every record the root handlers see."""

    def __init__(self) -> None:
        super().__init__()
        self.seen: list[tuple[str, int]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.seen.append((record.name, record.levelno))


def _stored_values(db_path: Path) -> tuple[set[str], set[str]]:
    """Return the stored settings values long enough to be secrets, and the encrypted fields."""
    with closing(sqlite3.connect(db_path)) as conn:
        settings = {v for (v,) in conn.execute("SELECT value FROM settings") if len(v) >= 16}
        columns = [
            row[1]
            for row in conn.execute("PRAGMA table_info(instances)")
            if row[1].startswith("encrypted_")
        ]
        encrypted = {
            v for column in columns for (v,) in conn.execute(f"SELECT {column} FROM instances") if v
        }
    return settings, encrypted


async def _ping_ok(self: ArrClient) -> SystemStatus | None:
    return SystemStatus(app_name="Sonarr", version="4.0.0")


@pytest.mark.usefixtures("restore_logging")
def test_debug_log_holds_no_database_statement_values(
    app: TestClient, test_settings: AppSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Setup, a password change and an instance add and edit at debug level."""
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    monkeypatch.setattr(ArrClient, "ping", _ping_ok)
    logging.config.dictConfig(uvicorn_log_config("debug"))
    records = _RecordLevels()
    logging.getLogger().addHandler(records)
    settings_values: set[str] = set()
    encrypted_values: set[str] = set()

    def collect() -> None:
        found_settings, found_encrypted = _stored_values(test_settings.db_path)
        settings_values.update(found_settings)
        encrypted_values.update(found_encrypted)

    password = {"password": "ValidPass1!", "password_confirm": "ValidPass1!"}
    assert app.post("/setup", data={"username": "admin", **password}).status_code == 200
    login = {"username": "admin", "password": "ValidPass1!"}
    assert app.post("/login", data=login).status_code == 200
    collect()
    change = {
        "current_password": "ValidPass1!",
        "new_password": "BetterPass2!",
        "new_password_confirm": "BetterPass2!",
    }
    resp = app.post("/settings/account/password", data=change, headers=csrf_headers(app))
    assert resp.status_code == 200
    collect()
    form = {
        "name": "My Sonarr",
        "type": "sonarr",
        "url": "http://sonarr:8989",
        "api_key": "first-api-key",
        "sonarr_search_mode": "episode",
        "connection_verified": "true",
    }
    resp = app.post("/settings/instances", data=form, headers=csrf_headers(app))
    assert resp.status_code == 200
    collect()
    edited = {**form, "api_key": "second-api-key"}
    resp = app.post("/settings/instances/1", data=edited, headers=csrf_headers(app))
    assert resp.status_code == 200
    collect()
    sentinel = "debug sentinel"
    logging.getLogger("houndarr.app").debug(sentinel)

    out = stream.getvalue()
    leaked = sum(value in out for value in settings_values | encrypted_values)
    statement_lines = out.count("functools.partial")
    driver_debug = sum(
        1 for name, level in records.seen if name.startswith("aiosqlite") and level < logging.INFO
    )
    sentinel_lines = out.count(ROOT_LOG_FORMAT % {"levelname": "DEBUG", "message": sentinel})
    assert len(settings_values) >= 2, f"{len(settings_values)} stored settings values found"
    assert len(encrypted_values) >= 2, f"{len(encrypted_values)} encrypted instance fields found"
    assert leaked == 0, f"{leaked} stored values appear in the debug log"
    assert statement_lines == 0, f"{statement_lines} database statement lines in the debug log"
    assert driver_debug == 0, f"{driver_debug} database driver records below INFO"
    assert sentinel_lines == 1, f"{sentinel_lines} Houndarr DEBUG sentinel lines in the debug log"
