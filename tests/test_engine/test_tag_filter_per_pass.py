"""Tag filters through full search cycles, pass by pass (issue #833)."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import httpx
import pytest
import respx

from houndarr.database import get_db
from houndarr.engine.adapters import readarr as readarr_adapter
from houndarr.engine.search_loop import run_instance_search
from houndarr.engine.supervisor import Supervisor
from houndarr.errors import ClientHTTPError, ClientTransportError, ClientValidationError
from houndarr.repositories.search_log import fetch_active_error_instance_ids
from houndarr.services.instances import (
    Instance,
    InstanceType,
    ReadarrSearchMode,
    SearchOrder,
    TagFilterPolicy,
)
from houndarr.services.metrics import gather_active_errors

from .conftest import (
    _BOOK_RECORD,
    _EPISODE_RECORD,
    _MOVIE_RECORD,
    MASTER_KEY,
    RADARR_URL,
    READARR_URL,
    SONARR_URL,
    get_log_rows,
    make_instance,
)

_TAG_500 = "tag list: HTTP 500 from /api/v3/tag"


def _radarr_all_passes(tag_filter: TagFilterPolicy) -> Instance:
    return dataclasses.replace(
        make_instance(
            instance_id=2,
            itype=InstanceType.radarr,
            cutoff_enabled=True,
            upgrade_enabled=True,
            upgrade_cooldown_days=7,
            upgrade_hourly_cap=5,
        ),
        tag_filter=tag_filter,
    )


def _serve_empty_radarr() -> dict[str, respx.Route]:
    """Serve empty wanted lists, an empty library and one tag."""
    return {
        "missing": respx.get(f"{RADARR_URL}/api/v3/wanted/missing").mock(
            return_value=httpx.Response(200, json={"records": []})
        ),
        "cutoff": respx.get(f"{RADARR_URL}/api/v3/wanted/cutoff").mock(
            return_value=httpx.Response(200, json={"records": []})
        ),
        "upgrade": respx.get(f"{RADARR_URL}/api/v3/movie").mock(
            return_value=httpx.Response(200, json=[])
        ),
        "tag": respx.get(f"{RADARR_URL}/api/v3/tag").mock(
            return_value=httpx.Response(200, json=[{"id": 3, "label": "skip"}])
        ),
    }


def _page(records: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(
        200, json={"page": 1, "pageSize": 10, "totalRecords": len(records), "records": records}
    )


def _episode(episode_id: int, *, number: int, series_tags: list[int]) -> dict[str, Any]:
    return {
        **_EPISODE_RECORD,
        "id": episode_id,
        "episodeNumber": number,
        "series": {"title": "My Show", "tags": series_tags},
    }


def _movie(movie_id: int, tags: list[int]) -> dict[str, Any]:
    return {**_MOVIE_RECORD, "id": movie_id, "title": f"Movie {movie_id}", "tags": tags}


def _library_movie(movie_id: int, tags: list[int]) -> dict[str, Any]:
    return {
        "id": movie_id,
        "title": f"Movie {movie_id}",
        "year": 2023,
        "monitored": True,
        "hasFile": True,
        "movieFile": {"qualityCutoffNotMet": False},
        "tags": tags,
    }


def _searched_ids(route: respx.Route, key: str) -> list[int]:
    return [i for call in route.calls for i in json.loads(call.request.content)[key]]


def _rows_for(rows: list[dict[str, Any]], kind: str) -> list[tuple[str, int, str | None]]:
    return [(r["action"], r["item_id"], r["reason"]) for r in rows if r["search_kind"] == kind]


@pytest.mark.pinning()
@pytest.mark.asyncio()
@respx.mock
async def test_no_tag_get_without_labels_on_any_pass(seeded_instances: None) -> None:
    """An instance with no tag labels never requests ``/tag``."""
    routes = _serve_empty_radarr()

    await run_instance_search(_radarr_all_passes(TagFilterPolicy()), MASTER_KEY)

    assert routes["missing"].called
    assert routes["cutoff"].called
    assert routes["upgrade"].called
    assert not routes["tag"].called


@pytest.mark.pinning()
@pytest.mark.asyncio()
@respx.mock
async def test_tag_get_once_per_cycle_instance_wide_labels(seeded_instances: None) -> None:
    """Instance-wide labels cost one ``/tag`` request per cycle, whatever the pass count."""
    routes = _serve_empty_radarr()

    await run_instance_search(
        _radarr_all_passes(TagFilterPolicy(include=(), exclude=("skip",))), MASTER_KEY
    )

    assert routes["missing"].called
    assert routes["cutoff"].called
    assert routes["upgrade"].called
    assert routes["tag"].call_count == 1


@pytest.mark.asyncio()
@respx.mock
async def test_tag_get_once_per_cycle_with_own_labels(seeded_instances: None) -> None:
    routes = _serve_empty_radarr()
    policy = TagFilterPolicy(
        missing_exclude=("skip",), cutoff_exclude=("skip",), upgrade_exclude=("skip",)
    )

    await run_instance_search(_radarr_all_passes(policy), MASTER_KEY)

    assert routes["upgrade"].called
    assert routes["tag"].call_count == 1


@pytest.mark.asyncio()
@respx.mock
async def test_cutoff_exclude_skips_series_while_missing_pass_still_searches(
    seeded_instances: None,
) -> None:
    """The #833 case: keep a series out of cutoff searches, still fill its gaps."""
    tag_route = respx.get(f"{SONARR_URL}/api/v3/tag").mock(
        return_value=httpx.Response(200, json=[{"id": 7, "label": "no-upgrade"}])
    )
    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(
        return_value=_page([_episode(101, number=1, series_tags=[7])])
    )
    respx.get(f"{SONARR_URL}/api/v3/wanted/cutoff").mock(
        return_value=_page([_episode(102, number=2, series_tags=[7])])
    )
    command = respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )
    instance = dataclasses.replace(
        make_instance(cutoff_enabled=True),
        tag_filter=TagFilterPolicy(cutoff_exclude=("no-upgrade",)),
    )

    count = await run_instance_search(instance, MASTER_KEY)

    assert count == 1
    assert _searched_ids(command, "episodeIds") == [101]
    rows = await get_log_rows()
    assert _rows_for(rows, "missing") == [("searched", 101, None)]
    assert _rows_for(rows, "cutoff") == [("skipped", 102, "tag filter (excluded tag)")]
    assert tag_route.call_count == 1


@pytest.mark.asyncio()
@respx.mock
async def test_missing_exclude_skips_only_the_missing_pass(seeded_instances: None) -> None:
    respx.get(f"{SONARR_URL}/api/v3/tag").mock(
        return_value=httpx.Response(200, json=[{"id": 7, "label": "no-backfill"}])
    )
    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(
        return_value=_page([_episode(101, number=1, series_tags=[7])])
    )
    respx.get(f"{SONARR_URL}/api/v3/wanted/cutoff").mock(
        return_value=_page([_episode(102, number=2, series_tags=[7])])
    )
    command = respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )
    instance = dataclasses.replace(
        make_instance(cutoff_enabled=True),
        tag_filter=TagFilterPolicy(missing_exclude=("no-backfill",)),
    )

    count = await run_instance_search(instance, MASTER_KEY)

    assert count == 1
    assert _searched_ids(command, "episodeIds") == [102]
    rows = await get_log_rows()
    assert _rows_for(rows, "missing") == [("skipped", 101, "tag filter (excluded tag)")]
    assert _rows_for(rows, "cutoff") == [("searched", 102, None)]


@pytest.mark.asyncio()
@respx.mock
async def test_upgrade_exclude_skips_library_movie_while_missing_pass_still_searches(
    seeded_instances: None,
) -> None:
    respx.get(f"{RADARR_URL}/api/v3/tag").mock(
        return_value=httpx.Response(200, json=[{"id": 7, "label": "no-upgrade"}])
    )
    respx.get(f"{RADARR_URL}/api/v3/wanted/missing").mock(return_value=_page([_movie(201, [7])]))
    respx.get(f"{RADARR_URL}/api/v3/movie").mock(
        return_value=httpx.Response(200, json=[_library_movie(202, [7])])
    )
    command = respx.post(f"{RADARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )
    instance = dataclasses.replace(
        make_instance(
            instance_id=2,
            itype=InstanceType.radarr,
            upgrade_enabled=True,
            upgrade_cooldown_days=7,
            upgrade_hourly_cap=5,
        ),
        tag_filter=TagFilterPolicy(upgrade_exclude=("no-upgrade",)),
    )

    count = await run_instance_search(instance, MASTER_KEY)

    assert count == 1
    assert _searched_ids(command, "movieIds") == [201]
    rows = await get_log_rows()
    assert _rows_for(rows, "upgrade") == [("skipped", 202, "tag filter (excluded tag)")]


@pytest.mark.asyncio()
@respx.mock
async def test_instance_wide_exclude_still_applies_on_pass_with_own_exclude(
    seeded_instances: None,
) -> None:
    respx.get(f"{RADARR_URL}/api/v3/tag").mock(
        return_value=httpx.Response(
            200, json=[{"id": 3, "label": "skip"}, {"id": 7, "label": "no-upgrade"}]
        )
    )
    respx.get(f"{RADARR_URL}/api/v3/wanted/cutoff").mock(
        return_value=_page([_movie(301, [3]), _movie(302, [7]), _movie(303, [])])
    )
    command = respx.post(f"{RADARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )
    instance = dataclasses.replace(
        make_instance(
            instance_id=2, itype=InstanceType.radarr, missing_enabled=False, cutoff_enabled=True
        ),
        tag_filter=TagFilterPolicy(exclude=("skip",), cutoff_exclude=("no-upgrade",)),
    )

    await run_instance_search(instance, MASTER_KEY)

    assert _searched_ids(command, "movieIds") == [303]
    rows = await get_log_rows()
    assert _rows_for(rows, "cutoff") == [
        ("skipped", 301, "tag filter (excluded tag)"),
        ("skipped", 302, "tag filter (excluded tag)"),
        ("searched", 303, None),
    ]


@pytest.mark.parametrize("labelled", ["missing", "cutoff", "upgrade"])
@pytest.mark.asyncio()
@respx.mock
async def test_tag_fetch_failure_skips_labelled_pass_runs_the_others_then_fails(
    seeded_instances: None, labelled: str
) -> None:
    routes = _serve_empty_radarr()
    routes["tag"].mock(return_value=httpx.Response(500))
    routes["missing"].mock(return_value=_page([_movie(201, [])]))
    routes["cutoff"].mock(return_value=_page([_movie(202, [])]))
    routes["upgrade"].mock(return_value=httpx.Response(200, json=[_library_movie(203, [])]))
    command = respx.post(f"{RADARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )
    policy = TagFilterPolicy(**{f"{labelled}_exclude": ("no-upgrade",)})

    with pytest.raises(ClientHTTPError, match=_TAG_500):
        await run_instance_search(_radarr_all_passes(policy), MASTER_KEY)

    item_by_pass = {"missing": 201, "cutoff": 202, "upgrade": 203}
    assert not routes[labelled].called
    assert sorted(_searched_ids(command, "movieIds")) == sorted(
        item for kind, item in item_by_pass.items() if kind != labelled
    )
    rows = await get_log_rows()
    assert _rows_for(rows, labelled) == []
    info = [r for r in rows if r["action"] == "info"]
    assert [(r["reason"], r["message"]) for r in info] == [
        (
            "tag filter (fetch failed)",
            f"tag filter unavailable, skipping the {labelled} pass this cycle: {_TAG_500}",
        )
    ]


@pytest.mark.parametrize("trigger", ["scheduled", "run_now"])
@pytest.mark.asyncio()
@respx.mock
async def test_tag_fetch_failure_with_instance_wide_label_skips_every_pass_and_fails(
    seeded_instances: None, trigger: str
) -> None:
    """Fail-closed replaces #644's fail-open: no pass runs unfiltered, and the
    cycle fails like any other failed request."""
    routes = _serve_empty_radarr()
    routes["tag"].mock(return_value=httpx.Response(500))
    command = respx.post(f"{RADARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )

    with pytest.raises(ClientHTTPError, match=_TAG_500):
        await run_instance_search(
            _radarr_all_passes(TagFilterPolicy(include=("1080p",))),
            MASTER_KEY,
            cycle_trigger=trigger,
        )

    assert not routes["missing"].called
    assert not routes["cutoff"].called
    assert not routes["upgrade"].called
    assert not command.called
    rows = await get_log_rows()
    assert [(r["action"], r["reason"], r["message"]) for r in rows] == [
        (
            "info",
            "tag filter (fetch failed)",
            "tag filter unavailable, skipping the missing, cutoff and upgrade passes this cycle: "
            f"{_TAG_500}",
        )
    ]


@pytest.mark.parametrize(
    ("policy", "error_rows"),
    [
        (TagFilterPolicy(exclude=("skip",)), 1),
        (TagFilterPolicy(cutoff_exclude=("skip",)), 1),
        # The upgrade pass writes its own error row for the refused library fetch.
        (TagFilterPolicy(missing_exclude=("skip",), cutoff_exclude=("skip",)), 2),
    ],
    ids=["every-pass-labelled", "cutoff-labelled", "only-upgrade-unlabelled"],
)
@pytest.mark.asyncio()
@respx.mock
async def test_rejected_tag_lookup_marks_instance_failing(
    seeded_instances: None, policy: TagFilterPolicy, error_rows: int
) -> None:
    """A *arr answering 401 to everything shows as failing on both status surfaces."""
    for route in _serve_empty_radarr().values():
        route.mock(return_value=httpx.Response(401))

    await Supervisor(master_key=MASTER_KEY)._run_search_cycle(
        _radarr_all_passes(policy), cycle_trigger="scheduled"
    )

    assert await fetch_active_error_instance_ids() == {2}
    async with get_db() as conn:
        active = await gather_active_errors(conn, [2])
    assert active[2]["failures_count"] == error_rows
    rows = await get_log_rows()
    assert rows[0]["reason"] == "tag filter (fetch failed)"
    assert rows[-1]["action"] == "error"


@pytest.mark.asyncio()
@respx.mock
async def test_tag_fetch_failure_on_upgrade_only_instance_fails_after_nothing_ran(
    seeded_instances: None,
) -> None:
    """Run now with every enabled pass skipped writes no "no wanted items" row."""
    routes = _serve_empty_radarr()
    routes["tag"].mock(return_value=httpx.Response(500))
    instance = dataclasses.replace(
        make_instance(
            instance_id=2,
            itype=InstanceType.radarr,
            missing_enabled=False,
            upgrade_enabled=True,
            upgrade_cooldown_days=7,
            upgrade_hourly_cap=5,
        ),
        tag_filter=TagFilterPolicy(upgrade_exclude=("keep-sd",)),
    )

    with pytest.raises(ClientHTTPError, match=_TAG_500):
        await run_instance_search(instance, MASTER_KEY, cycle_trigger="run_now")

    assert not routes["upgrade"].called
    assert [r["reason"] for r in await get_log_rows()] == ["tag filter (fetch failed)"]


@pytest.mark.asyncio()
@respx.mock
async def test_tag_non_json_body_skips_labelled_pass(seeded_instances: None) -> None:
    """A proxy login page on ``/tag`` fails closed instead of aborting the cycle."""
    respx.get(f"{SONARR_URL}/api/v3/tag").mock(
        return_value=httpx.Response(200, text="<html>Sign in</html>")
    )
    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(
        return_value=_page([_episode(101, number=1, series_tags=[])])
    )
    cutoff_route = respx.get(f"{SONARR_URL}/api/v3/wanted/cutoff").mock(return_value=_page([]))
    command = respx.post(f"{SONARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )
    instance = dataclasses.replace(
        make_instance(cutoff_enabled=True),
        tag_filter=TagFilterPolicy(cutoff_exclude=("no-upgrade",)),
    )

    with pytest.raises(ClientValidationError, match="non-JSON body"):
        await run_instance_search(instance, MASTER_KEY)

    assert _searched_ids(command, "episodeIds") == [101]
    assert not cutoff_route.called
    rows = await get_log_rows()
    assert [r["message"] for r in rows if r["action"] == "info"] == [
        "tag filter unavailable, skipping the cutoff pass this cycle: "
        "tag list: non-JSON body from /api/v3/tag"
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_tag_transport_error_propagates_from_cycle(seeded_instances: None) -> None:
    """An unreachable *arr reaches the supervisor's reconnect path, not a skip row."""
    respx.get(f"{RADARR_URL}/api/v3/tag").mock(side_effect=httpx.ConnectError("refused"))
    missing_route = respx.get(f"{RADARR_URL}/api/v3/wanted/missing").mock(return_value=_page([]))

    with pytest.raises(ClientTransportError):
        await run_instance_search(
            _radarr_all_passes(TagFilterPolicy(exclude=("skip",))), MASTER_KEY
        )

    assert not missing_route.called
    assert await get_log_rows() == []


@pytest.mark.asyncio()
@respx.mock
async def test_skipped_pass_keeps_its_page_offset(seeded_instances: None) -> None:
    async with get_db() as conn:
        await conn.execute("UPDATE instances SET cutoff_page_offset = 3 WHERE id = 1")
        await conn.commit()
    respx.get(f"{SONARR_URL}/api/v3/tag").mock(return_value=httpx.Response(500))
    respx.get(f"{SONARR_URL}/api/v3/wanted/missing").mock(return_value=_page([]))
    instance = dataclasses.replace(
        make_instance(
            cutoff_enabled=True, cutoff_page_offset=3, search_order=SearchOrder.chronological
        ),
        tag_filter=TagFilterPolicy(cutoff_exclude=("no-upgrade",)),
    )

    with pytest.raises(ClientHTTPError, match=_TAG_500):
        await run_instance_search(instance, MASTER_KEY)

    async with get_db() as conn:
        async with conn.execute("SELECT cutoff_page_offset FROM instances WHERE id = 1") as cur:
            row = await cur.fetchone()
    assert row is not None
    assert row[0] == 3


@pytest.mark.asyncio()
@respx.mock
async def test_own_label_on_disabled_pass_does_not_fetch_tags(seeded_instances: None) -> None:
    tag_route = respx.get(f"{RADARR_URL}/api/v3/tag").mock(
        return_value=httpx.Response(200, json=[{"id": 7, "label": "no-upgrade"}])
    )
    respx.get(f"{RADARR_URL}/api/v3/wanted/missing").mock(return_value=_page([_movie(201, [7])]))
    command = respx.post(f"{RADARR_URL}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1})
    )
    instance = dataclasses.replace(
        make_instance(instance_id=2, itype=InstanceType.radarr),
        tag_filter=TagFilterPolicy(upgrade_exclude=("no-upgrade",)),
    )

    count = await run_instance_search(instance, MASTER_KEY)

    assert count == 1
    assert _searched_ids(command, "movieIds") == [201]
    assert not tag_route.called


# Readarr sends no author with a library book, and sometimes none with a wanted
# row, so the author's tags come from /author.

_READARR_API = f"{READARR_URL}/api/v1"
_AUTHOR_500 = "HTTP 500 from /api/v1/author"


def _serve_readarr() -> dict[str, respx.Route]:
    """Serve one tagged and one untagged author, each owning one upgrade-eligible book."""
    respx.get(f"{_READARR_API}/tag").respond(json=[{"id": 7, "label": "keep"}])
    library = [
        {
            "id": book_id,
            "authorId": author_id,
            "title": f"Book {book_id}",
            "monitored": True,
            "statistics": {"bookFileCount": 1},
        }
        for book_id, author_id in ((501, 60), (502, 61))
    ]
    return {
        "library": respx.get(f"{_READARR_API}/book").respond(json=library),
        "missing": respx.get(f"{_READARR_API}/wanted/missing").mock(return_value=_page([])),
        "cutoff": respx.get(f"{_READARR_API}/wanted/cutoff").mock(return_value=_page([])),
        "author": respx.get(f"{_READARR_API}/author").respond(
            json=[
                {"id": 60, "authorName": "Tagged", "tags": [7]},
                {"id": 61, "authorName": "Untagged", "tags": []},
            ]
        ),
        "command": respx.post(f"{_READARR_API}/command").respond(201, json={"id": 1}),
    }


def _readarr(tag_filter: TagFilterPolicy, **kwargs: Any) -> Instance:
    return dataclasses.replace(
        make_instance(
            instance_id=4,
            itype=InstanceType.readarr,
            upgrade_enabled=True,
            upgrade_batch_size=5,
            upgrade_hourly_cap=5,
            **kwargs,
        ),
        tag_filter=tag_filter,
    )


def _commands(route: respx.Route) -> list[dict[str, Any]]:
    return [json.loads(call.request.content) for call in route.calls]


@pytest.mark.parametrize(
    ("policy", "searched", "reason"),
    [
        (TagFilterPolicy(include=("keep",)), 0, "tag filter (no included tag)"),
        (TagFilterPolicy(exclude=("keep",)), 1, "tag filter (excluded tag)"),
        (TagFilterPolicy(upgrade_exclude=("keep",)), 1, "tag filter (excluded tag)"),
    ],
    ids=["include", "exclude", "upgrade-exclude"],
)
@pytest.mark.parametrize("mode", [ReadarrSearchMode.book, ReadarrSearchMode.author_context])
@pytest.mark.asyncio()
@respx.mock
async def test_readarr_upgrade_pass_filters_by_the_author_tags(
    seeded_instances: None,
    mode: ReadarrSearchMode,
    policy: TagFilterPolicy,
    searched: int,
    reason: str,
) -> None:
    """The #1026 case: tags come from the author list, not from the library book."""
    routes = _serve_readarr()
    if mode is ReadarrSearchMode.book:
        ids = (501, 502)
        commands = [{"name": "BookSearch", "bookIds": [book_id]} for book_id in ids]
    else:
        ids = (-60_000, -61_000)
        commands = [{"name": "AuthorSearch", "authorId": author_id} for author_id in (60, 61)]

    await run_instance_search(_readarr(policy, upgrade_readarr_search_mode=mode), MASTER_KEY)

    assert _commands(routes["command"]) == [commands[searched]]
    assert sorted(_rows_for(await get_log_rows(), "upgrade")) == [
        ("searched", ids[searched], None),
        ("skipped", ids[1 - searched], reason),
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_readarr_unreadable_author_list_defers_only_the_labelled_upgrade_pass(
    seeded_instances: None, caplog: pytest.LogCaptureFixture
) -> None:
    """With every library book's tags unknown the pass waits; the next good read searches."""
    routes = _serve_readarr()
    routes["missing"].mock(return_value=_page([{**_BOOK_RECORD, "author": None}]))
    routes["author"].mock(side_effect=[httpx.Response(500)] * 2 + [routes["author"].return_value])
    instance = _readarr(TagFilterPolicy(upgrade_exclude=("keep",)))

    with caplog.at_level("WARNING"):
        await run_instance_search(instance, MASTER_KEY)

    assert _searched_ids(routes["command"], "bookIds") == [401]
    assert f"upgrade pool fetch deferred: author list: {_AUTHOR_500}" in caplog.text
    assert _rows_for(await get_log_rows(), "upgrade") == []

    routes["missing"].mock(return_value=_page([]))
    await run_instance_search(instance, MASTER_KEY)

    assert _searched_ids(routes["command"], "bookIds") == [401, 502]


@pytest.mark.asyncio()
@respx.mock
async def test_readarr_refused_author_list_fails_the_labelled_upgrade_pass(
    seeded_instances: None,
) -> None:
    routes = _serve_readarr()
    routes["author"].respond(200, text="<html>Sign in</html>")

    await run_instance_search(_readarr(TagFilterPolicy(include=("keep",))), MASTER_KEY)

    assert not routes["command"].called
    assert [(r["action"], r["message"]) for r in await get_log_rows()] == [
        (
            "error",
            "upgrade pool fetch failed: author list: answer was not JSON, such as a login page",
        )
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_readarr_unreadable_author_list_is_no_failure_when_nothing_is_upgradeable(
    seeded_instances: None,
) -> None:
    routes = _serve_readarr()
    fileless = {"id": 501, "authorId": 60, "title": "No file", "monitored": True}
    routes["library"].respond(json=[fileless])
    routes["author"].respond(401)

    await run_instance_search(_readarr(TagFilterPolicy(exclude=("keep",))), MASTER_KEY)

    assert [(r["action"], r["message"]) for r in await get_log_rows()] == [
        ("info", "nothing to upgrade right now")
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_readarr_library_book_of_an_unlisted_author_is_skipped_on_its_own(
    seeded_instances: None,
) -> None:
    routes = _serve_readarr()
    routes["author"].respond(json=[{"id": 61, "authorName": "Untagged", "tags": []}])

    await run_instance_search(_readarr(TagFilterPolicy(exclude=("keep",))), MASTER_KEY)

    assert _rows_for(await get_log_rows(), "upgrade") == [
        ("skipped", 501, "tag filter (tags unknown)"),
        ("searched", 502, None),
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_readarr_without_labels_searches_when_the_author_list_is_unreadable(
    seeded_instances: None,
) -> None:
    routes = _serve_readarr()
    routes["author"].respond(500)

    await run_instance_search(_readarr(TagFilterPolicy()), MASTER_KEY)

    assert _searched_ids(routes["command"], "bookIds") == [501, 502]


@pytest.mark.asyncio()
@respx.mock
async def test_readarr_reconcile_reads_the_library_without_the_author_list() -> None:
    """Upgrade cooldown cleanup needs ids only, so it doesn't wait on the authors."""
    routes = _serve_readarr()
    routes["author"].respond(500)
    instance = _readarr(TagFilterPolicy(upgrade_exclude=("keep",)))

    async with readarr_adapter.make_client(instance) as client:
        sets = await readarr_adapter.fetch_reconcile_sets(client, instance)

    assert sets.upgrade == {("book", 501), ("book", 502)}
    assert not routes["author"].called


@pytest.mark.asyncio()
@respx.mock
async def test_readarr_missing_row_without_author_is_filtered_by_the_author_tags(
    seeded_instances: None,
) -> None:
    routes = _serve_readarr()
    routes["missing"].mock(return_value=_page([{**_BOOK_RECORD, "author": None}]))

    await run_instance_search(_readarr(TagFilterPolicy(missing_exclude=("keep",))), MASTER_KEY)

    assert _rows_for(await get_log_rows(), "missing") == [
        ("skipped", 401, "tag filter (excluded tag)")
    ]


@pytest.mark.parametrize(
    "failure",
    [{"return_value": httpx.Response(500)}, {"side_effect": httpx.ReadTimeout("")}],
    ids=["500", "timeout"],
)
@pytest.mark.parametrize("labelled", ["missing", "cutoff"])
@pytest.mark.asyncio()
@respx.mock
async def test_readarr_unreadable_author_list_holds_back_only_the_books_it_would_describe(
    seeded_instances: None, labelled: str, failure: dict[str, Any]
) -> None:
    """A labelled pass still searches books with an author, and the other passes run as usual."""
    routes = _serve_readarr()
    books = [{**_BOOK_RECORD, "author": None}, {**_BOOK_RECORD, "id": 402}]
    routes[labelled].mock(return_value=_page(books))
    routes["author"].mock(**failure)
    policy = TagFilterPolicy(**{f"{labelled}_exclude": ("keep",)})

    await run_instance_search(_readarr(policy, cutoff_enabled=True), MASTER_KEY)

    assert _searched_ids(routes["command"], "bookIds") == [402, 501, 502]
    assert _rows_for(await get_log_rows(), labelled) == [
        ("skipped", 401, "tag filter (tags unknown)"),
        ("searched", 402, None),
    ]
