"""Tests for WhisparrV3Client - all HTTP calls mocked with respx."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from houndarr.clients.whisparr_v3 import (
    LibraryWhisparrV3Movie,
    MissingWhisparrV3Movie,
    WhisparrV3Client,
)

BASE = "http://whisparr-v3:6969"
API_KEY = "test-api-key"

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def client() -> WhisparrV3Client:
    return WhisparrV3Client(url=BASE, api_key=API_KEY)


# ---------------------------------------------------------------------------
# Sample movie records (Radarr-style API)
# ---------------------------------------------------------------------------

_MOVIE_RECORD_MISSING = {
    "id": 101,
    "title": "Scene One",
    "year": 2024,
    "status": "released",
    "minimumAvailability": "released",
    "isAvailable": True,
    "releaseDate": "2024-06-15T00:00:00Z",
    "hasFile": False,
    "monitored": True,
}

_MOVIE_RECORD_WITH_FILE = {
    "id": 102,
    "title": "Scene Two",
    "year": 2023,
    "status": "released",
    "minimumAvailability": "released",
    "isAvailable": True,
    "releaseDate": "2023-01-10T00:00:00Z",
    "hasFile": True,
    "monitored": True,
    "movieFile": {"qualityCutoffNotMet": True},
}

_MOVIE_RECORD_UNMONITORED = {
    "id": 103,
    "title": "Scene Three",
    "year": 2024,
    "hasFile": False,
    "monitored": False,
}

_MOVIE_RECORD_CUTOFF_MET = {
    "id": 104,
    "title": "Scene Four",
    "year": 2024,
    "hasFile": True,
    "monitored": True,
    "movieFile": {"qualityCutoffNotMet": False},
}

_ALL_MOVIES = [
    _MOVIE_RECORD_MISSING,
    _MOVIE_RECORD_WITH_FILE,
    _MOVIE_RECORD_UNMONITORED,
    _MOVIE_RECORD_CUTOFF_MET,
]


# ---------------------------------------------------------------------------
# ping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_ping_success(client: WhisparrV3Client) -> None:
    respx.get(f"{BASE}/api/v3/system/status").mock(
        return_value=httpx.Response(200, json={"appName": "Whisparr", "version": "3.3.2.604"})
    )
    result = await client.ping()
    assert result is not None
    assert result.app_name == "Whisparr"
    assert result.version == "3.3.2.604"


@pytest.mark.asyncio()
@respx.mock
async def test_ping_non_2xx_raises(client: WhisparrV3Client) -> None:
    respx.get(f"{BASE}/api/v3/system/status").mock(return_value=httpx.Response(401))
    with pytest.raises(httpx.HTTPStatusError):
        await client.ping()


# ---------------------------------------------------------------------------
# get_missing - fetches /api/v3/movie and filters client-side
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_filters_monitored_no_file(client: WhisparrV3Client) -> None:
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=_ALL_MOVIES))
    results = await client.get_missing(page=1, page_size=10)
    assert len(results) == 1
    movie = results[0]
    assert isinstance(movie, MissingWhisparrV3Movie)
    assert movie.movie_id == 101
    assert movie.title == "Scene One"
    assert movie.year == 2024
    assert movie.release_date == "2024-06-15T00:00:00Z"


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_empty_library(client: WhisparrV3Client) -> None:
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=[]))
    results = await client.get_missing()
    assert results == []


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_pagination(client: WhisparrV3Client) -> None:
    """Client-side pagination returns correct slices."""
    movies = [
        {
            **_MOVIE_RECORD_MISSING,
            "id": i,
            "title": f"Movie {i}",
            "releaseDate": f"2024-0{i}-01T00:00:00Z",
        }
        for i in range(1, 6)
    ]
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=movies))
    page1 = await client.get_missing(page=1, page_size=2)
    assert len(page1) == 2
    assert page1[0].movie_id == 1

    page2 = await client.get_missing(page=2, page_size=2)
    assert len(page2) == 2
    assert page2[0].movie_id == 3

    page3 = await client.get_missing(page=3, page_size=2)
    assert len(page3) == 1
    assert page3[0].movie_id == 5


@pytest.mark.asyncio()
@pytest.mark.parametrize("kind", ["missing", "cutoff"])
@respx.mock
async def test_wanted_lists_are_oldest_release_first(client: WhisparrV3Client, kind: str) -> None:
    """Undated items come first, and equal dates keep ID order across the page boundary."""
    record = _MOVIE_RECORD_MISSING if kind == "missing" else _MOVIE_RECORD_WITH_FILE
    undated = {name: value for name, value in record.items() if name != "releaseDate"}
    movies = [
        {**record, "id": 7, "releaseDate": "2024-03-01T00:00:00Z"},
        {**record, "id": 6, "releaseDate": None},
        {**record, "id": 5, "releaseDate": "2022-11-20T00:00:00Z"},
        {**record, "id": 4, "releaseDate": "2024-03-01T00:00:00Z"},
        {**record, "id": 3, "releaseDate": "2023-08-05T00:00:00Z"},
        {**undated, "id": 2},
    ]
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=movies))
    fetch = client.get_missing if kind == "missing" else client.get_cutoff_unmet

    page1 = await fetch(page=1, page_size=5)
    page2 = await fetch(page=2, page_size=5)

    assert [m.movie_id for m in page1] == [2, 6, 5, 3, 4]
    assert [m.movie_id for m in page2] == [7]


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_caches_library(client: WhisparrV3Client) -> None:
    """Library should be fetched only once per client instance."""
    route = respx.get(f"{BASE}/api/v3/movie").mock(
        return_value=httpx.Response(200, json=_ALL_MOVIES)
    )
    await client.get_missing(page=1, page_size=10)
    await client.get_missing(page=2, page_size=10)
    assert route.call_count == 1


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_non_2xx_raises(client: WhisparrV3Client) -> None:
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        await client.get_missing()


# ---------------------------------------------------------------------------
# search - MoviesSearch (movieIds is an array)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_search_posts_correct_payload(client: WhisparrV3Client) -> None:
    route = respx.post(f"{BASE}/api/v3/command").mock(
        return_value=httpx.Response(201, json={"id": 1, "name": "MoviesSearch"})
    )
    await client.search(101)
    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body["name"] == "MoviesSearch"
    assert body["movieIds"] == [101]


@pytest.mark.asyncio()
@respx.mock
async def test_search_non_2xx_raises(client: WhisparrV3Client) -> None:
    respx.post(f"{BASE}/api/v3/command").mock(return_value=httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        await client.search(101)


# ---------------------------------------------------------------------------
# get_cutoff_unmet - filters for has_file=True + qualityCutoffNotMet=True
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_get_cutoff_unmet_filters_correctly(client: WhisparrV3Client) -> None:
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=_ALL_MOVIES))
    results = await client.get_cutoff_unmet(page=1, page_size=10)
    assert len(results) == 1
    assert results[0].movie_id == 102
    assert results[0].title == "Scene Two"


@pytest.mark.asyncio()
@respx.mock
async def test_get_cutoff_unmet_empty(client: WhisparrV3Client) -> None:
    all_met = [{**_MOVIE_RECORD_CUTOFF_MET}]
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=all_met))
    results = await client.get_cutoff_unmet()
    assert results == []


# ---------------------------------------------------------------------------
# get_library - returns all movies with file/cutoff metadata
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_get_library_returns_all(client: WhisparrV3Client) -> None:
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=_ALL_MOVIES))
    results = await client.get_library()
    assert len(results) == 4
    assert all(isinstance(m, LibraryWhisparrV3Movie) for m in results)
    cutoff_met_movie = next(m for m in results if m.movie_id == 104)
    assert cutoff_met_movie.cutoff_met is True
    cutoff_unmet_movie = next(m for m in results if m.movie_id == 102)
    assert cutoff_unmet_movie.cutoff_met is False
    assert cutoff_unmet_movie.release_date == "2023-01-10T00:00:00Z"


@pytest.mark.asyncio()
@pytest.mark.parametrize("movie_file", [None, {}])
@respx.mock
async def test_unreported_cutoff_counts_as_not_met(
    client: WhisparrV3Client, movie_file: dict[str, object] | None
) -> None:
    """The cutoff list, its total and the library agree on a file with no cutoff state."""
    movie = {**_MOVIE_RECORD_WITH_FILE, "movieFile": movie_file}
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=[movie]))

    assert [m.movie_id for m in await client.get_cutoff_unmet()] == [102]
    assert await client.get_wanted_total("cutoff") == 1
    assert [m.cutoff_met for m in await client.get_library()] == [False]


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("item_type", "is_scene"),
    [
        ({"itemType": "scene"}, True),
        ({"itemType": "movie"}, False),
        ({"itemType": None}, False),
        ({}, False),
    ],
)
@respx.mock
async def test_only_a_scene_is_marked_as_one(
    client: WhisparrV3Client, item_type: dict[str, object], is_scene: bool
) -> None:
    movies = [{**_MOVIE_RECORD_MISSING, **item_type}, {**_MOVIE_RECORD_WITH_FILE, **item_type}]
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=movies))

    assert [m.is_scene for m in await client.get_missing()] == [is_scene]
    assert [m.is_scene for m in await client.get_cutoff_unmet()] == [is_scene]
    assert [m.is_scene for m in await client.get_library()] == [is_scene, is_scene]


@pytest.mark.asyncio()
@pytest.mark.parametrize("year", [0, None])
@respx.mock
async def test_item_without_a_year_is_left_out_of_missing_only(
    client: WhisparrV3Client, year: int | None
) -> None:
    """As in v3's own lists: its missing list needs a year, its cutoff list doesn't."""
    movies = [
        {**_MOVIE_RECORD_MISSING, "year": year},
        {**_MOVIE_RECORD_MISSING, "id": 105},
        {**_MOVIE_RECORD_WITH_FILE, "year": year},
    ]
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=movies))

    assert [m.movie_id for m in await client.get_missing()] == [105]
    assert await client.get_wanted_total("missing") == 1
    assert [m.movie_id for m in await client.get_cutoff_unmet()] == [102]
    assert await client.get_wanted_total("cutoff") == 1


# ---------------------------------------------------------------------------
# Context manager
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_context_manager() -> None:
    respx.get(f"{BASE}/api/v3/system/status").mock(return_value=httpx.Response(200, json={}))
    async with WhisparrV3Client(url=BASE, api_key=API_KEY) as c:
        result = await c.ping()
    assert result is not None


@pytest.mark.asyncio()
@respx.mock
async def test_get_wanted_total_counts_from_cache(client: WhisparrV3Client) -> None:
    movies = [
        {"id": 1, "monitored": True, "hasFile": False, "title": "A", "year": 2020},
        {"id": 2, "monitored": True, "hasFile": False, "title": "B", "year": 2020},
        {"id": 3, "monitored": False, "hasFile": False, "title": "C", "year": 2020},
        {
            "id": 4,
            "monitored": True,
            "hasFile": True,
            "title": "D",
            "year": 2020,
            "movieFile": {"qualityCutoffNotMet": True},
        },
        {
            "id": 5,
            "monitored": True,
            "hasFile": True,
            "title": "E",
            "year": 2020,
            "movieFile": {"qualityCutoffNotMet": False},
        },
    ]
    respx.get(f"{BASE}/api/v3/movie").mock(return_value=httpx.Response(200, json=movies))

    assert await client.get_wanted_total("missing") == 2
    assert await client.get_wanted_total("cutoff") == 1
