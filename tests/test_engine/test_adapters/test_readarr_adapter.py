"""Tests for the Readarr adapter functions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from houndarr.clients.base import WantedPage
from houndarr.clients.readarr import MissingBook, ReadarrClient
from houndarr.engine.adapters import _common
from houndarr.engine.adapters.readarr import (
    _author_context_label,
    _author_item_id,
    _book_label,
    adapt_cutoff,
    adapt_missing,
    dispatch_search,
    fetch_instance_snapshot,
    make_client,
)
from houndarr.engine.candidates import SearchCandidate
from houndarr.services.instances import (
    CutoffPolicy,
    Instance,
    InstanceCore,
    InstanceTimestamps,
    InstanceType,
    MissingPolicy,
    ReadarrSearchMode,
    RuntimeSnapshot,
    SchedulePolicy,
    SearchOrder,
    TagFilterPolicy,
    UpgradePolicy,
)
from tests.test_engine.test_adapters._wanted import serve_wanted

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_OLD_DATE = "2020-01-01T00:00:00Z"


def _make_instance(
    *,
    readarr_search_mode: ReadarrSearchMode = ReadarrSearchMode.book,
    post_release_grace_hrs: int = 24,
) -> Instance:
    return Instance(
        core=InstanceCore(
            id=4,
            name="Readarr Test",
            type=InstanceType.readarr,
            url="http://readarr:8787",
            api_key="test-key",
            enabled=True,
        ),
        missing=MissingPolicy(
            batch_size=10,
            sleep_interval_mins=15,
            hourly_cap=20,
            cooldown_days=7,
            post_release_grace_hrs=post_release_grace_hrs,
            queue_limit=0,
            readarr_search_mode=readarr_search_mode,
        ),
        cutoff=CutoffPolicy(
            cutoff_enabled=False,
            cutoff_batch_size=5,
            cutoff_cooldown_days=21,
            cutoff_hourly_cap=1,
        ),
        upgrade=UpgradePolicy(),
        schedule=SchedulePolicy(search_order=SearchOrder.chronological),
        tag_filter=TagFilterPolicy(),
        snapshot=RuntimeSnapshot(),
        timestamps=InstanceTimestamps(
            created_at="2024-01-01T00:00:00Z",
            updated_at="2024-01-01T00:00:00Z",
        ),
    )


def _make_book(
    *,
    book_id: int = 401,
    author_id: int = 60,
    author_name: str = "Test Author",
    title: str = "Test Book",
    release_date: str | None = _OLD_DATE,
) -> MissingBook:
    return MissingBook(
        book_id=book_id,
        author_id=author_id,
        author_name=author_name,
        title=title,
        release_date=release_date,
    )


# ---------------------------------------------------------------------------
# Label builders
# ---------------------------------------------------------------------------


class TestBookLabel:
    """Verify _book_label output."""

    def test_basic(self):
        item = _make_book(author_name="Tolkien", title="The Hobbit")
        assert _book_label(item) == "Tolkien - The Hobbit"

    def test_unknown_author(self):
        item = _make_book(author_name="", title="Some Book")
        assert _book_label(item) == "Unknown Author - Some Book"

    def test_unknown_book(self):
        item = _make_book(author_name="Author", title="")
        assert _book_label(item) == "Author - Unknown Book"

    def test_both_unknown(self):
        item = _make_book(author_name="", title="")
        assert _book_label(item) == "Unknown Author - Unknown Book"


class TestAuthorContextLabel:
    """Verify _author_context_label output."""

    def test_basic(self):
        item = _make_book(author_name="Asimov")
        assert _author_context_label(item) == "Asimov (author-context)"

    def test_unknown_author(self):
        item = _make_book(author_name="")
        assert _author_context_label(item) == "Unknown Author (author-context)"


# ---------------------------------------------------------------------------
# Author item ID
# ---------------------------------------------------------------------------


class TestAuthorItemId:
    """Verify _author_item_id formula."""

    def test_basic(self):
        assert _author_item_id(60) == -(60 * 1000)

    def test_negative_result(self):
        assert _author_item_id(60) == -60000

    def test_large_author(self):
        assert _author_item_id(999) == -999000

    def test_distinct_ids(self):
        assert _author_item_id(1) != _author_item_id(2)


# ---------------------------------------------------------------------------
# adapt_missing - book mode
# ---------------------------------------------------------------------------


class TestAdaptMissingBookMode:
    """Verify adapt_missing in book mode."""

    def test_basic_fields(self):
        instance = _make_instance()
        item = _make_book()
        candidate = adapt_missing(item, instance)

        assert isinstance(candidate, SearchCandidate)
        assert candidate.item_id == 401
        assert candidate.item_type == "book"
        assert candidate.label == "Test Author - Test Book"
        assert candidate.group_key is None
        assert candidate.search_payload == {"command": "BookSearch", "book_id": 401}

    def test_released_no_unreleased_reason(self):
        instance = _make_instance()
        item = _make_book(release_date=_OLD_DATE)
        candidate = adapt_missing(item, instance)
        assert candidate.unreleased_reason is None

    def test_unreleased_within_delay(self):
        instance = _make_instance(post_release_grace_hrs=24)
        recent = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        item = _make_book(release_date=recent)
        candidate = adapt_missing(item, instance)
        assert candidate.unreleased_reason == "post-release grace (24h)"

    def test_null_release_date_is_eligible(self):
        instance = _make_instance(post_release_grace_hrs=24)
        item = _make_book(release_date=None)
        candidate = adapt_missing(item, instance)
        assert candidate.unreleased_reason is None

    def test_empty_release_date_is_eligible(self):
        instance = _make_instance(post_release_grace_hrs=24)
        item = _make_book(release_date="")
        candidate = adapt_missing(item, instance)
        assert candidate.unreleased_reason is None

    def test_boundary_exact_delay(self):
        instance = _make_instance(post_release_grace_hrs=24)
        exactly_past = (datetime.now(UTC) - timedelta(hours=24, seconds=1)).isoformat()
        item = _make_book(release_date=exactly_past)
        candidate = adapt_missing(item, instance)
        assert candidate.unreleased_reason is None


# ---------------------------------------------------------------------------
# adapt_missing - author-context mode
# ---------------------------------------------------------------------------


class TestAdaptMissingAuthorContext:
    """Verify adapt_missing in author-context mode."""

    def test_basic_fields(self):
        instance = _make_instance(readarr_search_mode=ReadarrSearchMode.author_context)
        item = _make_book(author_id=60)
        candidate = adapt_missing(item, instance)

        assert candidate.item_id == _author_item_id(60)
        assert candidate.item_type == "book"
        assert candidate.label == "Test Author (author-context)"
        assert candidate.group_key == (60, 0)
        assert candidate.search_payload == {
            "command": "AuthorSearch",
            "author_id": 60,
        }

    def test_zero_author_id_falls_back(self):
        """When author_id is 0, falls back to book-mode behavior."""
        instance = _make_instance(readarr_search_mode=ReadarrSearchMode.author_context)
        item = _make_book(author_id=0)
        candidate = adapt_missing(item, instance)

        assert candidate.item_id == 401  # book_id
        assert candidate.group_key is None
        assert candidate.search_payload["command"] == "BookSearch"

    def test_large_author_id(self):
        """Large author IDs produce valid, distinct synthetic IDs."""
        instance = _make_instance(readarr_search_mode=ReadarrSearchMode.author_context)
        item = _make_book(author_id=999)
        candidate = adapt_missing(item, instance)

        assert candidate.item_id == _author_item_id(999)
        assert candidate.item_id < 0
        assert candidate.group_key == (999, 0)

    def test_distinct_authors_produce_distinct_ids(self):
        instance = _make_instance(readarr_search_mode=ReadarrSearchMode.author_context)
        item_a = _make_book(author_id=10)
        item_b = _make_book(author_id=20)
        assert adapt_missing(item_a, instance).item_id != adapt_missing(item_b, instance).item_id


# ---------------------------------------------------------------------------
# adapt_cutoff
# ---------------------------------------------------------------------------


class TestAdaptCutoff:
    """Verify adapt_cutoff searches per book unless its own mode says otherwise."""

    def test_book_mode(self):
        instance = _make_instance()
        item = _make_book()
        candidate = adapt_cutoff(item, instance)

        assert candidate.item_id == 401
        assert candidate.item_type == "book"
        assert candidate.label == "Test Author - Test Book"
        assert candidate.group_key is None
        assert candidate.search_payload == {"command": "BookSearch", "book_id": 401}

    def test_ignores_author_context_mode(self):
        """The missing pass's author_context mode does not reach the cutoff pass."""
        instance = _make_instance(readarr_search_mode=ReadarrSearchMode.author_context)
        item = _make_book(author_id=60)
        candidate = adapt_cutoff(item, instance)

        assert candidate.item_id == 401  # book_id, NOT synthetic author ID
        assert candidate.group_key is None
        assert candidate.search_payload["command"] == "BookSearch"

    def test_unreleased(self):
        instance = _make_instance(post_release_grace_hrs=24)
        recent = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        item = _make_book(release_date=recent)
        candidate = adapt_cutoff(item, instance)
        assert candidate.unreleased_reason == "post-release grace (24h)"


# ---------------------------------------------------------------------------
# dispatch_search
# ---------------------------------------------------------------------------


class TestDispatchSearch:
    """Verify dispatch_search calls the correct client method."""

    @pytest.mark.asyncio()
    async def test_book_search(self):
        client = AsyncMock(spec=ReadarrClient)
        candidate = SearchCandidate(
            item_id=401,
            item_type="book",
            label="Test",
            unreleased_reason=None,
            group_key=None,
            search_payload={"command": "BookSearch", "book_id": 401},
        )
        await dispatch_search(client, candidate)
        client.search.assert_awaited_once_with(401)

    @pytest.mark.asyncio()
    async def test_author_search(self):
        client = AsyncMock(spec=ReadarrClient)
        candidate = SearchCandidate(
            item_id=-60000,
            item_type="book",
            label="Test",
            unreleased_reason=None,
            group_key=(60, 0),
            search_payload={"command": "AuthorSearch", "author_id": 60},
        )
        await dispatch_search(client, candidate)
        client.search_author.assert_awaited_once_with(60)

    @pytest.mark.asyncio()
    async def test_unknown_command_raises(self):
        client = AsyncMock(spec=ReadarrClient)
        candidate = SearchCandidate(
            item_id=1,
            item_type="book",
            label="Test",
            unreleased_reason=None,
            group_key=None,
            search_payload={"command": "UnknownCommand"},
        )
        with pytest.raises(ValueError, match="Unknown Readarr search command"):
            await dispatch_search(client, candidate)


# ---------------------------------------------------------------------------
# make_client
# ---------------------------------------------------------------------------


class TestMakeClient:
    """Verify make_client returns a correctly configured ReadarrClient."""

    def test_returns_readarr_client(self):
        instance = _make_instance()
        client = make_client(instance)
        assert isinstance(client, ReadarrClient)


# ---------------------------------------------------------------------------
# fetch_instance_snapshot
# ---------------------------------------------------------------------------


class TestFetchInstanceSnapshot:
    """Verify the snapshot composition for Readarr.

    Marked ``pinning`` because ``fetch_instance_snapshot`` is a new
    behavioural contract.
    """

    pytestmark = pytest.mark.pinning

    @pytest.mark.asyncio()
    async def test_paginated_walk_counts_future_anchors(self):
        future = "2999-01-01T00:00:00Z"
        client = AsyncMock(spec=ReadarrClient)
        client.get_wanted_total.side_effect = lambda kind: {"missing": 2, "cutoff": 1}[kind]
        serve_wanted(
            client,
            missing=[
                _make_book(book_id=1, release_date=_OLD_DATE),
                _make_book(book_id=2, release_date=future),
            ],
            cutoff=[_make_book(book_id=3)],
        )

        snap = await fetch_instance_snapshot(client, _make_instance())

        assert snap.monitored_total == 3
        assert snap.unreleased_count == 1

    @pytest.mark.asyncio()
    async def test_a_cutoff_book_counts_once_however_many_files_it_has(self):
        """Readarr's cutoff total counts a row per below-cutoff file; the snapshot counts books."""
        client = AsyncMock(spec=ReadarrClient)
        client.get_wanted_total.side_effect = lambda kind: {"missing": 2, "cutoff": 3}[kind]
        serve_wanted(
            client,
            missing=[_make_book(book_id=1), _make_book(book_id=2)],
            cutoff=[_make_book(book_id=7), _make_book(book_id=7), _make_book(book_id=8)],
        )

        snap = await fetch_instance_snapshot(client, _make_instance())

        assert snap.monitored_total == 4

    @pytest.mark.asyncio()
    async def test_a_cutoff_list_past_the_page_cap_keeps_its_row_total(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(_common, "_RECONCILE_MAX_PAGES", 1)
        client = AsyncMock(spec=ReadarrClient)
        client.get_wanted_total.side_effect = lambda kind: {"missing": 0, "cutoff": 251}[kind]
        serve_wanted(client, cutoff=[_make_book(book_id=i) for i in range(1, 252)])

        snap = await fetch_instance_snapshot(client, _make_instance())

        assert snap.monitored_total == 251

    @pytest.mark.asyncio()
    async def test_a_cutoff_walk_that_fails_fails_the_snapshot(self):
        """As a failed missing walk does, so the dashboard keeps its last good count."""
        client = AsyncMock(spec=ReadarrClient)
        client.get_wanted_total.side_effect = lambda kind: {"missing": 1, "cutoff": 3}[kind]
        serve_wanted(client, missing=[_make_book(book_id=1)])
        serve_missing = client.get_wanted_page.side_effect

        async def page(kind: str, *, page: int, page_size: int) -> Any:
            if kind == "cutoff":
                raise httpx.ReadTimeout("slow")
            return await serve_missing(kind, page=page, page_size=page_size)

        client.get_wanted_page.side_effect = page

        with pytest.raises(httpx.ReadTimeout):
            await fetch_instance_snapshot(client, _make_instance())

    @pytest.mark.asyncio()
    async def test_a_cutoff_list_that_moved_counts_the_books_it_read(self):
        client = AsyncMock(spec=ReadarrClient)
        client.get_wanted_total.side_effect = lambda kind: {"missing": 0, "cutoff": 5}[kind]
        rows = [_make_book(book_id=7), _make_book(book_id=7), _make_book(book_id=8)]

        async def page(kind: str, *, page: int, page_size: int) -> WantedPage[Any]:
            chunk = rows[:page_size] if kind == "cutoff" and page == 1 else []
            # The size-1 count read sees a fourth row that is gone by page 1.
            total = 4 if kind == "cutoff" and page_size == 1 else len(chunk)
            ids = tuple(b.book_id for b in chunk)
            return WantedPage(items=chunk, ids=ids, total_records=total, total_counts_rows=True)

        client.get_wanted_page.side_effect = page

        snap = await fetch_instance_snapshot(client, _make_instance())

        assert snap.monitored_total == 2
