"""Sonarr adapter functions for the search engine pipeline.

Converts :class:`~houndarr.clients.sonarr.MissingEpisode` instances into
:class:`~houndarr.engine.candidates.SearchCandidate` and dispatches search
commands via :class:`~houndarr.clients.sonarr.SonarrClient`.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import httpx
from pydantic import ValidationError

from houndarr.clients._wire_models import ArrSeries
from houndarr.clients.base import InstanceSnapshot, ReconcileSets, WantedWalk, WantedWalks
from houndarr.clients.sonarr import LibraryEpisode, MissingEpisode, SonarrClient
from houndarr.engine.adapters._common import (
    ContextOverride,
    build_wanted_candidate,
    compute_default_snapshot,
    walk_wanted,
    wanted_parents,
)
from houndarr.engine.candidates import (
    SearchCandidate,
    _is_unreleased,
    _is_within_post_release_grace,
)
from houndarr.services.instances import Instance, SonarrSearchMode

__all__ = [
    "SonarrAdapter",
    "_UPGRADE_MAX_SERIES_PER_CYCLE",
    "adapt_cutoff",
    "adapt_missing",
    "adapt_upgrade",
    "dispatch_search",
    "fetch_instance_snapshot",
    "fetch_reconcile_sets",
    "fetch_upgrade_pool",
    "make_client",
]

logger = logging.getLogger(__name__)

_UPGRADE_MAX_SERIES_PER_CYCLE = 5

# ---------------------------------------------------------------------------
# Label builders
# ---------------------------------------------------------------------------


def _episode_label(item: MissingEpisode) -> str:
    """Build a human-readable log label for Sonarr episodes."""
    code = f"S{item.season:02d}E{item.episode:02d}"
    series = item.series_title or "Unknown Series"
    if item.episode_title:
        return f"{series} - {code} - {item.episode_title}"
    return f"{series} - {code}"


def _season_context_label(item: MissingEpisode) -> str:
    """Build a log label for Sonarr season-context search mode."""
    series = item.series_title or "Unknown Series"
    return f"{series} - S{item.season:02d} (season-context)"


def _season_item_id(series_id: int, season_number: int) -> int:
    """Return a stable, negative synthetic ID representing a (series, season) pair.

    Season-context searches must be keyed on a season-level identity rather than
    an individual episode ID so that cooldown and log history remain consistent
    across cycles regardless of which episode happens to be the first candidate.

    The scheme encodes ``series_id`` and ``season_number`` as a single negative
    integer: ``-(series_id * 1000 + season_number)``.  Sonarr episode IDs are
    always positive, so there is no collision risk with real episode IDs stored
    in the same ``cooldowns``/``search_log`` tables.

    The multiplier 1000 supports up to 999 seasons per series, which exceeds
    any realistic Sonarr library.

    Args:
        series_id: Sonarr series ID (positive integer).
        season_number: Season number (0-based specials supported; positive for
            regular seasons).

    Returns:
        A unique negative integer that identifies this season across all cycles.
    """
    return -(series_id * 1000 + season_number)


def _sonarr_unreleased_reason(air_date_utc: str | None, grace_hrs: int) -> str | None:
    """Return skip reason when an episode should be treated as not yet searchable."""
    if _is_unreleased(air_date_utc):
        return "not yet released"
    if _is_within_post_release_grace(air_date_utc, grace_hrs):
        return f"post-release grace ({grace_hrs}h)"
    return None


# ---------------------------------------------------------------------------
# Adapter functions
# ---------------------------------------------------------------------------


def _wanted_candidate(
    item: MissingEpisode, instance: Instance, mode: SonarrSearchMode
) -> SearchCandidate:
    """Build the candidate for a wanted episode under the pass's search *mode*.

    Specials and episodes with no series stay per episode in either mode.
    """
    context: ContextOverride | None = None
    if mode != SonarrSearchMode.episode and item.series_id is not None and item.season > 0:
        context = ContextOverride(
            item_id=_season_item_id(item.series_id, item.season),
            label=_season_context_label(item),
            group_key=(item.series_id, item.season),
            search_payload={
                "command": "SeasonSearch",
                "series_id": item.series_id,
                "season_number": item.season,
            },
        )

    return build_wanted_candidate(
        item_type="episode",
        item_id=item.episode_id,
        label=_episode_label(item),
        unreleased_reason=_sonarr_unreleased_reason(
            item.air_date_utc, instance.missing.post_release_grace_hrs
        ),
        search_payload={
            "command": "EpisodeSearch",
            "episode_id": item.episode_id,
        },
        context=context,
        tags=item.tags,
    )


def adapt_missing(item: MissingEpisode, instance: Instance) -> SearchCandidate:
    """Convert a Sonarr missing episode into a :class:`SearchCandidate`.

    Args:
        item: A missing episode returned by :meth:`SonarrClient.get_missing`.
        instance: The configured Sonarr instance (provides search-mode and
            unreleased-delay settings).

    Returns:
        A fully populated :class:`SearchCandidate`.
    """
    return _wanted_candidate(item, instance, instance.missing.sonarr_search_mode)


def adapt_cutoff(item: MissingEpisode, instance: Instance) -> SearchCandidate:
    """Convert a Sonarr cutoff-unmet episode into a :class:`SearchCandidate`.

    Args:
        item: A cutoff-unmet episode from :meth:`SonarrClient.get_cutoff_unmet`.
        instance: The configured Sonarr instance.  The cutoff pass reads its
            own ``cutoff_sonarr_search_mode``, whatever the missing pass uses.

    Returns:
        A fully populated :class:`SearchCandidate`.
    """
    return _wanted_candidate(item, instance, instance.cutoff.cutoff_sonarr_search_mode)


def _library_episode_label(item: LibraryEpisode) -> str:
    """Build a human-readable log label for library episodes."""
    code = f"S{item.season:02d}E{item.episode:02d}"
    series = item.series_title or "Unknown Series"
    if item.episode_title:
        return f"{series} - {code} - {item.episode_title}"
    return f"{series} - {code}"


def _library_season_context_label(item: LibraryEpisode) -> str:
    """Build a log label for library episode in season-context mode."""
    series = item.series_title or "Unknown Series"
    return f"{series} - S{item.season:02d} (season-context)"


def adapt_upgrade(item: LibraryEpisode, instance: Instance) -> SearchCandidate:
    """Convert a Sonarr library episode into a :class:`SearchCandidate` for upgrade.

    Respects ``instance.upgrade.upgrade_sonarr_search_mode`` for episode vs season-context.
    No unreleased checks: upgrade items already have files.

    Args:
        item: A library episode from :meth:`SonarrClient.get_episodes`.
        instance: The configured Sonarr instance.

    Returns:
        A fully populated :class:`SearchCandidate`.
    """
    episode_mode = instance.upgrade.upgrade_sonarr_search_mode == SonarrSearchMode.episode

    use_season_context = not episode_mode and item.series_id > 0 and item.season > 0

    if use_season_context:
        item_id = _season_item_id(item.series_id, item.season)
        label = _library_season_context_label(item)
        group_key: tuple[int, int] | None = (item.series_id, item.season)
        search_payload: dict[str, Any] = {
            "command": "SeasonSearch",
            "series_id": item.series_id,
            "season_number": item.season,
        }
    else:
        item_id = item.episode_id
        label = _library_episode_label(item)
        group_key = None
        search_payload = {
            "command": "EpisodeSearch",
            "episode_id": item.episode_id,
        }

    return SearchCandidate(
        item_id=item_id,
        item_type="episode",
        label=label,
        unreleased_reason=None,
        group_key=group_key,
        search_payload=search_payload,
        tags=item.tags,
        leaf_id=item.episode_id if use_season_context else None,
    )


async def _collect_upgrade_episodes(
    client: SonarrClient,
    instance: Instance,
    series_list: Sequence[ArrSeries],
) -> tuple[list[LibraryEpisode], bool]:
    """Return monitored, on-disk, cutoff-met episodes for the given series.

    Shared loop body between the rotation-windowed search-cycle fetch
    (:func:`fetch_upgrade_pool`) and the full-library reconcile fetch
    (:func:`_fetch_all_upgrade_episodes`).  Transport or validation
    errors on a single series are logged and skipped so one flaky
    series cannot blank the whole pool; the flag is false when any series
    was skipped.
    """
    episodes: list[LibraryEpisode] = []
    complete = True
    for s in series_list:
        series_id = s.id or 0
        try:
            eps = await client.get_episodes(series_id)
        except (httpx.HTTPError, httpx.InvalidURL, ValidationError):
            logger.warning(
                "[%s] failed to fetch episodes for series %d, skipping",
                instance.core.name,
                series_id,
            )
            complete = False
            continue
        episodes.extend(e for e in eps if e.monitored and e.has_file and e.cutoff_met)
    return episodes, complete


async def fetch_upgrade_pool(
    client: SonarrClient,
    instance: Instance,
) -> list[LibraryEpisode]:
    """Fetch and filter Sonarr library for upgrade-eligible episodes.

    Uses series rotation: fetches
    ``instance.upgrade.upgrade_series_window_size`` consecutive monitored
    series per cycle (default 5, at most every monitored series once),
    starting from ``instance.upgrade.upgrade_series_offset`` and wrapping
    past the end of the list.  The engine then moves the offset on by the
    configured window.

    Args:
        client: An open :class:`SonarrClient` context.
        instance: The configured Sonarr instance.

    Returns:
        List of upgrade-eligible :class:`LibraryEpisode` items.
    """
    all_series = await client.get_series()
    monitored = sorted(
        [s for s in all_series if s.monitored],
        key=lambda s: s.id or 0,
    )

    if not monitored:
        return []

    # Per-instance window size lets users with very large libraries trade
    # higher per-cycle *arr load for faster rotation coverage.  Clamp to
    # at least 1 so a stored 0 (impossible per CHECK constraint, but
    # defensive) still makes progress, and to the library size so the
    # wrap never lists a series twice.
    window = min(max(1, instance.upgrade.upgrade_series_window_size), len(monitored))
    offset = instance.upgrade.upgrade_series_offset % len(monitored)
    selected = monitored[offset : offset + window]
    if len(selected) < window:
        remaining = window - len(selected)
        selected += monitored[:remaining]

    episodes, _ = await _collect_upgrade_episodes(client, instance, selected)
    return episodes


async def _fetch_all_upgrade_episodes(
    client: SonarrClient,
    instance: Instance,
) -> tuple[list[LibraryEpisode], bool]:
    """Return upgrade-eligible episodes across EVERY monitored series.

    The cycle-facing :func:`fetch_upgrade_pool` windows the series list
    via ``upgrade_series_offset`` so indexer traffic stays polite per
    cycle.  Reconciliation cannot use that windowed set: it would mark
    every upgrade cooldown outside the current slice as an orphan and
    delete it on the next snapshot refresh, collapsing the configured
    ``upgrade_cooldown_days`` down to roughly one rotation period.
    This helper ignores the window and walks the full monitored list
    so the reconcile upgrade set matches everything
    :func:`adapt_upgrade` could legitimately stamp.  Amortised against
    the supervisor's 10-minute snapshot cadence.
    """
    all_series = await client.get_series()
    monitored = [s for s in all_series if s.monitored]
    return await _collect_upgrade_episodes(client, instance, monitored)


async def dispatch_search(client: SonarrClient, candidate: SearchCandidate) -> None:
    """Dispatch the appropriate Sonarr search command for *candidate*.

    Reads ``candidate.search_payload["command"]`` to decide between
    ``EpisodeSearch`` and ``SeasonSearch``.

    Args:
        client: An open :class:`SonarrClient` context.
        candidate: The candidate to search for.

    Raises:
        ValueError: If ``search_payload["command"]`` is unrecognised.
    """
    command = candidate.search_payload["command"]
    if command == "SeasonSearch":
        await client.search_season(
            candidate.search_payload["series_id"],
            candidate.search_payload["season_number"],
        )
    elif command == "EpisodeSearch":
        await client.search(candidate.search_payload["episode_id"])
    else:
        msg = f"Unknown Sonarr search command: {command}"
        raise ValueError(msg)


def make_client(instance: Instance) -> SonarrClient:
    """Construct a :class:`SonarrClient` for *instance*.

    Args:
        instance: The configured Sonarr instance.

    Returns:
        A new (unopened) :class:`SonarrClient`.
    """
    return SonarrClient(url=instance.core.url, api_key=instance.core.api_key)


def _episode_leaf_pairs(items: list[MissingEpisode]) -> frozenset[tuple[str, int]]:
    """Return the ``(item_type, episode_id)`` pairs for a wanted list.

    Shared between the missing and cutoff passes; leaf cooldown rows
    match episodes by positive episode_id.  Items whose ``episode_id``
    is missing are dropped (defensive: the Sonarr wire model marks it
    as ``int`` not optional, so this should not fire in practice).
    """
    return frozenset(("episode", it.episode_id) for it in items if it.episode_id)


def _season_synth_pairs(items: list[MissingEpisode]) -> frozenset[tuple[str, int]]:
    """Return ``(item_type, synthetic)`` pairs for season-context rows.

    Collapses the leaf wanted list to the set of ``(series_id,
    season)`` parents, then renders each parent through
    :func:`_season_item_id` so the synthetic negative ids match what
    :func:`_wanted_candidate` stamps onto cooldowns in season-context
    mode.  Items without ``series_id`` are skipped; they could not
    have produced a season-context cooldown in the first place.
    """
    parents: set[tuple[int, int]] = set()
    for it in items:
        if it.series_id:
            parents.add((it.series_id, it.season))
    return frozenset(("episode", _season_item_id(sid, sn)) for sid, sn in parents)


def _wanted_pairs(
    walk: WantedWalk[MissingEpisode], mode: SonarrSearchMode
) -> frozenset[tuple[str, int]] | None:
    """Return every id a pass searching in *mode* may have put on cooldown.

    ``None`` when the list was not read in full, which keeps the pass's
    cooldowns.  Episode ids stay in under season context, for specials
    and for rows written before the mode changed.
    """
    if not walk.complete:
        return None
    pairs = _episode_leaf_pairs(walk.items)
    if mode != SonarrSearchMode.episode:
        pairs |= _season_synth_pairs(walk.items)
    return pairs


async def fetch_reconcile_sets(
    client: SonarrClient,
    instance: Instance,
    *,
    walks: WantedWalks | None = None,
) -> ReconcileSets:
    """Return the authoritative wanted / upgrade-pool sets for Sonarr.

    The missing and cutoff sets always carry leaf episode ids.  A pass
    that runs in ``season_context`` mode ALSO carries synthetic negative
    season ids derived from its own wanted list, so cooldown rows
    stamped under the season-context path keep matching.  The upgrade
    set walks the FULL monitored library via
    :func:`_fetch_all_upgrade_episodes` rather than the cycle-rotation
    window, otherwise reconcile would treat every upgrade cooldown
    outside the current 5-series slice as an orphan and truncate
    ``upgrade_cooldown_days`` to one rotation.  When ``upgrade_enabled``
    is false the upgrade set is an empty frozenset so no library traffic
    is paid; no upgrade cooldowns can exist in that state anyway.
    """
    missing = await walk_wanted(walks, "missing", client.get_wanted_page)
    cutoff = await walk_wanted(walks, "cutoff", client.get_wanted_page)
    missing_set = _wanted_pairs(missing, instance.missing.sonarr_search_mode)
    cutoff_set = _wanted_pairs(cutoff, instance.cutoff.cutoff_sonarr_search_mode)
    upgrade_set: frozenset[tuple[str, int]] | None = frozenset()
    if instance.upgrade.upgrade_enabled:
        episodes, complete = await _fetch_all_upgrade_episodes(client, instance)
        upgrade_set = None
        if complete:
            upgrade_candidates = [adapt_upgrade(item, instance) for item in episodes]
            upgrade_set = frozenset((str(c.item_type), c.item_id) for c in upgrade_candidates)
    return ReconcileSets(
        missing=missing_set,
        cutoff=cutoff_set,
        upgrade=upgrade_set,
        wanted_parents=wanted_parents(
            SonarrSearchMode.episode,
            (instance.missing.missing_enabled, instance.missing.sonarr_search_mode, missing_set),
            (instance.cutoff.cutoff_enabled, instance.cutoff.cutoff_sonarr_search_mode, cutoff_set),
        ),
    )


async def fetch_instance_snapshot(
    client: SonarrClient,
    instance: Instance,
    *,
    walks: WantedWalks | None = None,
) -> InstanceSnapshot:
    """Compose the dashboard snapshot for a Sonarr instance.

    Anchor for unreleased detection is :attr:`MissingEpisode.air_date_utc`
    (single ISO string).  Episodes without an air date fall through to
    the "already released" branch in :func:`_is_unreleased`, matching
    the search-loop's classification: Sonarr-without-air-date is not
    something Houndarr should flag as pre-release on the dashboard.
    """

    def _anchor(ep: MissingEpisode) -> str | None:
        return ep.air_date_utc

    return await compute_default_snapshot(client, anchor_fn=_anchor, walks=walks)


class SonarrAdapter:
    """Class-form Sonarr adapter for the :data:`ADAPTERS` registry.

    Conforms to :class:`~houndarr.engine.adapters.protocols.AppAdapterProto`
    structurally via the eight staticmethod attributes below; the
    module-level functions remain importable for direct unit-test use.
    """

    adapt_missing = staticmethod(adapt_missing)
    adapt_cutoff = staticmethod(adapt_cutoff)
    adapt_upgrade = staticmethod(adapt_upgrade)
    fetch_upgrade_pool = staticmethod(fetch_upgrade_pool)
    dispatch_search = staticmethod(dispatch_search)
    make_client = staticmethod(make_client)
    fetch_reconcile_sets = staticmethod(fetch_reconcile_sets)
    fetch_instance_snapshot = staticmethod(fetch_instance_snapshot)
