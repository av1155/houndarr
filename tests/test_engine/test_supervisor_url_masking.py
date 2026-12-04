"""The supervisor writes no instance URL password into a row or a log line (#955).

The ``Could not reach`` row, the rows that close an outage and the
retry and refresh warnings name the instance URL.  Free text cannot
show where a password with a space in it ends, so the supervisor masks
the URL before it goes in.  ``caplog`` sees the record before the
container log's own formatter masks anything.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from houndarr.clients.base import ReconcileSets
from houndarr.engine import supervisor as supervisor_module
from houndarr.engine.supervisor import Supervisor
from houndarr.repositories.search_log import insert_log_row
from tests.test_engine.conftest import MASTER_KEY, get_log_rows, make_instance

POOL_REJECTED = "upgrade pool fetch failed: HTTP 401 from /api/v3/series"
NOT_RECHECKED = ", but its last error has not been rechecked yet: "

CREDENTIAL_URLS = {
    "space-in-password": (
        "http://admin:my s3cret@sonarr:8989",
        "http://admin:[secure]@sonarr:8989",
    ),
    "at-in-username": (
        "http://me@example.com:s3cret@sonarr:8989",
        "http://me@example.com:[secure]@sonarr:8989",
    ),
    "at-in-password": ("http://admin:p@ss@sonarr:8989", "http://admin:[secure]@sonarr:8989"),
    "no-username": ("http://:s3cret@sonarr:8989", "http://:[secure]@sonarr:8989"),
}
LEAKS = ("s3cret", "p@ss")


def _mark(kwargs: dict[str, Any], **fields: bool) -> None:
    report = kwargs.get("report")
    if report is not None:
        for name, value in fields.items():
            setattr(report, name, value)


async def unreachable(*_: Any, **__: Any) -> int:
    raise httpx.ConnectError("refused")


async def searched(*_: Any, **kwargs: Any) -> int:
    _mark(kwargs, reached=True, pass_ran=True)
    await insert_log_row(
        instance_id=1,
        item_id=101,
        item_type="episode",
        action="searched",
        search_kind="missing",
        cycle_id=kwargs["cycle_id"],
        cycle_trigger="scheduled",
    )
    return 1


async def pool_rejected(*_: Any, **kwargs: Any) -> int:
    await insert_log_row(
        instance_id=1,
        item_id=None,
        item_type=None,
        action="error",
        cycle_id=kwargs["cycle_id"],
        cycle_trigger="scheduled",
        message=POOL_REJECTED,
    )
    return 0


async def queue_only(*_: Any, **kwargs: Any) -> int:
    """The queue status answered, so the *arr is up, but no pass ran."""
    _mark(kwargs, reached=True)
    return 0


@pytest.mark.asyncio()
@pytest.mark.parametrize(("url", "shown"), CREDENTIAL_URLS.values(), ids=CREDENTIAL_URLS.keys())
async def test_outage_rows_and_warnings_mask_the_password(
    seeded_instances: None, caplog: pytest.LogCaptureFixture, url: str, shown: str
) -> None:
    instance = make_instance(instance_id=1, url=url)
    sup = Supervisor(master_key=MASTER_KEY)
    reachable = f"{instance.core.name!r} ({shown}) is reachable again"

    with caplog.at_level(logging.INFO, logger="houndarr.engine.supervisor"):
        for step in (unreachable, unreachable, searched, pool_rejected, unreachable, queue_only):
            with patch.object(supervisor_module, "run_instance_search", side_effect=step):
                await sup._run_search_cycle(instance, cycle_trigger="scheduled")

    messages = [(row["action"], row["message"]) for row in await get_log_rows()]
    assert messages == [
        ("error", f"Could not reach {shown}"),
        ("searched", None),
        ("info", reachable),
        ("error", POOL_REJECTED),
        ("error", f"Could not reach {shown}"),
        ("error", f"{reachable}{NOT_RECHECKED}{POOL_REJECTED}"),
    ]
    assert caplog.text.count(f"({shown}); retrying") == 3
    for leak in LEAKS:
        assert leak not in caplog.text


@pytest.mark.asyncio()
@pytest.mark.parametrize(("url", "shown"), CREDENTIAL_URLS.values(), ids=CREDENTIAL_URLS.keys())
async def test_snapshot_refresh_warning_masks_the_password(
    seeded_instances: None, caplog: pytest.LogCaptureFixture, url: str, shown: str
) -> None:
    instance = make_instance(instance_id=1, url=url)

    class _Client:
        async def __aenter__(self) -> AsyncMock:
            return AsyncMock()

        async def __aexit__(self, *_: object) -> None:
            return None

    adapter = type(
        "Adapter",
        (),
        {
            "make_client": staticmethod(lambda _inst: _Client()),
            "fetch_instance_snapshot": staticmethod(
                AsyncMock(side_effect=httpx.ConnectError("refused"))
            ),
            "fetch_reconcile_sets": staticmethod(AsyncMock(return_value=ReconcileSets.empty())),
        },
    )()

    with (
        caplog.at_level(logging.WARNING, logger="houndarr.engine.supervisor"),
        patch.object(supervisor_module, "get_adapter", return_value=adapter),
    ):
        await Supervisor(master_key=MASTER_KEY)._refresh_one_snapshot(instance)

    assert f"({shown}); dashboard counts keep" in caplog.text
    for leak in LEAKS:
        assert leak not in caplog.text
