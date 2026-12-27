"""Lidarr adapter functions for the search engine pipeline.

Converts :class:`~houndarr.clients.lidarr.MissingAlbum` instances into
:class:`~houndarr.engine.candidates.SearchCandidate` and dispatches search
commands via :class:`~houndarr.clients.lidarr.LidarrClient`.
"""

from __future__ import annotations

import logging

from houndarr.clients.base import InstanceSnapshot, ReconcileSets, WantedWalk, WantedWalks
from houndarr.clients.lidarr import LibraryAlbum, LidarrClient, MissingAlbum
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
from houndarr.services.instances import Instance, LidarrSearchMode

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Label builders
# ---------------------------------------------------------------------------


def _album_label(item: MissingAlbum) -> str:
    """Build a human-readable log label for Lidarr albums."""
    artist = item.artist_name or "Unknown Artist"
    title = item.title or "Unknown Album"
    return f"{artist} - {title}"


def _artist_context_label(item: MissingAlbum) -> str:
    """Build a log label for Lidarr artist-context search mode."""
    artist = item.artist_name or "Unknown Artist"
    return f"{artist} (artist-context)"


def _artist_item_id(artist_id: int) -> int:
    """Return a stable, negative synthetic ID representing an artist.

    Artist-context searches are keyed on the artist level, analogous to
    Sonarr's season-context pattern.  The synthetic ID avoids collision with
    real album IDs (always positive).
    """
    return -(artist_id * 1000)


def _lidarr_unreleased_reason(release_date: str | None, grace_hrs: int) -> str | None:
    """Return skip reason when an album should be treated as not yet searchable."""
    if _is_unreleased(release_date):
        return "not yet released"
    if _is_within_post_release_grace(release_date, grace_hrs):
        return f"post-release grace ({grace_hrs}h)"
    return None


# ---------------------------------------------------------------------------
# Adapter functions
# ---------------------------------------------------------------------------


def _wanted_candidate(
    item: MissingAlbum, instance: Instance, mode: LidarrSearchMode
) -> SearchCandidate:
    """Build the candidate for a wanted album under the pass's search *mode*.

    Albums with no artist stay per album in either mode.
    """
    context: ContextOverride | None = None
    if mode != LidarrSearchMode.album and item.artist_id > 0:
        context = ContextOverride(
            item_id=_artist_item_id(item.artist_id),
            label=_artist_context_label(item),
            group_key=(item.artist_id, 0),
            search_payload={
                "command": "ArtistSearch",
                "artist_id": item.artist_id,
            },
        )

    return build_wanted_candidate(
        item_type="album",
        item_id=item.album_id,
        label=_album_label(item),
        unreleased_reason=_lidarr_unreleased_reason(
            item.release_date, instance.missing.post_release_grace_hrs
        ),
        search_payload={
            "command": "AlbumSearch",
            "album_id": item.album_id,
        },
        context=context,
        tags=item.tags,
    )


def adapt_missing(item: MissingAlbum, instance: Instance) -> SearchCandidate:
    """Convert a Lidarr missing album into a :class:`SearchCandidate`.

    Args:
        item: A missing album returned by :meth:`LidarrClient.get_missing`.
        instance: The configured Lidarr instance.

    Returns:
        A fully populated :class:`SearchCandidate`.
    """
    return _wanted_candidate(item, instance, instance.missing.lidarr_search_mode)


def adapt_cutoff(item: MissingAlbum, instance: Instance) -> SearchCandidate:
    """Convert a Lidarr cutoff-unmet album into a :class:`SearchCandidate`.

    Args:
        item: A cutoff-unmet album from :meth:`LidarrClient.get_cutoff_unmet`.
        instance: The configured Lidarr instance.  The cutoff pass reads its
            own ``cutoff_lidarr_search_mode``, whatever the missing pass uses.

    Returns:
        A fully populated :class:`SearchCandidate`.
    """
    return _wanted_candidate(item, instance, instance.cutoff.cutoff_lidarr_search_mode)


def _library_album_label(item: LibraryAlbum) -> str:
    """Build a human-readable log label for library albums."""
    artist = item.artist_name or "Unknown Artist"
    title = item.title or "Unknown Album"
    return f"{artist} - {title}"


def _library_artist_context_label(item: LibraryAlbum) -> str:
    """Build a log label for library album in artist-context mode."""
    artist = item.artist_name or "Unknown Artist"
    return f"{artist} (artist-context)"


def adapt_upgrade(item: LibraryAlbum, instance: Instance) -> SearchCandidate:
    """Convert a Lidarr library album into a :class:`SearchCandidate` for upgrade.

    Respects ``instance.upgrade.upgrade_lidarr_search_mode`` for album vs artist-context.
    No unreleased checks: upgrade items already have files.

    Args:
        item: A library album from :meth:`LidarrClient.get_albums`.
        instance: The configured Lidarr instance.

    Returns:
        A fully populated :class:`SearchCandidate`.
    """
    album_mode = instance.upgrade.upgrade_lidarr_search_mode == LidarrSearchMode.album

    use_artist_context = not album_mode and item.artist_id > 0

    if use_artist_context:
        item_id = _artist_item_id(item.artist_id)
        label = _library_artist_context_label(item)
        group_key: tuple[int, int] | None = (item.artist_id, 0)
        search_payload = {
            "command": "ArtistSearch",
            "artist_id": item.artist_id,
        }
    else:
        item_id = item.album_id
        label = _library_album_label(item)
        group_key = None
        search_payload = {
            "command": "AlbumSearch",
            "album_id": item.album_id,
        }

    return SearchCandidate(
        item_id=item_id,
        item_type="album",
        label=label,
        unreleased_reason=None,
        group_key=group_key,
        search_payload=search_payload,
        tags=item.tags,
        leaf_id=item.album_id if use_artist_context else None,
    )


async def fetch_upgrade_pool(
    client: LidarrClient,
    instance: Instance,
) -> list[LibraryAlbum]:
    """Fetch and filter Lidarr library for upgrade-eligible albums.

    Returns monitored albums with files, less every album the
    ``wanted/cutoff`` list returned, which the cutoff pass searches.  The
    list is read as reconcile reads it (:func:`walk_wanted`), so an album
    a tie split skipped stays excluded once a re-read at another page size
    returns it.  A list that moved mid-read, or a split no re-read
    recovered, excludes the albums the first read and every re-read that
    did not fail returned, so an album it slid past or the split skipped
    may join this cycle's pool.  A page of the first read that fails raises:
    excluding the pages before it would search every unread cutoff-unmet
    album as an upgrade.

    Args:
        client: An open :class:`LidarrClient` context.
        instance: The configured Lidarr instance.

    Returns:
        List of upgrade-eligible :class:`LibraryAlbum` items.
    """
    cutoff = await walk_wanted(None, "cutoff", client.get_wanted_page)
    if cutoff.capped:
        logger.warning(
            "[%s] cutoff exclusion walk hit its page cap after %d albums; "
            "the upgrade pool may include some that are still cutoff-unmet",
            instance.core.name,
            len(cutoff.items),
        )
    return await _library_upgrade_pool(client, cutoff.items)


async def _library_upgrade_pool(
    client: LidarrClient,
    cutoff: list[MissingAlbum],
) -> list[LibraryAlbum]:
    """Return monitored albums with files that are not in the *cutoff* list."""
    exclusion = {item.album_id for item in cutoff}
    library = await client.get_albums()
    return [a for a in library if a.monitored and a.has_file and a.album_id not in exclusion]


async def dispatch_search(client: LidarrClient, candidate: SearchCandidate) -> None:
    """Dispatch the appropriate Lidarr search command for *candidate*.

    Args:
        client: An open :class:`LidarrClient` context.
        candidate: The candidate to search for.

    Raises:
        ValueError: If ``search_payload["command"]`` is unrecognised.
    """
    command = candidate.search_payload["command"]
    if command == "ArtistSearch":
        await client.search_artist(candidate.search_payload["artist_id"])
    elif command == "AlbumSearch":
        await client.search(candidate.search_payload["album_id"])
    else:
        msg = f"Unknown Lidarr search command: {command}"
        raise ValueError(msg)


def make_client(instance: Instance) -> LidarrClient:
    """Construct a :class:`LidarrClient` for *instance*.

    Args:
        instance: The configured Lidarr instance.

    Returns:
        A new (unopened) :class:`LidarrClient`.
    """
    return LidarrClient(url=instance.core.url, api_key=instance.core.api_key)


def _album_leaf_pairs(items: list[MissingAlbum]) -> frozenset[tuple[str, int]]:
    """Return the ``(item_type, album_id)`` pairs for a wanted list."""
    return frozenset(("album", it.album_id) for it in items if it.album_id)


def _artist_synth_pairs(items: list[MissingAlbum]) -> frozenset[tuple[str, int]]:
    """Return synthetic artist-context pairs for artist-context cooldowns.

    Collapses the leaf wanted list to the set of distinct artist ids,
    then renders each through :func:`_artist_item_id` so the negative
    synthetic ids match what :func:`_wanted_candidate` stamps in
    artist-context mode.  Items with ``artist_id <= 0`` are skipped;
    those would not have produced a context-mode cooldown.
    """
    artists = {it.artist_id for it in items if it.artist_id and it.artist_id > 0}
    return frozenset(("album", _artist_item_id(aid)) for aid in artists)


def _wanted_pairs(
    walk: WantedWalk[MissingAlbum], mode: LidarrSearchMode
) -> frozenset[tuple[str, int]] | None:
    """Return every id a pass searching in *mode* may have put on cooldown.

    ``None`` when the list was not read in full, which keeps the pass's
    cooldowns.  Album ids stay in under artist context, for albums with
    no artist and for rows written before the mode changed.
    """
    if not walk.complete:
        return None
    pairs = _album_leaf_pairs(walk.items)
    if mode != LidarrSearchMode.album:
        pairs |= _artist_synth_pairs(walk.items)
    return pairs


async def fetch_reconcile_sets(
    client: LidarrClient,
    instance: Instance,
    *,
    walks: WantedWalks | None = None,
) -> ReconcileSets:
    """Return the authoritative wanted / upgrade-pool sets for Lidarr.

    The missing and cutoff sets always carry leaf album ids.  A pass
    that runs in ``artist_context`` mode also carries synthetic negative
    artist ids derived from its own wanted list, so cooldown rows
    written under the context path keep matching.  When
    ``upgrade_enabled`` is false the upgrade set short-circuits to empty
    so the library scan is skipped.
    """
    missing = await walk_wanted(walks, "missing", client.get_wanted_page)
    cutoff = await walk_wanted(walks, "cutoff", client.get_wanted_page)
    missing_set = _wanted_pairs(missing, instance.missing.lidarr_search_mode)
    cutoff_set = _wanted_pairs(cutoff, instance.cutoff.cutoff_lidarr_search_mode)
    upgrade_set: frozenset[tuple[str, int]] = frozenset()
    if instance.upgrade.upgrade_enabled:
        upgrade_candidates = [
            adapt_upgrade(item, instance)
            for item in await _library_upgrade_pool(client, cutoff.items)
        ]
        upgrade_set = frozenset((str(c.item_type), c.item_id) for c in upgrade_candidates)
    return ReconcileSets(
        missing=missing_set,
        cutoff=cutoff_set,
        upgrade=upgrade_set,
        wanted_parents=wanted_parents(
            LidarrSearchMode.album,
            (instance.missing.missing_enabled, instance.missing.lidarr_search_mode, missing_set),
            (instance.cutoff.cutoff_enabled, instance.cutoff.cutoff_lidarr_search_mode, cutoff_set),
        ),
    )


async def fetch_instance_snapshot(
    client: LidarrClient,
    instance: Instance,
    *,
    walks: WantedWalks | None = None,
) -> InstanceSnapshot:
    """Compose the dashboard snapshot for a Lidarr instance.

    Anchor for unreleased detection is :attr:`MissingAlbum.release_date`
    (single ISO string).  Albums with no release date fall through to
    "already released", consistent with :func:`_lidarr_unreleased_reason`.
    """

    def _anchor(album: MissingAlbum) -> str | None:
        return album.release_date

    return await compute_default_snapshot(client, anchor_fn=_anchor, walks=walks)


class LidarrAdapter:
    """Class-form Lidarr adapter for the :data:`ADAPTERS` registry.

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
