"""Abstract base class for *arr API clients."""

from __future__ import annotations

import ipaddress
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Self
from urllib.parse import urlparse

import httpx
from pydantic import ValidationError

from houndarr.clients._wire_models import (
    ArrTag,
    PaginatedResponse,
    QueueRecord,
    QueueStatus,
    SystemStatus,
)
from houndarr.clients._wire_models.common import ArrLibraryEpisode, _WireEpisodeFile
from houndarr.errors import (
    ClientHTTPError,
    ClientRedirectError,
    ClientTransportError,
    ClientValidationError,
    describe_exception,
    redact_url_password,
)
from houndarr.services.url_validation import is_blocked_address

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class InstanceSnapshot:
    """Per-instance library counts surfaced on the dashboard.

    ``monitored_total`` is the total monitored missing plus cutoff-unmet
    library size.  ``unreleased_count`` is the subset of monitored items
    whose release date is in the future (pre-release).  Written to the
    ``instances`` table by the supervisor's refresh task at the
    configured cadence; read by ``/api/status`` per request.
    """

    monitored_total: int
    unreleased_count: int


@dataclass(frozen=True, slots=True)
class ReconcileSets:
    """Authoritative (item_type, item_id) sets for each search pass.

    One set per ``search_kind`` value stamped on cooldown rows.  Each
    entry is a pair that matches a cooldown row's ``(item_type,
    item_id)`` columns: leaf item ids for straight-episode / movie /
    album / book / scene searches, or the negative synthetic ids
    (e.g. ``-(series_id * 1000 + season_number)``) that context-mode
    adapters stamp when the search was dispatched at the parent
    level.  A cooldown row is live while its ``(item_type, item_id)``
    appears in the matching ``search_kind`` set, or under the
    ``wanted_parents`` rule below.  ``reconcile_cooldowns`` decides what
    happens to any other row.

    The adapter populates both leaves AND synthetics in one pass:
    synthetics are derived from the leaf wanted list by grouping on
    the parent id carried on each item (e.g. ``series_id``,
    ``artist_id``, ``author_id``).  Reconciliation stays a pure set
    membership check and does not need adapter-specific logic.

    ``None`` marks a pass whose list could not be read in full this
    refresh (a wanted list past the page cap, one whose page reads did
    not add up, a series that failed to load); the reconciler leaves
    that pass's rows alone rather than delete cooldowns for items it
    never saw.

    ``wanted_parents`` holds the synthetic ids on the list of any
    enabled wanted pass that searches by parent.  A parent can be on
    both lists while its one row names only the pass that searched it
    last, so a missing or cutoff row of a parent also lives while it
    appears here.  ``None`` means one of those lists was not read in
    full.
    """

    missing: frozenset[tuple[str, int]] | None
    cutoff: frozenset[tuple[str, int]] | None
    upgrade: frozenset[tuple[str, int]] | None
    wanted_parents: frozenset[tuple[str, int]] | None = frozenset()

    @classmethod
    def empty(cls) -> ReconcileSets:
        """Return a :class:`ReconcileSets` with three empty sets.

        Used when an adapter cannot build a reliable authoritative set
        (network failure mid-fetch, unsupported feature path) so the
        supervisor skips reconciliation for that cycle rather than
        wiping every cooldown row against an empty reference.
        """
        return cls(missing=frozenset(), cutoff=frozenset(), upgrade=frozenset())

    def is_empty(self) -> bool:
        """Return True if every pass was read in full and holds no id.

        A ``None`` pass proves the fetch itself succeeded, so the passes
        beside it that were read in full still reconcile.

        The reconciler treats an all-empty result as an explicit
        signal to SKIP the DELETE step: an instance that genuinely has
        zero wanted items and zero upgrade-pool items will not have
        cooldowns either, so the no-op is safe; and a mid-fetch
        failure that returned :meth:`empty` must never drive the DB
        to a blank state.
        """
        passes = (self.missing, self.cutoff, self.upgrade)
        return all(ids is not None and not ids for ids in passes)

    def incomplete(self) -> tuple[str, ...]:
        """Return the passes whose list could not be read in full."""
        passes = (("missing", self.missing), ("cutoff", self.cutoff), ("upgrade", self.upgrade))
        return tuple(name for name, ids in passes if ids is None)


WantedKind = Literal["missing", "cutoff"]


@dataclass(frozen=True, slots=True)
class WantedPage[T]:
    """One ``/wanted`` page, with what a walk needs to vouch for the whole list.

    ``ids`` holds the wire id of every record, repeats kept.
    ``total_records`` is ``None`` when the envelope left ``totalRecords``
    out.  ``total_counts_rows`` is set when the app counts rows rather than
    items for this list, so one item may fill several rows.
    """

    items: list[T]
    ids: tuple[int, ...]
    total_records: int | None
    total_counts_rows: bool


@dataclass(frozen=True, slots=True)
class WantedWalk[T]:
    """Every item one ``/wanted`` list returned, and whether that was all of it.

    ``complete`` is false when the walk is ``capped``, stopped at the
    reconcile page cap with pages still full, or ``churned``: the page
    totals moved or the records read did not match them, so the list
    changed or reordered between reads and ``items`` may be missing some
    of it.

    When a re-read at another page size covered a reordered first read,
    ``items`` lists each item once.
    """

    items: list[T]
    complete: bool
    churned: bool = False
    capped: bool = False


type WantedWalks = dict[WantedKind, WantedWalk[Any]]
"""Walks already made during one snapshot refresh, keyed by list.

The supervisor creates one per refresh and hands it to both the snapshot
and the reconcile fetch, so each list is read once per refresh."""


# Default timeouts (seconds): connect=5, read=30
_DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=5.0)

# HTTP status codes that carry a redirect target in the Location header.
# The AsyncClient is configured with ``follow_redirects=False`` so httpx
# surfaces these as a normal response.  The response event_hook below
# re-validates the Location target against the SSRF guard as defense-in-
# depth against a future accidental ``follow_redirects=True`` flip.
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})

_WANTED_SORT_DIRECTION = "ascending"

# (client class, base URL, wanted path) already warned about a sort
# mismatch.  A client is rebuilt for every pass and refresh, so the memory
# lives here.
_sort_echo_warned: set[tuple[str, str, str]] = set()


def _sort_column(sort_key: str) -> str:
    return sort_key.rsplit(".", 1)[-1].casefold()


async def _redirect_guard(response: httpx.Response) -> None:
    """Reject redirect targets that resolve to a blocked address range.

    Invoked by httpx on every response (``event_hooks["response"]``).
    Only 3xx responses with a ``Location`` header are inspected; relative
    locations are treated as same-host (the *arr URL already validated)
    and left alone.  Absolute targets are parsed and the host (IP
    literal or resolved hostname) is checked via
    :func:`houndarr.services.url_validation.is_blocked_address`.

    Raises:
        ClientRedirectError: The Location header names a blocked target.
    """
    if response.status_code not in _REDIRECT_STATUS_CODES:
        return
    location = response.headers.get("Location", "").strip()
    if not location:
        return
    # Parse the Location; urlparse tolerates scheme-relative URLs via the
    # `scheme=` fallback.  A relative location (no scheme, no netloc) is
    # same-host and inherits the *arr URL we already validated at
    # connect time, so nothing to check.
    parsed = urlparse(location)
    if not parsed.scheme and not parsed.netloc:
        return
    host = parsed.hostname or ""
    if not host:
        return
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        # Hostname: hand off to the DNS-resolving validator so any A / AAAA
        # record that resolves to a blocked range trips the guard.  We
        # import late to avoid a circular import during module load.
        from houndarr.services.url_validation import validate_instance_url

        error = await validate_instance_url(location)
        if error is not None:
            raise ClientRedirectError(
                f"refusing redirect to blocked target {location!r}: {error}"
            ) from None
        return
    if is_blocked_address(addr):
        raise ClientRedirectError(f"refusing redirect to blocked target {location!r}") from None


class ArrClient(ABC):
    """Thin async wrapper around an *arr REST API.

    Subclasses implement :meth:`get_missing`, :meth:`get_cutoff_unmet`, and
    :meth:`search` for their specific resource type.

    Override :attr:`_SYSTEM_STATUS_PATH` for apps whose API version differs
    from the v3 default (e.g. Lidarr and Readarr use ``/api/v1/``).

    Subclasses that read the ``/wanted`` endpoints (every client today
    apart from Whisparr v3) override the four ``_WANTED_*`` class-level
    hooks and let :meth:`_fetch_wanted_page` and :meth:`_fetch_wanted_total`
    do the request shaping, validation, and typed-error wrap.

    Usage::

        async with SonarrClient(url="http://sonarr:8989", api_key="abc") as client:
            missing = await client.get_missing(page=1, page_size=10)

    The client can also be used without the context manager if the caller
    manages the lifecycle of the underlying :class:`httpx.AsyncClient`.
    """

    _SYSTEM_STATUS_PATH: str = "/api/v3/system/status"
    _QUEUE_STATUS_PATH: str = "/api/v3/queue/status"
    _QUEUE_DETAILS_PATH: str = "/api/v3/queue/details"
    # Lidarr and Readarr embed the full album / book in every queue record
    # unless this flag is sent as false.
    _QUEUE_DETAILS_EMBED_PARAM: ClassVar[str | None] = None
    _TAG_PATH: ClassVar[str] = "/api/v3/tag"

    # Class-level hooks for the /wanted template.  Subclasses that read
    # /wanted override these; Whisparr v3 leaves them unset because it
    # computes totals from /api/v3/movie instead.  See _fetch_wanted_page
    # for the per-hook contract.
    _WANTED_BASE_PATH: ClassVar[str] = "/api/v3/wanted"
    _WANTED_SORT_KEY: ClassVar[str] = ""
    _WANTED_INCLUDE_PARAM: ClassVar[str | None] = None
    _WANTED_ENVELOPE: ClassVar[type[PaginatedResponse[Any]] | None] = None
    # Lists whose ``totalRecords`` counts rows rather than distinct items.
    _WANTED_TOTAL_COUNTS_ROWS: ClassVar[frozenset[WantedKind]] = frozenset()

    def __init__(
        self,
        url: str,
        api_key: str,
        timeout: httpx.Timeout = _DEFAULT_TIMEOUT,
    ) -> None:
        self._base_url = url.rstrip("/")
        # SSRF posture: redirects never followed at the client level; see
        # services/url_validation.py threat model.  ``follow_redirects``
        # is stated explicitly (httpx's own default is False) so a
        # future dependency upgrade that flips the default cannot
        # silently weaken the posture.  The response event_hook below
        # is the defense-in-depth layer: even if follow_redirects ever
        # goes True, any 3xx ``Location`` that resolves to a blocked
        # target (loopback, link-local, unspecified) raises before the
        # transport would chase it.
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers={"X-Api-Key": api_key, "Accept": "application/json"},
            timeout=timeout,
            follow_redirects=False,
            event_hooks={"response": [_redirect_guard]},
        )

    # Context-manager support

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self._client.__aexit__(*args)

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    # Low-level helpers

    async def _get(self, path: str, **params: Any) -> Any:
        """GET *path* with optional query *params*, raise on non-2xx."""
        response = await self._client.get(path, params=params)
        response.raise_for_status()
        return response.json()

    async def _get_json_list(self, path: str, label: str, **params: str) -> list[Any]:
        """GET *path* and return its JSON list, wrapping every failure as a typed error.

        *label* prefixes each error message (``"queue details"``, ``"tag list"``).

        Raises:
            ClientHTTPError: The server returned a non-2xx status.
            ClientTransportError: The request failed before a response
                arrived.
            ClientValidationError: The body was not JSON or not a list.
        """
        try:
            result = await self._get(path, **params)
        except httpx.HTTPStatusError as exc:
            raise ClientHTTPError(f"{label}: HTTP {exc.response.status_code} from {path}") from exc
        except (httpx.RequestError, httpx.InvalidURL) as exc:
            raise ClientTransportError(
                f"{label}: transport error reaching {path}: {describe_exception(exc)}"
            ) from exc
        except ValueError as exc:
            # A non-JSON body (e.g. a proxy login page) must reach the
            # engine as a typed error so its caller can fail open or closed.
            raise ClientValidationError(f"{label}: non-JSON body from {path}") from exc
        if not isinstance(result, list):
            raise ClientValidationError(f"{label}: expected a JSON list from {path}")
        return result

    async def _get_series_episodes[T: ArrLibraryEpisode](
        self, series_id: int, model: type[T]
    ) -> list[T]:
        """Return the episodes of a Sonarr or Whisparr v2 series, each with its file.

        Sonarr before 4.0.9.2421 and Whisparr v2 before 2.1.0.105 ignore
        ``includeEpisodeFile``, so their files come from the file list.
        They ignore ``includeSeries`` too, and no list fills that gap here:
        a caller that needs the series takes it from the series list.
        """
        records = await self._get(
            "/api/v3/episode",
            seriesId=series_id,
            includeEpisodeFile="true",
            includeSeries="true",
        )
        episodes = [model.model_validate(r) for r in records]
        if any(e.monitored and e.has_file and e.episode_file is None for e in episodes):
            listed = await self._get("/api/v3/episodefile", seriesId=series_id)
            files = {f.id: f for f in map(_WireEpisodeFile.model_validate, listed)}
            for episode in episodes:
                if episode.episode_file is None and episode.episode_file_id:
                    episode.episode_file = files.get(episode.episode_file_id)
        return episodes

    async def _post(self, path: str, json: Any = None) -> Any:
        """POST *path* with optional JSON body, raise on non-2xx."""
        response = await self._client.post(path, json=json)
        response.raise_for_status()
        return response.json()

    # Health check

    async def ping(self) -> SystemStatus:
        """Return the parsed system status.

        Uses the system/status endpoint at :attr:`_SYSTEM_STATUS_PATH`.
        Defaults to ``/api/v3/system/status`` (Radarr, Sonarr, Whisparr);
        Lidarr and Readarr override to ``/api/v1/system/status``.

        The returned :class:`SystemStatus` exposes ``app_name``,
        ``instance_name``, and ``version``; all are optional because *arr
        forks sometimes omit them.

        Raises:
            httpx.HTTPStatusError: The server returned a non-2xx status.
            httpx.RequestError: The request failed before a full
                response arrived.
            httpx.InvalidURL: The request URL is too long.
            ExceptionGroup: The port is outside 0 to 65535 and the event
                loop is not uvloop.
            ClientRedirectError: The response redirected to a blocked
                address.
            ValueError: The body was not JSON or did not match the
                :class:`SystemStatus` schema.
        """
        return SystemStatus.model_validate(await self._get(self._SYSTEM_STATUS_PATH))

    # Queue status

    async def get_queue_status(self) -> QueueStatus:
        """Fetch the download queue status from the *arr instance.

        Returns a :class:`QueueStatus` with ``total_count``: the total
        number of items currently in the download queue.  All five *arr
        apps expose the same ``QueueStatusResource`` schema here.

        Uses :attr:`_QUEUE_STATUS_PATH` which defaults to
        ``/api/v3/queue/status`` (Sonarr, Radarr, Whisparr) and is overridden
        to ``/api/v1/queue/status`` by Lidarr and Readarr.

        Raw ``httpx`` and ``pydantic`` failures are wrapped in typed
        :class:`~houndarr.errors.ClientError` subclasses so callers get
        a Houndarr-specific surface they can catch.  The original
        exception is preserved on ``__cause__`` via ``raise ... from``.

        Raises:
            ClientHTTPError: The server returned a non-2xx status.
            ClientTransportError: The request failed before a response
                arrived (connection refused, DNS failure, timeout,
                malformed URL, etc.).
            ClientValidationError: The response was not JSON or did not
                match the :class:`QueueStatus` schema.
        """
        try:
            result = await self._get(self._QUEUE_STATUS_PATH)
        except httpx.HTTPStatusError as exc:
            raise ClientHTTPError(
                f"queue status: HTTP {exc.response.status_code} from {self._QUEUE_STATUS_PATH}"
            ) from exc
        except (httpx.RequestError, httpx.InvalidURL) as exc:
            raise ClientTransportError(
                f"queue status: transport error reaching {self._QUEUE_STATUS_PATH}: "
                f"{describe_exception(exc)}"
            ) from exc
        except ValueError as exc:
            # A non-JSON body (e.g. a proxy login page) must reach the
            # backpressure gate as a typed error so the cycle fails open.
            raise ClientValidationError(
                f"queue status: non-JSON body from {self._QUEUE_STATUS_PATH}"
            ) from exc

        try:
            return QueueStatus.model_validate(result)
        except ValidationError as exc:
            raise ClientValidationError(
                f"queue status: malformed payload from {self._QUEUE_STATUS_PATH}"
            ) from exc

    async def get_queue_item_ids(self) -> frozenset[int]:
        """Return the ids of library items that already have a queued download.

        Reads :attr:`_QUEUE_DETAILS_PATH` (``/api/v3/queue/details``, or
        ``/api/v1/...`` for Lidarr and Readarr), which lists tracked
        downloads and pending releases in one unpaged response with one
        record per episode, movie, album, or book.  Downloads the *arr could
        not match to a library item carry no id and are left out.

        Raises:
            ClientHTTPError: The server returned a non-2xx status.
            ClientTransportError: The request failed before a response
                arrived (connection refused, DNS failure, timeout,
                malformed URL, etc.).
            ClientValidationError: The body was not JSON, not a list, or
                held a record that did not match :class:`QueueRecord`.
        """
        params: dict[str, str] = {}
        if self._QUEUE_DETAILS_EMBED_PARAM is not None:
            params[self._QUEUE_DETAILS_EMBED_PARAM] = "false"
        result = await self._get_json_list(self._QUEUE_DETAILS_PATH, "queue details", **params)
        try:
            records = [QueueRecord.model_validate(row) for row in result]
        except ValidationError as exc:
            raise ClientValidationError(
                f"queue details: malformed payload from {self._QUEUE_DETAILS_PATH}"
            ) from exc
        return frozenset(item_id for record in records if (item_id := record.item_id))

    # /tag definitions (used by the engine's per-cycle tag filter, issue #637)

    async def get_tags(self) -> dict[str, int]:
        """Return a label -> id map of every tag defined on the *arr instance.

        Calls :attr:`_TAG_PATH` (``/api/v3/tag`` for Radarr / Sonarr /
        Whisparr v2 / v3; ``/api/v1/tag`` for Lidarr / Readarr).  The
        engine's tag-filter feature (issue #637) calls this once per cycle
        per filtered instance to resolve operator-typed labels to numeric
        tag IDs.

        Labels are lowercased so look-ups are case-insensitive against the
        operator's typed input.  When the response contains duplicate
        lowercased labels the last one wins; in practice *arr does not
        permit duplicates so this is a safety net rather than a real case.

        Raises:
            ClientHTTPError: The server returned a non-2xx status.
            ClientTransportError: The request failed before a response
                arrived.
            ClientValidationError: The response was not JSON or did not
                match the :class:`ArrTag` list shape.
        """
        result = await self._get_json_list(self._TAG_PATH, "tag list")
        try:
            tags = [ArrTag.model_validate(row) for row in result]
        except ValidationError as exc:
            raise ClientValidationError(
                f"tag list: malformed payload from {self._TAG_PATH}"
            ) from exc
        return {tag.label.lower(): tag.id for tag in tags}

    # /wanted template (paginated clients only; Whisparr v3 does not use it)

    async def _fetch_wanted_page(
        self,
        kind: WantedKind,
        *,
        page: int,
        page_size: int,
        include_param: bool = True,
    ) -> PaginatedResponse[Any]:
        """Fetch one page of ``/wanted/{kind}`` via the per-subclass envelope.

        The four class-level hooks (override at subclass scope):

        - :attr:`_WANTED_BASE_PATH`: API root that prefixes ``/{kind}``.
          Defaults to ``/api/v3/wanted`` for v3-API clients (Sonarr, Radarr,
          Whisparr v2); Lidarr and Readarr override to ``/api/v1/wanted``.
        - :attr:`_WANTED_SORT_KEY`: the release-date column every page sorts
          ascending by.  Required for every paginated /wanted client.
        - :attr:`_WANTED_INCLUDE_PARAM`: optional embed-parent query param
          (``includeSeries`` for Sonarr / Whisparr v2, ``includeArtist`` for
          Lidarr, ``includeAuthor`` for Readarr, ``None`` for Radarr).
        - :attr:`_WANTED_ENVELOPE`: the parametrised :class:`PaginatedResponse`
          subclass (e.g. ``PaginatedResponse[RadarrWantedMovie]``) that
          validates the response payload.

        Every request sends ``sortKey`` and ``sortDirection=ascending``.
        Without them each app falls back to an order of its own choosing,
        and Sonarr 3.0.10.1567's cutoff endpoint answers 500.

        ``include_param`` defaults to ``True`` because the page reads on
        every embed-using client want the parent aggregate inlined into
        each record (so the parser can read ``series.title`` /
        ``artist.artistName`` / ``author.authorName`` without an extra
        round trip).  :meth:`_fetch_wanted_total` flips it to ``False``
        because the size-1 probe only needs ``totalRecords`` and
        omitting the embed keeps that probe as cheap as the *arr APIs
        allow.

        Subclasses that do not read ``/wanted`` (Whisparr v3) leave the
        hooks unset and never call this method; calling it on a client
        whose :attr:`_WANTED_ENVELOPE` is unset raises
        :class:`NotImplementedError` so the misconfiguration surfaces
        immediately rather than silently producing an empty result.

        Raw ``httpx`` and ``pydantic`` errors propagate unwrapped so
        callers can choose: page-level reads (``get_missing``,
        ``get_cutoff_unmet``) re-raise the raw exception today; the
        size-1 probe in :meth:`_fetch_wanted_total` wraps them into
        typed :class:`~houndarr.errors.ClientError` subclasses.

        Args:
            kind: ``"missing"`` or ``"cutoff"``.
            page: 1-based page number.
            page_size: Number of records to request.
            include_param: When true and :attr:`_WANTED_INCLUDE_PARAM` is
                set, append ``{_WANTED_INCLUDE_PARAM}=true`` to the
                request.

        Returns:
            The parsed :class:`PaginatedResponse` envelope.  Records are
            typed ``Any`` at the static-typing layer because the envelope
            class is supplied at the class-attribute level; runtime
            records are the per-app wire model declared in
            :attr:`_WANTED_ENVELOPE`.

        Raises:
            NotImplementedError: :attr:`_WANTED_ENVELOPE` is unset on the
                concrete subclass.
            httpx.HTTPError: Non-2xx response or transport failure.
            pydantic.ValidationError: Response payload did not match the
                declared envelope schema.
        """
        envelope_cls = type(self)._WANTED_ENVELOPE
        if envelope_cls is None:
            raise NotImplementedError(
                f"{type(self).__name__} did not declare _WANTED_ENVELOPE; "
                "the /wanted template requires a per-subclass envelope."
            )
        path = f"{self._WANTED_BASE_PATH}/{kind}"
        params: dict[str, Any] = {
            "page": page,
            "pageSize": page_size,
            "monitored": "true",
            "sortKey": self._WANTED_SORT_KEY,
            "sortDirection": _WANTED_SORT_DIRECTION,
        }
        if include_param and self._WANTED_INCLUDE_PARAM is not None:
            params[self._WANTED_INCLUDE_PARAM] = "true"
        data = await self._get(path, **params)
        envelope = envelope_cls.model_validate(data)
        self._warn_on_sort_mismatch(path, data)
        return envelope

    def _wanted_page[T](
        self, kind: WantedKind, envelope: PaginatedResponse[Any], items: list[T]
    ) -> WantedPage[T]:
        """Pair a page's parsed ``items`` with its wire ids and the list's total."""
        total = envelope.total_records if "total_records" in envelope.model_fields_set else None
        return WantedPage(
            items=items,
            ids=tuple(record.id for record in envelope.records),
            total_records=total,
            total_counts_rows=kind in self._WANTED_TOTAL_COUNTS_ROWS,
        )

    async def get_wanted_page(
        self, kind: WantedKind, *, page: int, page_size: int
    ) -> WantedPage[Any]:
        """Return one page of ``/wanted/{kind}`` for a walk that must account for every item.

        Every client that reads ``/wanted`` overrides this; Whisparr v3's
        does not.  ``get_missing`` and ``get_cutoff_unmet`` return the same
        page's items alone.

        Raises:
            NotImplementedError: The client does not read ``/wanted``.
            httpx.HTTPError: Non-2xx response or transport failure.
            pydantic.ValidationError: Response payload did not match the
                declared envelope schema.
        """
        raise NotImplementedError(f"{type(self).__name__} has no paginated /wanted endpoint")

    def _warn_on_sort_mismatch(self, path: str, data: object) -> None:
        """Log once per instance and list when the app sorted differently.

        Allowlisted builds swap an unlisted key for their own default and
        report the swap only in the envelope, so without this a key that
        stops being honoured reads as a healthy page in the wrong order.
        Keys compare by the part after the last ``.`` so Sonarr's bare
        ``airDateUtc`` matches the ``episodes.airDateUtc`` it reports.  The
        raw payload is read so an odd echo can never fail the page.
        """
        if not isinstance(data, dict):
            return
        reported_key = data.get("sortKey")
        if not isinstance(reported_key, str):
            return
        direction = data.get("sortDirection")
        same_key = _sort_column(reported_key) == _sort_column(self._WANTED_SORT_KEY)
        ascending = not isinstance(direction, str) or direction.casefold() == _WANTED_SORT_DIRECTION
        if same_key and ascending:
            return
        warn_key = (type(self).__name__, self._base_url, path)
        if warn_key in _sort_echo_warned:
            return
        _sort_echo_warned.add(warn_key)
        reported = f"{reported_key} {direction}" if isinstance(direction, str) else reported_key
        logger.warning(
            "Wanted list %s came back sorted by %s instead of %s %s, so the Chronological "
            "search order will not run oldest-first",
            redact_url_password(self._base_url + path),
            reported,
            self._WANTED_SORT_KEY,
            _WANTED_SORT_DIRECTION,
        )

    async def _fetch_wanted_total(self, kind: WantedKind) -> int:
        """Default size-1 probe for ``/wanted/{kind}`` totals with typed wraps.

        Subclasses that read ``/wanted`` rely on this default and let
        :meth:`get_wanted_total` collapse to a one-liner.  Whisparr v3
        overrides :meth:`get_wanted_total` directly and computes the total
        from a cached ``/api/v3/movie`` response.

        Wraps raw ``httpx`` and ``pydantic`` failures into typed
        :class:`~houndarr.errors.ClientError` subclasses so callers get
        a Houndarr-specific surface they can catch.  The original
        exception is preserved on ``__cause__`` via ``raise ... from``.

        Raises:
            ClientHTTPError: Non-2xx response.
            ClientTransportError: Transport failure (connect, timeout,
                malformed URL, etc.).
            ClientValidationError: Response shape did not match the
                paginated envelope schema.
        """
        path = f"{self._WANTED_BASE_PATH}/{kind}"
        try:
            # The probe omits the embed-parent param because
            # ``totalRecords`` is independent of record shape; keeping
            # the probe payload minimal lowers the cost of the probe
            # against the *arr APIs.
            envelope = await self._fetch_wanted_page(
                kind,
                page=1,
                page_size=1,
                include_param=False,
            )
        except httpx.HTTPStatusError as exc:
            raise ClientHTTPError(
                f"wanted total: HTTP {exc.response.status_code} from {path}"
            ) from exc
        except (httpx.RequestError, httpx.InvalidURL) as exc:
            raise ClientTransportError(
                f"wanted total: transport error reaching {path}: {describe_exception(exc)}"
            ) from exc
        except ValidationError as exc:
            raise ClientValidationError(f"wanted total: malformed payload from {path}") from exc
        return envelope.total_records

    # Abstract interface

    @abstractmethod
    async def get_missing(self, *, page: int = 1, page_size: int = 10) -> list[Any]:
        """Return a page of missing items from the *arr instance."""

    @abstractmethod
    async def get_cutoff_unmet(self, *, page: int = 1, page_size: int = 10) -> list[Any]:
        """Return a page of cutoff-unmet items from the *arr instance."""

    @abstractmethod
    async def search(self, item_id: int) -> None:
        """Trigger an automatic search for the item identified by *item_id*."""

    @abstractmethod
    async def get_wanted_total(self, kind: WantedKind) -> int:
        """Return the total number of records in the wanted/*kind* list.

        Used by the engine's random-start-page computation to size the
        random page range.  Implementations should use the cheapest available
        probe (``pageSize=1`` for paged APIs; cached counts for Whisparr v3).
        """
