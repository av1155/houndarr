"""Shared Pydantic wire models: base class, envelope, status, aggregates.

These are the fields every ``*arr`` family uses verbatim, so they live
apart from the per-app files.  Anything with a name starting with
``_Wire`` is a private helper only meant to be composed into a public
per-app model; ``Arr{Series,Artist,Author}`` are the parent-aggregate
types that several apps embed.

Every model extends :class:`_ArrModel` which sets
``populate_by_name=True`` (so both the Python name and the
``Field(alias=...)`` camelCase name parse) and ``extra="ignore"``
(so new unused fields from an ``*arr`` release never raise).
"""

from __future__ import annotations

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

__all__ = [
    "ArrArtist",
    "ArrAuthor",
    "ArrSeries",
    "ArrTag",
    "PaginatedResponse",
    "QueueRecord",
    "QueueStatus",
    "SystemStatus",
    "_ArrModel",
    "_WireAlbumStatistics",
    "_WireBookStatistics",
    "_WireEpisodeFile",
    "_WireMovieFile",
]


class _ArrModel(BaseModel):
    """Base for every wire model: tolerant of unknown fields, alias-driven."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")


class PaginatedResponse[T](_ArrModel):
    """Shared ``/wanted`` envelope across Sonarr, Radarr, Lidarr, Readarr, Whisparr v2.

    The Whisparr v3 client does not read ``/wanted``; it filters the cached
    ``/api/v3/movie`` payload in memory instead.

    The envelope fields default to zero / one so responses that supply only
    ``records`` (seen in tests and in the wild from some misbehaving
    proxies) still validate.  Real *arr responses always include the full
    envelope; the defaults merely preserve the tolerance the old
    ``dict.get(..., 0)`` chain already had.
    """

    records: list[T]
    total_records: int = Field(default=0, alias="totalRecords")
    page: int = 1
    page_size: int = Field(default=0, alias="pageSize")


class SystemStatus(_ArrModel):
    """Result of ``/system/status``; used by :meth:`ArrClient.ping` and the
    Test Connection flow on the Settings page.

    All fields are optional because an *arr fork may omit ``appName`` or
    ``version`` from its status payload and Houndarr must still report the
    instance as reachable.
    ``instance_name`` is the operator-assigned display name from the *arr's
    own settings; it defaults to the app name upstream, so a differing value
    is the signal that identifies which of several same-app servers answered.

    The ``app_name`` field uses ``validation_alias=AliasChoices(...)``
    rather than ``alias=`` so the constructor parameter exposed to static
    analysers stays the snake_case Python name.  Pyright's Pydantic
    plugin reflects ``alias=`` directly into ``__init__`` and ignores
    ``populate_by_name=True``, which would force every test caller to
    write ``SystemStatus(appName=...)``; using ``validation_alias`` gives
    us snake_case in code while still parsing the upstream camelCase
    payload.  ``serialization_alias`` preserves the camelCase output for
    the rare case anyone serialises this model back to wire form.
    """

    app_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("appName", "app_name"),
        serialization_alias="appName",
    )
    instance_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("instanceName", "instance_name"),
        serialization_alias="instanceName",
    )
    version: str | None = None


class QueueStatus(_ArrModel):
    """Result of ``/queue/status``.  ``total_count`` drives the supervisor's
    queue-backpressure gate: when it reaches an instance's ``queue_limit``
    the cycle skips dispatch.
    """

    total_count: int = Field(alias="totalCount")


class QueueRecord(_ArrModel):
    """One entry of ``/queue/details``: tracked downloads and pending releases.

    Each app fills exactly one of the leaf ids (``episodeId`` for Sonarr and
    Whisparr v2, ``movieId`` for Radarr and Whisparr v3, ``albumId`` for
    Lidarr, ``bookId`` for Readarr).  Downloads the *arr could not match to a
    library item omit the key, so every id is optional.
    """

    episode_id: int | None = Field(default=None, alias="episodeId")
    movie_id: int | None = Field(default=None, alias="movieId")
    album_id: int | None = Field(default=None, alias="albumId")
    book_id: int | None = Field(default=None, alias="bookId")

    @property
    def item_id(self) -> int | None:
        """Return the leaf id this download belongs to, or ``None`` if unmatched."""
        return self.episode_id or self.movie_id or self.album_id or self.book_id


# ---------------------------------------------------------------------------
# Shared parent-aggregate references
#
# Sonarr and Whisparr v2 episodes embed a ``series`` object; Lidarr albums
# embed ``artist``; Readarr books embed ``author``.  The same shapes are
# also returned as list items by ``get_series`` / ``get_artists`` /
# ``get_authors`` so adapters can filter by ``monitored``.
# ---------------------------------------------------------------------------


class ArrSeries(_ArrModel):
    id: int | None = None
    title: str | None = None
    monitored: bool | None = None
    tags: list[int] | None = None


class ArrArtist(_ArrModel):
    id: int | None = None
    artist_name: str | None = Field(default=None, alias="artistName")
    monitored: bool | None = None
    tags: list[int] | None = None


class ArrAuthor(_ArrModel):
    id: int | None = None
    author_name: str | None = Field(default=None, alias="authorName")
    monitored: bool | None = None
    tags: list[int] | None = None


class ArrTag(_ArrModel):
    """A single tag definition row returned by ``/api/v*/tag``.

    Houndarr's tag-based filter (issue #637) resolves operator-typed labels
    to numeric IDs by fetching this list once per cycle per filtered
    instance.
    """

    id: int
    label: str


# ---------------------------------------------------------------------------
# File and statistics nested objects
# ---------------------------------------------------------------------------


class _WireEpisodeFile(_ArrModel):
    id: int | None = None
    quality_cutoff_not_met: bool | None = Field(default=None, alias="qualityCutoffNotMet")


class ArrLibraryEpisode(_ArrModel):
    """What the episode list of Sonarr and Whisparr v2 has in common."""

    id: int
    series_id: int | None = Field(default=None, alias="seriesId")
    series: ArrSeries | None = None
    title: str | None = None
    season_number: int | None = Field(default=None, alias="seasonNumber")
    monitored: bool | None = None
    has_file: bool | None = Field(default=None, alias="hasFile")
    episode_file_id: int | None = Field(default=None, alias="episodeFileId")
    episode_file: _WireEpisodeFile | None = Field(default=None, alias="episodeFile")


class _WireMovieFile(_ArrModel):
    quality_cutoff_not_met: bool | None = Field(default=None, alias="qualityCutoffNotMet")


class _WireAlbumStatistics(_ArrModel):
    track_file_count: int | None = Field(default=None, alias="trackFileCount")


class _WireBookStatistics(_ArrModel):
    book_file_count: int | None = Field(default=None, alias="bookFileCount")
