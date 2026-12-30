"""Houndarr exits when startup fails or shutdown is cut short (#915).

Each aiosqlite connection runs a non-daemon worker thread that the
interpreter joins at exit, so one connection left open keeps the process
alive after uvicorn or the CLI has given up.
"""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import closing, suppress
from pathlib import Path
from typing import IO, Any

import aiosqlite
import pytest
import pytest_asyncio
from aiosqlitepool.connection import PoolConnection
from cryptography.fernet import Fernet
from fastapi import FastAPI

from houndarr import app as app_module
from houndarr import database
from houndarr.bootstrap import bootstrap_non_web
from houndarr.config import AppSettings
from houndarr.crypto import MasterKeyError, encrypt, ensure_master_key
from houndarr.database import close_all_pools, close_database, get_db, init_db, set_db_path
from houndarr.engine import supervisor as supervisor_module
from houndarr.engine.supervisor import Supervisor
from houndarr.errors import ServiceError
from houndarr.services.admin import factory_reset

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SUPERVISOR_TASK_PREFIXES = ("search-loop-", "snapshot-")


@pytest_asyncio.fixture()
async def opened(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[list[aiosqlite.Connection]]:
    """Record every aiosqlite connection the test opens."""
    connections: list[aiosqlite.Connection] = []
    real_connect = aiosqlite.connect

    def recording_connect(*args: Any, **kwargs: Any) -> aiosqlite.Connection:
        conn = real_connect(*args, **kwargs)
        connections.append(conn)
        return conn

    monkeypatch.setattr(aiosqlite, "connect", recording_connect)
    yield connections
    await close_all_pools()
    # Stop what a failing test leaked, or the xdist worker never exits.
    for conn in connections:
        if conn._thread.is_alive():
            conn.stop()
            conn._thread.join(timeout=5)


def _assert_workers_stopped(connections: list[aiosqlite.Connection]) -> None:
    assert connections, "the test opened no connection"
    for conn in connections:
        conn._thread.join(timeout=5)
    assert [conn for conn in connections if conn._thread.is_alive()] == []


async def _borrow() -> None:
    async with get_db() as conn:
        await conn.execute("SELECT 1")


async def _seed_instance(db_path: Path, key: bytes) -> None:
    set_db_path(str(db_path))
    await init_db()
    try:
        async with get_db() as conn:
            await conn.execute(
                "INSERT INTO instances (name, type, url, encrypted_api_key) VALUES (?, ?, ?, ?)",
                ("Sonarr", "sonarr", "http://sonarr.invalid:8989", encrypt("api-key", key)),
            )
            await conn.commit()
    finally:
        await close_all_pools()


def _supervisor_tasks() -> list[asyncio.Task[Any]]:
    return [
        task
        for task in asyncio.all_tasks()
        if not task.done() and task.get_name().startswith(_SUPERVISOR_TASK_PREFIXES)
    ]


async def _cancel(tasks: Iterable[asyncio.Task[Any] | None]) -> None:
    pending = [task for task in tasks if task is not None and not task.done()]
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


async def _block_forever(*args: object, **kwargs: object) -> None:
    await asyncio.Event().wait()


# Connection setup


async def test_a_file_that_is_not_sqlite_leaves_no_worker_running(
    opened: list[aiosqlite.Connection], tmp_path: Path
) -> None:
    db_path = tmp_path / "houndarr.db"
    db_path.write_bytes(b"this is not a database\n" * 64)
    set_db_path(str(db_path))

    with pytest.raises(sqlite3.DatabaseError, match="file is not a database"):
        await _borrow()

    _assert_workers_stopped(opened)


async def test_a_cancel_during_connection_setup_leaves_no_worker_running(
    opened: list[aiosqlite.Connection], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_db_path(str(tmp_path / "houndarr.db"))
    entered = asyncio.Event()

    async def blocked_execute(self: aiosqlite.Connection, *args: object) -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(aiosqlite.Connection, "execute", blocked_execute)
    task = asyncio.create_task(_borrow())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # ``opened`` holds the connection, so its __del__ cannot stop the thread
    # and hide the leak.
    _assert_workers_stopped(opened)


async def _leave_a_connection_from_a_cancelled_health_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_db_path(str(tmp_path / "houndarr.db"))
    entered = asyncio.Event()

    async def blocked_is_alive(self: PoolConnection) -> bool:
        entered.set()
        await asyncio.Event().wait()
        return True

    # aiosqlitepool neither registers nor closes a new connection whose
    # health check is cancelled.
    monkeypatch.setattr(PoolConnection, "is_alive", blocked_is_alive)
    task = asyncio.create_task(_borrow())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_cancel_during_the_pool_health_check_leaves_no_worker_running(
    opened: list[aiosqlite.Connection], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _leave_a_connection_from_a_cancelled_health_check(tmp_path, monkeypatch)

    await close_all_pools()
    _assert_workers_stopped(opened)


async def test_close_all_pools_closes_a_pool_opened_while_it_runs(
    opened: list[aiosqlite.Connection], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_db_path(str(tmp_path / "houndarr.db"))
    await _borrow()
    pool = database._pools[str(tmp_path / "houndarr.db")]
    real_close = pool.close

    async def close_then_borrow() -> None:
        await real_close()
        await _borrow()

    monkeypatch.setattr(pool, "close", close_then_borrow)
    await close_all_pools()

    assert database._pools == {}
    _assert_workers_stopped(opened)


async def test_a_stop_leaves_every_change_in_the_database_file(tmp_path: Path) -> None:
    """A backup copies ``houndarr.db`` alone.  Two connections that close at once left the
    changes in ``houndarr.db-wal`` in one of six runs."""
    for run in range(40):
        path = tmp_path / f"houndarr-{run}.db"
        set_db_path(str(path))
        async with get_db() as first, get_db() as second:
            await first.execute("CREATE TABLE changes (id INTEGER)")
            await first.commit()
            await second.execute("SELECT id FROM changes")

        await close_database()

        assert [p.name for p in tmp_path.glob(f"{path.name}*")] == [path.name]


@pytest.mark.parametrize("process", ["server", "bootstrap"])
async def test_each_process_ends_with_the_last_changes_in_the_database_file(
    process: str, test_settings: AppSettings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SQLite leaves them in ``houndarr.db-wal`` while another program holds the database open."""
    # bootstrap_non_web exports this variable; monkeypatch takes it back after the test.
    monkeypatch.setenv("HOUNDARR_DATA_DIR", test_settings.data_dir)
    await asyncio.to_thread(bootstrap_non_web, data_dir=test_settings.data_dir)
    with closing(sqlite3.connect(test_settings.db_path)) as other_program:
        other_program.execute("INSERT INTO settings (key, value) VALUES ('last_change', '1')")
        other_program.commit()

        if process == "server":
            app = app_module.create_app()
            async with app.router.lifespan_context(app):
                pass
        else:
            await asyncio.to_thread(bootstrap_non_web, data_dir=test_settings.data_dir)

        backup = shutil.copy(test_settings.db_path, tmp_path / "backup.db")

    with closing(sqlite3.connect(backup)) as conn:
        saved = conn.execute("SELECT value FROM settings WHERE key = 'last_change'").fetchone()
    assert saved == ("1",)


async def test_close_all_pools_ends_with_the_last_connection_it_closes(
    opened: list[aiosqlite.Connection], tmp_path: Path
) -> None:
    """A factory reset deletes the files next.  A request served during any further step would
    open a new pool, and the app would go on serving the old account from the deleted files."""
    path = tmp_path / "houndarr.db"
    set_db_path(str(path))
    async with get_db() as conn:
        await conn.execute("CREATE TABLE changes (id INTEGER)")
        await conn.commit()
    with closing(sqlite3.connect(path)) as other_program:
        other_program.execute("SELECT id FROM changes")
        connections = len(opened)

        await close_all_pools()

        assert Path(f"{path}-wal").exists()
        assert len(opened) == connections


@pytest.mark.parametrize("ticks", [0, 1, 2, 3, 4])
async def test_overlapping_close_all_pools_calls_both_return(
    opened: list[aiosqlite.Connection], tmp_path: Path, ticks: int
) -> None:
    # Two factory resets in flight, or a cancelled reset and the lifespan exit.
    set_db_path(str(tmp_path / "houndarr.db"))
    await _borrow()
    first = asyncio.create_task(close_all_pools())
    for _ in range(ticks):
        await asyncio.sleep(0)

    await asyncio.wait_for(asyncio.gather(first, close_all_pools()), timeout=5)

    _assert_workers_stopped(opened)


@pytest.mark.parametrize("ticks", [0, 1, 2, 3])
async def test_overlapping_close_all_pools_calls_both_return_with_a_leftover_connection(
    opened: list[aiosqlite.Connection],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ticks: int,
) -> None:
    await _leave_a_connection_from_a_cancelled_health_check(tmp_path, monkeypatch)

    first = asyncio.create_task(close_all_pools())
    for _ in range(ticks):
        await asyncio.sleep(0)
    await asyncio.wait_for(asyncio.gather(first, close_all_pools()), timeout=5)

    _assert_workers_stopped(opened)


# Cancelling the caller of a stop


async def _slow_to_stop() -> None:
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        await asyncio.sleep(0.2)
        raise


async def _stop_background_work_on(task: asyncio.Task[None]) -> None:
    app = FastAPI()
    app.state.retention_task = task
    await app_module._stop_background_work(app)


async def _supervisor_stop_on(task: asyncio.Task[None]) -> None:
    supervisor = Supervisor(master_key=Fernet.generate_key())
    supervisor._snapshot_task = task
    await supervisor.stop()


async def _stop_scheduled_instance_task_on(task: asyncio.Task[None]) -> None:
    supervisor = Supervisor(master_key=Fernet.generate_key())
    supervisor._tasks[1] = task
    await supervisor.stop_instance_task(1)


async def _stop_manual_run_on(task: asyncio.Task[None]) -> None:
    supervisor = Supervisor(master_key=Fernet.generate_key())
    supervisor._manual_runs[1] = task
    await supervisor.stop_instance_task(1)


@pytest.mark.parametrize(
    "stop",
    [
        _stop_background_work_on,
        _supervisor_stop_on,
        _stop_scheduled_instance_task_on,
        _stop_manual_run_on,
    ],
)
async def test_a_cancel_while_waiting_for_a_stopped_task_reaches_the_caller(
    stop: Callable[[asyncio.Task[None]], Awaitable[None]],
) -> None:
    # A second Ctrl-C during a factory reset must not let the reset carry on
    # and reopen the database after shutdown has closed it.
    slow = asyncio.create_task(_slow_to_stop())
    await asyncio.sleep(0)
    stopper = asyncio.create_task(stop(slow))
    await asyncio.sleep(0.05)
    stopper.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await stopper
    finally:
        await _cancel([slow])


# Lifespan


@pytest.mark.parametrize("step", ["init_db_migrations", "list_instances"])
async def test_a_startup_failure_closes_the_database(
    opened: list[aiosqlite.Connection],
    test_settings: AppSettings,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    async def failing_step(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"{step} failed")

    monkeypatch.setattr(app_module, step, failing_step)
    app = app_module.create_app()

    with pytest.raises(RuntimeError, match=f"{step} failed"):
        async with app.router.lifespan_context(app):
            pass

    assert str(test_settings.db_path) not in database._pools
    _assert_workers_stopped(opened)


def _key_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name == app_module.__name__ and "cannot be decrypted" in record.getMessage()
    ]


async def test_a_master_key_that_does_not_match_still_starts(
    opened: list[aiosqlite.Connection],
    test_settings: AppSettings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed_instance(test_settings.db_path, Fernet.generate_key())
    caplog.set_level(logging.INFO)
    app = app_module.create_app()

    async with app.router.lifespan_context(app):
        assert app.state.supervisor._tasks == {}

    assert str(test_settings.db_path) not in database._pools
    _assert_workers_stopped(opened)
    [warning] = _key_warnings(caplog)
    assert warning.levelno == logging.WARNING
    message = warning.getMessage()
    assert str(test_settings.master_key_path) in message
    assert "'Sonarr'" in message
    assert "sonarr.invalid" not in message


async def test_a_fresh_install_logs_no_master_key_warning(
    test_settings: AppSettings, caplog: pytest.LogCaptureFixture
) -> None:
    await _seed_instance(test_settings.db_path, ensure_master_key(test_settings.data_dir))
    caplog.set_level(logging.INFO)
    app = app_module.create_app()

    async with app.router.lifespan_context(app):
        pass

    assert _key_warnings(caplog) == []


async def test_a_damaged_master_key_file_fails_startup_before_the_database_opens(
    opened: list[aiosqlite.Connection], test_settings: AppSettings
) -> None:
    test_settings.master_key_path.write_bytes(b"not a key\n")
    app = app_module.create_app()

    with pytest.raises(MasterKeyError, match="houndarr.masterkey"):
        async with app.router.lifespan_context(app):
            pass

    assert str(test_settings.db_path) not in database._pools
    assert opened == []


async def test_a_partial_supervisor_start_leaves_no_task_running(
    opened: list[aiosqlite.Connection],
    test_settings: AppSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_instance(test_settings.db_path, ensure_master_key(test_settings.data_dir))

    async def failing_write_log(**kwargs: object) -> None:
        raise RuntimeError("search_log write failed")

    monkeypatch.setattr(Supervisor, "_instance_loop", _block_forever)
    monkeypatch.setattr(Supervisor, "_refresh_one_snapshot", _block_forever)
    monkeypatch.setattr(supervisor_module, "_write_log", failing_write_log)
    app = app_module.create_app()

    try:
        with pytest.raises(RuntimeError, match="search_log write failed"):
            async with app.router.lifespan_context(app):
                pass

        assert _supervisor_tasks() == []
        assert str(test_settings.db_path) not in database._pools
        _assert_workers_stopped(opened)
    finally:
        await _cancel(_supervisor_tasks())


async def test_a_cancel_while_serving_closes_the_database(
    opened: list[aiosqlite.Connection],
    test_settings: AppSettings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = app_module.create_app()
    serving = asyncio.Event()
    caplog.set_level(logging.INFO, logger="houndarr.app")

    async def serve() -> None:
        async with app.router.lifespan_context(app):
            serving.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(serve())
    await serving.wait()
    supervisor = app.state.supervisor
    try:
        # uvicorn skips the lifespan shutdown on a second Ctrl-C and the
        # event loop cancels the lifespan at the yield instead.
        task.cancel()
        await task

        assert "Houndarr shutting down" in caplog.messages
        assert supervisor._snapshot_task is None
        assert app.state.rate_limit_sweep_task.done()
        assert str(test_settings.db_path) not in database._pools
        _assert_workers_stopped(opened)
    finally:
        await supervisor.stop()
        await _cancel([app.state.rate_limit_sweep_task, app.state.retention_task])


async def test_a_cancel_while_serving_reports_a_clean_lifespan_shutdown(
    opened: list[aiosqlite.Connection], test_settings: AppSettings
) -> None:
    """A ``lifespan.shutdown.failed`` message is what uvicorn logs at ERROR, traceback and all."""
    app = app_module.create_app()
    started = asyncio.Event()
    sent: list[str] = []

    async def receive() -> dict[str, str]:
        if not started.is_set():
            return {"type": "lifespan.startup"}
        # uvicorn's forced exit never sends lifespan.shutdown.
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def send(message: dict[str, str]) -> None:
        sent.append(message["type"])
        if message["type"] == "lifespan.startup.complete":
            started.set()

    scope = {"type": "lifespan", "asgi": {"version": "3.0", "spec_version": "2.0"}, "state": {}}
    task = asyncio.create_task(app(scope, receive, send))
    await started.wait()
    supervisor = app.state.supervisor
    try:
        task.cancel()
        await asyncio.wait({task})

        assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
        assert not task.cancelled()
        _assert_workers_stopped(opened)
    finally:
        await supervisor.stop()
        await _cancel([app.state.rate_limit_sweep_task, app.state.retention_task])


async def test_a_failing_stop_is_logged_and_the_database_still_closes(
    opened: list[aiosqlite.Connection],
    test_settings: AppSettings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def failing_stop(self: Supervisor) -> None:
        raise RuntimeError("supervisor stop failed")

    caplog.set_level(logging.ERROR, logger="houndarr.app")
    app = app_module.create_app()
    try:
        async with app.router.lifespan_context(app):
            monkeypatch.setattr(Supervisor, "stop", failing_stop)

        assert "Error stopping background work" in caplog.text
        assert str(test_settings.db_path) not in database._pools
        _assert_workers_stopped(opened)
    finally:
        await _cancel(_supervisor_tasks())


async def test_shutdown_after_a_factory_reset_stops_the_new_background_work(
    opened: list[aiosqlite.Connection], test_settings: AppSettings
) -> None:
    app = app_module.create_app()
    async with app.router.lifespan_context(app):
        await factory_reset(app=app, data_dir=test_settings.data_dir)
        supervisor = app.state.supervisor
        snapshot_task = supervisor._snapshot_task
        sweep_task = app.state.rate_limit_sweep_task
        retention_task = app.state.retention_task

    try:
        assert snapshot_task is not None
        assert snapshot_task.done()
        assert sweep_task.done()
        assert retention_task is not None
        assert retention_task.done()
        assert str(test_settings.db_path) not in database._pools
        _assert_workers_stopped(opened)
    finally:
        await supervisor.stop()
        await _cancel([sweep_task, retention_task])


async def test_shutdown_after_a_failed_factory_reset_start_stops_the_new_supervisor(
    opened: list[aiosqlite.Connection],
    test_settings: AppSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_start = Supervisor.start
    started: list[Supervisor] = []

    async def start_then_fail(self: Supervisor) -> None:
        await real_start(self)
        started.append(self)
        raise RuntimeError("supervisor start failed")

    app = app_module.create_app()
    async with app.router.lifespan_context(app):
        monkeypatch.setattr(Supervisor, "start", start_then_fail)
        with pytest.raises(ServiceError):
            await factory_reset(app=app, data_dir=test_settings.data_dir)

    try:
        assert len(started) == 1
        assert started[0]._snapshot_task is None
        assert str(test_settings.db_path) not in database._pools
        _assert_workers_stopped(opened)
    finally:
        for supervisor in started:
            await supervisor.stop()


# The CLI process


def _cli_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("HOUNDARR_", "PYTEST_"))
    }


def _cli_command(data_dir: Path) -> list[str]:
    # Port 0 binds a free loopback port, so a server that starts never collides.
    return [
        sys.executable,
        "-m",
        "houndarr",
        "--data-dir",
        str(data_dir),
        "--host",
        "127.0.0.1",
        "--port",
        "0",
    ]


def _run_cli(data_dir: Path) -> tuple[int, str]:
    try:
        result = subprocess.run(
            _cli_command(data_dir),
            cwd=_REPO_ROOT,
            env=_cli_env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"houndarr was still running after {exc.timeout} s")
    return result.returncode, result.stdout + result.stderr


def _pump(stream: IO[str], sink: queue.Queue[str]) -> None:
    for line in stream:
        sink.put(line)


def _read_until(
    marker: str, lines: queue.Queue[str], output: list[str], reader: threading.Thread
) -> None:
    """Move lines into *output* until one contains *marker*; fail after 60 s or at EOF."""
    deadline = time.monotonic() + 60
    while True:
        # The reader ends at EOF, once every line of a crashed process is queued.
        if time.monotonic() > deadline or (not reader.is_alive() and lines.empty()):
            pytest.fail(f"houndarr never logged {marker!r}:\n{''.join(output)}")
        with suppress(queue.Empty):
            line = lines.get(timeout=1)
            output.append(line)
            if marker in line:
                return


def _open_unfinished_post(address: str) -> socket.socket:
    """Send half a login form to *address*, the line in which uvicorn names its port."""
    port = re.search(r"http://127\.0\.0\.1:(\d+)", address)
    assert port is not None, address
    client = socket.create_connection(("127.0.0.1", int(port[1])), timeout=30)
    client.sendall(
        b"POST /login HTTP/1.1\r\nHost: x\r\nExpect: 100-continue\r\nContent-Length: 1000\r\n"
        b"Content-Type: application/x-www-form-urlencoded\r\n\r\n"
    )
    # The server asks for the body only once the app is waiting for it.
    assert b"100 Continue" in client.recv(1024)
    client.sendall(b"username=a")
    return client


def _run_cli_and_interrupt(
    data_dir: Path, *, twice: bool = False, unfinished_post: bool = False
) -> tuple[int, str]:
    """Run the CLI until uvicorn reports startup, stop it with SIGINT, return its exit and output.

    With *twice*, a second SIGINT follows once uvicorn logs ``Shutting down``,
    which leaves it at least the 0.1 s it sleeps before the lifespan shutdown.
    With *unfinished_post*, a client is in the middle of sending a form.
    """
    lines: queue.Queue[str] = queue.Queue()
    output: list[str] = []
    with subprocess.Popen(
        _cli_command(data_dir),
        cwd=_REPO_ROOT,
        env=_cli_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    ) as proc:
        assert proc.stdout is not None
        reader = threading.Thread(target=_pump, args=(proc.stdout, lines), daemon=True)
        reader.start()
        started = False
        client: socket.socket | None = None
        try:
            _read_until("Application startup complete.", lines, output, reader)
            started = True
            if unfinished_post:
                _read_until("Uvicorn running on", lines, output, reader)
                client = _open_unfinished_post(output[-1])
        finally:
            proc.send_signal(signal.SIGINT)
            if twice and started:
                _read_until("Shutting down", lines, output, reader)
                proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                pytest.fail("houndarr was still running 30 s after SIGINT")
            finally:
                if client is not None:
                    client.close()
        reader.join(timeout=5)
    while not lines.empty():
        output.append(lines.get_nowait())
    return proc.returncode, "".join(output)


def test_cli_exits_when_the_database_file_is_not_sqlite(tmp_path: Path) -> None:
    (tmp_path / "houndarr.db").write_bytes(b"this is not a database\n" * 64)

    returncode, output = _run_cli(tmp_path)

    assert returncode == 1, output
    assert "file is not a database" in output


def test_cli_exits_when_the_lifespan_startup_fails(tmp_path: Path) -> None:
    db_path = tmp_path / "houndarr.db"
    asyncio.run(_seed_instance(db_path, ensure_master_key(tmp_path)))
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "CREATE TRIGGER refuse_start BEFORE INSERT ON search_log"
            " WHEN NEW.message LIKE 'Supervisor started%'"
            " BEGIN SELECT RAISE(ABORT, 'search_log write refused'); END"
        )
        conn.commit()

    returncode, output = _run_cli(tmp_path)

    assert returncode == 3, output
    assert "search_log write refused" in output
    assert "Application startup failed. Exiting." in output


def test_cli_starts_when_the_master_key_was_lost(tmp_path: Path) -> None:
    asyncio.run(_seed_instance(tmp_path / "houndarr.db", ensure_master_key(tmp_path)))
    (tmp_path / "houndarr.masterkey").unlink()

    _, output = _run_cli_and_interrupt(tmp_path)

    assert "cannot be decrypted with" in output
    assert str(tmp_path / "houndarr.masterkey") in output
    assert (tmp_path / "houndarr.masterkey").is_file()
    generated = f"No master key file at {tmp_path / 'houndarr.masterkey'}; generated a new one"
    assert output.count(generated) == 1
    assert output.index(generated) < output.index("Master key loaded from")


def test_cli_ends_quietly_on_a_second_ctrl_c(tmp_path: Path) -> None:
    returncode, output = _run_cli_and_interrupt(tmp_path, twice=True)

    if "Application shutdown complete." in output:
        pytest.skip("the second SIGINT arrived after the graceful shutdown had begun")
    assert returncode == 0, output
    assert "Traceback" not in output
    assert "Houndarr shutting down" in output


def test_cli_ends_while_a_client_is_still_sending_a_form(tmp_path: Path) -> None:
    returncode, output = _run_cli_and_interrupt(tmp_path, unfinished_post=True)

    assert returncode == 0, output
    assert "timeout graceful shutdown exceeded" in output
    assert "Application shutdown complete." in output
    assert not (tmp_path / "houndarr.db-wal").exists()


def test_cli_exits_when_the_master_key_file_is_damaged(tmp_path: Path) -> None:
    key_path = tmp_path / "houndarr.masterkey"
    key_path.write_bytes(b"not a key\n")

    returncode, output = _run_cli(tmp_path)

    assert returncode == 1, output
    assert "CRITICAL" in output
    assert str(key_path) in output
    assert "Traceback" not in output
    assert key_path.read_bytes() == b"not a key\n"
