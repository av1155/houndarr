"""Full tier: give a stopped *arr a small library in every state, in its own SQLite database.

real-apps.py feeds it on stdin to a container's python that holds the app's /config volume:

    docker run --rm -i -v <config volume>:/config -e RV_PLAN --entrypoint python RV_IMAGE - APP TAG

A file, a cutoff or a queued download can't be made through an *arr's API without a real download,
so this writes the rows an import would. APP is radarr, lidarr, readarr, bookshelf, faustvii,
chaptarr, whisparr2 or whisparr3; TAG is the id of the tag "keep". RV_PLAN holds the items the
app's API already added, as JSON [{"parent", "kind", "tagged", "ids"}]; when it is empty, the
library itself is made here too: three parents with six items each, named "Sample ...", since
those apps' metadata servers are gone or not for a public test.

Per parent the items become missing, below the cutoff, at the cutoff, missing, below, missing.
One missing item gets a date in 2031, one waits in the queue and one is not monitored. A column
the app's version does not have is left out, and one it demands is filled with an empty value.
Prints what it did as JSON. Exit: 0 done, 1 when the library is too small, damaged or already
seeded, 2 usage.
"""

import json
import os
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any

NOW = datetime.now(UTC).replace(microsecond=0)
FUTURE = datetime(2031, 5, 1, tzinfo=UTC)
FILES = {
    "radarr": "radarr.db",
    "lidarr": "lidarr.db",
    "readarr": "readarr.db",
    "bookshelf": "readarr.db",
    "faustvii": "readarr.db",
    "chaptarr": "chaptarr.db",
    "whisparr2": "whisparr2.db",
    "whisparr3": "whisparr3.db",
}
NO_RATING = '{"votes": 0, "value": 0}'

Group = dict[str, Any]


def stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%d %H:%M:%SZ")


def released(number: int) -> datetime:
    """A date in the past that does not follow the ids."""
    return datetime(2015, 1, 10, tzinfo=UTC) + timedelta(days=61 * ((number * 17) % 47))


def quality(ident: int, name: str = "") -> dict[str, Any]:
    """The quality of a file: an id, or for some apps' queue rows an object."""
    value: object = {"id": ident, "name": name} if name else ident
    return {"quality": value, "revision": {"version": 1, "real": 0, "isRepack": False}}


def insert(db: sqlite3.Connection, table: str, **row: object) -> int:
    columns = db.execute(f'PRAGMA table_info("{table}")').fetchall()
    known = {name for _, name, *_ in columns}
    row = {name: value for name, value in row.items() if name in known}
    for _, name, kind, required, default, primary in columns:
        if required and default is None and not primary and name not in row:
            row[name] = 0 if any(k in kind.upper() for k in ("INT", "NUM", "BOOL")) else ""
    names = ", ".join(f'"{name}"' for name in row)
    marks = ", ".join("?" * len(row))
    # The table and column names are the constants below, not input.
    sql = f'INSERT INTO "{table}" ({names}) VALUES ({marks})'  # noqa: S608
    done = db.execute(sql, list(row.values()))
    if done.lastrowid is None:
        raise RuntimeError(f"{table}: no row added")
    return done.lastrowid


def release(title: str) -> str:
    return json.dumps(
        {
            "guid": f"none-{title}",
            "title": title,
            "size": 1000,
            "downloadUrl": "http://none.invalid/x",
            "infoUrl": "http://none.invalid/x",
            "commentUrl": "",
            "indexerId": 0,
            "indexer": "none",
            "indexerPriority": 25,
            "downloadProtocol": "usenet",
            "publishDate": NOW.isoformat().replace("+00:00", "Z"),
        }
    )


def split(groups: list[Group]) -> dict[str, Any]:
    """Give every item its state; the special ones come from parents without the tag."""
    groups = [{**g, "ids": sorted(g["ids"])[:6]} for g in groups if len(g["ids"]) >= 3]
    plain = sorted((g for g in groups if not g["tagged"]), key=lambda g: -len(g["ids"]))
    if len(plain) < 2 or len(plain) == len(groups):
        raise SystemExit("too small: two parents without the tag and one with it are needed")
    if len(plain[0]["ids"]) < 6:
        raise SystemExit("too small: one parent without the tag needs six items")
    held = plain[1]["ids"][3] if len(plain[1]["ids"]) > 3 else plain[0]["ids"][0]
    kinds = {item: g.get("kind", "") for g in groups for item in g["ids"]}
    return {
        "keep": sorted(kinds),
        "kinds": kinds,
        "below": sorted(i for g in groups for i in g["ids"][1::3]),
        "met": sorted(i for g in groups for i in g["ids"][2:3]),
        "future": plain[0]["ids"][3],
        "unmonitored": plain[0]["ids"][5],
        "queued": held,
    }


# ------------------------------------------------------------ films: Radarr, Whisparr v3


def film_files(db: sqlite3.Connection, plan: dict[str, Any]) -> None:
    for state, ident in (("below", 9), ("met", 7)):
        for movie in plan[state]:
            file = insert(
                db,
                "MovieFiles",
                MovieId=movie,
                Quality=json.dumps(quality(ident)),
                Size=1000,
                DateAdded=stamp(NOW),
                RelativePath=f"{movie}.mkv",
                Languages="[1]",
                IndexerFlags=0,
            )
            db.execute("UPDATE Movies SET MovieFileId = ? WHERE Id = ?", (file, movie))
    db.execute("UPDATE Movies SET Monitored = 0 WHERE Id = ?", (plan["unmonitored"],))
    title, year = db.execute(
        "SELECT m.Title, m.Year FROM Movies x JOIN MovieMetadata m ON m.Id = x.MovieMetadataId "
        "WHERE x.Id = ?",
        (plan["queued"],),
    ).fetchone()
    name = f"{title} {year}"
    parsed = {
        "movieTitles": [title],
        "originalTitle": title,
        "releaseTitle": name,
        "simpleReleaseTitle": name,
        "quality": quality(9),
        "languages": [1],
        "year": year,
    }
    insert(
        db,
        "PendingReleases",
        MovieId=plan["queued"],
        Title=name,
        Added=stamp(NOW),
        ParsedMovieInfo=json.dumps(parsed),
        Release=release(name),
        Reason=0,
    )


def radarr(db: sqlite3.Connection, groups: list[Group], tag: int) -> dict[str, Any]:
    plan = split(groups)
    for group in groups:
        tags = json.dumps([tag] if group["tagged"] else [])
        for movie in group["ids"]:
            db.execute("UPDATE Movies SET Tags = ? WHERE Id = ?", (tags, movie))
    film_files(db, plan)
    db.execute(
        "UPDATE MovieMetadata SET InCinemas = ?, PhysicalRelease = NULL, DigitalRelease = NULL, "
        "Status = 1 WHERE Id = (SELECT MovieMetadataId FROM Movies WHERE Id = ?)",
        (stamp(FUTURE), plan["future"]),
    )
    return plan


def whisparr3(db: sqlite3.Connection, _: list[Group], tag: int) -> dict[str, Any]:
    groups: list[Group] = []
    for parent in range(3):
        ids = []
        for k in range(6):
            number = parent * 6 + k
            when = FUTURE if (parent, k) == (0, 3) else released(number)
            title = f"Sample Entry {number + 1:02}"
            meta = insert(
                db,
                "MovieMetadata",
                ForeignId=f"sample-{number:04}",
                MetadataSource=0,
                Images="[]",
                Genres="[]",
                Title=title,
                SortTitle=title.lower(),
                CleanTitle=title.lower().replace(" ", ""),
                OriginalLanguage=1,
                Status=3,
                LastInfoSync=stamp(NOW),
                Runtime=30,
                ReleaseDate=when.strftime("%Y-%m-%d"),
                ReleaseDateUtc=stamp(when),
                Year=when.year,
                Ratings="{}",
                Recommendations="[]",
                ItemType=1,
                StudioTitle="Sample Studio",
                PerformerNames="[]",
                PerformerForeignIds="[]",
            )
            movie = insert(
                db,
                "Movies",
                Path=f"/config/media/{title}",
                Monitored=1,
                QualityProfileId=4,
                Added=stamp(NOW),
                Tags=json.dumps([tag] if parent == 1 else []),
                MovieMetadataId=meta,
            )
            ids.append(movie)
        groups.append({"parent": parent, "tagged": parent == 1, "ids": ids})
    plan = split(groups)
    film_files(db, plan)
    return plan


# ------------------------------------------------------------ episodes: Whisparr v2


def whisparr2(db: sqlite3.Connection, _: list[Group], tag: int) -> dict[str, Any]:
    groups: list[Group] = []
    for parent in range(3):
        title = f"Sample Site {parent + 1}"
        dates = [released(parent * 6 + k) for k in range(6)]
        years = sorted({when.year for when in dates})
        series = insert(
            db,
            "Series",
            TvdbId=900001 + parent,
            Title=title,
            TitleSlug=f"sample-site-{parent + 1}",
            CleanTitle=f"samplesite{parent + 1}",
            SortTitle=title.lower(),
            Status=0,
            Images="[]",
            Path=f"/config/media/{title}",
            Monitored=1,
            QualityProfileId=4,
            LastInfoSync=stamp(NOW),
            Runtime=0,
            UseSceneNumbering=0,
            Year=years[0],
            Added=stamp(NOW),
            OriginalLanguage=1,
            Seasons=json.dumps(
                [{"seasonNumber": year, "monitored": True, "images": []} for year in years]
            ),
            Ratings=NO_RATING,
            Genres="[]",
            Tags=json.dumps([tag] if parent == 1 else []),
        )
        ids = [
            insert(
                db,
                "Episodes",
                Monitored=1,
                SeriesId=series,
                SeasonNumber=when.year,
                Title=f"Sample Entry {parent * 6 + k + 1:02}",
                Runtime=30,
                EpisodeFileId=0,
                AirDate=when.strftime("%Y-%m-%d"),
                AirDateUtc=stamp(when),
                Ratings=NO_RATING,
                Images="[]",
                Actors="[]",
                TvdbId=910000 + parent * 6 + k,
            )
            for k, when in enumerate(dates)
        ]
        groups.append({"parent": series, "tagged": parent == 1, "ids": ids})
    plan = split(groups)
    for state, ident in (("below", 4), ("met", 7)):
        for episode in plan[state]:
            series, season = db.execute(
                "SELECT SeriesId, SeasonNumber FROM Episodes WHERE Id = ?", (episode,)
            ).fetchone()
            file = insert(
                db,
                "EpisodeFiles",
                SeriesId=series,
                SeasonNumber=season,
                Quality=json.dumps(quality(ident)),
                Size=1000,
                DateAdded=stamp(NOW),
                RelativePath=f"{episode}.mkv",
                Languages="[1]",
            )
            db.execute("UPDATE Episodes SET EpisodeFileId = ? WHERE Id = ?", (file, episode))
    db.execute("UPDATE Episodes SET Monitored = 0 WHERE Id = ?", (plan["unmonitored"],))
    db.execute(
        "UPDATE Episodes SET AirDateUtc = ?, AirDate = ? WHERE Id = ?",
        (stamp(FUTURE), FUTURE.strftime("%Y-%m-%d"), plan["future"]),
    )
    series, season, title, date = db.execute(
        "SELECT e.SeriesId, e.SeasonNumber, s.Title, e.AirDate FROM Episodes e "
        "JOIN Series s ON s.Id = e.SeriesId WHERE e.Id = ?",
        (plan["queued"],),
    ).fetchone()
    name = f"{title} {date}"
    parsed = {
        "releaseTitle": name,
        "seriesTitle": title,
        "seasonNumber": season,
        "episodeNumbers": [],
        "absoluteEpisodeNumbers": [],
        "specialAbsoluteEpisodeNumbers": [],
        "airDate": date,
        "quality": quality(9),
        "languages": [1],
    }
    insert(
        db,
        "PendingReleases",
        SeriesId=series,
        Title=name,
        Added=stamp(NOW),
        ParsedEpisodeInfo=json.dumps(parsed),
        Release=release(name),
        Reason=0,
    )
    return plan


# ------------------------------------------------------------ albums: Lidarr


def lidarr(db: sqlite3.Connection, groups: list[Group], tag: int) -> dict[str, Any]:
    plan = split(groups)
    db.execute("UPDATE Albums SET Monitored = 0")
    for album in plan["keep"]:
        db.execute("UPDATE Albums SET Monitored = 1 WHERE Id = ?", (album,))
    db.execute("UPDATE Albums SET Monitored = 0 WHERE Id = ?", (plan["unmonitored"],))
    for group in groups:
        tags = json.dumps([tag] if group["tagged"] else [])
        db.execute("UPDATE Artists SET Tags = ? WHERE Id = ?", (tags, group["parent"]))
    for state, ident in (("below", 4), ("met", 6)):
        for album in plan[state]:
            tracks = db.execute(
                "SELECT t.Id FROM Tracks t JOIN AlbumReleases r ON r.Id = t.AlbumReleaseId "
                "WHERE r.AlbumId = ? AND r.Monitored = 1",
                (album,),
            ).fetchall()
            if not tracks:
                raise SystemExit(f"album {album} has no tracks")
            for (track,) in tracks:
                file = insert(
                    db,
                    "TrackFiles",
                    AlbumId=album,
                    Quality=json.dumps(quality(ident)),
                    Size=1000,
                    DateAdded=stamp(NOW),
                    Modified=stamp(NOW),
                    Path=f"/config/media/{album}/{track}.flac",
                )
                db.execute("UPDATE Tracks SET TrackFileId = ? WHERE Id = ?", (file, track))
    db.execute("UPDATE Albums SET ReleaseDate = ? WHERE Id = ?", (stamp(FUTURE), plan["future"]))
    title, artist, name = db.execute(
        "SELECT a.Title, x.Id, m.Name FROM Albums a "
        "JOIN Artists x ON x.ArtistMetadataId = a.ArtistMetadataId "
        "JOIN ArtistMetadata m ON m.Id = x.ArtistMetadataId WHERE a.Id = ?",
        (plan["queued"],),
    ).fetchone()
    parsed = {
        "releaseTitle": f"{name} - {title}",
        "albumTitle": title,
        "artistName": name,
        "artistTitleInfo": {"title": name, "year": 0},
        "quality": quality(6, "FLAC"),
        "discography": False,
        "discographyStart": 0,
        "discographyEnd": 0,
    }
    insert(
        db,
        "PendingReleases",
        ArtistId=artist,
        Title=parsed["releaseTitle"],
        Added=stamp(NOW),
        ParsedAlbumInfo=json.dumps(parsed),
        Release=release(f"{name} - {title}"),
        Reason=0,
    )
    return plan


# ------------------------------------------------------------ books: Readarr and its forks


def queue_book(
    db: sqlite3.Connection, author: int, name: str, title: str, value: dict[str, Any]
) -> None:
    parsed = {
        "releaseTitle": f"{name} - {title}",
        "bookTitle": title,
        "authorName": name,
        "authorTitleInfo": {"title": name, "year": 0},
        "quality": value,
        "discography": False,
        "discographyStart": 0,
        "discographyEnd": 0,
    }
    insert(
        db,
        "PendingReleases",
        AuthorId=author,
        Title=parsed["releaseTitle"],
        Added=stamp(NOW),
        ParsedBookInfo=json.dumps(parsed),
        Release=release(f"{name} - {title}"),
        Reason=0,
    )


def readarr(db: sqlite3.Connection, _: list[Group], tag: int) -> dict[str, Any]:
    groups: list[Group] = []
    for parent, name in enumerate(("Sample Writer One", "Sample Writer Two", "Sample Writer Six")):
        ident = f"90000{parent + 1}"
        meta = insert(
            db,
            "AuthorMetadata",
            ForeignAuthorId=ident,
            TitleSlug=ident,
            Name=name,
            Status=0,
            Images="[]",
            Links="[]",
            Genres="[]",
            Ratings=NO_RATING,
            Aliases="[]",
            SortName=name.lower(),
            NameLastFirst=name,
            SortNameLastFirst=name.lower(),
        )
        author = insert(
            db,
            "Authors",
            CleanName=name.lower().replace(" ", ""),
            Path=f"/config/media/{name}",
            Monitored=1,
            LastInfoSync=stamp(NOW),
            QualityProfileId=1,
            Tags=json.dumps([tag] if parent == 1 else []),
            Added=stamp(NOW),
            MetadataProfileId=1,
            AuthorMetadataId=meta,
            MonitorNewItems=0,
        )
        ids = []
        for k in range(6):
            serial = parent * 6 + k
            title, date = f"Sample Book {serial + 1:02}", stamp(released(serial))
            book = insert(
                db,
                "Books",
                AuthorMetadataId=meta,
                ForeignBookId=f"91{serial:04}",
                TitleSlug=f"91{serial:04}",
                Title=title,
                ReleaseDate=date,
                Links="[]",
                Genres="[]",
                Ratings=NO_RATING,
                CleanTitle=title.lower().replace(" ", ""),
                Monitored=1,
                AnyEditionOk=1,
                LastInfoSync=stamp(NOW),
                Added=stamp(NOW),
                RelatedBooks="[]",
            )
            insert(
                db,
                "Editions",
                BookId=book,
                ForeignEditionId=f"92{serial:04}",
                Title=title,
                TitleSlug=f"92{serial:04}",
                Language="eng",
                IsEbook=1,
                ReleaseDate=date,
                Images="[]",
                Links="[]",
                Ratings=NO_RATING,
                Monitored=1,
                ManualAdd=0,
            )
            ids.append(book)
        groups.append({"parent": author, "tagged": parent == 1, "ids": ids})
    plan = split(groups)
    for state, ident_ in (("below", 1), ("met", 3)):
        for book in plan[state]:
            edition = db.execute("SELECT Id FROM Editions WHERE BookId = ?", (book,)).fetchone()[0]
            insert(
                db,
                "BookFiles",
                EditionId=edition,
                CalibreId=0,
                Quality=json.dumps(quality(ident_)),
                Size=1000,
                DateAdded=stamp(NOW),
                Modified=stamp(NOW),
                Path=f"/config/media/{book}.epub",
                Part=1,
            )
    db.execute("UPDATE Books SET Monitored = 0 WHERE Id = ?", (plan["unmonitored"],))
    db.execute("UPDATE Books SET ReleaseDate = ? WHERE Id = ?", (stamp(FUTURE), plan["future"]))
    title, author, name = db.execute(
        "SELECT b.Title, a.Id, m.Name FROM Books b "
        "JOIN Authors a ON a.AuthorMetadataId = b.AuthorMetadataId "
        "JOIN AuthorMetadata m ON m.Id = a.AuthorMetadataId WHERE b.Id = ?",
        (plan["queued"],),
    ).fetchone()
    queue_book(db, author, name, title, quality(3, "EPUB"))
    return plan


def chaptarr(db: sqlite3.Connection, groups: list[Group], _: int) -> dict[str, Any]:
    plan = split(groups)
    switch = {"ebook": "EbookMonitored", "audiobook": "AudiobookMonitored"}
    db.execute("UPDATE Books SET EbookMonitored = 0, AudiobookMonitored = 0")
    for book in plan["keep"]:
        if book != plan["unmonitored"]:
            column = switch[plan["kinds"][book]]
            db.execute(f"UPDATE Books SET {column} = 1 WHERE Id = ?", (book,))  # noqa: S608
    idents = {"ebook": (2, 4), "audiobook": (10, 12)}
    for place, state in enumerate(("below", "met")):
        for book in plan[state]:
            kind = plan["kinds"][book]
            edition = db.execute(
                "SELECT Id FROM Editions WHERE BookId = ? ORDER BY Monitored DESC", (book,)
            ).fetchone()[0]
            insert(
                db,
                "BookFiles",
                Path=f"/config/media/{kind}s/{book}.bin",
                Size=1000,
                Modified=stamp(NOW),
                DateAdded=stamp(NOW),
                Quality=json.dumps(quality(idents[kind][place])),
                MediaInfo="{}",
                EditionId=edition,
                CalibreId=0,
                Part=1,
                MediaType=kind,
            )
    db.execute("UPDATE Books SET ReleaseDate = ? WHERE Id = ?", (stamp(FUTURE), plan["future"]))
    title, author, name = db.execute(
        "SELECT b.Title, a.Id, a.Name FROM Books b JOIN Authors a ON a.Id = b.AuthorId "
        "WHERE b.Id = ?",
        (plan["queued"],),
    ).fetchone()
    # Chaptarr reads a waiting release's quality only as an object, name included.
    best = idents[plan["kinds"][plan["queued"]]][1]
    queue_book(db, author, name, title, quality(best, {4: "AZW3", 12: "M4B"}[best]))
    return plan


SEEDS: dict[str, Callable[[sqlite3.Connection, list[Group], int], dict[str, Any]]] = {
    "radarr": radarr,
    "lidarr": lidarr,
    "readarr": readarr,
    "bookshelf": readarr,
    "faustvii": readarr,
    "chaptarr": chaptarr,
    "whisparr2": whisparr2,
    "whisparr3": whisparr3,
}


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in SEEDS:
        print(__doc__, file=sys.stderr)
        return 2
    app, tag = sys.argv[1], int(sys.argv[2])
    groups = json.loads(os.environ.get("RV_PLAN") or "[]")
    with closing(sqlite3.connect(f"file:/config/{FILES[app]}?mode=rw", uri=True)) as db:
        with db:
            if db.execute("SELECT COUNT(*) FROM PendingReleases").fetchone()[0]:
                raise SystemExit("already seeded")
            plan = SEEDS[app](db, groups, tag)
        sound = db.execute("PRAGMA integrity_check").fetchone()[0]
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    print(json.dumps({**plan, "integrity": sound}))
    return 0 if sound == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
