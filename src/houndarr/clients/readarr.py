"""Readarr v1 API client: missing books and automatic search."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Any, ClassVar, TypeVar

from pydantic import TypeAdapter

from houndarr.clients._wire_models import (
    ArrAuthor,
    PaginatedResponse,
    ReadarrLibraryBook,
    ReadarrWantedBook,
)
from houndarr.clients.base import ArrClient, WantedKind, WantedPage
from houndarr.enums import SearchKind

__all__ = ["LibraryBook", "MissingBook", "ReadarrClient"]


@dataclass(frozen=True, slots=True)
class LibraryBook:
    """A book from Readarr's full library endpoint."""

    book_id: int
    author_id: int
    author_name: str
    title: str
    monitored: bool
    has_file: bool
    release_date: str | None
    tags: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class MissingBook:
    """A single missing book returned by Readarr's wanted/missing endpoint."""

    book_id: int
    author_id: int
    author_name: str
    title: str
    release_date: str | None  # ISO-8601 nullable string
    tags: tuple[int, ...] = ()


_BookT = TypeVar("_BookT", "MissingBook", "LibraryBook")
_AUTHOR_LIST = TypeAdapter(list[ArrAuthor])


class ReadarrClient(ArrClient):
    """Async client for the Readarr v1 REST API."""

    _SYSTEM_STATUS_PATH: str = "/api/v1/system/status"
    _QUEUE_STATUS_PATH: str = "/api/v1/queue/status"
    _QUEUE_DETAILS_PATH: str = "/api/v1/queue/details"
    _QUEUE_DETAILS_EMBED_PARAM: ClassVar[str | None] = "includeBook"
    _TAG_PATH: ClassVar[str] = "/api/v1/tag"
    # Readarr is a v1 API; the override routes the /wanted template at
    # /api/v1/wanted/{kind} (matches Lidarr's pattern).
    _WANTED_BASE_PATH: ClassVar[str] = "/api/v1/wanted"
    _WANTED_SORT_KEY: ClassVar[str] = "releaseDate"
    _WANTED_INCLUDE_PARAM: ClassVar[str | None] = "includeAuthor"
    # See SonarrClient for the rationale on dropping the per-subclass
    # ``ClassVar`` re-annotation.
    _WANTED_ENVELOPE = PaginatedResponse[ReadarrWantedBook]
    # Cutoff returns one row per below-cutoff file, so a multi-part book repeats.
    _WANTED_TOTAL_COUNTS_ROWS: ClassVar[frozenset[WantedKind]] = frozenset({"cutoff"})

    def __init__(
        self, *args: Any, tag_filtered: Collection[SearchKind] = (), **kwargs: Any
    ) -> None:
        """Set up the client.

        Args:
            *args: Passed to :class:`ArrClient`.
            tag_filtered: The passes whose books are filtered by tag.  Their
                reads raise when the author list cannot be read, because a
                book with unknown tags would pass an exclude filter.
            **kwargs: Passed to :class:`ArrClient`.
        """
        super().__init__(*args, **kwargs)
        self._tag_filtered = frozenset(tag_filtered)
        # A /book row never embeds its author, and a /wanted row can say
        # author=null despite includeAuthor=true.  Both are filled from one
        # /author read per client, failed or not: None means not read yet.
        self._authors: dict[int, ArrAuthor] | None = None
        self._authors_error: Exception | None = None

    async def _load_authors(self) -> dict[int, ArrAuthor]:
        """Return every author by id, or nothing when the list could not be read."""
        if self._authors is None:
            rows: list[ArrAuthor] = []
            try:
                rows = _AUTHOR_LIST.validate_python(await self._get("/api/v1/author"))
            except Exception as exc:
                self._authors_error = exc
            self._authors = {row.id: row for row in rows if row.id}
        return self._authors

    async def _fill_authors(self, books: list[_BookT]) -> list[_BookT]:
        """Give each book that came without its author that author's name and tags."""
        if not any(b.author_id and not b.author_name for b in books):
            return books
        authors = await self._load_authors()
        return [
            replace(b, author_name=author.author_name or "", tags=tuple(author.tags or ()))
            if not b.author_name and (author := authors.get(b.author_id))
            else b
            for b in books
        ]

    def _require_tags(self, kind: SearchKind) -> None:
        """Raise the failed author read if *kind*'s pass filters by tag."""
        if self._authors_error is not None and kind in self._tag_filtered:
            raise self._authors_error

    async def get_missing(
        self,
        *,
        page: int = 1,
        page_size: int = 10,
    ) -> list[MissingBook]:
        """Return a page of monitored missing books.

        Calls ``GET /api/v1/wanted/missing`` with ``includeAuthor=true``
        so that author metadata is embedded in each record.  Readarr
        sometimes returns ``author: null`` even with the include flag;
        :meth:`_fill_authors` fills those in from the bulk
        ``/api/v1/author`` list on first miss.

        Args:
            page: 1-based page number.
            page_size: Number of records per page.

        Returns:
            List of :class:`MissingBook` dataclasses.
        """
        books = await self.get_wanted_page("missing", page=page, page_size=page_size)
        self._require_tags(SearchKind.missing)
        return books.items

    async def get_wanted_page(
        self, kind: WantedKind, *, page: int, page_size: int
    ) -> WantedPage[MissingBook]:
        """Return one page of ``/wanted/{kind}`` books with its ids and total.

        An unreadable author list leaves names and tags empty here, whatever
        the tag filter: the walks that read whole lists need the ids only.
        """
        envelope = await self._fetch_wanted_page(kind, page=page, page_size=page_size)
        books = await self._fill_authors([_parse_book(w) for w in envelope.records])
        return self._wanted_page(kind, envelope, books)

    async def search(self, item_id: int) -> None:
        """Trigger an automatic book search in Readarr.

        Calls ``POST /api/v1/command`` with command ``BookSearch``.

        Args:
            item_id: Readarr book ID to search for.
        """
        await self._post(
            "/api/v1/command",
            json={"name": "BookSearch", "bookIds": [item_id]},
        )

    async def search_author(self, author_id: int) -> None:
        """Trigger an author-context search in Readarr.

        Calls ``POST /api/v1/command`` with command ``AuthorSearch``.

        Args:
            author_id: Readarr author ID.
        """
        await self._post(
            "/api/v1/command",
            json={"name": "AuthorSearch", "authorId": author_id},
        )

    async def get_cutoff_unmet(
        self,
        *,
        page: int = 1,
        page_size: int = 10,
    ) -> list[MissingBook]:
        """Return a page of monitored books that have not met their quality cutoff.

        Calls ``GET /api/v1/wanted/cutoff`` with ``includeAuthor=true``.

        Args:
            page: 1-based page number.
            page_size: Number of records per page.

        Returns:
            List of :class:`MissingBook` dataclasses.
        """
        books = await self.get_wanted_page("cutoff", page=page, page_size=page_size)
        self._require_tags(SearchKind.cutoff)
        return books.items

    async def get_wanted_total(self, kind: WantedKind) -> int:
        """Return the totalRecords count for ``wanted/{kind}`` via a size-1 probe.

        Delegates to :meth:`ArrClient._fetch_wanted_total`, which wraps
        raw ``httpx`` and ``pydantic`` failures in typed
        :class:`~houndarr.errors.ClientError` subclasses with the
        original exception preserved on ``__cause__``.

        Raises:
            ClientHTTPError: Non-2xx response.
            ClientTransportError: Transport failure (connect, timeout,
                malformed URL, etc.).
            ClientValidationError: Response shape did not match the
                paginated envelope schema.
        """
        return await self._fetch_wanted_total(kind)

    async def get_books(self, *, with_authors: bool = True) -> list[LibraryBook]:
        """Return the full book library.

        Calls ``GET /api/v1/book``, whose rows name their author by id only;
        :meth:`_fill_authors` adds the author's name and tags.

        Args:
            with_authors: Whether to add them.  A caller that needs ids only
                saves the request for the author list.

        Returns:
            List of :class:`LibraryBook` dataclasses.
        """
        records = await self._get("/api/v1/book")
        books = [_parse_library_book(ReadarrLibraryBook.model_validate(r)) for r in records]
        if with_authors:
            books = await self._fill_authors(books)
            self._require_tags(SearchKind.upgrade)
        return books


# Parsing helpers


def _parse_library_book(wire: ReadarrLibraryBook) -> LibraryBook:
    book_file_count = (
        wire.statistics.book_file_count or 0
        if wire.statistics is not None and wire.statistics.book_file_count is not None
        else 0
    )
    author_id = wire.author_id or (wire.author.id if wire.author else None) or 0
    author_name = (wire.author.author_name if wire.author else None) or ""
    author_tags = tuple(wire.author.tags or ()) if wire.author else ()
    return LibraryBook(
        book_id=wire.id,
        author_id=author_id,
        author_name=author_name,
        title=wire.title or "",
        monitored=bool(wire.monitored),
        has_file=book_file_count > 0,
        release_date=wire.release_date,
        tags=author_tags,
    )


def _parse_book(wire: ReadarrWantedBook) -> MissingBook:
    author_id = wire.author_id or (wire.author.id if wire.author else None) or 0
    author_name = (wire.author.author_name if wire.author else None) or ""
    author_tags = tuple(wire.author.tags or ()) if wire.author else ()
    return MissingBook(
        book_id=wire.id,
        author_id=author_id,
        author_name=author_name,
        title=wire.title or "",
        release_date=wire.release_date,
        tags=author_tags,
    )
