"""Per-instance search loop.

:func:`run_instance_search` is the single entry point called by the supervisor.
It fetches one batch of missing items, applies cooldown and hourly-cap checks,
triggers the *arr search command for each eligible item, and writes a row to
``search_log`` for every item processed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import count, groupby
from operator import itemgetter
from typing import Any
from uuid import uuid4

import httpx
from pydantic import ValidationError

from houndarr.engine.adapters import get_adapter
from houndarr.engine.adapters.protocols import AppAdapterProto
from houndarr.engine.candidates import NO_RELEASE_DATE_REASON, SearchCandidate
from houndarr.engine.config.search_pass import SearchPassConfig
from houndarr.enums import CycleTrigger, ItemType, SearchAction, SearchKind
from houndarr.errors import (
    ClientError,
    ClientRedirectError,
    ClientTransportError,
    EngineDispatchError,
    EngineError,
    EngineOffsetPersistError,
    EnginePoolFetchError,
    describe_exception,
    failure_reason,
)
from houndarr.services.cooldown import (
    active_cooldown_searched_at_ref,
    is_on_cooldown_ref,
    last_searches,
    record_search_ref,
    should_log_skip,
)
from houndarr.services.instances import (
    Instance,
    InstanceType,
    OffsetColumn,
    SearchOrder,
    update_instance_offset,
)
from houndarr.services.time_window import (
    describe_outside_window,
    is_within_window,
    parse_time_window,
)
from houndarr.value_objects import ItemRef

__all__ = [
    "_QUEUED_REASON",
    "_QUEUE_FETCH_FAILED_REASON",
    "CycleReport",
    "_reset_random_deck",
    "run_instance_search",
]

logger = logging.getLogger(__name__)

_MAX_LIST_PAGES_PER_PASS = 5
_MISSING_PAGE_SIZE_MIN = 10
_MISSING_PAGE_SIZE_MAX = 50
_MISSING_SCAN_BUDGET_MIN = 24
_MISSING_SCAN_BUDGET_MAX = 120
_CUTOFF_PAGE_SIZE_MIN = 5
_CUTOFF_PAGE_SIZE_MAX = 25
_CUTOFF_SCAN_BUDGET_MIN = 12
_CUTOFF_SCAN_BUDGET_MAX = 60

# Delay inserted between consecutive real searches within one cycle to spread
# downstream indexer fan-out.  Each *arr search command causes the arr app to
# query every configured indexer simultaneously; back-to-back searches compound
# that burst.  A short pause keeps Houndarr polite without changing its
# sequential architecture.  Zero this in tests via patch.object.
_INTER_SEARCH_DELAY_SECONDS: float = 3.0

# Upgrade pass hard caps (very conservative, items already have files)
_UPGRADE_SCAN_BUDGET_MIN = 8
_UPGRADE_SCAN_BUDGET_MAX = 40
_UPGRADE_BATCH_HARD_CAP = 5
_UPGRADE_HOURLY_CAP_HARD_CAP = 5
_UPGRADE_MIN_COOLDOWN_DAYS = 7

# 4xx codes that ask the client to come back later, so they pass like a 5xx.
_RETRYABLE_CLIENT_STATUSES = frozenset({408, 429})
# A reverse proxy's way of saying the *arr behind it did not answer.
_GATEWAY_STATUSES = frozenset({502, 504})


@dataclass(slots=True)
class CycleReport:
    """What one cycle learned about its *arr, filled in as the cycle runs.

    ``reached`` is set once the *arr answered a request: the queue status,
    ``/tag``, a wanted page or the upgrade list, or a status code (other
    than a gateway error) or payload on an upgrade list it could not
    serve.  ``pass_ran`` is set once a search pass read its list; a cycle
    that reached the *arr without one, such as a queue status read with
    every pass off, proves the *arr answers, not that an earlier failure
    is fixed.  ``upgrade_deferred`` is set when the upgrade list could not
    be read for a reason that is expected to pass, and ``passes_skipped``
    when queue backpressure stopped the cycle before any pass ran; neither
    proves that an earlier failure is fixed.
    """

    reached: bool = False
    pass_ran: bool = False
    upgrade_deferred: bool = False
    passes_skipped: bool = False


# ---------------------------------------------------------------------------
# Random search order: stratified-shuffle deck
# ---------------------------------------------------------------------------
#
# When ``SearchOrder.random`` is active, ``_run_search_pass`` picks page
# numbers from a shuffled permutation of ``[1, max_page]`` rather than a
# fresh ``random.randint`` each cycle plus a forward walk with wrap-once.
# The deck is held in this module-level cache, keyed by
# ``(instance_id, search_kind)`` so each (instance, missing/cutoff) pair
# tracks its own progress through the current round.
#
# Two properties this design buys over the old algorithm:
#
#   1. Bounded short-term variance.  Every page is visited exactly once
#      per round (one round == ``max_page`` page-draws). The worst-case
#      wait for a given page is therefore ``ceil(max_page / K)`` cycles,
#      where K = ``_MAX_LIST_PAGES_PER_PASS``.  The previous algorithm
#      could skip a page for arbitrarily many cycles in a row by chance.
#
#   2. No wrap-once asymmetry.  The original walk visited
#      ``{start, start+1, ..., max_page, 1, 2, ...}`` which favoured
#      pages near the end of the list when start>1 (a 1.25x-1.5x bias
#      under multi-page-walk conditions; see AGENTS.md "Verifying
#      Claims About Algorithms").  Pulling from a fresh shuffle has
#      no positional asymmetry.
#
# The deck is rebuilt whenever ``max_page`` changes (the wanted-list
# grew or shrank since the last cycle) or whenever the previous round
# is exhausted.  Stale entries for deleted instances stay in the dict
# but cost only a small list of integers per (instance, kind) pair.


@dataclass(slots=True)
class _RandomDeckState:
    """Per-(instance, kind) deck of remaining page numbers for random mode."""

    max_page: int
    remaining: list[int]


_random_decks: dict[tuple[int, str], _RandomDeckState] = {}


def _draw_next_random_page(instance_id: int, search_kind: SearchKind | str, max_page: int) -> int:
    """Pop the next page from this (instance, kind)'s shuffled deck.

    Refreshes the deck when it is empty or when ``max_page`` differs from
    the value the deck was built against (which happens when the user has
    added or removed wanted items in the *arr instance since the last
    cycle).
    """
    key = (instance_id, str(search_kind))
    state = _random_decks.get(key)
    if state is None or state.max_page != max_page or not state.remaining:
        deck = list(range(1, max_page + 1))
        random.shuffle(deck)  # nosec B311
        state = _RandomDeckState(max_page=max_page, remaining=deck)
        _random_decks[key] = state
    return state.remaining.pop()


def _reset_random_deck(instance_id: int, search_kind: SearchKind | str) -> None:
    """Drop the cached deck for one (instance, kind) pair.

    Test helper.  Production code does not need to call this because the
    deck self-refreshes on ``max_page`` mismatch and on exhaustion.
    """
    _random_decks.pop((instance_id, str(search_kind)), None)


# ---------------------------------------------------------------------------
# Chronological search order: the walk through the wanted list
# ---------------------------------------------------------------------------
#
# A Chronological pass that fills its batch partway down a page leaves the
# offset on that page, and the next cycle reads the page from the top again.
# Cooldowns are what move that cycle past the items already searched, so with
# Cooldown 0, or a cooldown that ends before the walk leaves the page, nothing
# else would move it on (#954).  Each (instance, missing/cutoff) pair
# therefore remembers the ids it has searched on the page its walk stopped
# at, and a pass that resumes on that page, page size and URL skips them.
# With the pass's cooldown on, only that page: past it, cooldowns alone
# decide, so a season met again further down after its cooldown ends is
# searched again.  At cooldown 0 nothing else holds an item back, so the
# walk keeps every id searched since it last started at page 1, and a
# season, artist or author that appears on several pages is searched once
# per lap.  An Edit save or a reset, which put the offset back to page 1,
# forgets the walk, and so does deleting the instance.
#
# The walk lives in memory: after a restart the pass re-searches what it had
# already done on its current page, and at cooldown 0 a season, artist or
# author it meets again before the lap ends, once.


@dataclass(slots=True)
class _ChronologicalWalk:
    """Where one (instance, kind) walk stopped, and the ids it searched there or this lap."""

    url: str
    page: int
    page_size: int
    searched_ids: set[int]


_chronological_walks: dict[tuple[int, str], _ChronologicalWalk] = {}


def forget_chronological_walks(instance_id: int | None = None) -> None:
    """Drop the held Chronological walks of one instance, or of every instance.

    Called wherever the page offsets go back to page 1 (an Edit save, a
    reset of instance settings, a factory reset) and when an instance is
    deleted, so the next cycle starts the list over.

    Args:
        instance_id: The instance whose walks to drop; ``None`` drops all.
    """
    if instance_id is None:
        _chronological_walks.clear()
        return
    for kind in (SearchKind.missing, SearchKind.cutoff):
        _chronological_walks.pop(_walk_key(instance_id, kind), None)


def _walk_key(instance_id: int, search_kind: SearchKind | str) -> tuple[int, str]:
    return (instance_id, str(search_kind))


def _held_walk_ids(key: tuple[int, str], url: str, page: int, page_size: int) -> set[int]:
    """Return a copy of the ids the walk searched, or none when the pass does not resume it."""
    held = _chronological_walks.get(key)
    if held is None or held.url != url or held.page != page or held.page_size != page_size:
        return set()
    return set(held.searched_ids)


# Sentinel used to pad partial last pages out to ``page_size`` in random mode
# so the within-page selection probability is the same on partial and full
# pages.  Without this padding, items on a short last page would be drained
# every visit (``actual_items < page_size`` means each item has higher than
# ``batch_size / page_size`` per-visit dispatch probability), accumulating a
# small but persistent over-selection of the last 1-9 items in any backlog
# whose ``totalRecords`` is not a multiple of ``page_size``.  Identity
# comparison (``item is _SHUFFLE_PAD``) is the cheap and unambiguous gate.
_SHUFFLE_PAD: object = object()


# search_log helpers


# Tag-filter helpers (issue #637)

_TAG_FILTER_INCLUDE_REASON = "tag filter (no included tag)"
_TAG_FILTER_EXCLUDE_REASON = "tag filter (excluded tag)"
_TAG_FILTER_UNKNOWN_REASON = "tag filter (tags unknown)"


def _tags_skip_reason(
    tags: Collection[int] | None,
    include_ids: frozenset[int] | None,
    exclude_ids: frozenset[int] | None,
) -> str | None:
    """Return None if an item with *tags* passes the tag filter; a reason otherwise.

    Include semantics: when *include_ids* is provided and non-empty, the
    item must carry at least one matching tag.  Items with zero tags
    fail a non-empty include filter (they have nothing that could match).

    Exclude semantics: when *exclude_ids* is provided, no tag on the
    item may appear in it.  Items with zero tags always pass an
    exclude filter.

    An item whose tags are unknown (``None``) fails either filter, so
    it is never searched as though it were untagged.

    Either side is ``None`` when the operator has not configured that
    direction for the pass.
    """
    if tags is None:
        return _TAG_FILTER_UNKNOWN_REASON if include_ids is not None or exclude_ids else None
    if include_ids is not None and (not include_ids or not (set(tags) & include_ids)):
        return _TAG_FILTER_INCLUDE_REASON
    if exclude_ids and (set(tags) & exclude_ids):
        return _TAG_FILTER_EXCLUDE_REASON
    return None


def _tag_filter_skip_reason(
    candidate: SearchCandidate,
    include_ids: frozenset[int] | None,
    exclude_ids: frozenset[int] | None,
) -> str | None:
    """Return :func:`_tags_skip_reason` for the candidate's tags."""
    return _tags_skip_reason(candidate.tags, include_ids, exclude_ids)


@dataclass(frozen=True, slots=True)
class _PassTagFilter:
    """One pass's resolved tag IDs, or the order to sit this cycle out (#833)."""

    include_ids: frozenset[int] | None = None
    exclude_ids: frozenset[int] | None = None
    skip: bool = False


_NO_TAG_FILTER = _PassTagFilter()
_SKIP_TAG_FILTER = _PassTagFilter(skip=True)


async def _newest_row_is_error(instance_id: int) -> bool:
    """Return whether *instance_id*'s newest log row is an error.

    An info row that says nothing about whether an earlier error is fixed
    (a window skip, a queue-backpressure skip, an unknown tag label, a
    manual run that read nothing) must not land on top of an open error:
    the status surfaces would read the instance as healthy until a later
    cycle.
    """
    from houndarr.repositories.search_log import fetch_newest_log_row

    newest = await fetch_newest_log_row(instance_id)
    return newest is not None and newest.action == SearchAction.error.value


def _enabled_kinds(instance: Instance) -> tuple[SearchKind, ...]:
    """Return the passes whose master switch is on, in cycle order."""
    switches = (
        (SearchKind.missing, instance.missing.missing_enabled),
        (SearchKind.cutoff, instance.cutoff.cutoff_enabled),
        (SearchKind.upgrade, instance.upgrade.upgrade_enabled),
    )
    return tuple(kind for kind, enabled in switches if enabled)


async def _resolve_tag_filter_ids(
    instance: Instance,
    adapter: AppAdapterProto,
    *,
    cycle_id: str,
    cycle_trigger: CycleTrigger | str,
    report: CycleReport | None = None,
) -> tuple[dict[SearchKind, _PassTagFilter], ClientError | httpx.InvalidURL | None]:
    """Resolve each enabled pass's tag labels to numeric tag IDs.

    One ``/tag`` GET serves every pass, and none is made when no enabled
    pass carries a label.  A pass's include is the instance-wide include;
    its exclude is the instance-wide exclude plus its own (issue #833).
    Each side of a :class:`_PassTagFilter` is:

    - ``None`` when that direction has no labels for the pass.
    - A possibly-empty ``frozenset[int]`` of resolved tag IDs.  An
      empty set for *include* means every operator-typed label was
      unknown to the *arr; in that case no candidate can match.

    When ``/tag`` answers with an error or an unusable body, every
    enabled pass with labels gets ``skip=True`` and one info row records
    it: searching those passes unfiltered could grab what the operator
    excluded.  The error is returned so the cycle can raise it once the
    unlabelled passes have run, and the instance reads as failing rather
    than quietly searching less than configured.  A transport error
    propagates without the row, so the supervisor's unreachable handling
    and quick retry apply as for any other request.

    Labels that do not resolve against the *arr's current /tag list
    are dropped silently for the cycle but recorded as an info row (held
    back while the newest row is an error) so the operator can see the
    typo without the loop failing on every candidate.  A ``/tag`` list
    read marks *report* reached.

    Returns:
        The per-pass filters, and the ``/tag`` error when the lookup
        failed (``None`` otherwise).

    Raises:
        ClientTransportError: ``/tag`` could not be reached.
    """
    policy = instance.tag_filter
    resolved = dict.fromkeys(SearchKind, _NO_TAG_FILTER)
    enabled = _enabled_kinds(instance)
    labelled = [kind for kind in enabled if policy.applies_to(kind)]
    if not labelled:
        return resolved, None

    try:
        async with adapter.make_client(instance) as client:
            label_to_id = await client.get_tags()
        if report is not None:
            report.reached = True
    except ClientTransportError:
        raise
    except (ClientError, httpx.InvalidURL) as exc:
        *head, last = labelled
        passes = f"{', '.join(head)} and {last} passes" if head else f"{last} pass"
        message = (
            f"tag filter unavailable, skipping the {passes} this cycle: {describe_exception(exc)}"
        )
        logger.warning("[%s] %s", instance.core.name, message)
        await _write_log(
            instance.core.id,
            None,
            None,
            SearchAction.info.value,
            cycle_id=cycle_id,
            cycle_trigger=cycle_trigger,
            reason="tag filter (fetch failed)",
            message=message,
        )
        return {**resolved, **dict.fromkeys(labelled, _SKIP_TAG_FILTER)}, exc

    def _ids(labels: tuple[str, ...]) -> frozenset[int] | None:
        if not labels:
            return None
        return frozenset(label_to_id[label] for label in labels if label in label_to_id)

    include_ids = _ids(policy.include)
    for kind in labelled:
        resolved[kind] = _PassTagFilter(include_ids, _ids(policy.exclude_for(kind)))

    instance_wide = {*policy.include, *policy.exclude}
    unknown = sorted(label for label in instance_wide if label not in label_to_id)
    for kind in labelled:
        unknown.extend(
            f"{label} ({kind.capitalize()} Tag Exclude)"
            for label in sorted(set(policy.pass_exclude(kind)))
            if label not in label_to_id and label not in instance_wide
        )

    if unknown:
        message = f"tag filter: unknown label(s) on {instance.core.name}: {', '.join(unknown)}"
        logger.info("[%s] %s", instance.core.name, message)
        if not await _newest_row_is_error(instance.core.id):
            await _write_log(
                instance.core.id,
                None,
                None,
                SearchAction.info.value,
                cycle_id=cycle_id,
                cycle_trigger=cycle_trigger,
                reason="tag filter (unknown label)",
                message=message,
            )

    return resolved, None


# Download-queue check (issue #765)

_QUEUED_REASON = "already in download queue"
_QUEUE_FETCH_FAILED_REASON = "download queue check (fetch failed)"


def _download_queue_lookup(
    adapter: AppAdapterProto,
    instance: Instance,
    *,
    cycle_id: str,
    cycle_trigger: CycleTrigger | str,
) -> Callable[[SearchCandidate], Awaitable[bool]]:
    """Return a predicate reporting whether a candidate is already downloading.

    The *arr queue is fetched on the first call and reused for the rest of
    the cycle.  Callers only ask once a candidate has cleared every other
    gate, so a cycle where nothing gets that far sends no queue request,
    and a cycle that reaches dispatch from several passes sends exactly
    one.  A failed fetch turns the check off for the cycle: searching an
    item that is already downloading (the behaviour before the check
    existed) beats skipping searches because the *arr hiccuped.

    A failure that only affects this one endpoint (a reverse proxy rule,
    an ACL, a narrow API key) leaves every other request working, so the
    check stays off indefinitely while the cycle looks ordinary.  The
    ``info`` row is what makes that visible; it is throttled the way the
    empty upgrade pool is, because the condition persists across cycles.
    """
    queued_ids: frozenset[int] = frozenset()
    fetched = False

    async def in_queue(candidate: SearchCandidate) -> bool:
        nonlocal queued_ids, fetched
        if not fetched:
            fetched = True
            try:
                async with adapter.make_client(instance) as client:
                    queued_ids = await client.get_queue_item_ids()
            except (ClientError, httpx.InvalidURL) as exc:
                message = f"download queue check skipped this cycle: {describe_exception(exc)}"
                logger.warning("[%s] %s", instance.core.name, message)
                from houndarr.services.cooldown import should_log_info

                if await should_log_info(
                    (instance.core.id, "download_queue_fetch_failed"), 6 * 3600
                ):
                    await _write_log(
                        instance.core.id,
                        None,
                        None,
                        SearchAction.info.value,
                        cycle_id=cycle_id,
                        cycle_trigger=cycle_trigger,
                        reason=_QUEUE_FETCH_FAILED_REASON,
                        message=message,
                    )
            else:
                logger.debug(
                    "[%s] download queue holds %d item(s)",
                    instance.core.name,
                    len(queued_ids),
                )
        leaf_id = candidate.item_id if candidate.leaf_id is None else candidate.leaf_id
        return leaf_id in queued_ids

    return in_queue


@dataclass(slots=True)
class _QueuedSkips:
    """Per-pass handling of candidates whose wanted record is already downloading.

    Item-level candidates get their skip row immediately.  A
    season/artist/author candidate hands its group slot back so a sibling
    record that is not downloading can still drive the parent search; its
    skip row waits for :meth:`flush` and is dropped when a sibling took
    the slot.
    """

    instance: Instance
    in_queue_fn: Callable[[SearchCandidate], Awaitable[bool]] | None
    search_kind: SearchKind | str
    cycle_id: str
    cycle_trigger: CycleTrigger | str
    deferred: dict[tuple[int, int], tuple[SearchCandidate, ItemRef]] = field(default_factory=dict)

    async def skip(
        self,
        candidate: SearchCandidate,
        ref: ItemRef,
        seen_item_ids: set[int],
        seen_group_keys: set[tuple[int, int]],
    ) -> bool:
        """Return ``True`` when *candidate* is in the queue and must not be dispatched."""
        if self.in_queue_fn is None or not await self.in_queue_fn(candidate):
            return False
        if candidate.group_key is None:
            await self._log(candidate, ref)
        else:
            seen_group_keys.discard(candidate.group_key)
            seen_item_ids.discard(candidate.item_id)
            self.deferred.setdefault(candidate.group_key, (candidate, ref))
        return True

    async def flush(self, seen_group_keys: set[tuple[int, int]]) -> None:
        """Write the deferred rows for groups no sibling went on to search."""
        for group_key, (candidate, ref) in self.deferred.items():
            # A sibling that took the group slot put the key back.
            if group_key not in seen_group_keys:
                await self._log(candidate, ref)

    async def _log(self, candidate: SearchCandidate, ref: ItemRef) -> None:
        skip_key = (self.instance.core.id, candidate.item_id, self.search_kind, "queue")
        if self.cycle_trigger == "run_now" or await should_log_skip(skip_key):
            logger.debug(
                "[%s] %s %s: %s",
                self.instance.core.name,
                self.search_kind,
                candidate.item_id,
                _QUEUED_REASON,
            )
            await _write_item_log(
                ref,
                SearchAction.skipped.value,
                search_kind=self.search_kind,
                cycle_id=self.cycle_id,
                cycle_trigger=self.cycle_trigger,
                item_label=candidate.label,
                reason=_QUEUED_REASON,
            )


@dataclass(slots=True)
class _ReleaseGateSkips:
    """Per-pass handling of the rows the release gate writes.

    An item-level candidate gets its skip row immediately.  A
    season/artist/author candidate's row carries the parent's synthetic
    id, so it reads as the parent's own release state; it waits for
    :meth:`flush` and is dropped when another record of that parent got
    past the same gate on this pass, whatever became of that record
    afterwards, and including a record ``run_now`` waved through its
    grace window.  A parent no record got past the gate for still gets
    its row, which is the one that arms its retry once a record
    releases.

    ``post-release grace`` rows are written either way.  One proves its
    record was already released, which is what arms the parent's
    release-timing retry once the window elapses, and the bound in
    :func:`_is_group_grace_unresolved` keeps that from repeating.  A
    ``not yet released`` row carries no such proof: on the missing pass
    in a context mode it only appears while this host's clock trails
    the *arr's, since the apps that have those modes keep unreleased
    records out of ``wanted/missing``.

    One row is held per blocked record rather than per parent, which is
    what the gate wrote before it deferred: several records of one
    parent each mean something, where the queue gate's one row per
    parent does not.

    ``no release date`` rows are throttled to one a day per item and
    pass, because only a metadata change in the *arr ends that state.
    """

    search_kind: SearchKind | str
    cycle_id: str
    cycle_trigger: CycleTrigger | str
    deferred: list[tuple[tuple[int, int], SearchCandidate, ItemRef]] = field(default_factory=list)
    handled: set[tuple[int, int | None]] = field(default_factory=set)

    async def skip(self, candidate: SearchCandidate, ref: ItemRef, *, is_grace: bool) -> None:
        """Log the gate's skip, or hold it back for a sibling to settle.

        A record met again in the same pass, after a wrap back to a page
        already read, is handled once.
        """
        record = (candidate.item_id, candidate.leaf_id)
        if record in self.handled:
            return
        self.handled.add(record)
        if candidate.group_key is None or is_grace:
            await self._log(candidate, ref)
            return
        self.deferred.append((candidate.group_key, candidate, ref))

    async def flush(self, cleared_group_keys: set[tuple[int, int]]) -> None:
        """Write the held rows for the parents no record cleared the gate for.

        This reads its own set, not the pass's ``seen_group_keys``.  That
        one doubles as "the group slot is taken", which
        :meth:`_QueuedSkips.skip` hands back so a sibling can search in
        place of a downloading record.  Sharing it would make a held row
        land again whenever the only record that cleared the gate turned
        out to be downloading.
        """
        for group_key, candidate, ref in self.deferred:
            if group_key not in cleared_group_keys:
                await self._log(candidate, ref)

    async def _log(self, candidate: SearchCandidate, ref: ItemRef) -> None:
        if candidate.unreleased_reason == NO_RELEASE_DATE_REASON:
            skip_key = (ref.instance_id, ref.item_id, self.search_kind, "no_release_date")
            if self.cycle_trigger != "run_now" and not await should_log_skip(skip_key):
                return
        await _write_item_log(
            ref,
            SearchAction.skipped.value,
            search_kind=self.search_kind,
            cycle_id=self.cycle_id,
            cycle_trigger=self.cycle_trigger,
            item_label=candidate.label,
            reason=candidate.unreleased_reason,
        )


def _format_hourly_limit_reason(kind: SearchKind | str, cap: int) -> str:
    """Return the skip-reason string for a cap-exhausted pass.

    Centralises the phrasing used at the three hourly-cap gate sites
    (missing / cutoff / upgrade) so they cannot drift apart.  The
    parameter shape ``(N/hr)`` reads as "N per hour" to a user, where
    the older ``(N)`` form read as an error code (a repeat finding
    in post-Huntarr self-hoster research).
    """
    prefix = "" if kind == "missing" else f"{kind} "
    return f"{prefix}hourly limit reached ({cap}/hr)"


async def _write_log(
    instance_id: int | None,
    item_id: int | None,
    item_type: str | None,
    action: str,
    search_kind: SearchKind | str | None = None,
    cycle_id: str | None = None,
    cycle_trigger: CycleTrigger | str | None = None,
    item_label: str | None = None,
    reason: str | None = None,
    message: str | None = None,
) -> None:
    """Insert a single row into ``search_log``.

    Thin delegator over
    :func:`houndarr.repositories.search_log.insert_log_row`.  The
    engine keeps this module-local symbol so the many hot-path call
    sites (queue gate, window gate, dispatch, cycle prologue / epilogue,
    upgrade pool fetch) all continue to import from one place; D.27
    will sweep remaining ``_write_log`` call sites to the repository
    directly.  The :class:`~houndarr.enums.SearchKind` /
    :class:`~houndarr.enums.CycleTrigger` unions collapse to their
    underlying str here so the repository sees a plain column value.
    """
    from houndarr.repositories.search_log import insert_log_row

    await insert_log_row(
        instance_id=instance_id,
        item_id=item_id,
        item_type=item_type,
        action=action,
        search_kind=str(search_kind) if search_kind is not None else None,
        cycle_id=cycle_id,
        cycle_trigger=str(cycle_trigger) if cycle_trigger is not None else None,
        item_label=item_label,
        reason=reason,
        message=message,
    )


async def _write_item_log(
    ref: ItemRef,
    action: str,
    *,
    search_kind: SearchKind | str | None = None,
    cycle_id: str | None = None,
    cycle_trigger: CycleTrigger | str | None = None,
    item_label: str | None = None,
    reason: str | None = None,
    message: str | None = None,
) -> None:
    """Write one ``search_log`` row tied to a specific item reference.

    Thin wrapper over :func:`_write_log` that accepts :class:`ItemRef`
    in place of the three positional ``(instance_id, item_id, item_type)``
    arguments.  Used by the hot loops in :func:`_run_search_pass` and
    :func:`_run_upgrade_pass` where every persisted row is tied to an
    identified candidate.  Cycle-scope info / error rows (queue gate,
    window gate, upgrade pool fetch failure, upgrade pool empty) have no
    ``ItemRef`` and continue to call :func:`_write_log` directly with
    ``None`` for ``item_id`` and ``item_type``.

    Args:
        ref: The item this log row pertains to.
        action: One of the :class:`SearchAction` values (as ``str``).
        search_kind: ``"missing"`` / ``"cutoff"`` / ``"upgrade"``.
        cycle_id: Shared cycle identifier for all rows in one cycle.
        cycle_trigger: ``"scheduled"`` / ``"run_now"`` / ``"system"``.
        item_label: Human-readable label for the item.
        reason: Structured skip reason for ``skipped`` rows.
        message: Free-form detail for ``error`` / ``info`` rows.
    """
    await _write_log(
        ref.instance_id,
        ref.item_id,
        ref.item_type.value,
        action,
        search_kind=search_kind,
        cycle_id=cycle_id,
        cycle_trigger=cycle_trigger,
        item_label=item_label,
        reason=reason,
        message=message,
    )


def _clamp(value: int, minimum: int, maximum: int) -> int:
    """Clamp *value* to the [minimum, maximum] range."""
    return max(minimum, min(value, maximum))


def _missing_page_size(batch_size: int) -> int:
    """Return list page size for the missing pass."""
    return _clamp(batch_size * 4, _MISSING_PAGE_SIZE_MIN, _MISSING_PAGE_SIZE_MAX)


def _cutoff_page_size(batch_size: int) -> int:
    """Return list page size for the cutoff pass."""
    return _clamp(batch_size * 4, _CUTOFF_PAGE_SIZE_MIN, _CUTOFF_PAGE_SIZE_MAX)


def _missing_scan_budget(batch_size: int) -> int:
    """Return max candidates to evaluate during one missing pass."""
    return _clamp(batch_size * 12, _MISSING_SCAN_BUDGET_MIN, _MISSING_SCAN_BUDGET_MAX)


def _cutoff_scan_budget(batch_size: int) -> int:
    """Return max candidates to evaluate during one cutoff pass."""
    return _clamp(batch_size * 12, _CUTOFF_SCAN_BUDGET_MIN, _CUTOFF_SCAN_BUDGET_MAX)


async def _count_searches_last_hour(instance_id: int, search_kind: SearchKind | str) -> int:
    """Count successful searches in the last hour for one pass kind.

    Thin delegator over
    :func:`houndarr.repositories.search_log.fetch_recent_searches`
    since D.27.  The hourly cap only ever passes a 3600-second window;
    the repository surface takes the window as a parameter so the
    engine can stay on that single contract.
    """
    from houndarr.repositories.search_log import fetch_recent_searches

    return await fetch_recent_searches(
        instance_id,
        search_kind=str(search_kind),
        within_seconds=3600,
    )


async def _latest_missing_reason_ref(ref: ItemRef) -> str | None:
    """Return the latest logged missing-pass reason for *ref*, if any.

    Thin delegator over
    :func:`houndarr.repositories.search_log.fetch_latest_missing_reason`
    since D.27.  Used by the release-timing retry branch in
    :func:`_run_search_pass` to decide whether an item on cooldown
    should be retried (because the newest dispatch or release-gate row
    was a pre-release or post-release-grace skip that has since
    elapsed).  The repository function owns which rows count.
    """
    from houndarr.repositories.search_log import fetch_latest_missing_reason

    return await fetch_latest_missing_reason(
        ref.instance_id,
        ref.item_id,
        ref.item_type.value,
    )


async def _latest_missing_grace_skip_ref(ref: ItemRef) -> tuple[str, str] | None:
    """Return the newest post-release-grace missing skip for *ref*, if any."""
    from houndarr.repositories.search_log import fetch_latest_missing_grace_skip

    return await fetch_latest_missing_grace_skip(
        ref.instance_id,
        ref.item_id,
        ref.item_type.value,
    )


async def _is_group_grace_unresolved(ref: ItemRef, grace_hrs: int) -> bool:
    """Return whether a grace window logged under *ref* can still be open.

    Only meaningful in season, artist, and author modes.  There a
    wanted record that has a parent logs under the parent's synthetic
    id (season 0, and records the *arr gave no parent, keep their own),
    and the release gate writes its skip before group dedup, so a
    record the gate is still blocking would re-arm the parent's retry
    on every cycle while a released sibling drives the search.

    This bounds the ``post-release grace`` half of that.  Such a row
    carries a bound: it proves its record was already released when the
    row landed, so that record leaves the window at the latest
    *grace_hrs* after the row.  The newest row written since the parent
    was last dispatched therefore bounds every grace window logged
    since that dispatch.  In exchange the parent is not searched while
    a window it has logged could still be open: the retry lands up to
    one window after the grace expires, and a parent whose records keep
    entering grace closer than about two windows apart can fall back to
    its ordinary cooldown.

    A ``not yet released`` row says nothing about when its record
    becomes searchable, so no bound can be derived from one.  Those
    rows are handled by :class:`_ReleaseGateSkips` instead, which never
    writes one against a parent another record cleared the gate for.

    Args:
        ref: The parent the retry would search.
        grace_hrs: The instance's current post-release grace window.

    Returns:
        ``True`` while a logged block could still be holding.
    """
    if grace_hrs <= 0:
        return False

    from houndarr.repositories.search_log import fetch_last_missing_grace_skip_since_dispatch

    last_grace_at = await fetch_last_missing_grace_skip_since_dispatch(
        ref.instance_id,
        ref.item_id,
        ref.item_type.value,
    )
    return last_grace_at is not None and _elapsed_hours_since(last_grace_at) < grace_hrs


def _parse_log_timestamp(value: str) -> datetime:
    """Parse SQLite UTC timestamps written by cooldowns and search_log."""
    return datetime.fromisoformat(value.removesuffix("Z") + "+00:00")


def _elapsed_hours_since(timestamp: str) -> float:
    """Return hours elapsed since a stored UTC timestamp."""
    return (datetime.now(UTC) - _parse_log_timestamp(timestamp)).total_seconds() / 3600


def _is_hot_retry_window_active(grace_timestamp: str, window_hrs: int) -> bool:
    """Return whether a post-release-grace skip still anchors hot retries."""
    return _elapsed_hours_since(grace_timestamp) < window_hrs


def _format_hot_retry_reason(window_hrs: int) -> str:
    """Return the search-log reason for an interval-throttled hot retry."""
    return f"in hot retry window ({window_hrs}h)"


def _format_group_hold_reason(grace_hrs: int) -> str:
    """Return the search-log reason for a parent waiting on a record's grace.

    Deliberately not prefixed ``post-release grace``: three queries match
    that prefix anchored (``repositories/search_log.py``), one of them the
    lookup :func:`_is_group_grace_unresolved` derives the wait from, and
    another the allowlist that decides whether a retry is armed at all.

    A row this reason matched would push that bound out again each time
    one landed.  The log throttle holds that to one a day, which is
    enough to sustain the wait for good once the grace window is longer
    than the throttle, and a restart clears the throttle either way.
    """
    return f"waiting on post-release grace ({grace_hrs}h)"


def _is_release_timing_reason(reason: str | None) -> bool:
    """Return ``True`` when *reason* indicates a release-timing block."""
    return reason == "not yet released" or (
        reason is not None and reason.startswith("post-release grace")
    )


# Typed wrap helpers for adapter calls


async def _dispatch_candidate_and_record(
    instance: Instance,
    adapter: AppAdapterProto,
    dispatch_fn: Callable[..., Awaitable[None]],
    candidate: SearchCandidate,
    ref: ItemRef,
    *,
    search_kind: SearchKind | str,
    cycle_id: str,
    cycle_trigger: CycleTrigger | str,
    log_prefix: str,
) -> bool:
    """Dispatch one candidate and write the matching item-level log row.

    Returns:
        ``True`` when the dispatch succeeded and the search was recorded,
        ``False`` when dispatch failed and an error row was written.
    """
    try:
        await _dispatch_with_typed_wrap(adapter, instance, dispatch_fn, candidate)
    except EngineDispatchError as exc:
        msg = str(exc)
        logger.warning(
            "[%s] %ssearch failed for %s: %s",
            instance.core.name,
            log_prefix,
            candidate.item_id,
            msg,
        )
        await _write_item_log(
            ref,
            SearchAction.error.value,
            search_kind=search_kind,
            cycle_id=cycle_id,
            cycle_trigger=cycle_trigger,
            item_label=candidate.label,
            message=msg,
        )
        return False

    await record_search_ref(ref, search_kind)
    await _write_item_log(
        ref,
        SearchAction.searched.value,
        search_kind=search_kind,
        cycle_id=cycle_id,
        cycle_trigger=cycle_trigger,
        item_label=candidate.label,
    )
    logger.info(
        "[%s] %ssearched %s %s",
        instance.core.name,
        log_prefix,
        candidate.item_type,
        candidate.item_id,
    )
    await asyncio.sleep(_INTER_SEARCH_DELAY_SECONDS)
    return True


async def _dispatch_with_typed_wrap(
    adapter: AppAdapterProto,
    instance: Instance,
    dispatch_fn: Callable[..., Awaitable[None]],
    candidate: SearchCandidate,
) -> None:
    """Open a client, call *dispatch_fn*, and surface failures typed.

    The three dispatch call sites in :func:`_run_search_pass` and
    :func:`_run_upgrade_pass` share this helper so each one narrows
    its ``except Exception`` to :class:`EngineDispatchError`.  The
    helper owns the whole ``adapter.make_client -> dispatch`` attempt
    boundary: client construction (``httpx.InvalidURL``),
    context-manager entry and exit, and the dispatch call itself all
    get typed into one surface.

    Already-typed :class:`EngineError` and :class:`ClientError`
    subclasses propagate unchanged so richer context from the client
    layer is not flattened.

    The typed error message is one line from
    :func:`~houndarr.errors.failure_reason`, since callers store it as
    the item's ``search_log`` row and log it.

    Args:
        adapter: :class:`AppAdapterProto` for the instance.
        instance: Fully-populated instance.
        dispatch_fn: Adapter dispatch callable; takes ``(client,
            candidate)`` and sends the search command.
        candidate: Item to dispatch.

    Raises:
        EngineDispatchError: Any non-typed ``Exception``; the original
            is preserved on ``__cause__``.
    """
    try:
        async with adapter.make_client(instance) as client:
            await dispatch_fn(client, candidate)
    except (EngineError, ClientError):
        raise
    except Exception as exc:
        logger.debug(
            "[%s] search request for %s failed",
            instance.core.name,
            candidate.item_id,
            exc_info=True,
        )
        raise EngineDispatchError(failure_reason(exc)) from exc


async def _persist_offset_with_typed_wrap(
    instance: Instance,
    column: OffsetColumn,
    *,
    start: int,
    value: int,
) -> bool:
    """Store one advanced offset while the row still holds the cycle's start and mode.

    Callers reach this only through :func:`_persist_offset_or_warn`.

    The write lands only while the row still holds *start* and the mode
    that advances *column* (see
    :func:`houndarr.repositories.instances.update_instance_offset` for
    the change it cannot detect), so a reset, an Edit save that moved
    the offset or changed that mode, or a newer cycle that moved the
    offset keeps its value.  A skipped write is expected and logs at
    DEBUG only.

    A failed write is non-fatal by design: the typed error gives
    observability a surface to key on, :func:`_persist_offset_or_warn`
    logs it as ``failed to persist <column>``, and the next cycle
    retries the persist.

    Args:
        instance: The snapshot the cycle ran on.
        column: The offset column to write.
        start: The stored value the cycle read for *column*.
        value: The advanced value.

    Returns:
        ``True`` when the row took *value*, ``False`` when it had changed.

    Raises:
        EngineOffsetPersistError: Any non-typed ``Exception``; the
            original is preserved on ``__cause__``.
    """
    try:
        written = await update_instance_offset(
            instance.core.id, column, expected=start, value=value
        )
    except (EngineError, ClientError):
        raise
    except Exception as exc:
        raise EngineOffsetPersistError(str(exc)) from exc
    if not written:
        logger.debug(
            "[%s] %s not written: the instance changed during the cycle",
            instance.core.name,
            column,
        )
    return written


async def _persist_offset_or_warn(
    instance: Instance,
    column: OffsetColumn,
    *,
    start: int,
    value: int,
) -> bool:
    """Run :func:`_persist_offset_with_typed_wrap`, logging a failed write as a warning.

    Returns:
        ``True`` when the row took *value*, ``False`` when it had changed
        or the write failed.
    """
    try:
        return await _persist_offset_with_typed_wrap(instance, column, start=start, value=value)
    except EngineOffsetPersistError:
        logger.warning("[%s] failed to persist %s", instance.core.name, column)
        return False


async def _persist_page_offset(
    instance: Instance,
    column: OffsetColumn,
    search_kind: SearchKind,
    *,
    start: int,
    value: int,
    held_walk: _ChronologicalWalk | None,
) -> None:
    """Store the page a Chronological pass stopped at, keeping its walk in step with the row.

    In random mode the page a pass returns comes from a random pick, not a
    rotation offset, so storing it would write a misleading value and churn
    the row every cycle; nothing is stored.  When the row refuses the
    offset (the cycle ran from an older one, or a save or reset changed the
    row), the walk the pass started from, *held_walk*, goes back too.
    """
    if instance.schedule.search_order != SearchOrder.chronological:
        return
    if await _persist_offset_or_warn(instance, column, start=start, value=value):
        return
    key = _walk_key(instance.core.id, search_kind)
    if held_walk is None:
        _chronological_walks.pop(key, None)
    else:
        _chronological_walks[key] = held_walk


async def _fetch_pool_with_typed_wrap(
    adapter: AppAdapterProto,
    instance: Instance,
    **pool_options: Any,
) -> list[Any]:
    """Open a client, call ``adapter.fetch_upgrade_pool``, surface typed.

    Sibling of :func:`_dispatch_with_typed_wrap` for the upgrade-pool
    build path.  Owns the ``adapter.make_client -> fetch`` boundary so
    construction + context entry + pool fetch all land in the same
    :class:`EnginePoolFetchError` surface.

    Args:
        adapter: :class:`AppAdapterProto` for the instance.
        instance: Fully-populated instance.
        **pool_options: Keyword arguments only some adapters take.

    Returns:
        The raw upgrade-pool list produced by the adapter.

    Raises:
        EnginePoolFetchError: Any non-typed ``Exception``; the original
            is preserved on ``__cause__``.
    """
    try:
        async with adapter.make_client(instance) as client:
            return await adapter.fetch_upgrade_pool(client, instance, **pool_options)
    except (EngineError, ClientError):
        raise
    except Exception as exc:
        logger.debug("[%s] upgrade pool fetch raised", instance.core.name, exc_info=True)
        raise EnginePoolFetchError(failure_reason(exc)) from exc


def _upgrade_pool_defers(exc: EnginePoolFetchError) -> bool:
    """Return whether an upgrade list failure is expected to pass, so the pass defers.

    A 3xx or 4xx does not pass on its own: a wrong API key, a reverse
    proxy's login redirect (the client never follows redirects), a moved
    URL base.  A 5xx, a 408 or 429, a transport error past the connect
    and a payload that fails validation are expected to, so they defer.
    """
    cause = exc.__cause__
    if isinstance(cause, httpx.HTTPStatusError):
        status = cause.response.status_code
        return status >= 500 or status in _RETRYABLE_CLIENT_STATUSES
    return isinstance(cause, (httpx.HTTPError, ValidationError))


# Unified search pass


async def _run_search_pass(
    instance: Instance,
    adapter: AppAdapterProto,
    config: SearchPassConfig,
) -> tuple[int, int]:
    """Execute a single search pass (missing or cutoff) using the adapter.

    This is the unified pipeline that replaces the previously duplicated
    missing-pass inline code and the bifurcated ``_run_cutoff_pass()``
    function.  It pages through items, converts each to a
    :class:`SearchCandidate` via ``config.adapt_fn``, applies eligibility
    checks (unreleased delay, hourly cap, cooldown), and dispatches
    searches via ``config.dispatch_fn``, skipping any candidate that
    ``config.in_queue_fn`` reports as already in the download queue.

    Args:
        instance: Fully-populated (decrypted) instance.
        adapter: The :class:`AppAdapterProto` implementation for this
            instance type.
        config: :class:`SearchPassConfig` carrying the adapter bindings,
            rate-shape knobs, cycle metadata, and pagination / total
            probe for this pass.  See the class docstring for the
            per-field contract.  Random search order uses
            ``config.total_fn`` to pick a random start page each cycle;
            probe failure falls back to ``config.start_page`` with a
            warning.

    Returns:
        Tuple of (items_searched, next_start_page).

    Raises:
        EngineError: The list read was refused or its answer could not be
            read; the original is preserved on ``__cause__``.
        ClientRedirectError: A search was redirected to a blocked address.
        httpx.TransportError: The list read got no answer.
    """
    adapt_fn = config.adapt_fn
    dispatch_fn = config.dispatch_fn
    fetch_fn = config.fetch_fn
    search_kind = config.search_kind
    batch_size = config.batch_size
    hourly_cap = config.hourly_cap
    cooldown_days = config.cooldown_days
    page_size = config.page_size
    scan_budget = config.scan_budget
    cycle_id = config.cycle_id
    cycle_trigger = config.cycle_trigger
    start_page = config.start_page
    total_fn = config.total_fn
    target = max(0, batch_size)
    if target == 0:
        return 0, start_page

    is_cutoff = search_kind == "cutoff"
    log_prefix = "cutoff " if is_cutoff else ""

    searches_this_hour = await _count_searches_last_hour(instance.core.id, search_kind)
    seen_item_ids: set[int] = set()
    seen_group_keys: set[tuple[int, int]] = set()
    queued_skips = _QueuedSkips(
        instance=instance,
        in_queue_fn=config.in_queue_fn,
        search_kind=search_kind,
        cycle_id=cycle_id,
        cycle_trigger=cycle_trigger,
    )
    cleared_group_keys: set[tuple[int, int]] = set()
    release_skips = _ReleaseGateSkips(
        search_kind=search_kind,
        cycle_id=cycle_id,
        cycle_trigger=cycle_trigger,
    )
    searched = 0
    scanned = 0
    page = max(1, start_page)
    wrapped = False
    random_max_page = 0
    use_random_deck = False

    if instance.schedule.search_order == SearchOrder.random and total_fn is not None:
        try:
            total = await total_fn()
        except Exception as exc:
            logger.warning(
                "[%s] %stotal probe failed (%s); falling back to page %d",
                instance.core.name,
                log_prefix,
                failure_reason(exc),
                page,
            )
        else:
            if total > 0:
                random_max_page = max(1, math.ceil(total / page_size))
                use_random_deck = True
                page = _draw_next_random_page(instance.core.id, search_kind, random_max_page)

    walk_key = _walk_key(instance.core.id, search_kind)
    start_walk: _ChronologicalWalk | None = None
    walk_ids: set[int] = set()
    walk_skipped = False
    if instance.schedule.search_order == SearchOrder.chronological:
        walk_ids = _held_walk_ids(walk_key, instance.core.url, page, page_size)
        # Held from the start, so a pass that raises keeps what it searched on its
        # start page, or at cooldown 0 everything before its wrap.
        start_walk = _ChronologicalWalk(instance.core.url, page, page_size, walk_ids)
        _chronological_walks[walk_key] = start_walk

    for _ in range(_MAX_LIST_PAGES_PER_PASS):
        if searched >= target or scanned >= scan_budget:
            break

        try:
            items = await fetch_fn(page=page, page_size=page_size)
        except (
            ClientRedirectError,
            httpx.HTTPStatusError,
            httpx.DecodingError,
            ValidationError,
            json.JSONDecodeError,
            UnicodeDecodeError,
        ) as exc:
            raise EngineError(f"{search_kind} list fetch failed: {failure_reason(exc)}") from exc
        # Pad partial pages out to page_size with sentinels in random mode so
        # the per-item probability of being in the first batch_size positions
        # of the shuffle is exactly batch_size / page_size on every page.  We
        # only pad when there is more than one page in the wanted-list: with
        # max_page == 1 the partial page is the entire backlog and there is
        # no other page to compete with, so padding would only reduce
        # throughput without affecting fairness.  See the cooldown probe and
        # the AGENTS.md "Verifying Claims About Algorithms" section for the
        # bias derivation this guards against.
        pad_partial = use_random_deck and random_max_page > 1 and items and len(items) < page_size
        if pad_partial:
            items = list(items)
            while len(items) < page_size:
                items.append(_SHUFFLE_PAD)
        if instance.schedule.search_order == SearchOrder.random and items:
            random.shuffle(items)  # nosec B311
        logger.debug(
            "[%s] fetched %d %sitem(s) from page %d",
            instance.core.name,
            len(items),
            "cutoff-unmet " if is_cutoff else "missing ",
            page,
        )
        if not items:
            # Random mode draws every page from a pre-shuffled deck of
            # ``[1, max_page]``, so an empty response means the deck is
            # carrying a stale page number from before the wanted-list
            # shrank.  Skip to the next deck entry; the deck will refresh
            # itself when exhausted or when ``max_page`` no longer matches.
            if use_random_deck:
                page = _draw_next_random_page(instance.core.id, search_kind, random_max_page)
                continue
            # Chronological mode: paged past available data; wrap to page
            # 1 once per pass so items at the start of the list (which may
            # have come off cooldown) still get evaluated.  A pass that
            # started on page 1 wraps too when its walk held items back,
            # so a list on one page starts its next lap in the same pass.
            if (start_page > 1 or walk_skipped) and not wrapped:
                page = 1
                wrapped = True
                walk_ids = set()
                continue
            break

        stop_pass = False
        page_fully_consumed = True
        positions_consumed = 0
        # In random mode each page visit consumes exactly ``batch_size``
        # shuffled positions: padding sentinels count toward the position
        # quota but produce no dispatch, so partial pages dispatch fewer
        # real items per visit, equalising per-item attention across the
        # backlog.  Hitting the cap is treated as "page work done" so the
        # outer loop advances to the next deck page instead of re-fetching
        # this one.  In chronological mode there is no per-page position
        # cap; the existing ``searched >= target`` gate is the only break.
        position_cap = batch_size if pad_partial else None
        for item in items:
            if searched >= target or scanned >= scan_budget:
                page_fully_consumed = False
                break
            if position_cap is not None and positions_consumed >= position_cap:
                break
            positions_consumed += 1

            if item is _SHUFFLE_PAD:
                # Sentinel from partial-page padding: no real item to dispatch.
                # Counts as scanned (consumes scan budget) so the engine still
                # bounds its outbound work, but contributes zero dispatches.
                scanned += 1
                continue

            candidate = adapt_fn(item, instance)
            ref = ItemRef(
                instance.core.id,
                candidate.item_id,
                ItemType(candidate.item_type),
            )

            # Item-level modes can dedup immediately. Context modes defer dedup
            # until after release-timing checks so a temporarily blocked record
            # does not hide a later eligible record from the same group.
            if candidate.group_key is None:
                if candidate.item_id in seen_item_ids:
                    continue
                seen_item_ids.add(candidate.item_id)

            # Unreleased / post-release grace checks.
            # Pre-release gate is unconditional; post-release grace is
            # bypassed by run_now so the user's manual intent is respected.
            if candidate.unreleased_reason is not None:
                is_grace = candidate.unreleased_reason.startswith("post-release grace")
                if not (is_grace and cycle_trigger == "run_now"):
                    await release_skips.skip(candidate, ref, is_grace=is_grace)
                    continue

            # Context-mode dedup happens after release-timing checks so a later
            # eligible record in the same season/artist/author can still drive
            # the group search when an earlier record was temporarily blocked.
            if candidate.group_key is not None:
                # Records the gate let through, whatever a later gate does
                # with them.  Held release-gate rows read this, not the
                # slot below, which the queue gate hands back.
                cleared_group_keys.add(candidate.group_key)
                if candidate.group_key in seen_group_keys:
                    continue
                seen_group_keys.add(candidate.group_key)

                if candidate.item_id in seen_item_ids:
                    continue
                seen_item_ids.add(candidate.item_id)

            # Tag filter (issue #637).  Cheap set lookup; runs before the
            # DB-hitting cooldown check and before hourly-cap accounting so
            # filtered items never count against either gate.  Throttled
            # under its own log bucket so a cycle that filters thousands
            # of items writes at most one row per (item, direction).
            tag_skip_reason = _tag_filter_skip_reason(
                candidate,
                config.tag_filter_include_ids,
                config.tag_filter_exclude_ids,
            )
            if tag_skip_reason is not None:
                skip_key = (
                    instance.core.id,
                    candidate.item_id,
                    search_kind,
                    "tag_filter",
                )
                if cycle_trigger == "run_now" or await should_log_skip(skip_key):
                    await _write_item_log(
                        ref,
                        SearchAction.skipped.value,
                        search_kind=search_kind,
                        cycle_id=cycle_id,
                        cycle_trigger=cycle_trigger,
                        item_label=candidate.label,
                        reason=tag_skip_reason,
                    )
                continue

            # Hourly cap.
            if hourly_cap > 0 and searches_this_hour >= hourly_cap:
                reason = _format_hourly_limit_reason(
                    "cutoff" if is_cutoff else "missing", hourly_cap
                )
                logger.info(
                    "[%s] %s%s: %s", instance.core.name, log_prefix, candidate.item_id, reason
                )
                await _write_item_log(
                    ref,
                    SearchAction.skipped.value,
                    search_kind=search_kind,
                    cycle_id=cycle_id,
                    cycle_trigger=cycle_trigger,
                    item_label=candidate.label,
                    reason=reason,
                )
                stop_pass = True
                break

            # Cooldown.
            cooldown_searched_at = await active_cooldown_searched_at_ref(ref, cooldown_days)
            if cooldown_searched_at is not None:
                if search_kind == "missing":
                    window_hrs = config.missing_hot_retry_window_hrs
                    interval_hrs = config.missing_hot_retry_interval_hrs
                    if window_hrs <= 0:
                        latest_reason = await _latest_missing_reason_ref(ref)
                        should_retry = _is_release_timing_reason(latest_reason)
                    else:
                        grace_skip = await _latest_missing_grace_skip_ref(ref)
                        should_retry = False
                        if grace_skip is not None:
                            _, grace_timestamp = grace_skip
                            if _is_hot_retry_window_active(grace_timestamp, window_hrs):
                                should_retry = cycle_trigger == "run_now" or (
                                    _elapsed_hours_since(cooldown_searched_at) >= interval_hrs
                                )
                                if not should_retry:
                                    reason = _format_hot_retry_reason(window_hrs)
                                    skip_key = (
                                        instance.core.id,
                                        candidate.item_id,
                                        search_kind,
                                        "hot_retry",
                                    )
                                    should_write_hot_retry_skip = (
                                        cycle_trigger == "run_now"
                                        or await should_log_skip(skip_key)
                                    )
                                    if should_write_hot_retry_skip:
                                        logger.debug(
                                            "[%s] %s%s: %s",
                                            instance.core.name,
                                            log_prefix,
                                            candidate.item_id,
                                            reason,
                                        )
                                        await _write_item_log(
                                            ref,
                                            SearchAction.skipped.value,
                                            search_kind=search_kind,
                                            cycle_id=cycle_id,
                                            cycle_trigger=cycle_trigger,
                                            item_label=candidate.label,
                                            reason=reason,
                                        )
                                    continue
                        if not should_retry:
                            latest_reason = await _latest_missing_reason_ref(ref)
                            should_retry = _is_release_timing_reason(latest_reason)

                    if (
                        should_retry
                        and candidate.group_key is not None
                        and cycle_trigger != "run_now"
                        and await _is_group_grace_unresolved(
                            ref, instance.missing.post_release_grace_hrs
                        )
                    ):
                        reason = _format_group_hold_reason(instance.missing.post_release_grace_hrs)
                        skip_key = (
                            instance.core.id,
                            candidate.item_id,
                            search_kind,
                            "grace_hold",
                        )
                        # Its own bucket, not the cooldown's: the cycle before
                        # the wait begins writes the cooldown row and would
                        # otherwise mute the first held cycle for a day.  No
                        # run_now arm here, unlike the gates around it, since
                        # the wait above never applies to a manual run.
                        # Debug stays outside the throttle: it is what an
                        # operator turns up to ask why a season is not
                        # searching, and the answer is wanted every cycle.
                        logger.debug(
                            "[%s] %s%s: %s",
                            instance.core.name,
                            log_prefix,
                            candidate.item_id,
                            reason,
                        )
                        if await should_log_skip(skip_key):
                            await _write_item_log(
                                ref,
                                SearchAction.skipped.value,
                                search_kind=search_kind,
                                cycle_id=cycle_id,
                                cycle_trigger=cycle_trigger,
                                item_label=candidate.label,
                                reason=reason,
                            )
                        continue

                    if should_retry:
                        if await queued_skips.skip(candidate, ref, seen_item_ids, seen_group_keys):
                            continue
                        logger.info(
                            "[%s] allowing missing retry for %s after release-timing block",
                            instance.core.name,
                            candidate.item_id,
                        )
                        scanned += 1
                        if await _dispatch_candidate_and_record(
                            instance,
                            adapter,
                            dispatch_fn,
                            candidate,
                            ref,
                            search_kind=search_kind,
                            cycle_id=cycle_id,
                            cycle_trigger=cycle_trigger,
                            log_prefix=log_prefix,
                        ):
                            searched += 1
                            searches_this_hour += 1
                            walk_ids.add(candidate.item_id)
                        continue

                reason = (
                    f"on cutoff cooldown ({cooldown_days}d)"
                    if is_cutoff
                    else f"on cooldown ({cooldown_days}d)"
                )
                bucket = "cutoff_cd" if is_cutoff else "cooldown"
                skip_key = (instance.core.id, candidate.item_id, search_kind, bucket)
                if cycle_trigger == "run_now" or await should_log_skip(skip_key):
                    logger.debug(
                        "[%s] %s%s: %s",
                        instance.core.name,
                        log_prefix,
                        candidate.item_id,
                        reason,
                    )
                    await _write_item_log(
                        ref,
                        SearchAction.skipped.value,
                        search_kind=search_kind,
                        cycle_id=cycle_id,
                        cycle_trigger=cycle_trigger,
                        item_label=candidate.label,
                        reason=reason,
                    )
                continue

            # Searched earlier in the walk and no longer on cooldown, or never put on
            # one.  Its seen slots go back, so after a wrap to page 1 the same pass
            # can search it again as part of the new lap.
            if candidate.item_id in walk_ids:
                walk_skipped = True
                seen_item_ids.discard(candidate.item_id)
                if candidate.group_key is not None:
                    seen_group_keys.discard(candidate.group_key)
                continue

            if await queued_skips.skip(candidate, ref, seen_item_ids, seen_group_keys):
                continue

            # Count only eligible (non-skipped) candidates against scan budget.
            scanned += 1

            # Dispatch search via a fresh client context.
            if await _dispatch_candidate_and_record(
                instance,
                adapter,
                dispatch_fn,
                candidate,
                ref,
                search_kind=search_kind,
                cycle_id=cycle_id,
                cycle_trigger=cycle_trigger,
                log_prefix=log_prefix,
            ):
                searched += 1
                searches_this_hour += 1
                walk_ids.add(candidate.item_id)

        if stop_pass:
            break

        # Only advance to the next page if the current one was fully
        # consumed.  When the batch fills or scan budget is reached
        # mid-page, the remaining items should be re-evaluated next cycle.
        if page_fully_consumed:
            if use_random_deck:
                page = _draw_next_random_page(instance.core.id, search_kind, random_max_page)
            else:
                page += 1
                # At cooldown 0 the walk holds the whole lap; with cooldowns on
                # they alone decide past this page.
                if cooldown_days > 0:
                    walk_ids = set()

    await queued_skips.flush(seen_group_keys)
    await release_skips.flush(cleared_group_keys)
    if start_walk is None:
        _chronological_walks.pop(walk_key, None)
    # Otherwise a save, reset or delete during the pass forgot the walk; leave it forgotten.
    elif _chronological_walks.get(walk_key) is start_walk:
        if walk_ids:
            _chronological_walks[walk_key] = _ChronologicalWalk(
                instance.core.url, page, page_size, walk_ids
            )
        else:
            _chronological_walks.pop(walk_key, None)
    return searched, page


# Upgrade pass (dedicated, does NOT reuse _run_search_pass)


def _in_series_turns(dated: list[tuple[str, Any]], last_turn: dict[int, int]) -> Iterator[Any]:
    """Yield never searched items first, then the oldest search, taking turns between series.

    Items with the same last search go to the series with the lowest
    *last_turn*, which is read again for every item.  The caller raises it
    once a search is sent, and from a series' second failed search on, so a
    skipped item or a single failure costs its series nothing.

    Args:
        dated: ``(last search, item)`` pairs, by id.
        last_turn: Number of each series' last turn; a series without one goes first.

    Yields:
        The items of *dated*.
    """
    for _, tied in groupby(sorted(dated, key=itemgetter(0)), key=itemgetter(0)):
        waiting: dict[int, deque[Any]] = defaultdict(deque)
        for _, item in tied:
            waiting[item.series_id].append(item)
        while waiting:
            series_id = min(waiting, key=lambda s: last_turn.get(s, 0))
            yield waiting[series_id].popleft()
            if not waiting[series_id]:
                del waiting[series_id]


async def _run_upgrade_pass(
    instance: Instance,
    adapter: AppAdapterProto,
    *,
    cycle_id: str,
    cycle_trigger: CycleTrigger | str,
    tag_filter_include_ids: frozenset[int] | None = None,
    tag_filter_exclude_ids: frozenset[int] | None = None,
    in_queue_fn: Callable[[SearchCandidate], Awaitable[bool]] | None = None,
    report: CycleReport | None = None,
) -> int:
    """Execute the upgrade search pass for *instance*.

    Fetches the library via the adapter, puts it in search order, applies
    cooldown checks, and dispatches searches for upgrade-eligible items.

    Args:
        instance: Fully-populated (decrypted) instance.
        adapter: The :class:`AppAdapterProto` implementation for this
            instance type.
        cycle_id: Shared cycle identifier for all log rows.
        cycle_trigger: How this cycle was initiated.
        tag_filter_include_ids: Resolved include tag-IDs from
            :func:`_resolve_tag_filter_ids`, or ``None`` when the
            operator has not enabled an include filter.  Issue #637.
        tag_filter_exclude_ids: Resolved IDs of the upgrade pass's
            effective exclude (instance-wide plus its own, issue #833),
            or ``None``.
        in_queue_fn: Predicate from :func:`_download_queue_lookup`;
            candidates it reports as already downloading are skipped
            instead of dispatched.  ``None`` disables the check.
        report: The cycle's :class:`CycleReport`; marked reached and
            ``pass_ran`` once the upgrade list is read, or deferred when it
            could not be read for a reason expected to pass.

    Returns:
        Count of items searched in this upgrade pass.

    Raises:
        ClientTransportError: The upgrade list fetch could not connect.
    """
    batch_size = min(max(0, instance.upgrade.upgrade_batch_size), _UPGRADE_BATCH_HARD_CAP)
    hourly_cap = min(max(0, instance.upgrade.upgrade_hourly_cap), _UPGRADE_HOURLY_CAP_HARD_CAP)
    cooldown_days = max(instance.upgrade.upgrade_cooldown_days, _UPGRADE_MIN_COOLDOWN_DAYS)
    scan_budget = _clamp(batch_size * 8, _UPGRADE_SCAN_BUDGET_MIN, _UPGRADE_SCAN_BUDGET_MAX)

    if batch_size == 0:
        return 0

    is_series_slice = instance.core.type in (InstanceType.sonarr, InstanceType.whisparr_v2)

    def _tags_allowed(tags: Collection[int]) -> bool:
        return _tags_skip_reason(tags, tag_filter_include_ids, tag_filter_exclude_ids) is None

    pool_options = {"tags_allowed": _tags_allowed} if is_series_slice else {}

    # A transient failure (5xx, read timeout, the *arr still rebuilding
    # metadata) defers the pass without a row, so a flaky *arr does not
    # spam the log feed; the reconcile path keeps upgrade cooldowns
    # across the same failure via ``ReconcileSets.empty()``.  A refused
    # connection is an outage and a rejected request is a failure, and
    # both must mark the instance failing.
    try:
        pool = await _fetch_pool_with_typed_wrap(adapter, instance, **pool_options)
    except EnginePoolFetchError as exc:
        cause = exc.__cause__
        if isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout)):
            raise ClientTransportError(f"upgrade pool fetch: {exc}") from cause
        if _upgrade_pool_defers(exc):
            logger.warning("[%s] upgrade pool fetch deferred: %s", instance.core.name, exc)
            if report is not None:
                report.upgrade_deferred = True
                if isinstance(cause, ValidationError) or (
                    isinstance(cause, httpx.HTTPStatusError)
                    and cause.response.status_code not in _GATEWAY_STATUSES
                ):
                    report.reached = True
            return 0
        logger.warning("[%s] upgrade pool fetch failed: %s", instance.core.name, exc)
        await _write_log(
            instance.core.id,
            None,
            None,
            SearchAction.error.value,
            search_kind="upgrade",
            cycle_id=cycle_id,
            cycle_trigger=cycle_trigger,
            message=f"upgrade pool fetch failed: {exc}",
        )
        return 0
    if report is not None:
        report.reached = True
        report.pass_ran = True

    # Advance series offset for series-based apps (Sonarr/Whisparr v2) by
    # the configured window, so the next slice starts right after this
    # one.  An empty slice advances too, including one whose episode
    # fetches all failed (each failure already logs a warning): holding
    # the offset would let series with nothing to upgrade, or one series
    # that always fails, stop the rotation for good, while a skipped
    # slice comes round again on the next rotation.  The adapter reads
    # the offset modulo the series count, so an empty library only grows
    # the stored number.
    # A cycle that starts with its hourly cap used up keeps a slice that
    # holds anything: at the default interval and cap every second cycle is
    # one of those, and moving on would pass over every second slice
    # (issue #1043).
    # Unlike upgrade_item_offset, this advances in both chronological and
    # random modes on purpose: the series offset decides which slice of
    # series feeds the upgrade pool, so continuing to rotate it in random
    # mode preserves whole-library coverage while the shuffle happens
    # within each rotated slice.
    searches_this_hour = await _count_searches_last_hour(instance.core.id, "upgrade")
    capped = hourly_cap > 0 and searches_this_hour >= hourly_cap
    if is_series_slice and not (capped and pool):
        series_start = instance.upgrade.upgrade_series_offset
        await _persist_offset_or_warn(
            instance,
            "upgrade_series_offset",
            start=series_start,
            value=series_start + max(1, instance.upgrade.upgrade_series_window_size),
        )

    if not pool:
        logger.info("[%s] upgrade pool empty, nothing to upgrade", instance.core.name)
        # Suppress identical info rows on every cycle for an instance
        # that has nothing to upgrade.  One row per 6 hours per
        # instance keeps the logs feed calm while still proving the
        # pass ran periodically.  See `services/cooldown.py::
        # should_log_info` for the LRU + TTL contract.
        from houndarr.services.cooldown import should_log_info

        if await should_log_info((instance.core.id, "upgrade_pool_empty"), 6 * 3600):
            await _write_log(
                instance.core.id,
                None,
                None,
                SearchAction.info.value,
                search_kind="upgrade",
                cycle_id=cycle_id,
                cycle_trigger=cycle_trigger,
                message="nothing to upgrade right now",
            )
        return 0

    # Random mode shuffles the pool.  Chronological mode sorts it by id and
    # starts at the stored offset, so coverage is guaranteed over time; a
    # slice of series goes by last search instead and keeps no offset.
    rotated: Iterable[Any] = pool
    item_offset: int | None = None
    turns = count(1)
    last_turn: dict[int, int] = {}
    failed_series: set[int] = set()
    if instance.schedule.search_order == SearchOrder.random:
        random.shuffle(pool)  # nosec B311
    else:

        def _item_sort_key(item: object) -> int:
            return (
                getattr(item, "movie_id", None)
                or getattr(item, "episode_id", None)
                or getattr(item, "album_id", None)
                or getattr(item, "book_id", None)
                or 0
            )

        pool.sort(key=_item_sort_key)
        if is_series_slice:
            # The next cycle brings other series, so a position in this slice
            # says nothing about that one.  Never searched first, then the
            # oldest search, needs no position.  Items that tie, as all the
            # never searched ones do, go to the series this pass searched
            # longest ago; by id alone one series would be searched to its end
            # before the next one got a turn (issue #1085).  Searches of the
            # other passes don't count: a weekly show whose new episodes they
            # find would lose every tie.
            searches = await last_searches(instance.core.id)

            dated: list[tuple[str, Any]] = []
            series_searched_at: dict[int, str] = {}
            for item in pool:
                candidate = adapter.adapt_upgrade(item, instance)
                last, kind = searches.get((candidate.item_type, candidate.item_id), ("", ""))
                dated.append((last, item))
                if kind == SearchKind.upgrade:
                    newest = series_searched_at.get(item.series_id, "")
                    series_searched_at[item.series_id] = max(newest, last)
            for series_id in sorted(series_searched_at, key=series_searched_at.__getitem__):
                last_turn[series_id] = next(turns)
            rotated = _in_series_turns(dated, last_turn)
        else:
            item_offset = instance.upgrade.upgrade_item_offset % len(pool)
            rotated = pool[item_offset:] + pool[:item_offset]

    searched = 0
    scanned = 0
    seen_item_ids: set[int] = set()
    seen_group_keys: set[tuple[int, int]] = set()
    queued_skips = _QueuedSkips(
        instance=instance,
        in_queue_fn=in_queue_fn,
        search_kind="upgrade",
        cycle_id=cycle_id,
        cycle_trigger=cycle_trigger,
    )
    release_skips = _ReleaseGateSkips(
        search_kind="upgrade",
        cycle_id=cycle_id,
        cycle_trigger=cycle_trigger,
    )
    # Items the next cycle starts after.  ``scanned`` leaves out the ones a tag
    # filter, the queue or the dedup skips, so it can't stand in for this.
    passed = 0

    for item in rotated:
        if searched >= batch_size or scanned >= scan_budget:
            break
        passed += 1

        candidate = adapter.adapt_upgrade(item, instance)
        ref = ItemRef(
            instance.core.id,
            candidate.item_id,
            ItemType(candidate.item_type),
        )

        # Dedup
        if candidate.group_key is None:
            if candidate.item_id in seen_item_ids:
                continue
            seen_item_ids.add(candidate.item_id)
        else:
            if candidate.group_key in seen_group_keys:
                continue
            seen_group_keys.add(candidate.group_key)
            if candidate.item_id in seen_item_ids:
                continue
            seen_item_ids.add(candidate.item_id)

        # Whisparr v3 scenes it cannot search (issue #1037).  They count as
        # scanned, like a cooldown.  They carry no group key, so no row is
        # held back for a flush.
        if candidate.unreleased_reason is not None:
            await release_skips.skip(candidate, ref, is_grace=False)
            scanned += 1
            continue

        # Tag filter (issue #637).  Mirrors the missing/cutoff pass placement:
        # runs after dedup, before the DB-hitting cooldown check, with its own
        # log-throttle bucket.
        tag_skip_reason = _tag_filter_skip_reason(
            candidate,
            tag_filter_include_ids,
            tag_filter_exclude_ids,
        )
        if tag_skip_reason is not None:
            skip_key = (instance.core.id, candidate.item_id, "upgrade", "tag_filter")
            if cycle_trigger == "run_now" or await should_log_skip(skip_key):
                await _write_item_log(
                    ref,
                    SearchAction.skipped.value,
                    search_kind="upgrade",
                    cycle_id=cycle_id,
                    cycle_trigger=cycle_trigger,
                    item_label=candidate.label,
                    reason=tag_skip_reason,
                )
            continue

        # Hourly cap
        if hourly_cap > 0 and searches_this_hour >= hourly_cap:
            reason = _format_hourly_limit_reason("upgrade", hourly_cap)
            logger.info("[%s] upgrade %s: %s", instance.core.name, candidate.item_id, reason)
            await _write_item_log(
                ref,
                SearchAction.skipped.value,
                search_kind="upgrade",
                cycle_id=cycle_id,
                cycle_trigger=cycle_trigger,
                item_label=candidate.label,
                reason=reason,
            )
            # Still to be searched, so the next cycle starts with it.
            passed -= 1
            break

        # Cooldown
        if await is_on_cooldown_ref(ref, cooldown_days):
            reason = f"on upgrade cooldown ({cooldown_days}d)"
            skip_key = (instance.core.id, candidate.item_id, "upgrade", "upgrade_cd")
            if cycle_trigger == "run_now" or await should_log_skip(skip_key):
                logger.debug("[%s] upgrade %s: %s", instance.core.name, candidate.item_id, reason)
                await _write_item_log(
                    ref,
                    SearchAction.skipped.value,
                    search_kind="upgrade",
                    cycle_id=cycle_id,
                    cycle_trigger=cycle_trigger,
                    item_label=candidate.label,
                    reason=reason,
                )
            scanned += 1
            continue

        if await queued_skips.skip(candidate, ref, seen_item_ids, seen_group_keys):
            continue

        scanned += 1

        # Dispatch search
        try:
            await _dispatch_with_typed_wrap(adapter, instance, adapter.dispatch_search, candidate)
        except EngineDispatchError as exc:
            msg = str(exc)
            logger.warning(
                "[%s] upgrade search failed for %s: %s",
                instance.core.name,
                candidate.item_id,
                msg,
            )
            await _write_item_log(
                ref,
                SearchAction.error.value,
                search_kind="upgrade",
                cycle_id=cycle_id,
                cycle_trigger=cycle_trigger,
                item_label=candidate.label,
                message=msg,
            )
            if is_series_slice:
                # One bad item costs its series nothing; a series that keeps
                # failing would use up the scan budget of every cycle.
                if item.series_id in failed_series:
                    last_turn[item.series_id] = next(turns)
                failed_series.add(item.series_id)
            continue

        await record_search_ref(ref, "upgrade")
        await _write_item_log(
            ref,
            SearchAction.searched.value,
            search_kind="upgrade",
            cycle_id=cycle_id,
            cycle_trigger=cycle_trigger,
            item_label=candidate.label,
        )
        searched += 1
        searches_this_hour += 1
        if is_series_slice:
            last_turn[item.series_id] = next(turns)
        logger.info(
            "[%s] upgrade searched %s %s",
            instance.core.name,
            candidate.item_type,
            candidate.item_id,
        )
        await asyncio.sleep(_INTER_SEARCH_DELAY_SECONDS)

    await queued_skips.flush(seen_group_keys)

    # Persist new offset.  A pool that was not rotated has none, so skip the
    # write entirely to keep the column meaningful and avoid per-cycle row churn.
    if item_offset is not None:
        await _persist_offset_or_warn(
            instance,
            "upgrade_item_offset",
            start=instance.upgrade.upgrade_item_offset,
            value=(item_offset + passed) % len(pool),
        )

    return searched


# Public API


async def run_instance_search(
    instance: Instance,
    master_key: bytes,
    *,
    cycle_id: str | None = None,
    cycle_trigger: CycleTrigger | str = CycleTrigger.scheduled,
    report: CycleReport | None = None,
) -> int:
    """Execute one search cycle for *instance*.

    Steps:
    1. Look up the adapter for the instance type.
    2. Run the missing pass via :func:`_run_search_pass`.
    3. Optionally run the cutoff pass via :func:`_run_search_pass`.
    4. Return the total number of items searched.

    Error surface:
    Typed Houndarr errors (:class:`~houndarr.errors.EngineError` and
    :class:`~houndarr.errors.ClientError` subclasses) and
    :class:`httpx.TransportError` propagate unchanged; the supervisor's
    reconnect loop inspects ``httpx.TransportError`` specifically, and
    its typed catch consumes the two Houndarr bases.  Any other
    exception escaping the internal handlers is wrapped in a fresh
    :class:`EngineError` with the original on ``__cause__`` so callers
    only ever see a Houndarr-specific surface.

    Args:
        instance: Fully-populated (decrypted) instance.
        master_key: Unused here but kept in signature for symmetry with
            supervisor; future callers may need it for re-encryption.
        report: Optional :class:`CycleReport` the cycle fills in as it
            runs, for the supervisor's health rows.

    Returns:
        Count of items searched in this cycle.
    """
    try:
        return await _run_instance_search_impl(
            instance,
            cycle_id=cycle_id,
            cycle_trigger=cycle_trigger,
            report=report if report is not None else CycleReport(),
        )
    except httpx.TransportError:
        raise
    except (EngineError, ClientError):
        raise
    except Exception as exc:
        raise EngineError(
            f"unhandled error in search cycle for {instance.core.name!r}: {exc}"
        ) from exc


async def _run_instance_search_impl(
    instance: Instance,
    *,
    cycle_id: str | None = None,
    cycle_trigger: CycleTrigger | str = CycleTrigger.scheduled,
    report: CycleReport,
) -> int:
    """Cycle body; wrapped by :func:`run_instance_search` for typed errors.

    Kept as a private implementation so the public entrypoint can own
    the error-surface contract without indenting a 200-line try block.
    Callers outside this module should use :func:`run_instance_search`.
    """
    logger.info("[%s] starting search cycle", instance.core.name)

    adapter = get_adapter(instance.core.type)
    cycle_id_value = cycle_id or str(uuid4())
    searched = 0

    # --- Allowed-time-window gate (scheduled cycles only) ---
    # Manual "Run Now" clicks (cycle_trigger == "run_now") bypass this gate
    # on purpose: the time window is an operator-preference schedule, not a
    # safety gate.  Queue backpressure and hourly caps still apply to manual
    # runs below.
    if cycle_trigger == "scheduled" and instance.schedule.allowed_time_window:
        try:
            ranges = parse_time_window(instance.schedule.allowed_time_window)
        except ValueError:
            # Malformed spec should have been rejected at save time; if it
            # slipped through (e.g. manual DB edit), fail open rather than
            # silently skipping every cycle forever.
            logger.warning(
                "[%s] malformed allowed_time_window %r; ignoring gate",
                instance.core.name,
                instance.schedule.allowed_time_window,
            )
            ranges = []
        if ranges:
            now_local = datetime.now(UTC).astimezone().time()
            if not is_within_window(now_local, ranges):
                reason, message = describe_outside_window(now_local, ranges)
                logger.info("[%s] skipping cycle: %s (%s)", instance.core.name, reason, message)
                if not await _newest_row_is_error(instance.core.id):
                    await _write_log(
                        instance.core.id,
                        None,
                        None,
                        SearchAction.info.value,
                        cycle_id=cycle_id_value,
                        cycle_trigger=cycle_trigger,
                        reason=reason,
                        message=message,
                    )
                return 0

    # --- Queue backpressure gate ---
    if instance.missing.queue_limit > 0:
        try:
            async with adapter.make_client(instance) as queue_client:
                queue_status = await queue_client.get_queue_status()
            report.reached = True
            total_queued = queue_status.total_count
            if total_queued >= instance.missing.queue_limit:
                report.passes_skipped = True
                reason = f"queue backpressure ({total_queued}/{instance.missing.queue_limit})"
                logger.info("[%s] skipping cycle: %s", instance.core.name, reason)
                if not await _newest_row_is_error(instance.core.id):
                    await _write_log(
                        instance.core.id,
                        None,
                        None,
                        SearchAction.info.value,
                        cycle_id=cycle_id_value,
                        cycle_trigger=cycle_trigger,
                        reason=reason,
                        message=(
                            f"Download queue has {total_queued} items,"
                            f" limit is {instance.missing.queue_limit}"
                        ),
                    )
                return 0
            logger.debug(
                "[%s] queue check passed (%d/%d)",
                instance.core.name,
                total_queued,
                instance.missing.queue_limit,
            )
        except (ClientError, httpx.InvalidURL) as exc:
            # If the queue check fails, log a warning and continue with the
            # search cycle; failing open avoids blocking searches when the
            # queue endpoint is temporarily unavailable or the payload
            # shape drifts.  ``ClientError`` covers HTTP, transport, and
            # validation failures from ``get_queue_status``; raw
            # ``httpx.InvalidURL`` can still surface from client
            # construction in ``adapter.make_client`` before the wrap
            # boundary applies.
            logger.warning(
                "[%s] queue status check failed; proceeding with search: %s",
                instance.core.name,
                failure_reason(exc),
            )
            logger.debug("[%s] queue status check raised", instance.core.name, exc_info=True)

    # --- Tag-filter resolution (issues #637, #833) ---
    # One ``/tag`` GET at the top of the cycle serves all three passes.
    # A pass with labels sits the cycle out when that GET fails, and no
    # GET is made when no enabled pass carries a label.
    tag_filters, tag_fetch_error = await _resolve_tag_filter_ids(
        instance,
        adapter,
        cycle_id=cycle_id_value,
        cycle_trigger=cycle_trigger,
        report=report,
    )
    missing_tags = tag_filters[SearchKind.missing]
    cutoff_tags = tag_filters[SearchKind.cutoff]
    upgrade_tags = tag_filters[SearchKind.upgrade]

    # --- Download-queue check (issue #765) ---
    # One lazy lookup shared by all three passes: the *arr queue is read at
    # the first candidate about to be dispatched, at most once per cycle.
    in_queue_fn = _download_queue_lookup(
        adapter, instance, cycle_id=cycle_id_value, cycle_trigger=cycle_trigger
    )

    # --- Missing pass ---
    # The outer gate is the per-instance master switch (issue #619).  It
    # mirrors ``instance.cutoff.cutoff_enabled`` / ``upgrade.upgrade_enabled``
    # and is search-dispatch-only: snapshot fetches and cooldown
    # reconciliation in the supervisor path still walk the missing
    # wanted list so dashboard counts stay accurate and missing
    # cooldowns are still pruned when items leave the *arr's wanted
    # state.  ``missing_tags.skip`` (a failed ``/tag`` fetch, issue #833)
    # and the inner ``missing_target > 0`` check also skip the pass.
    if instance.missing.missing_enabled and not missing_tags.skip:
        missing_target = max(0, instance.missing.batch_size)
        if missing_target > 0:
            logger.info(
                "[%s] starting missing pass (batch_size=%d)",
                instance.core.name,
                instance.missing.batch_size,
            )
            held_missing_walk = _chronological_walks.get(
                _walk_key(instance.core.id, SearchKind.missing)
            )
            client = adapter.make_client(instance)
            async with client:
                missing_searched, next_missing_page = await _run_search_pass(
                    instance,
                    adapter,
                    SearchPassConfig(
                        adapt_fn=adapter.adapt_missing,
                        dispatch_fn=adapter.dispatch_search,
                        fetch_fn=client.get_missing,
                        search_kind="missing",
                        batch_size=instance.missing.batch_size,
                        hourly_cap=instance.missing.hourly_cap,
                        cooldown_days=instance.missing.cooldown_days,
                        page_size=_missing_page_size(missing_target),
                        scan_budget=_missing_scan_budget(missing_target),
                        cycle_id=cycle_id_value,
                        cycle_trigger=cycle_trigger,
                        start_page=instance.schedule.missing_page_offset,
                        total_fn=lambda: client.get_wanted_total("missing"),
                        tag_filter_include_ids=missing_tags.include_ids,
                        tag_filter_exclude_ids=missing_tags.exclude_ids,
                        missing_hot_retry_window_hrs=(
                            instance.missing.missing_hot_retry_window_hrs
                        ),
                        missing_hot_retry_interval_hrs=(
                            instance.missing.missing_hot_retry_interval_hrs
                        ),
                        in_queue_fn=in_queue_fn,
                    ),
                )
            report.reached = True
            report.pass_ran = True
            logger.info(
                "[%s] missing pass complete: %d searched", instance.core.name, missing_searched
            )
            searched += missing_searched
            await _persist_page_offset(
                instance,
                "missing_page_offset",
                SearchKind.missing,
                start=instance.schedule.missing_page_offset,
                value=next_missing_page,
                held_walk=held_missing_walk,
            )

    # --- Cutoff-unmet pass ---
    if instance.cutoff.cutoff_enabled and not cutoff_tags.skip:
        cutoff_target = max(0, instance.cutoff.cutoff_batch_size)
        if cutoff_target > 0:
            logger.info(
                "[%s] starting cutoff-unmet pass (cutoff_batch_size=%d)",
                instance.core.name,
                instance.cutoff.cutoff_batch_size,
            )
            held_cutoff_walk = _chronological_walks.get(
                _walk_key(instance.core.id, SearchKind.cutoff)
            )
            cutoff_client = adapter.make_client(instance)
            async with cutoff_client:
                cutoff_searched, next_cutoff_page = await _run_search_pass(
                    instance,
                    adapter,
                    SearchPassConfig(
                        adapt_fn=adapter.adapt_cutoff,
                        dispatch_fn=adapter.dispatch_search,
                        fetch_fn=cutoff_client.get_cutoff_unmet,
                        search_kind="cutoff",
                        batch_size=instance.cutoff.cutoff_batch_size,
                        hourly_cap=instance.cutoff.cutoff_hourly_cap,
                        cooldown_days=instance.cutoff.cutoff_cooldown_days,
                        page_size=_cutoff_page_size(cutoff_target),
                        scan_budget=_cutoff_scan_budget(cutoff_target),
                        cycle_id=cycle_id_value,
                        cycle_trigger=cycle_trigger,
                        start_page=instance.schedule.cutoff_page_offset,
                        total_fn=lambda: cutoff_client.get_wanted_total("cutoff"),
                        tag_filter_include_ids=cutoff_tags.include_ids,
                        tag_filter_exclude_ids=cutoff_tags.exclude_ids,
                        in_queue_fn=in_queue_fn,
                    ),
                )
            report.reached = True
            report.pass_ran = True
            logger.info(
                "[%s] cutoff pass complete: %d searched", instance.core.name, cutoff_searched
            )
            await _persist_page_offset(
                instance,
                "cutoff_page_offset",
                SearchKind.cutoff,
                start=instance.schedule.cutoff_page_offset,
                value=next_cutoff_page,
                held_walk=held_cutoff_walk,
            )
            searched += cutoff_searched

    # --- Upgrade pass ---
    if instance.upgrade.upgrade_enabled and not upgrade_tags.skip:
        upgrade_target = min(
            max(0, instance.upgrade.upgrade_batch_size),
            _UPGRADE_BATCH_HARD_CAP,
        )
        if upgrade_target > 0:
            logger.info(
                "[%s] starting upgrade pass (upgrade_batch_size=%d)",
                instance.core.name,
                upgrade_target,
            )
            upgrade_searched = await _run_upgrade_pass(
                instance,
                adapter,
                cycle_id=cycle_id_value,
                cycle_trigger=cycle_trigger,
                tag_filter_include_ids=upgrade_tags.include_ids,
                tag_filter_exclude_ids=upgrade_tags.exclude_ids,
                in_queue_fn=in_queue_fn,
                report=report,
            )
            logger.info(
                "[%s] upgrade pass complete: %d searched",
                instance.core.name,
                upgrade_searched,
            )
            searched += upgrade_searched

    # A pass skipped for a failed ``/tag`` lookup must leave the instance
    # failing even when the passes that did run swallow their own errors.
    if tag_fetch_error is not None:
        raise tag_fetch_error

    # --- Run-now empty-cycle epilogue ---
    # A manual cycle that wrote no rows at all (empty wanted list, or
    # every pass disabled) would otherwise finish with no visible
    # outcome anywhere: the button flashes success and the history stays
    # empty, which reads as "Run now is broken" to the operator.  One
    # info row keeps the explicit user action observable.  Scheduled
    # cycles stay quiet on purpose; they repeat every interval and an
    # info row per empty cycle would flood the feed.
    if cycle_trigger == "run_now" and searched == 0:
        from houndarr.repositories.search_log import has_rows_for_cycle

        if not await has_rows_for_cycle(cycle_id_value) and not await _newest_row_is_error(
            instance.core.id
        ):
            if report.upgrade_deferred:
                message = "Run now finished: the upgrade pool could not be read; try again shortly"
            elif _enabled_kinds(instance):
                message = "Run now finished: no wanted items to evaluate"
            else:
                message = "Run now finished: every search pass is disabled for this instance"
            # Message-only, like the reconnect rows: the logs page renders
            # ``reason or message``, so setting a reason here would shadow
            # the full sentence and both variants would display alike.
            await _write_log(
                instance.core.id,
                None,
                None,
                SearchAction.info.value,
                cycle_id=cycle_id_value,
                cycle_trigger=cycle_trigger,
                message=message,
            )

    logger.info("[%s] cycle complete: %d searched", instance.core.name, searched)
    return searched
