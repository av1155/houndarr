"""Tests for ReadarrClient - all HTTP calls mocked with respx."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx
from pydantic import ValidationError

from houndarr.clients.base import WantedKind
from houndarr.clients.readarr import MissingBook, ReadarrClient
from houndarr.enums import SearchKind

BASE = "http://readarr:8787"
API_KEY = "test-api-key"

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def client() -> ReadarrClient:
    return ReadarrClient(url=BASE, api_key=API_KEY)


# ---------------------------------------------------------------------------
# ping - uses /api/v1/system/status (NOT v3)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_ping_success(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/system/status").mock(
        return_value=httpx.Response(200, json={"appName": "Readarr", "version": "0.4.20"})
    )
    result = await client.ping()
    assert result is not None
    assert result.app_name == "Readarr"


@pytest.mark.asyncio()
@respx.mock
async def test_ping_non_2xx_returns_none(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/system/status").mock(return_value=httpx.Response(401))
    assert await client.ping() is None


@pytest.mark.asyncio()
@respx.mock
async def test_ping_network_error_returns_none(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/system/status").mock(side_effect=httpx.ConnectError("refused"))
    assert await client.ping() is None


# ---------------------------------------------------------------------------
# get_missing - /api/v1/wanted/missing
# ---------------------------------------------------------------------------

_BOOK_RECORD = {
    "id": 401,
    "authorId": 60,
    "title": "Test Book",
    "releaseDate": "2023-06-01T00:00:00Z",
    "author": {"id": 60, "authorName": "Test Author"},
}

_MISSING_RESPONSE = {"page": 1, "pageSize": 10, "totalRecords": 1, "records": [_BOOK_RECORD]}


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_returns_books(client: ReadarrClient) -> None:
    route = respx.get(f"{BASE}/api/v1/wanted/missing").mock(
        return_value=httpx.Response(200, json=_MISSING_RESPONSE)
    )
    results = await client.get_missing(page=1, page_size=10)
    assert len(results) == 1
    book = results[0]
    assert isinstance(book, MissingBook)
    assert book.book_id == 401
    assert book.author_id == 60
    assert book.author_name == "Test Author"
    assert book.title == "Test Book"
    assert book.release_date == "2023-06-01T00:00:00Z"
    request = route.calls[0].request
    assert request.url.params["monitored"] == "true"
    assert request.url.params["includeAuthor"] == "true"
    assert request.url.params["sortKey"] == "releaseDate"
    assert request.url.params["sortDirection"] == "ascending"


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_empty(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/wanted/missing").mock(
        return_value=httpx.Response(
            200, json={"page": 1, "pageSize": 10, "totalRecords": 0, "records": []}
        )
    )
    results = await client.get_missing()
    assert results == []


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_null_release_date(client: ReadarrClient) -> None:
    record = {**_BOOK_RECORD, "releaseDate": None}
    respx.get(f"{BASE}/api/v1/wanted/missing").mock(
        return_value=httpx.Response(200, json={"records": [record]})
    )
    results = await client.get_missing()
    assert results[0].release_date is None


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_author_id_fallback(client: ReadarrClient) -> None:
    """When authorId is missing, falls back to author.id."""
    record = {
        "id": 402,
        "title": "Fallback Book",
        "releaseDate": None,
        "author": {"id": 88, "authorName": "Fallback Author"},
    }
    respx.get(f"{BASE}/api/v1/wanted/missing").mock(
        return_value=httpx.Response(200, json={"records": [record]})
    )
    results = await client.get_missing()
    assert results[0].author_id == 88
    assert results[0].author_name == "Fallback Author"


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_no_author_object(client: ReadarrClient) -> None:
    """When author key is entirely missing, defaults to 0 / empty string."""
    record = {"id": 403, "title": "Orphan Book", "releaseDate": None}
    respx.get(f"{BASE}/api/v1/wanted/missing").mock(
        return_value=httpx.Response(200, json={"records": [record]})
    )
    results = await client.get_missing()
    assert results[0].author_id == 0
    assert results[0].author_name == ""


@pytest.mark.asyncio()
@respx.mock
async def test_get_missing_non_2xx_raises(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/wanted/missing").mock(return_value=httpx.Response(403))
    with pytest.raises(httpx.HTTPStatusError):
        await client.get_missing()


# ---------------------------------------------------------------------------
# search - BookSearch (bookIds is an array)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_search_posts_correct_payload(client: ReadarrClient) -> None:
    route = respx.post(f"{BASE}/api/v1/command").mock(
        return_value=httpx.Response(201, json={"id": 1, "name": "BookSearch"})
    )
    await client.search(401)
    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body["name"] == "BookSearch"
    assert body["bookIds"] == [401]


@pytest.mark.asyncio()
@respx.mock
async def test_search_non_2xx_raises(client: ReadarrClient) -> None:
    respx.post(f"{BASE}/api/v1/command").mock(return_value=httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        await client.search(401)


# ---------------------------------------------------------------------------
# search_author - AuthorSearch (authorId is a scalar)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_search_author_posts_correct_payload(client: ReadarrClient) -> None:
    route = respx.post(f"{BASE}/api/v1/command").mock(
        return_value=httpx.Response(201, json={"id": 2, "name": "AuthorSearch"})
    )
    await client.search_author(60)
    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body["name"] == "AuthorSearch"
    assert body["authorId"] == 60


@pytest.mark.asyncio()
@respx.mock
async def test_search_author_non_2xx_raises(client: ReadarrClient) -> None:
    respx.post(f"{BASE}/api/v1/command").mock(return_value=httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        await client.search_author(60)


# ---------------------------------------------------------------------------
# get_cutoff_unmet - /api/v1/wanted/cutoff
# ---------------------------------------------------------------------------

_CUTOFF_RESPONSE = {
    "page": 1,
    "pageSize": 10,
    "totalRecords": 1,
    "records": [_BOOK_RECORD],
}


@pytest.mark.asyncio()
@respx.mock
async def test_get_cutoff_unmet_returns_books(client: ReadarrClient) -> None:
    route = respx.get(f"{BASE}/api/v1/wanted/cutoff").mock(
        return_value=httpx.Response(200, json=_CUTOFF_RESPONSE)
    )
    results = await client.get_cutoff_unmet(page=1, page_size=10)
    assert len(results) == 1
    book = results[0]
    assert isinstance(book, MissingBook)
    assert book.book_id == 401
    assert book.author_name == "Test Author"
    request = route.calls[0].request
    assert request.url.params["monitored"] == "true"
    assert request.url.params["includeAuthor"] == "true"


@pytest.mark.asyncio()
@respx.mock
async def test_get_cutoff_unmet_empty(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/wanted/cutoff").mock(
        return_value=httpx.Response(
            200, json={"page": 1, "pageSize": 10, "totalRecords": 0, "records": []}
        )
    )
    results = await client.get_cutoff_unmet()
    assert results == []


@pytest.mark.asyncio()
@respx.mock
async def test_get_cutoff_unmet_non_2xx_raises(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/wanted/cutoff").mock(return_value=httpx.Response(403))
    with pytest.raises(httpx.HTTPStatusError):
        await client.get_cutoff_unmet()


# ---------------------------------------------------------------------------
# Author lookup: /book never embeds the author, /wanted sometimes sends null
# ---------------------------------------------------------------------------

_LIBRARY_BOOK = {
    "id": 501,
    "authorId": 60,
    "title": "Owned Book",
    "monitored": True,
    "releaseDate": "2020-06-01T00:00:00Z",
    "statistics": {"bookFileCount": 1},
}
_AUTHORS = [
    {"id": 60, "authorName": "Tagged Author", "tags": [7, 9]},
    {"id": 61, "authorName": "Untagged Author", "tags": []},
]
_READERS = [
    pytest.param("missing", ReadarrClient.get_missing, id="missing"),
    pytest.param("cutoff", ReadarrClient.get_cutoff_unmet, id="cutoff"),
    pytest.param("upgrade", ReadarrClient.get_books, id="upgrade"),
]
_BAD_AUTHOR_LISTS = [
    pytest.param({"return_value": httpx.Response(500)}, httpx.HTTPStatusError, id="500"),
    pytest.param(
        {"return_value": httpx.Response(200, text="<html>Sign in</html>")},
        json.JSONDecodeError,
        id="login-page",
    ),
    pytest.param(
        {"return_value": httpx.Response(200, json={"id": 60})}, ValidationError, id="not-a-list"
    ),
    pytest.param(
        {"return_value": httpx.Response(200, json=[{"id": 60, "tags": "7"}])},
        ValidationError,
        id="bad-row",
    ),
    pytest.param({"side_effect": httpx.ConnectError("refused")}, httpx.ConnectError, id="refused"),
]


def _serve_books_without_author() -> respx.Route:
    """Serve one book on every list as Readarr sends it, and return the author route."""
    wanted = {"totalRecords": 1, "records": [{**_BOOK_RECORD, "author": None}]}
    for kind in ("missing", "cutoff"):
        respx.get(f"{BASE}/api/v1/wanted/{kind}").respond(json=wanted)
    respx.get(f"{BASE}/api/v1/book").respond(json=[_LIBRARY_BOOK])
    return respx.get(f"{BASE}/api/v1/author").respond(json=_AUTHORS)


@pytest.mark.asyncio()
@respx.mock
async def test_library_books_take_name_and_tags_from_the_author_list(
    client: ReadarrClient,
) -> None:
    book_route = respx.get(f"{BASE}/api/v1/book").respond(
        json=[_LIBRARY_BOOK, {**_LIBRARY_BOOK, "id": 502, "authorId": 61}]
    )
    respx.get(f"{BASE}/api/v1/author").respond(json=_AUTHORS)

    books = await client.get_books()

    assert [(b.book_id, b.author_name, b.tags) for b in books] == [
        (501, "Tagged Author", (7, 9)),
        (502, "Untagged Author", ()),
    ]
    assert not book_route.calls[0].request.url.params


@pytest.mark.parametrize("kind", ["missing", "cutoff"])
@pytest.mark.asyncio()
@respx.mock
async def test_wanted_row_without_author_takes_name_and_tags_from_the_author_list(
    client: ReadarrClient, kind: WantedKind
) -> None:
    embedded = {"id": 60, "authorName": "Embedded Author", "tags": [3]}
    respx.get(f"{BASE}/api/v1/wanted/{kind}").respond(
        json={
            "records": [
                {**_BOOK_RECORD, "author": None},
                {**_BOOK_RECORD, "id": 402, "author": embedded},
            ]
        }
    )
    respx.get(f"{BASE}/api/v1/author").respond(json=_AUTHORS)

    page = await client.get_wanted_page(kind, page=1, page_size=10)

    assert [(b.book_id, b.author_name, b.tags) for b in page.items] == [
        (401, "Tagged Author", (7, 9)),
        (402, "Embedded Author", (3,)),
    ]


@pytest.mark.asyncio()
@respx.mock
async def test_author_without_a_name_still_gives_tags(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/book").respond(json=[_LIBRARY_BOOK])
    respx.get(f"{BASE}/api/v1/author").respond(json=[{"id": 60, "authorName": None, "tags": [7]}])

    [book] = await client.get_books()

    assert (book.author_name, book.tags) == ("", (7,))


@pytest.mark.asyncio()
@respx.mock
async def test_author_list_is_read_once_per_client(client: ReadarrClient) -> None:
    author_route = _serve_books_without_author()

    await client.get_missing()
    await client.get_cutoff_unmet()
    await client.get_books()

    assert author_route.call_count == 1


@pytest.mark.asyncio()
@respx.mock
async def test_no_author_request_when_every_row_embeds_its_author(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/wanted/missing").respond(json=_MISSING_RESPONSE)
    author_route = respx.get(f"{BASE}/api/v1/author").respond(json=_AUTHORS)

    await client.get_missing()

    assert not author_route.called


@pytest.mark.parametrize(("answer", "_error"), _BAD_AUTHOR_LISTS)
@pytest.mark.parametrize(("kind", "read"), _READERS)
@pytest.mark.asyncio()
@respx.mock
async def test_unreadable_author_list_does_not_stop_a_pass_without_tag_filter(
    kind: str, read: Any, answer: dict[str, Any], _error: type[Exception]
) -> None:
    author_route = _serve_books_without_author()
    author_route.mock(**answer)
    others = frozenset(SearchKind) - {SearchKind(kind)}
    client = ReadarrClient(url=BASE, api_key=API_KEY, tag_filtered=others)

    [book] = await read(client)
    await read(client)

    assert (book.author_id, book.author_name, book.tags) == (60, "", ())
    assert author_route.call_count == 1


@pytest.mark.parametrize(("answer", "error"), _BAD_AUTHOR_LISTS)
@pytest.mark.parametrize(("kind", "read"), _READERS)
@pytest.mark.asyncio()
@respx.mock
async def test_unreadable_author_list_raises_on_a_tag_filtered_pass(
    kind: str, read: Any, answer: dict[str, Any], error: type[Exception]
) -> None:
    author_route = _serve_books_without_author()
    author_route.mock(**answer)
    client = ReadarrClient(url=BASE, api_key=API_KEY, tag_filtered={SearchKind(kind)})

    for _ in range(2):
        with pytest.raises(error):
            await read(client)

    assert author_route.call_count == 1


@pytest.mark.asyncio()
@respx.mock
async def test_snapshot_walk_survives_an_unreadable_author_list() -> None:
    """The dashboard and reconcile walks need book ids only, whatever the tag filter."""
    _serve_books_without_author().respond(500)
    client = ReadarrClient(url=BASE, api_key=API_KEY, tag_filtered=frozenset(SearchKind))

    page = await client.get_wanted_page("missing", page=1, page_size=10)

    assert page.ids == (401,)


# ---------------------------------------------------------------------------
# Timeout propagation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_timeout_propagates(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/wanted/missing").mock(side_effect=httpx.ReadTimeout("timed out"))
    with pytest.raises(httpx.ReadTimeout):
        await client.get_missing()


# ---------------------------------------------------------------------------
# Context manager
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
@respx.mock
async def test_context_manager() -> None:
    respx.get(f"{BASE}/api/v1/system/status").mock(return_value=httpx.Response(200, json={}))
    async with ReadarrClient(url=BASE, api_key=API_KEY) as c:
        result = await c.ping()
    assert result is not None


@pytest.mark.asyncio()
@respx.mock
async def test_get_wanted_total_missing(client: ReadarrClient) -> None:
    respx.get(f"{BASE}/api/v1/wanted/missing").mock(
        return_value=httpx.Response(200, json={"totalRecords": 150, "records": []})
    )
    assert await client.get_wanted_total("missing") == 150
