"""Give a stopped Sonarr's one show three files, so all three of Houndarr's passes have work.

    docker run --rm -i --volumes-from <sonarr container> --entrypoint python "$RV_IMAGE" - \
        < "$RV_BIN/real-sonarr-seed.py"

Season 1's episodes 1 and 2 stay missing, 3 and 4 get an HDTV-720p file (below the HD-1080p
profile's cutoff) and 5 gets a Bluray-1080p one (above it). Sonarr 3 stores one language
number per file, Sonarr 4 a list. The files exist in the database only.
"""

import json
import os
import sqlite3
from datetime import UTC, datetime

DB = "/config/sonarr.db"
owner = os.stat(DB)
db = sqlite3.connect(DB)
columns = [r[1] for r in db.execute('PRAGMA table_info("EpisodeFiles")')]
ids = [
    r[0]
    for r in db.execute(
        "SELECT Id FROM Episodes WHERE Monitored = 1 AND SeasonNumber = 1 ORDER BY EpisodeNumber"
    )
]
if len(ids) < 5 or db.execute("SELECT COUNT(*) FROM EpisodeFiles").fetchone()[0]:
    raise SystemExit(f"seed: want 5 episodes and no file yet, found {len(ids)} episodes")
now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%SZ")
for episode, quality in ((ids[2], 4), (ids[3], 4), (ids[4], 7)):
    series = db.execute("SELECT SeriesId FROM Episodes WHERE Id = ?", (episode,)).fetchone()[0]
    revision = {"version": 1, "real": 0, "isRepack": False}
    row = {
        "SeriesId": series,
        "SeasonNumber": 1,
        "RelativePath": f"Season 1/{episode}.mkv",
        "Size": 1000,
        "DateAdded": now,
        "Quality": json.dumps({"quality": quality, "revision": revision}),
    }
    if "Languages" in columns:
        row["Languages"] = "[1]"
    else:
        row["Language"] = 1
    names = ", ".join(f'"{n}"' for n in row)
    marks = ", ".join("?" * len(row))
    # Only this script's own column names reach the SQL.
    insert = f'INSERT INTO "EpisodeFiles" ({names}) VALUES ({marks})'  # noqa: S608
    file = db.execute(insert, list(row.values())).lastrowid
    db.execute("UPDATE Episodes SET EpisodeFileId = ? WHERE Id = ?", (file, episode))
db.commit()
print("integrity", db.execute("PRAGMA integrity_check").fetchone()[0], "episodes", ids)
db.close()
for suffix in ("", "-wal", "-shm"):
    if os.path.exists(DB + suffix):
        os.chown(DB + suffix, owner.st_uid, owner.st_gid)
