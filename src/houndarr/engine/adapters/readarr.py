"""Readarr adapter functions for the search engine pipeline.

Converts :class:`~houndarr.clients.readarr.MissingBook` instances into
:class:`~houndarr.engine.candidates.SearchCandidate` and dispatches search
commands via :class:`~houndarr.clients.readarr.ReadarrClient`.
"""

from __future__ import annotations

import logging

from houndarr.clients.base import InstanceSnapshot, ReconcileSets, WantedWalk, WantedWalks
from houndarr.clients.readarr import LibraryBook, MissingBook, ReadarrClient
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
from houndarr.enums import SearchKind
from houndarr.errors import EnginePoolFetchError, failure_reason
from houndarr.services.instances import Instance, ReadarrSearchMode

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Label builders
# ---------------------------------------------------------------------------


def _book_label(item: MissingBook) -> str:
    """Build a human-readable log label for Readarr books."""
    author = item.author_name or "Unknown Author"
    title = item.title or "Unknown Book"
    return f"{author} - {title}"


def _author_context_label(item: MissingBook) -> str:
    """Build a log label for Readarr author-context search mode."""
    author = item.author_name or "Unknown Author"
    return f"{author} (author-context)"


def _author_item_id(author_id: int) -> int:
    """Return a stable, negative synthetic ID representing an author.

    Author-context searches are keyed on the author level, analogous to
    Lidarr's artist-context pattern.
    """
    return -(author_id * 1000)


def _readarr_unreleased_reason(release_date: str | None, grace_hrs: int) -> str | None:
    """Return skip reason when a book should be treated as not yet searchable."""
    if _is_unreleased(release_date):
        return "not yet released"
    if _is_within_post_release_grace(release_date, grace_hrs):
        return f"post-release grace ({grace_hrs}h)"
    return None


# ---------------------------------------------------------------------------
# Adapter functions
# ---------------------------------------------------------------------------


def _wanted_candidate(
    item: MissingBook, instance: Instance, mode: ReadarrSearchMode
) -> SearchCandidate:
    """Build the candidate for a wanted book under the pass's search *mode*.

    Books with no author stay per book in either mode.
    """
    context: ContextOverride | None = None
    if mode != ReadarrSearchMode.book and item.author_id > 0:
        context = ContextOverride(
            item_id=_author_item_id(item.author_id),
            label=_author_context_label(item),
            group_key=(item.author_id, 0),
            search_payload={
                "command": "AuthorSearch",
                "author_id": item.author_id,
            },
        )

    return build_wanted_candidate(
        item_type="book",
        item_id=item.book_id,
        label=_book_label(item),
        unreleased_reason=_readarr_unreleased_reason(
            item.release_date, instance.missing.post_release_grace_hrs
        ),
        search_payload={
            "command": "BookSearch",
            "book_id": item.book_id,
        },
        context=context,
        tags=item.tags,
    )


def adapt_missing(item: MissingBook, instance: Instance) -> SearchCandidate:
    """Convert a Readarr missing book into a :class:`SearchCandidate`.

    Args:
        item: A missing book returned by :meth:`ReadarrClient.get_missing`.
        instance: The configured Readarr instance.

    Returns:
        A fully populated :class:`SearchCandidate`.
    """
    return _wanted_candidate(item, instance, instance.missing.readarr_search_mode)


def adapt_cutoff(item: MissingBook, instance: Instance) -> SearchCandidate:
    """Convert a Readarr cutoff-unmet book into a :class:`SearchCandidate`.

    Args:
        item: A cutoff-unmet book from :meth:`ReadarrClient.get_cutoff_unmet`.
        instance: The configured Readarr instance.  The cutoff pass reads its
            own ``cutoff_readarr_search_mode``, whatever the missing pass uses.

    Returns:
        A fully populated :class:`SearchCandidate`.
    """
    return _wanted_candidate(item, instance, instance.cutoff.cutoff_readarr_search_mode)


def _library_book_label(item: LibraryBook) -> str:
    """Build a human-readable log label for library books."""
    author = item.author_name or "Unknown Author"
    title = item.title or "Unknown Book"
    return f"{author} - {title}"


def _library_author_context_label(item: LibraryBook) -> str:
    """Build a log label for library book in author-context mode."""
    author = item.author_name or "Unknown Author"
    return f"{author} (author-context)"


def adapt_upgrade(item: LibraryBook, instance: Instance) -> SearchCandidate:
    """Convert a Readarr library book into a :class:`SearchCandidate` for upgrade.

    Respects ``instance.upgrade.upgrade_readarr_search_mode`` for book vs author-context.
    No unreleased checks: upgrade items already have files.

    Args:
        item: A library book from :meth:`ReadarrClient.get_books`.
        instance: The configured Readarr instance.

    Returns:
        A fully populated :class:`SearchCandidate`.
    """
    book_mode = instance.upgrade.upgrade_readarr_search_mode == ReadarrSearchMode.book

    use_author_context = not book_mode and item.author_id > 0

    if use_author_context:
        item_id = _author_item_id(item.author_id)
        label = _library_author_context_label(item)
        group_key: tuple[int, int] | None = (item.author_id, 0)
        search_payload = {
            "command": "AuthorSearch",
            "author_id": item.author_id,
        }
    else:
        item_id = item.book_id
        label = _library_book_label(item)
        group_key = None
        search_payload = {
            "command": "BookSearch",
            "book_id": item.book_id,
        }

    return SearchCandidate(
        item_id=item_id,
        item_type="book",
        label=label,
        unreleased_reason=None,
        group_key=group_key,
        search_payload=search_payload,
        tags=item.tags,
        leaf_id=item.book_id if use_author_context else None,
    )


async def fetch_upgrade_pool(
    client: ReadarrClient,
    instance: Instance,
) -> list[LibraryBook]:
    """Fetch and filter Readarr library for upgrade-eligible books.

    Returns monitored books with files, less every book the
    ``wanted/cutoff`` list returned, which the cutoff pass searches.  The
    list is read as reconcile reads it (:func:`walk_wanted`).  Readarr
    counts that list by file, so a tie split there goes unseen and its
    skipped book may join this cycle's pool, as may one a list that moved
    mid-read slid past.  A page that fails raises: excluding the pages
    before it would search every unread cutoff-unmet book as an upgrade.

    Args:
        client: An open :class:`ReadarrClient` context.
        instance: The configured Readarr instance.

    Returns:
        List of upgrade-eligible :class:`LibraryBook` items.

    Raises:
        EnginePoolFetchError: The pass filters by tag and the author list,
            which holds the tags, could not be read.
    """
    cutoff = await walk_wanted(None, "cutoff", client.get_wanted_page)
    if cutoff.capped:
        logger.warning(
            "[%s] cutoff exclusion walk hit its page cap after %d books; "
            "the upgrade pool may include some that are still cutoff-unmet",
            instance.core.name,
            len({item.book_id for item in cutoff.items}),
        )
    pool = await _library_upgrade_pool(client, cutoff.items)
    error = client.authors_error
    # Left to the tag filter, the whole library would be skipped at one log row per book.
    if (
        error is not None
        and instance.tag_filter.applies_to(SearchKind.upgrade)
        and any(book.tags is None for book in pool)
    ):
        raise EnginePoolFetchError(f"author list: {failure_reason(error)}") from error
    return pool


async def _library_upgrade_pool(
    client: ReadarrClient,
    cutoff: list[MissingBook],
    *,
    with_authors: bool = True,
) -> list[LibraryBook]:
    """Return monitored books with files that are not in the *cutoff* list."""
    exclusion = {item.book_id for item in cutoff}
    library = await client.get_books(with_authors=with_authors)
    return [b for b in library if b.monitored and b.has_file and b.book_id not in exclusion]


async def dispatch_search(client: ReadarrClient, candidate: SearchCandidate) -> None:
    """Dispatch the appropriate Readarr search command for *candidate*.

    Args:
        client: An open :class:`ReadarrClient` context.
        candidate: The candidate to search for.

    Raises:
        ValueError: If ``search_payload["command"]`` is unrecognised.
    """
    command = candidate.search_payload["command"]
    if command == "AuthorSearch":
        await client.search_author(candidate.search_payload["author_id"])
    elif command == "BookSearch":
        await client.search(candidate.search_payload["book_id"])
    else:
        msg = f"Unknown Readarr search command: {command}"
        raise ValueError(msg)


def make_client(instance: Instance) -> ReadarrClient:
    """Construct a :class:`ReadarrClient` for *instance*.

    Args:
        instance: The configured Readarr instance.

    Returns:
        A new (unopened) :class:`ReadarrClient`.
    """
    return ReadarrClient(url=instance.core.url, api_key=instance.core.api_key)


def _book_leaf_pairs(items: list[MissingBook]) -> frozenset[tuple[str, int]]:
    """Return the ``(item_type, book_id)`` pairs for a wanted list."""
    return frozenset(("book", it.book_id) for it in items if it.book_id)


def _author_synth_pairs(items: list[MissingBook]) -> frozenset[tuple[str, int]]:
    """Return synthetic author-context pairs for author-context cooldowns."""
    authors = {it.author_id for it in items if it.author_id and it.author_id > 0}
    return frozenset(("book", _author_item_id(aid)) for aid in authors)


def _wanted_pairs(
    walk: WantedWalk[MissingBook], mode: ReadarrSearchMode
) -> frozenset[tuple[str, int]] | None:
    """Return every id a pass searching in *mode* may have put on cooldown.

    ``None`` when the list was not read in full, which keeps the pass's
    cooldowns.  Book ids stay in under author context, for books with no
    author and for rows written before the mode changed.
    """
    if not walk.complete:
        return None
    pairs = _book_leaf_pairs(walk.items)
    if mode != ReadarrSearchMode.book:
        pairs |= _author_synth_pairs(walk.items)
    return pairs


async def fetch_reconcile_sets(
    client: ReadarrClient,
    instance: Instance,
    *,
    walks: WantedWalks | None = None,
) -> ReconcileSets:
    """Return the authoritative wanted / upgrade-pool sets for Readarr.

    Parallels the Lidarr implementation: leaf book ids always, plus
    synthetic negative author ids for a pass that runs in author-context
    mode.  When ``upgrade_enabled`` is false the upgrade set
    short-circuits to empty so the library scan is skipped.
    """
    missing = await walk_wanted(walks, "missing", client.get_wanted_page)
    cutoff = await walk_wanted(walks, "cutoff", client.get_wanted_page)
    missing_set = _wanted_pairs(missing, instance.missing.readarr_search_mode)
    cutoff_set = _wanted_pairs(cutoff, instance.cutoff.cutoff_readarr_search_mode)
    upgrade_set: frozenset[tuple[str, int]] = frozenset()
    if instance.upgrade.upgrade_enabled:
        upgrade_candidates = [
            adapt_upgrade(item, instance)
            for item in await _library_upgrade_pool(client, cutoff.items, with_authors=False)
        ]
        upgrade_set = frozenset((str(c.item_type), c.item_id) for c in upgrade_candidates)
    return ReconcileSets(
        missing=missing_set,
        cutoff=cutoff_set,
        upgrade=upgrade_set,
        wanted_parents=wanted_parents(
            ReadarrSearchMode.book,
            (instance.missing.missing_enabled, instance.missing.readarr_search_mode, missing_set),
            (
                instance.cutoff.cutoff_enabled,
                instance.cutoff.cutoff_readarr_search_mode,
                cutoff_set,
            ),
        ),
    )


async def fetch_instance_snapshot(
    client: ReadarrClient,
    instance: Instance,
    *,
    walks: WantedWalks | None = None,
) -> InstanceSnapshot:
    """Compose the dashboard snapshot for a Readarr instance.

    Anchor for unreleased detection is :attr:`MissingBook.release_date`
    (single ISO string).  Books with no release date fall through to
    "already released", consistent with :func:`_readarr_unreleased_reason`.
    Readarr's cutoff total counts a row per below-cutoff file, so the
    cutoff books are counted by id.
    """

    def _anchor(book: MissingBook) -> str | None:
        return book.release_date

    def _book_id(book: MissingBook) -> int:
        return book.book_id

    return await compute_default_snapshot(
        client, anchor_fn=_anchor, walks=walks, cutoff_id_fn=_book_id
    )


class ReadarrAdapter:
    """Class-form Readarr adapter for the :data:`ADAPTERS` registry.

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
