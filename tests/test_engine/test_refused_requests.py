"""A request the *arr refuses gives one short line in the row and in the log (#992).

These tests drive the real ``Supervisor._run_search_cycle`` against a mocked
*arr and read what an operator reads: the ``search_log`` row, which the
dashboard alert and the Logs page show, and the container log line.
"""

from __future__ import annotations

import logging

import httpx
import pytest
import respx

from houndarr.engine.retry import CycleOutcome
from houndarr.engine.supervisor import Supervisor
from houndarr.services.instances import Instance, InstanceType, SearchOrder
from tests.test_engine.conftest import (
    _MISSING_SONARR,
    LIDARR_URL,
    MASTER_KEY,
    RADARR_URL,
    READARR_URL,
    SONARR_URL,
    WHISPARR_V2_URL,
    WHISPARR_V3_URL,
    get_log_rows,
    make_instance,
)

_EMPTY_PAGE = {"page": 1, "pageSize": 10, "totalRecords": 0, "records": []}
_NOT_JSON = "answer was not JSON, such as a login page"
_WRONG_SHAPE = "answer did not have the expected shape"

# Seeded instance id, URL, and the path its missing or cutoff list is read from.
_LISTS = {
    InstanceType.sonarr: (1, SONARR_URL, "/api/v3/wanted/{kind}"),
    InstanceType.radarr: (2, RADARR_URL, "/api/v3/wanted/{kind}"),
    InstanceType.lidarr: (3, LIDARR_URL, "/api/v1/wanted/{kind}"),
    InstanceType.readarr: (4, READARR_URL, "/api/v1/wanted/{kind}"),
    InstanceType.whisparr_v2: (5, WHISPARR_V2_URL, "/api/v3/wanted/{kind}"),
    InstanceType.whisparr_v3: (6, WHISPARR_V3_URL, "/api/v3/movie"),
}

_every_list = pytest.mark.parametrize("kind", ["missing", "cutoff"])
_every_type = pytest.mark.parametrize("itype", list(_LISTS), ids=str)


def _instance(itype: InstanceType, kind: str, *, url: str | None = None) -> Instance:
    """Return the seeded *itype* instance with only its *kind* pass on."""
    instance_id, default_url, _ = _LISTS[itype]
    return make_instance(
        instance_id=instance_id,
        itype=itype,
        url=url or default_url,
        missing_enabled=kind == "missing",
        cutoff_enabled=kind == "cutoff",
    )


def _list_route(itype: InstanceType, kind: str) -> tuple[respx.Route, str]:
    _, url, path = _LISTS[itype]
    path = path.format(kind=kind)
    return respx.get(f"{url}{path}"), path


async def _run(instance: Instance) -> CycleOutcome:
    return await Supervisor(master_key=MASTER_KEY)._run_search_cycle(
        instance, cycle_trigger="scheduled"
    )


async def _rows() -> list[tuple[str, str | None]]:
    return [(r["action"], r["message"]) for r in await get_log_rows()]


def _logged(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == level]


@pytest.mark.asyncio()
@respx.mock
@_every_type
@_every_list
@pytest.mark.parametrize("status", [401, 302, 500])
async def test_a_refused_list_names_the_list_the_status_and_the_path(
    seeded_instances: None,
    caplog: pytest.LogCaptureFixture,
    itype: InstanceType,
    kind: str,
    status: int,
) -> None:
    route, path = _list_route(itype, kind)
    route.mock(return_value=httpx.Response(status, headers={"Location": "/login"}))

    outcome = await _run(_instance(itype, kind))

    reason = f"{kind} list fetch failed: HTTP {status} from {path}"
    assert outcome is CycleOutcome.failed
    assert await _rows() == [("error", reason)]
    assert _logged(caplog, logging.ERROR) == [
        f"Supervisor: search cycle for 'Test Instance' failed: {reason}"
    ]


@pytest.mark.asyncio()
@respx.mock
@_every_type
@_every_list
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (httpx.Response(200, html="<title>Sign in</title>"), _NOT_JSON),
        (httpx.Response(200, content=b"\x80 not utf-8"), _NOT_JSON),
        (httpx.Response(200, json={"error": "private detail"}), _WRONG_SHAPE),
    ],
    ids=["html", "undecodable", "wrong-shape"],
)
async def test_an_unreadable_list_says_so_without_quoting_the_body(
    seeded_instances: None,
    caplog: pytest.LogCaptureFixture,
    itype: InstanceType,
    kind: str,
    answer: httpx.Response,
    reason: str,
) -> None:
    _list_route(itype, kind)[0].mock(return_value=answer)

    outcome = await _run(_instance(itype, kind))

    assert outcome is CycleOutcome.failed
    assert await _rows() == [("error", f"{kind} list fetch failed: {reason}")]
    assert _logged(caplog, logging.ERROR) == [
        f"Supervisor: search cycle for 'Test Instance' failed: {kind} list fetch failed: {reason}"
    ]


@pytest.mark.asyncio()
@respx.mock
@_every_list
async def test_a_redirect_to_a_blocked_address_names_the_list(
    seeded_instances: None, kind: str
) -> None:
    _list_route(InstanceType.sonarr, kind)[0].mock(
        return_value=httpx.Response(302, headers={"Location": "http://127.0.0.1/login"})
    )

    outcome = await _run(_instance(InstanceType.sonarr, kind))

    assert outcome is CycleOutcome.failed
    assert await _rows() == [
        (
            "error",
            f"{kind} list fetch failed: "
            "refusing redirect to blocked target 'http://127.0.0.1/login'",
        )
    ]


@pytest.mark.asyncio()
@respx.mock
@_every_list
async def test_a_list_that_does_not_decompress_names_the_list(
    seeded_instances: None, kind: str
) -> None:
    _list_route(InstanceType.sonarr, kind)[0].mock(side_effect=httpx.DecodingError("bad gzip"))

    outcome = await _run(_instance(InstanceType.sonarr, kind))

    assert outcome is CycleOutcome.failed
    assert await _rows() == [("error", f"{kind} list fetch failed: bad gzip")]


@pytest.mark.asyncio()
@respx.mock
async def test_the_original_errors_are_kept_at_debug(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    """The short reason drops which field failed, so DEBUG keeps the original error."""
    library = respx.get(f"{SONARR_URL}/api/v3/series").mock(return_value=httpx.Response(401))
    missing = _list_route(InstanceType.sonarr, "missing")[0]
    missing.mock(return_value=httpx.Response(200, json={"error": "x"}))
    respx.post(f"{SONARR_URL}/api/v3/command").mock(return_value=httpx.Response(404))

    with caplog.at_level(logging.DEBUG, logger="houndarr"):
        await _run(make_instance())
        missing.mock(return_value=httpx.Response(200, json=_MISSING_SONARR))
        await _run(make_instance(upgrade_enabled=True))

    assert library.called
    kept = {
        r.getMessage(): caplog.handler.format(r)
        for r in caplog.records
        if r.levelno == logging.DEBUG and r.exc_info
    }
    assert list(kept) == [
        "Supervisor: search cycle for 'Test Instance' failed",
        "[Test Instance] search request for 101 failed",
        "[Test Instance] upgrade pool fetch raised",
    ]
    cycle, search, pool = kept.values()
    assert "records\n  Field required" in cycle
    assert "404 Not Found" in search
    assert "401 Unauthorized" in pool


@pytest.mark.asyncio()
@respx.mock
@pytest.mark.parametrize(
    ("answer", "probe_reason", "reason"),
    [
        (
            httpx.Response(401),
            "wanted total: HTTP 401 from /api/v3/wanted/missing",
            "HTTP 401 from /api/v3/wanted/missing",
        ),
        (httpx.Response(200, html="<title>Sign in</title>"), _NOT_JSON, _NOT_JSON),
    ],
    ids=["401", "html"],
)
async def test_random_order_gives_the_reason_in_its_total_warning_too(
    seeded_instances: None,
    caplog: pytest.LogCaptureFixture,
    answer: httpx.Response,
    probe_reason: str,
    reason: str,
) -> None:
    """Random order reads the list's total first, so the same refusal shows there."""
    _list_route(InstanceType.sonarr, "missing")[0].mock(return_value=answer)

    await _run(make_instance(search_order=SearchOrder.random))

    assert _logged(caplog, logging.WARNING) == [
        f"[Test Instance] total probe failed ({probe_reason}); falling back to page 1"
    ]
    assert await _rows() == [("error", f"missing list fetch failed: {reason}")]


@pytest.mark.asyncio()
@respx.mock
async def test_the_row_keeps_the_url_base_and_drops_the_login(seeded_instances: None) -> None:
    respx.route(host="sonarr", path="/tv/api/v3/wanted/missing").mock(
        return_value=httpx.Response(401)
    )

    await _run(
        _instance(InstanceType.sonarr, "missing", url="http://admin:s3cret@sonarr:8989/tv"),
    )

    assert await _rows() == [
        ("error", "missing list fetch failed: HTTP 401 from /tv/api/v3/wanted/missing")
    ]


@pytest.mark.asyncio()
@respx.mock
@_every_list
@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("refused"), httpx.ReadTimeout(""), httpx.RemoteProtocolError("reset")],
    ids=["refused", "read-timeout", "protocol"],
)
async def test_a_list_read_that_gets_no_answer_is_still_an_outage(
    seeded_instances: None, kind: str, failure: Exception
) -> None:
    _list_route(InstanceType.sonarr, kind)[0].mock(side_effect=failure)

    outcome = await _run(_instance(InstanceType.sonarr, kind))

    assert outcome is CycleOutcome.unreachable
    assert await _rows() == [("error", f"Could not reach {SONARR_URL}")]


@pytest.mark.asyncio()
@respx.mock
async def test_an_unexpected_failure_is_not_blamed_on_the_list(seeded_instances: None) -> None:
    _list_route(InstanceType.sonarr, "missing")[0].mock(side_effect=RuntimeError("boom"))

    outcome = await _run(_instance(InstanceType.sonarr, "missing"))

    assert outcome is CycleOutcome.failed
    assert await _rows() == [("error", "unhandled error in search cycle for 'Test Instance': boom")]


@pytest.mark.asyncio()
@respx.mock
@_every_list
async def test_the_instance_recovers_once_the_list_reads_again(
    seeded_instances: None, kind: str
) -> None:
    route, path = _list_route(InstanceType.sonarr, kind)
    route.mock(side_effect=[httpx.Response(401), httpx.Response(200, json=_EMPTY_PAGE)])
    instance = _instance(InstanceType.sonarr, kind)

    outcomes = [await _run(instance), await _run(instance)]

    assert outcomes == [CycleOutcome.failed, CycleOutcome.ok]
    assert await _rows() == [
        ("error", f"{kind} list fetch failed: HTTP 401 from {path}"),
        ("info", "'Test Instance' is healthy again"),
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_a_refused_search_names_the_status_and_the_path(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    _list_route(InstanceType.sonarr, "missing")[0].mock(
        return_value=httpx.Response(200, json=_MISSING_SONARR)
    )
    respx.post(f"{SONARR_URL}/api/v3/command").mock(return_value=httpx.Response(404))

    await _run(_instance(InstanceType.sonarr, "missing"))

    assert await _rows() == [("error", "HTTP 404 from /api/v3/command")]
    assert _logged(caplog, logging.WARNING) == [
        "[Test Instance] search failed for 101: HTTP 404 from /api/v3/command"
    ]
