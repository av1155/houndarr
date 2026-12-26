"""Tests for Whisparr v3 adapter functions.

Whisparr v3 is Radarr-based, so adapter patterns mirror the Radarr adapter:
movie-level search, no group keys, and 4-layer unreleased eligibility logic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from houndarr.clients.whisparr_v3 import (
    LibraryWhisparrV3Movie,
    MissingWhisparrV3Movie,
    WhisparrV3Client,
)
from houndarr.engine.adapters.whisparr_v3 import (
    _movie_label,
    _whisparr_v3_unreleased_reason,
    adapt_cutoff,
    adapt_missing,
    adapt_upgrade,
    dispatch_search,
    fetch_instance_snapshot,
    fetch_reconcile_sets,
    fetch_upgrade_pool,
)
from houndarr.engine.candidates import SearchCandidate
from houndarr.services.instances import (
    CutoffPolicy,
    Instance,
    InstanceCore,
    InstanceTimestamps,
    InstanceType,
    MissingPolicy,
    RuntimeSnapshot,
    SchedulePolicy,
    SearchOrder,
    SonarrSearchMode,
    TagFilterPolicy,
    UpgradePolicy,
)

_NOW_ISO = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
_OLD_RELEASE = "2020-01-15T00:00:00Z"
_FUTURE_RELEASE = "2099-06-01T00:00:00Z"


def _make_instance(*, post_release_grace_hrs: int = 6) -> Instance:
    return Instance(
        core=InstanceCore(
            id=1,
            name="Whisparr V3 Test",
            type=InstanceType.whisparr_v3,
            url="http://whisparr:6969",
            api_key="test-key",
            enabled=True,
        ),
        missing=MissingPolicy(
            batch_size=5,
            sleep_interval_mins=30,
            hourly_cap=4,
            cooldown_days=14,
            post_release_grace_hrs=post_release_grace_hrs,
            queue_limit=0,
            sonarr_search_mode=SonarrSearchMode.episode,
        ),
        cutoff=CutoffPolicy(
            cutoff_enabled=False,
            cutoff_batch_size=1,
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


def _make_movie(**overrides: object) -> MissingWhisparrV3Movie:
    defaults: dict[str, object] = {
        "movie_id": 201,
        "title": "Great Scene",
        "year": 2024,
        "status": "released",
        "minimum_availability": "released",
        "is_available": True,
        "release_date": _OLD_RELEASE,
    }
    defaults.update(overrides)
    return MissingWhisparrV3Movie(**defaults)  # type: ignore[arg-type]


def _make_library_movie(**overrides: object) -> LibraryWhisparrV3Movie:
    defaults: dict[str, object] = {
        "movie_id": 301,
        "title": "Library Scene",
        "year": 2023,
        "monitored": True,
        "has_file": True,
        "cutoff_met": True,
        "release_date": _OLD_RELEASE,
    }
    defaults.update(overrides)
    return LibraryWhisparrV3Movie(**defaults)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Label formatting
# ---------------------------------------------------------------------------


class TestMovieLabel:
    def test_title_and_year(self) -> None:
        assert _movie_label(_make_movie()) == "Great Scene (2024)"

    def test_no_year(self) -> None:
        assert _movie_label(_make_movie(year=0)) == "Great Scene"

    def test_empty_title(self) -> None:
        assert _movie_label(_make_movie(title="")) == "Unknown Movie (2024)"


# ---------------------------------------------------------------------------
# Unreleased reason
# ---------------------------------------------------------------------------


class TestUnreleasedReason:
    def test_released_returns_none(self) -> None:
        assert _whisparr_v3_unreleased_reason(_make_movie(), 6) is None

    def test_available_without_release_date(self) -> None:
        assert _whisparr_v3_unreleased_reason(_make_movie(release_date=None), 6) is None

    def test_undated_scene(self) -> None:
        m = _make_movie(release_date=None, is_scene=True)
        assert _whisparr_v3_unreleased_reason(m, 6) == "no release date"

    def test_undated_scene_reason_comes_before_the_availability_ones(self) -> None:
        m = _make_movie(release_date=None, is_scene=True, is_available=False, status="tba")
        assert _whisparr_v3_unreleased_reason(m, 6) == "no release date"

    def test_dated_scene(self) -> None:
        assert _whisparr_v3_unreleased_reason(_make_movie(is_scene=True), 6) is None

    def test_future_release_date(self) -> None:
        m = _make_movie(release_date=_FUTURE_RELEASE)
        assert _whisparr_v3_unreleased_reason(m, 6) == "not yet released"

    def test_post_release_grace(self) -> None:
        recent = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        m = _make_movie(release_date=recent)
        assert _whisparr_v3_unreleased_reason(m, 6) == "post-release grace (6h)"

    def test_is_available_false(self) -> None:
        m = _make_movie(is_available=False)
        assert _whisparr_v3_unreleased_reason(m, 0) == "whisparr v3 reports not available"

    def test_tba_status(self) -> None:
        m = _make_movie(status="tba", is_available=None)
        assert _whisparr_v3_unreleased_reason(m, 0) == "whisparr v3 status indicates unreleased"

    def test_announced_status(self) -> None:
        m = _make_movie(status="announced", is_available=None)
        assert _whisparr_v3_unreleased_reason(m, 0) == "whisparr v3 status indicates unreleased"

    def test_future_year(self) -> None:
        m = _make_movie(year=2099, status="", is_available=None)
        assert _whisparr_v3_unreleased_reason(m, 0) == "future title not yet available"


# ---------------------------------------------------------------------------
# adapt_missing
# ---------------------------------------------------------------------------


class TestAdaptMissing:
    def test_basic_fields(self) -> None:
        instance = _make_instance()
        candidate = adapt_missing(_make_movie(), instance)
        assert isinstance(candidate, SearchCandidate)
        assert candidate.item_id == 201
        assert candidate.item_type == "whisparr_v3_movie"
        assert candidate.label == "Great Scene (2024)"
        assert candidate.unreleased_reason is None
        assert candidate.group_key is None
        assert candidate.search_payload == {
            "command": "MoviesSearch",
            "movie_id": 201,
        }

    def test_unreleased_sets_reason(self) -> None:
        instance = _make_instance()
        movie = _make_movie(release_date=_FUTURE_RELEASE)
        candidate = adapt_missing(movie, instance)
        assert candidate.unreleased_reason == "not yet released"


# ---------------------------------------------------------------------------
# adapt_cutoff (delegates to adapt_missing)
# ---------------------------------------------------------------------------


class TestAdaptCutoff:
    def test_same_as_missing(self) -> None:
        instance = _make_instance()
        movie = _make_movie()
        assert adapt_cutoff(movie, instance) == adapt_missing(movie, instance)


# ---------------------------------------------------------------------------
# adapt_upgrade
# ---------------------------------------------------------------------------


class TestAdaptUpgrade:
    def test_basic_fields(self) -> None:
        instance = _make_instance()
        lib = _make_library_movie()
        candidate = adapt_upgrade(lib, instance)
        assert candidate.item_id == 301
        assert candidate.item_type == "whisparr_v3_movie"
        assert candidate.unreleased_reason is None
        assert candidate.search_payload["command"] == "MoviesSearch"

    @pytest.mark.parametrize(("is_scene", "reason"), [(True, "no release date"), (False, None)])
    def test_undated_item(self, is_scene: bool, reason: str | None) -> None:
        lib = _make_library_movie(release_date=None, is_scene=is_scene)
        assert adapt_upgrade(lib, _make_instance()).unreleased_reason == reason

    def test_future_scene_with_a_file_is_still_eligible(self) -> None:
        lib = _make_library_movie(release_date=_FUTURE_RELEASE, is_scene=True)
        assert adapt_upgrade(lib, _make_instance()).unreleased_reason is None


# ---------------------------------------------------------------------------
# fetch_upgrade_pool
# ---------------------------------------------------------------------------


class TestFetchUpgradePool:
    @pytest.mark.asyncio()
    async def test_filters_eligible(self) -> None:
        eligible = _make_library_movie(monitored=True, has_file=True, cutoff_met=True)
        ineligible_no_file = _make_library_movie(
            movie_id=302, monitored=True, has_file=False, cutoff_met=False
        )
        ineligible_unmonitored = _make_library_movie(
            movie_id=303, monitored=False, has_file=True, cutoff_met=True
        )
        mock_client = AsyncMock()
        mock_client.get_library.return_value = [
            eligible,
            ineligible_no_file,
            ineligible_unmonitored,
        ]
        instance = _make_instance()
        pool = await fetch_upgrade_pool(mock_client, instance)
        assert len(pool) == 1
        assert pool[0].movie_id == 301


# ---------------------------------------------------------------------------
# dispatch_search
# ---------------------------------------------------------------------------


class TestDispatchSearch:
    @pytest.mark.asyncio()
    async def test_dispatches_movie_search(self) -> None:
        mock_client = AsyncMock()
        candidate = adapt_missing(_make_movie(), _make_instance())
        await dispatch_search(mock_client, candidate)
        mock_client.search.assert_awaited_once_with(201)


# ---------------------------------------------------------------------------
# fetch_reconcile_sets
# ---------------------------------------------------------------------------


class TestFetchReconcileSets:
    @pytest.mark.asyncio()
    async def test_yearless_item_is_left_out_of_missing_only(self) -> None:
        client = AsyncMock(spec=WhisparrV3Client)
        client.get_library.return_value = [
            _make_library_movie(movie_id=1, has_file=False, cutoff_met=False),
            _make_library_movie(movie_id=2, has_file=False, cutoff_met=False, year=0),
            _make_library_movie(movie_id=3, cutoff_met=False, year=0),
            _make_library_movie(movie_id=4, year=0),
        ]

        sets = await fetch_reconcile_sets(client, _make_instance())

        assert sets.missing == {("whisparr_v3_movie", 1)}
        assert sets.cutoff == {("whisparr_v3_movie", 3)}
        assert sets.upgrade == {("whisparr_v3_movie", 4)}


# ---------------------------------------------------------------------------
# fetch_instance_snapshot
# ---------------------------------------------------------------------------


class TestFetchInstanceSnapshot:
    """Verify the snapshot composition for Whisparr v3.

    The v3 client does not read ``/wanted``, so this adapter walks the
    cached library directly.  ``monitored_total`` counts items that are
    monitored AND (missing OR cutoff-unmet).  ``unreleased_count``
    counts monitored items whose release date is strictly in the
    future.  Status-based skips
    (``isAvailable=false``, ``status in {tba, announced}``) stay at
    the dispatch-time path and intentionally do NOT inflate the
    Unreleased dashboard bucket.

    Marked ``pinning`` because ``fetch_instance_snapshot`` is a new
    behavioural contract.
    """

    pytestmark = pytest.mark.pinning

    @pytest.mark.asyncio()
    async def test_counts_monitored_and_unreleased(self) -> None:
        client = AsyncMock(spec=WhisparrV3Client)
        client.get_library.return_value = [
            # Monitored, missing, past release: counted in monitored only.
            _make_library_movie(
                movie_id=1,
                has_file=False,
                cutoff_met=False,
                release_date=_OLD_RELEASE,
            ),
            # Monitored, has-file but cutoff unmet: counted in monitored.
            _make_library_movie(
                movie_id=2,
                has_file=True,
                cutoff_met=False,
                release_date=_OLD_RELEASE,
            ),
            # Monitored, missing, future release: counted in both.
            _make_library_movie(
                movie_id=3,
                has_file=False,
                cutoff_met=False,
                release_date=_FUTURE_RELEASE,
            ),
            # Unmonitored future release: counted nowhere.
            _make_library_movie(
                movie_id=4,
                monitored=False,
                has_file=False,
                cutoff_met=False,
                release_date=_FUTURE_RELEASE,
            ),
            # Monitored, has-file, cutoff met: not in monitored, not unreleased.
            _make_library_movie(
                movie_id=5,
                has_file=True,
                cutoff_met=True,
                release_date=_OLD_RELEASE,
            ),
        ]

        snap = await fetch_instance_snapshot(client, _make_instance())

        assert snap.monitored_total == 3
        assert snap.unreleased_count == 1

    @pytest.mark.asyncio()
    async def test_undated_item_is_not_unreleased(self) -> None:
        client = AsyncMock(spec=WhisparrV3Client)
        client.get_library.return_value = [
            _make_library_movie(has_file=False, cutoff_met=False, release_date=None),
        ]

        snap = await fetch_instance_snapshot(client, _make_instance())

        assert snap.monitored_total == 1
        assert snap.unreleased_count == 0

    @pytest.mark.asyncio()
    async def test_yearless_item_counts_only_with_a_file(self) -> None:
        client = AsyncMock(spec=WhisparrV3Client)
        client.get_library.return_value = [
            _make_library_movie(
                movie_id=1,
                year=0,
                has_file=False,
                cutoff_met=False,
                release_date=_FUTURE_RELEASE,
            ),
            _make_library_movie(movie_id=2, year=0, has_file=True, cutoff_met=False),
        ]

        snap = await fetch_instance_snapshot(client, _make_instance())

        assert snap.monitored_total == 1
        assert snap.unreleased_count == 0

    @pytest.mark.asyncio()
    async def test_empty_library(self) -> None:
        client = AsyncMock(spec=WhisparrV3Client)
        client.get_library.return_value = []

        snap = await fetch_instance_snapshot(client, _make_instance())

        assert snap.monitored_total == 0
        assert snap.unreleased_count == 0
