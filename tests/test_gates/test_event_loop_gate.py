"""A test can use the database while the app it drives does the same (issue #1047).

``TestClient`` runs the app in its own event loop, and a pool's lock works in
one loop only.  Without ``_keep_each_pool_to_one_event_loop`` in
``tests/conftest.py`` the two collide only now and then, on a slow machine.
"""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from houndarr import database
from houndarr.repositories.settings import get_setting, set_setting


def test_a_test_reaches_the_database_while_the_app_holds_the_pool(app: TestClient) -> None:
    async def hold_the_lock() -> tuple[asyncio.Lock, asyncio.Task[bool]]:
        lock = database._get_or_create_pool()._pool._lock
        await lock.acquire()
        waiting = asyncio.create_task(lock.acquire())
        await asyncio.sleep(0)  # The wait is what ties the lock to the app's loop.
        return lock, waiting

    async def let_go(lock: asyncio.Lock, waiting: asyncio.Task[bool]) -> None:
        lock.release()
        await waiting
        lock.release()

    assert app.portal is not None
    held = app.portal.call(hold_the_lock)
    try:
        asyncio.run(set_setting("gate", "written by the test"))
        assert asyncio.run(get_setting("gate")) == "written by the test"
    finally:
        app.portal.call(let_go, *held)

    assert app.portal.call(get_setting, "gate") == "written by the test"
