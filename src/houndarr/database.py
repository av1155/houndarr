"""SQLite database connection, schema initialization, and migration helpers."""

from __future__ import annotations

import logging
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import cast

import aiosqlite
from aiosqlitepool import SQLiteConnectionPool
from aiosqlitepool.protocols import Connection as PoolConnection

from houndarr import __version__

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Schema version: bump when adding new migrations
# ---------------------------------------------------------------------------
SCHEMA_VERSION = 24

# v20: per-instance tag-based include / exclude filter for *arr items.
# Column names are baked in here as constants so a future rename never
# retroactively invalidates the v20 ALTER TABLE statements when an older
# database is rebuilt through the migration ladder.
_V20_TAG_FILTER_INCLUDE_COLUMN = "tag_filter_include"
_V20_TAG_FILTER_EXCLUDE_COLUMN = "tag_filter_exclude"

# v21: per-instance missing-pass hot retry window after post-release grace.
# Same version-locking discipline as v20: the column names are pinned here
# so a future rename cannot retroactively break the rebuild ladder.
_V21_HOT_RETRY_WINDOW_COLUMN = "missing_hot_retry_window_hrs"
_V21_HOT_RETRY_INTERVAL_COLUMN = "missing_hot_retry_interval_hrs"

# v22: per-pass tag exclude lists, name-locked like v20 and v21.
_V22_TAG_FILTER_MISSING_EXCLUDE_COLUMN = "tag_filter_missing_exclude"
_V22_TAG_FILTER_CUTOFF_EXCLUDE_COLUMN = "tag_filter_cutoff_exclude"
_V22_TAG_FILTER_UPGRADE_EXCLUDE_COLUMN = "tag_filter_upgrade_exclude"

# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------
# Version-locked DDL constants.  Each rebuild migration references the snapshot
# matching its own schema version so that future renames (e.g. PR #493 rotating
# 'whisparr_episode' to 'whisparr_v2_episode') cannot retroactively invalidate
# the CHECK clauses written by earlier migrations.  Never edit a snapshot once
# its migration has shipped: add a new constant for the migration that performs
# the change instead, and point the _ITEM_TYPES / _INSTANCES_COLUMNS aliases
# below at the latest snapshot for fresh-install DDL.

_INSTANCE_TYPES_V5 = "'sonarr', 'radarr', 'lidarr', 'readarr', 'whisparr'"
_INSTANCE_TYPES_V10 = "'radarr', 'sonarr', 'lidarr', 'readarr', 'whisparr_v2', 'whisparr_v3'"

_ITEM_TYPES_V5 = "'episode', 'movie', 'album', 'book', 'whisparr_episode'"
_ITEM_TYPES_V10 = "'episode', 'movie', 'album', 'book', 'whisparr_episode', 'whisparr_v3_movie'"
# v15 rebuilt cooldowns to enforce search_kind CHECK; the item_type list was
# unchanged, so v15 reuses the v10 snapshot.
_ITEM_TYPES_V15 = _ITEM_TYPES_V10
_ITEM_TYPES_V16 = "'episode', 'movie', 'album', 'book', 'whisparr_v2_episode', 'whisparr_v3_movie'"

# The instances column block at v23.  _migrate_to_v23 rebuilds older tables from
# it and the fresh DDL starts from it, so both carry the same columns, order,
# defaults and CHECK clauses.
_INSTANCES_COLUMNS_V23 = f"""
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    name                 TEXT    NOT NULL,
    type                 TEXT    NOT NULL CHECK(type IN ({_INSTANCE_TYPES_V10})),
    url                  TEXT    NOT NULL,
    encrypted_api_key    TEXT    NOT NULL DEFAULT '',
    missing_enabled      INTEGER NOT NULL DEFAULT 1,
    batch_size           INTEGER NOT NULL DEFAULT 2,
    sleep_interval_mins  INTEGER NOT NULL DEFAULT 30,
    hourly_cap           INTEGER NOT NULL DEFAULT 4,
    cooldown_days        INTEGER NOT NULL DEFAULT 14,
    post_release_grace_hrs INTEGER NOT NULL DEFAULT 6,
    missing_hot_retry_window_hrs INTEGER NOT NULL DEFAULT 0,
    missing_hot_retry_interval_hrs INTEGER NOT NULL DEFAULT 2,
    queue_limit            INTEGER NOT NULL DEFAULT 0,
    cutoff_enabled         INTEGER NOT NULL DEFAULT 0,
    cutoff_batch_size    INTEGER NOT NULL DEFAULT 1,
    cutoff_cooldown_days INTEGER NOT NULL DEFAULT 21,
    cutoff_hourly_cap    INTEGER NOT NULL DEFAULT 1,
    sonarr_search_mode   TEXT    NOT NULL DEFAULT 'episode'
                                CHECK(sonarr_search_mode IN ('episode', 'season_context')),
    lidarr_search_mode   TEXT    NOT NULL DEFAULT 'album'
                                CHECK(lidarr_search_mode IN ('album', 'artist_context')),
    readarr_search_mode  TEXT    NOT NULL DEFAULT 'book'
                                CHECK(readarr_search_mode IN ('book', 'author_context')),
    whisparr_v2_search_mode TEXT NOT NULL DEFAULT 'episode'
                                CHECK(whisparr_v2_search_mode IN ('episode', 'season_context')),
    upgrade_enabled      INTEGER NOT NULL DEFAULT 0,
    upgrade_batch_size   INTEGER NOT NULL DEFAULT 1,
    upgrade_cooldown_days INTEGER NOT NULL DEFAULT 90,
    upgrade_hourly_cap   INTEGER NOT NULL DEFAULT 1,
    upgrade_sonarr_search_mode  TEXT NOT NULL DEFAULT 'episode'
                                CHECK(upgrade_sonarr_search_mode IN ('episode', 'season_context')),
    upgrade_lidarr_search_mode  TEXT NOT NULL DEFAULT 'album'
                                CHECK(upgrade_lidarr_search_mode IN ('album', 'artist_context')),
    upgrade_readarr_search_mode TEXT NOT NULL DEFAULT 'book'
                                CHECK(upgrade_readarr_search_mode IN ('book', 'author_context')),
    upgrade_whisparr_v2_search_mode TEXT NOT NULL DEFAULT 'episode'
                                CHECK(upgrade_whisparr_v2_search_mode
                                      IN ('episode', 'season_context')),
    upgrade_item_offset  INTEGER NOT NULL DEFAULT 0,
    upgrade_series_offset INTEGER NOT NULL DEFAULT 0,
    upgrade_series_window_size INTEGER NOT NULL DEFAULT 5
                                    CHECK(upgrade_series_window_size >= 1
                                          AND upgrade_series_window_size <= 100),
    missing_page_offset  INTEGER NOT NULL DEFAULT 1,
    cutoff_page_offset   INTEGER NOT NULL DEFAULT 1,
    allowed_time_window  TEXT    NOT NULL DEFAULT '',
    search_order         TEXT    NOT NULL DEFAULT 'random'
                                CHECK(search_order IN ('chronological', 'random')),
    monitored_total      INTEGER NOT NULL DEFAULT 0,
    unreleased_count     INTEGER NOT NULL DEFAULT 0,
    snapshot_refreshed_at TEXT   NOT NULL DEFAULT '',
    tag_filter_include   TEXT    NOT NULL DEFAULT '',
    tag_filter_exclude   TEXT    NOT NULL DEFAULT '',
    tag_filter_missing_exclude TEXT NOT NULL DEFAULT '',
    tag_filter_cutoff_exclude  TEXT NOT NULL DEFAULT '',
    tag_filter_upgrade_exclude TEXT NOT NULL DEFAULT '',
    enabled              INTEGER NOT NULL DEFAULT 1,
    created_at           TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at           TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
"""

# Column order of _INSTANCES_COLUMNS_V23; the v23 copy names every column.
_INSTANCES_COLUMN_NAMES_V23 = (
    "id",
    "name",
    "type",
    "url",
    "encrypted_api_key",
    "missing_enabled",
    "batch_size",
    "sleep_interval_mins",
    "hourly_cap",
    "cooldown_days",
    "post_release_grace_hrs",
    "missing_hot_retry_window_hrs",
    "missing_hot_retry_interval_hrs",
    "queue_limit",
    "cutoff_enabled",
    "cutoff_batch_size",
    "cutoff_cooldown_days",
    "cutoff_hourly_cap",
    "sonarr_search_mode",
    "lidarr_search_mode",
    "readarr_search_mode",
    "whisparr_v2_search_mode",
    "upgrade_enabled",
    "upgrade_batch_size",
    "upgrade_cooldown_days",
    "upgrade_hourly_cap",
    "upgrade_sonarr_search_mode",
    "upgrade_lidarr_search_mode",
    "upgrade_readarr_search_mode",
    "upgrade_whisparr_v2_search_mode",
    "upgrade_item_offset",
    "upgrade_series_offset",
    "upgrade_series_window_size",
    "missing_page_offset",
    "cutoff_page_offset",
    "allowed_time_window",
    "search_order",
    "monitored_total",
    "unreleased_count",
    "snapshot_refreshed_at",
    "tag_filter_include",
    "tag_filter_exclude",
    "tag_filter_missing_exclude",
    "tag_filter_cutoff_exclude",
    "tag_filter_upgrade_exclude",
    "enabled",
    "created_at",
    "updated_at",
)

# v24: the cutoff pass's per-app search modes, column name to definition.  The
# v24 ALTERs append them to an existing table, so the fresh DDL lists them last.
_V24_CUTOFF_MODE_COLUMNS = {
    "cutoff_sonarr_search_mode": (
        "TEXT NOT NULL DEFAULT 'episode'"
        " CHECK(cutoff_sonarr_search_mode IN ('episode', 'season_context'))"
    ),
    "cutoff_lidarr_search_mode": (
        "TEXT NOT NULL DEFAULT 'album'"
        " CHECK(cutoff_lidarr_search_mode IN ('album', 'artist_context'))"
    ),
    "cutoff_readarr_search_mode": (
        "TEXT NOT NULL DEFAULT 'book'"
        " CHECK(cutoff_readarr_search_mode IN ('book', 'author_context'))"
    ),
}

_INSTANCES_COLUMNS_V24 = _INSTANCES_COLUMNS_V23.rstrip() + "".join(
    f",\n    {name} {definition}" for name, definition in _V24_CUTOFF_MODE_COLUMNS.items()
)

# Aliases used by _SCHEMA_SQL.  Always point at the most recent snapshot.
_INSTANCES_COLUMNS = _INSTANCES_COLUMNS_V24
_ITEM_TYPES = _ITEM_TYPES_V16

_SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS widget_api_key (
    id           INTEGER PRIMARY KEY CHECK(id = 1),
    hash         TEXT    NOT NULL CHECK(length(hash) = 64 AND hash NOT GLOB '*[^0-9a-f]*'),
    created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_used_at TEXT
);

CREATE TABLE IF NOT EXISTS instances ({_INSTANCES_COLUMNS});

CREATE TABLE IF NOT EXISTS cooldowns (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    item_id     INTEGER NOT NULL,
    item_type   TEXT    NOT NULL CHECK(item_type IN ({_ITEM_TYPES})),
    search_kind TEXT    NOT NULL DEFAULT 'missing'
                        CHECK(search_kind IN ('missing', 'cutoff', 'upgrade')),
    searched_at TEXT    NOT NULL,
    UNIQUE(instance_id, item_id, item_type)
);

CREATE INDEX IF NOT EXISTS idx_cooldowns_lookup
    ON cooldowns(instance_id, item_type, searched_at);

CREATE TABLE IF NOT EXISTS search_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER REFERENCES instances(id) ON DELETE SET NULL,
    item_id     INTEGER,
    item_type   TEXT    CHECK(item_type IN ({_ITEM_TYPES})),
    search_kind TEXT,
    cycle_id    TEXT,
    cycle_trigger TEXT CHECK(cycle_trigger IN ('scheduled', 'run_now', 'system')),
    item_label  TEXT,
    action      TEXT    NOT NULL CHECK(action IN ('searched', 'skipped', 'error', 'info')),
    reason      TEXT,
    message     TEXT,
    timestamp   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_search_log_timestamp
    ON search_log(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_search_log_instance
    ON search_log(instance_id, timestamp DESC);
-- Serves the v14 cooldown back-fill correlated lookup and the cooldown
-- item_label N+1 in services/metrics._COOLDOWNS_SQL.  Without this the
-- back-fill runs O(N*M) against an unindexed search_log and starves the
-- Kubernetes liveness probe on large databases (issue #586).
CREATE INDEX IF NOT EXISTS idx_search_log_lookup
    ON search_log(instance_id, item_id, item_type, timestamp DESC);
-- Covers action-filtered window aggregations (24h SUMs, last-activity
-- ROW_NUMBER) on the dashboard poll path.  The leading instance_id keeps
-- per-instance scans bounded; trailing timestamp lets ORDER BY skip a sort.
CREATE INDEX IF NOT EXISTS idx_search_log_action_time
    ON search_log(instance_id, action, timestamp DESC);
"""


# ---------------------------------------------------------------------------
# Connection helper
# ---------------------------------------------------------------------------

_db_path: str = ""

# Per-path pool registry.  ``_db_path`` is mutated per-test by the ``db``
# fixture in tests/conftest.py and by tests that build their own temp
# databases; a single global pool would bind to the first path and break
# every subsequent test.  Keying on the path lets the same module-level
# state back both the production lifecycle (one path, one pool) and the
# test suite (many paths, many short-lived pools).  A pool stays open
# until close_all_pools() runs.  Every aiosqlite connection runs a
# non-daemon thread the interpreter joins at exit, so one left open keeps
# the process alive.
_pools: dict[str, SQLiteConnectionPool] = {}

# Connections the factory opened that no pool has handed out yet, so
# close_all_pools() can close the ones a pool never registered: aiosqlitepool
# 1.0.0 drops a new connection whose health check is cancelled without
# closing it.  get_db() removes a connection on its first borrow, so the
# sweep never touches one a pool has handed out: two concurrent closes of
# one aiosqlite connection leave the second caller waiting forever.
_unclaimed_connections: weakref.WeakSet[aiosqlite.Connection] = weakref.WeakSet()


def set_db_path(path: str) -> None:
    """Set the database path before the app starts."""
    global _db_path
    _db_path = path


async def _connection_factory() -> aiosqlite.Connection:
    """Open and configure one connection for the active pool.

    Called by aiosqlitepool whenever the pool needs to grow.  The PRAGMAs
    set here apply once per pool member instead of on every borrow, which
    is both faster (no extra round-trips) and safer (a connection cannot
    leave the pool without the configured row factory and FK enforcement).

    Why each PRAGMA matters:

    * ``synchronous=NORMAL`` is corruption-safe in WAL mode and roughly
      2-3x faster than ``FULL``; SQLite's own docs recommend it for WAL.
    * ``temp_store=MEMORY`` keeps temp B-trees (used by the dashboard's
      window-function aggregations) in RAM instead of spilling to /tmp.
    * ``cache_size=-20000`` is 20 MB per connection (negative = KB).
      Default 2 MB starves the page cache for the 280 k-row aggregation
      queries on the dashboard hot path.
    * ``mmap_size=134217728`` (128 MB) maps the DB file into the process
      address space; cold reads become memcpy instead of pread().
    * ``journal_size_limit=67108864`` (64 MB) caps WAL growth even if a
      reader stalls; defends against a runaway WAL on long-lived pods.
    * ``foreign_keys=ON`` enforces the FKs declared on cooldowns and
      search_log; SQLite defaults to OFF on every fresh connection.
    * ``busy_timeout=5000`` waits 5 s before raising SQLITE_BUSY, so
      transient writer contention does not produce user-visible errors.
    """
    conn = await aiosqlite.connect(_db_path)
    try:
        conn.row_factory = aiosqlite.Row
        # journal_mode=WAL must precede synchronous=NORMAL: NORMAL is only
        # corruption-safe in WAL mode (per sqlite.org/pragma.html#pragma_synchronous).
        # The pragma is file-level and idempotent, so it is a no-op fetch on
        # every pool member after the first.
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA synchronous=NORMAL")
        await conn.execute("PRAGMA temp_store=MEMORY")
        await conn.execute("PRAGMA cache_size=-20000")
        await conn.execute("PRAGMA mmap_size=134217728")
        await conn.execute("PRAGMA journal_size_limit=67108864")
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.execute("PRAGMA busy_timeout=5000")
    except BaseException:
        # The pool never sees this connection, so only this close stops its
        # thread; a file that is not SQLite fails at the first PRAGMA.
        with suppress(Exception):
            await conn.close()
        raise
    _unclaimed_connections.add(conn)
    return conn


def _get_or_create_pool() -> SQLiteConnectionPool:
    """Return the pool for the active ``_db_path``, creating it on first use.

    Lazy initialisation keeps the production lifecycle simple (the first
    ``get_db()`` call after ``set_db_path`` builds the pool) and lets test
    fixtures swap in a new path without touching pool plumbing.
    """
    pool = _pools.get(_db_path)
    if pool is None:
        # ``pool_size=10`` budgets two connections per concurrent dashboard
        # request: the route's outer connection holds the instance fetch +
        # cooldown gather, and ``_gather_dashboard_aggregates`` borrows a
        # second connection on cache miss to run the four aggregations.  At
        # the default 5 a thundering-herd cold start with 5 simultaneous
        # tabs could saturate the pool and queue clients on
        # ``acquisition_timeout=30s`` (audit finding from the #586 review).
        # 10 leaves comfortable headroom for the supervisor's parallel
        # instance loops without materially increasing memory cost (each
        # SQLite connection holds ~20 MB of page cache via the configured
        # cache_size pragma).
        # Cast scopes the Coroutine-vs-Awaitable variance flex to one line
        # at the library boundary; aiosqlite.Connection structurally
        # satisfies aiosqlitepool's Connection Protocol.
        factory = cast("Callable[[], Awaitable[PoolConnection]]", _connection_factory)
        pool = SQLiteConnectionPool(factory, pool_size=10)
        _pools[_db_path] = pool
    return pool


async def close_all_pools() -> None:
    """Close every per-path pool, then any connection no pool handed out.

    The process can only exit, and the database files can only be deleted,
    once this has closed every connection.  The loop also closes a pool that
    a concurrent ``get_db()`` opens before the last pool has closed.
    ``get_db()`` still works after the call and opens a new pool.
    """
    while _pools:
        _, pool = _pools.popitem()
        try:
            await pool.close()
        except Exception:
            logger.exception("Error closing SQLite connection pool")
    while True:
        try:
            conn = _unclaimed_connections.pop()
        except KeyError:
            break
        try:
            await conn.close()
        except Exception:
            logger.exception("Error closing SQLite connection")


async def close_database() -> None:
    """Close every pool as the process ends, and leave all changes in the database file.

    SQLite moves them there from the -wal file when the last connection
    closes.  A pool closes all of its connections at once, and each can take
    another one for the last.  A factory reset calls close_all_pools()
    instead: a request served during this extra step would open a new pool
    on the files the reset deletes next.
    """
    await close_all_pools()
    if not Path(f"{_db_path}-wal").exists():
        return
    try:
        # mode=rw: a database deleted meanwhile must not come back empty.
        uri = f"{Path(_db_path).absolute().as_uri()}?mode=rw"
        async with aiosqlite.connect(uri, uri=True) as conn:
            await conn.execute("PRAGMA wal_checkpoint")
    except Exception:
        logger.exception("Error moving the last changes into the database file")


@asynccontextmanager
async def get_db() -> AsyncIterator[aiosqlite.Connection]:
    """Borrow a pooled connection with the configured PRAGMAs applied.

    The pool is keyed on the active ``_db_path``, so production reuses
    long-lived hot-cache connections and tests get a fresh pool per
    temporary database file.  The yielded connection is returned to the
    pool when the context exits; callers are responsible for committing
    or rolling back, exactly as before.
    """
    pool = _get_or_create_pool()
    async with pool.connection() as db:
        # The pool re-types the connection as its structural Protocol; the
        # underlying object is the aiosqlite.Connection from the factory.
        conn = cast("aiosqlite.Connection", db)
        _unclaimed_connections.discard(conn)
        yield conn


# ---------------------------------------------------------------------------
# Schema initialization
# ---------------------------------------------------------------------------


async def init_db_schema() -> None:
    """Apply the fresh-install DDL so the core tables exist.

    Split out from :func:`init_db` so the lifespan can run
    :func:`~houndarr.repositories.search_log.purge_old_logs` between the
    schema DDL and the migration sweep on upgrade boots.  Trimming the log
    first keeps the v14 cooldown back-fill from grinding through 30+ days
    of unused rows on Kubernetes deployments where the liveness probe
    would otherwise kill the pod (issue #586).
    """
    async with get_db() as db:
        # WAL is set in :func:`_connection_factory`, so the connection
        # this borrows from the pool is already in WAL mode by the time
        # the DDL writes start.
        await db.executescript(_SCHEMA_SQL)
        await db.commit()


async def init_db_migrations() -> None:
    """Advance the schema to the current ``SCHEMA_VERSION`` and re-heal."""
    async with get_db() as db:
        try:
            await _init_db_migrations(db)
        finally:
            # A rebuild migration that ran inside an open transaction turned
            # foreign_keys off and its own PRAGMA foreign_keys=ON was a no-op
            # there.  This connection goes back to the pool, so end any
            # transaction and turn enforcement back on whatever happened.
            if db.in_transaction:
                await db.rollback()
            await db.execute("PRAGMA foreign_keys=ON")


async def _init_db_migrations(db: aiosqlite.Connection) -> None:
    async with db.execute("SELECT value FROM settings WHERE key = 'schema_version'") as cur:
        row = await cur.fetchone()

    if row is None:
        await db.execute(
            "INSERT INTO settings (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        # Without it, the second boot's self-heal applies the frozen v23
        # bounds to values a later release may allow.
        await db.execute(_V23_RESET_MARKER_SQL)
        # A new install has no older release to show the changes from.
        await db.execute(
            "INSERT INTO settings (key, value) VALUES ('changelog_last_seen_version', ?)"
            " ON CONFLICT(key) DO NOTHING",
            (__version__,),
        )
        await _ensure_v3_indexes(db)
        await db.commit()
        logger.info("Database initialized at schema version %d", SCHEMA_VERSION)
        return

    current = int(row["value"])
    if current < SCHEMA_VERSION:
        await _run_migrations(db, current)
    # Self-heal: re-apply every idempotent migration so that a corrupted
    # state (version bumped but columns or CHECK clauses missing) is
    # repaired automatically.  Each one guards on the column it adds or on
    # the CHECK text in sqlite_master, so this is a no-op on a healthy
    # database.
    await _migrate_to_v9(db)
    await _migrate_to_v10(db)
    await _migrate_to_v11(db)
    await _migrate_to_v12(db)
    await _migrate_to_v13(db)
    await _migrate_to_v14(db)
    await _migrate_to_v15(db)
    await _migrate_to_v16(db)
    await _migrate_to_v17(db)
    await _migrate_to_v18(db)
    await _migrate_to_v19(db)
    await _migrate_to_v20(db)
    await _migrate_to_v21(db)
    await _migrate_to_v22(db)
    # Only here, never in _run_migrations: the v23 rebuild copies every
    # v23 column by name, and only this pass guarantees they all exist on
    # a database stamped ahead of its columns.
    await _migrate_to_v23(db)
    # Only here as well: the v23 rebuild would drop columns it does not know.
    await _migrate_to_v24(db)
    await _ensure_v3_indexes(db)
    # PRAGMA optimize keeps the planner's sqlite_stat1 entries fresh as
    # search_log grows.  Cheap on healthy DBs, prevents silent index
    # regressions after large back-fills (issue #586).
    await db.execute("PRAGMA optimize")
    await db.commit()


async def init_db() -> None:
    """Compatibility shim: schema DDL then migrations, in order.

    Call sites that don't need to interleave a step between the two
    (tests, scripts, marketing seeders) can keep calling :func:`init_db`
    unchanged.  The lifespan in :mod:`houndarr.app` calls
    :func:`init_db_schema` and :func:`init_db_migrations` separately so
    log retention can run in between.
    """
    await init_db_schema()
    await init_db_migrations()


async def _run_migrations(db: aiosqlite.Connection, from_version: int) -> None:
    """Apply incremental migrations from from_version to SCHEMA_VERSION."""
    if from_version < 2:
        await _migrate_to_v2(db)
    if from_version < 3:
        await _migrate_to_v3(db)
    if from_version < 4:
        await _migrate_to_v4(db)
    if from_version < 5:
        await _migrate_to_v5(db)
    if from_version < 6:
        await _migrate_to_v6(db)
    if from_version < 7:
        await _migrate_to_v7(db)
    if from_version < 8:
        await _migrate_to_v8(db)
    if from_version < 9:
        await _migrate_to_v9(db)
    if from_version < 10:
        await _migrate_to_v10(db)
    if from_version < 11:
        await _migrate_to_v11(db)
    if from_version < 12:
        await _migrate_to_v12(db)
    if from_version < 13:
        await _migrate_to_v13(db)
    if from_version < 14:
        await _migrate_to_v14(db)
    if from_version < 15:
        await _migrate_to_v15(db)
    if from_version < 16:
        await _migrate_to_v16(db)
    if from_version < 17:
        await _migrate_to_v17(db)
    if from_version < 18:
        await _migrate_to_v18(db)
    if from_version < 19:
        await _migrate_to_v19(db)
    if from_version < 20:
        await _migrate_to_v20(db)
    if from_version < 21:
        await _migrate_to_v21(db)
    if from_version < 22:
        await _migrate_to_v22(db)
    # v23 and v24 run from the self-heal pass in init_db_migrations instead.

    logger.info("Migrated database from schema version %d to %d", from_version, SCHEMA_VERSION)
    await db.execute(
        "UPDATE settings SET value = ? WHERE key = 'schema_version'",
        (str(SCHEMA_VERSION),),
    )
    await db.commit()


async def _migrate_to_v2(db: aiosqlite.Connection) -> None:
    """Add v2 columns for richer logs and cutoff-specific throttling."""
    if not await _column_exists(db, "search_log", "search_kind"):
        await db.execute("ALTER TABLE search_log ADD COLUMN search_kind TEXT")

    if not await _column_exists(db, "search_log", "item_label"):
        await db.execute("ALTER TABLE search_log ADD COLUMN item_label TEXT")

    if not await _column_exists(db, "instances", "cutoff_cooldown_days"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN cutoff_cooldown_days INTEGER NOT NULL DEFAULT 21"
        )

    if not await _column_exists(db, "instances", "cutoff_hourly_cap"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN cutoff_hourly_cap INTEGER NOT NULL DEFAULT 1"
        )


async def _migrate_to_v3(db: aiosqlite.Connection) -> None:
    """Add v3 columns for cycle and trigger log context."""
    if not await _column_exists(db, "search_log", "cycle_id"):
        await db.execute("ALTER TABLE search_log ADD COLUMN cycle_id TEXT")

    if not await _column_exists(db, "search_log", "cycle_trigger"):
        await db.execute("ALTER TABLE search_log ADD COLUMN cycle_trigger TEXT")


async def _migrate_to_v4(db: aiosqlite.Connection) -> None:
    """Add v4 column for Sonarr missing-search strategy mode."""
    if not await _column_exists(db, "instances", "sonarr_search_mode"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN sonarr_search_mode TEXT NOT NULL DEFAULT 'episode'"
        )


async def _migrate_to_v5(db: aiosqlite.Connection) -> None:
    """Expand CHECK constraints for multi-app support and add per-app search mode columns.

    SQLite cannot ALTER CHECK constraints, so affected tables are recreated.
    Foreign keys are temporarily disabled to prevent CASCADE deletes when
    the parent ``instances`` table is dropped and recreated.
    New columns (lidarr/readarr/whisparr search modes) are added afterwards
    via ALTER TABLE since they have defaults.
    """
    # Flush any pending transaction first.  PRAGMA foreign_keys is a no-op
    # inside an open transaction (per SQLite docs), and earlier migrations
    # may have left one open via DML statements.  Without this commit, FK
    # enforcement stays ON and the DROP TABLE instances below would CASCADE
    # delete every cooldowns row.
    await db.commit()
    # Disable FK enforcement during table recreation to prevent CASCADE deletes
    await db.execute("PRAGMA foreign_keys=OFF")

    # -- 1) Recreate instances with expanded type CHECK ----------------------
    # Use the v5 snapshot of the instance-type list so this rebuild stays
    # correct after a later migration changes the list.
    await db.execute(  # nosem
        f"""
        CREATE TABLE instances_new (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            name                 TEXT    NOT NULL,
            type                 TEXT    NOT NULL CHECK(type IN ({_INSTANCE_TYPES_V5})),
            url                  TEXT    NOT NULL,
            encrypted_api_key    TEXT    NOT NULL DEFAULT '',
            batch_size           INTEGER NOT NULL DEFAULT 2,
            sleep_interval_mins  INTEGER NOT NULL DEFAULT 30,
            hourly_cap           INTEGER NOT NULL DEFAULT 4,
            cooldown_days        INTEGER NOT NULL DEFAULT 14,
            unreleased_delay_hrs INTEGER NOT NULL DEFAULT 36,
            cutoff_enabled       INTEGER NOT NULL DEFAULT 0,
            cutoff_batch_size    INTEGER NOT NULL DEFAULT 1,
            cutoff_cooldown_days INTEGER NOT NULL DEFAULT 21,
            cutoff_hourly_cap    INTEGER NOT NULL DEFAULT 1,
            sonarr_search_mode   TEXT    NOT NULL DEFAULT 'episode'
                                        CHECK(sonarr_search_mode IN ('episode', 'season_context')),
            enabled              INTEGER NOT NULL DEFAULT 1,
            created_at           TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            updated_at           TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """
    )
    await db.execute(
        """
        INSERT INTO instances_new (
            id, name, type, url, encrypted_api_key,
            batch_size, sleep_interval_mins, hourly_cap, cooldown_days,
            unreleased_delay_hrs, cutoff_enabled, cutoff_batch_size,
            cutoff_cooldown_days, cutoff_hourly_cap, sonarr_search_mode,
            enabled, created_at, updated_at
        )
        SELECT
            id, name, type, url, encrypted_api_key,
            batch_size, sleep_interval_mins, hourly_cap, cooldown_days,
            unreleased_delay_hrs, cutoff_enabled, cutoff_batch_size,
            cutoff_cooldown_days, cutoff_hourly_cap, sonarr_search_mode,
            enabled, created_at, updated_at
        FROM instances
        """
    )
    await db.execute("DROP TABLE instances")
    await db.execute("ALTER TABLE instances_new RENAME TO instances")

    # -- 2) Recreate cooldowns with expanded item_type CHECK -----------------
    # v5 snapshot still allows 'whisparr_episode'; the rename to
    # 'whisparr_v2_episode' belongs to v16, not here.
    await db.execute(  # nosem
        f"""
        CREATE TABLE cooldowns_new (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
            item_id     INTEGER NOT NULL,
            item_type   TEXT    NOT NULL CHECK(item_type IN ({_ITEM_TYPES_V5})),
            searched_at TEXT    NOT NULL,
            UNIQUE(instance_id, item_id, item_type)
        )
        """
    )
    await db.execute(
        """
        INSERT INTO cooldowns_new (id, instance_id, item_id, item_type, searched_at)
        SELECT id, instance_id, item_id, item_type, searched_at
        FROM cooldowns
        """
    )
    await db.execute("DROP TABLE cooldowns")
    await db.execute("ALTER TABLE cooldowns_new RENAME TO cooldowns")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_cooldowns_lookup "
        "ON cooldowns(instance_id, item_type, searched_at)"
    )

    # -- 3) Recreate search_log with expanded item_type CHECK ----------------
    await db.execute(  # nosem
        f"""
        CREATE TABLE search_log_new (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            instance_id INTEGER REFERENCES instances(id) ON DELETE SET NULL,
            item_id     INTEGER,
            item_type   TEXT    CHECK(item_type IN ({_ITEM_TYPES_V5})),
            search_kind TEXT,
            cycle_id    TEXT,
            cycle_trigger TEXT CHECK(cycle_trigger IN ('scheduled', 'run_now', 'system')),
            item_label  TEXT,
            action      TEXT    NOT NULL CHECK(action IN ('searched', 'skipped', 'error', 'info')),
            reason      TEXT,
            message     TEXT,
            timestamp   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """
    )
    await db.execute(
        """
        INSERT INTO search_log_new (
            id, instance_id, item_id, item_type, search_kind,
            cycle_id, cycle_trigger, item_label, action, reason, message, timestamp
        )
        SELECT
            id, instance_id, item_id, item_type,
            search_kind, cycle_id, cycle_trigger, item_label, action, reason, message, timestamp
        FROM search_log
        """
    )
    await db.execute("DROP TABLE search_log")
    await db.execute("ALTER TABLE search_log_new RENAME TO search_log")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_search_log_timestamp ON search_log(timestamp DESC)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_search_log_instance "
        "ON search_log(instance_id, timestamp DESC)"
    )

    # -- 4) Add new per-app search mode columns via ALTER TABLE --------------
    if not await _column_exists(db, "instances", "lidarr_search_mode"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN lidarr_search_mode TEXT NOT NULL DEFAULT 'album'"
        )
    if not await _column_exists(db, "instances", "readarr_search_mode"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN readarr_search_mode TEXT NOT NULL DEFAULT 'book'"
        )
    if not await _column_exists(db, "instances", "whisparr_search_mode"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN whisparr_search_mode TEXT NOT NULL DEFAULT 'episode'"
        )

    # Re-enable FK enforcement after table recreation
    await db.execute("PRAGMA foreign_keys=ON")


async def _migrate_to_v6(db: aiosqlite.Connection) -> None:
    """Rename ``unreleased_delay_hrs`` to ``post_release_grace_hrs``.

    The old 36-hour default is migrated to the new 6-hour default for
    instances that were never customised.  Instances with a user-set value
    (anything other than 36) keep their existing value.

    SQLite does not support ``RENAME COLUMN`` with default changes, so the
    migration adds the new column, copies values, and drops the old column
    via table recreation.
    """
    if not await _column_exists(db, "instances", "unreleased_delay_hrs"):
        # Already migrated (e.g. fresh DB created at schema version 6).
        return

    # Add the new column
    await db.execute(
        "ALTER TABLE instances ADD COLUMN post_release_grace_hrs INTEGER NOT NULL DEFAULT 6"
    )

    # Copy existing values: 36 → 6 (old default → new default), others as-is
    await db.execute(
        """
        UPDATE instances
        SET post_release_grace_hrs = CASE
            WHEN unreleased_delay_hrs = 36 THEN 6
            ELSE unreleased_delay_hrs
        END
        """
    )

    # Drop the old column.  SQLite 3.35+ supports DROP COLUMN directly.
    # For older SQLite (pre-3.35), table recreation is needed, but Python
    # 3.12 ships with SQLite ≥3.40, so DROP COLUMN is safe.
    await db.execute("ALTER TABLE instances DROP COLUMN unreleased_delay_hrs")


async def _migrate_to_v7(db: aiosqlite.Connection) -> None:
    """Add ``queue_limit`` column for download-queue backpressure.

    Default is 0 (disabled; no backpressure check).  When set to a positive
    value, the search loop skips cycles while the *arr download queue exceeds
    the configured threshold.
    """
    if not await _column_exists(db, "instances", "queue_limit"):
        await db.execute("ALTER TABLE instances ADD COLUMN queue_limit INTEGER NOT NULL DEFAULT 0")


async def _migrate_to_v8(db: aiosqlite.Connection) -> None:
    """Add upgrade search columns for the opt-in third search pass.

    Ten new columns on ``instances``: four rate controls, four per-app search
    modes (dedicated to the upgrade pass), and two offset-tracking columns.
    All have NOT NULL DEFAULT so the ALTER TABLE is safe for existing rows.
    """
    # Rate controls
    if not await _column_exists(db, "instances", "upgrade_enabled"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_enabled INTEGER NOT NULL DEFAULT 0"
        )
    if not await _column_exists(db, "instances", "upgrade_batch_size"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_batch_size INTEGER NOT NULL DEFAULT 1"
        )
    if not await _column_exists(db, "instances", "upgrade_cooldown_days"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_cooldown_days INTEGER NOT NULL DEFAULT 90"
        )
    if not await _column_exists(db, "instances", "upgrade_hourly_cap"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_hourly_cap INTEGER NOT NULL DEFAULT 1"
        )

    # Per-app search modes (dedicated to upgrade pass)
    if not await _column_exists(db, "instances", "upgrade_sonarr_search_mode"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_sonarr_search_mode"
            " TEXT NOT NULL DEFAULT 'episode'"
        )
    if not await _column_exists(db, "instances", "upgrade_lidarr_search_mode"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_lidarr_search_mode"
            " TEXT NOT NULL DEFAULT 'album'"
        )
    if not await _column_exists(db, "instances", "upgrade_readarr_search_mode"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_readarr_search_mode"
            " TEXT NOT NULL DEFAULT 'book'"
        )
    if not await _column_exists(db, "instances", "upgrade_whisparr_search_mode"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_whisparr_search_mode"
            " TEXT NOT NULL DEFAULT 'episode'"
        )

    # Offset tracking (operational state, not user-configurable)
    if not await _column_exists(db, "instances", "upgrade_item_offset"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_item_offset INTEGER NOT NULL DEFAULT 0"
        )
    if not await _column_exists(db, "instances", "upgrade_series_offset"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_series_offset INTEGER NOT NULL DEFAULT 0"
        )


async def _migrate_to_v9(db: aiosqlite.Connection) -> None:
    """Add page-offset tracking for missing and cutoff passes."""
    if not await _column_exists(db, "instances", "missing_page_offset"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN missing_page_offset INTEGER NOT NULL DEFAULT 1"
        )
    if not await _column_exists(db, "instances", "cutoff_page_offset"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN cutoff_page_offset INTEGER NOT NULL DEFAULT 1"
        )


async def _migrate_to_v10(db: aiosqlite.Connection) -> None:
    """Rename ``whisparr`` instance type to ``whisparr_v2`` and expand CHECK constraints.

    Whisparr v2 (Sonarr-based) and v3 (Radarr-based) are separate applications.
    Existing ``whisparr`` instances become ``whisparr_v2``; the new
    ``whisparr_v3`` type is added alongside it.

    SQLite cannot ALTER CHECK constraints, so affected tables are recreated.
    On a healthy database where the CHECK already includes ``whisparr_v3``,
    this is a no-op (detected via the DDL stored in ``sqlite_master``).

    Self-heal note: when this runs after :func:`_migrate_to_v16` (which
    happens during the self-heal pass on a corrupted v10 database), the
    ``whisparr_search_mode`` column has already been renamed to
    ``whisparr_v2_search_mode``.  The two column-name branches below
    select whichever name currently exists so the rebuild succeeds in
    both orders.
    """
    # Guard: skip the expensive table recreation if the migration was already
    # applied.  Querying sqlite_master for the CREATE TABLE DDL is the
    # cheapest reliable way to detect whether the CHECK constraint has been
    # expanded, because SQLite stores the original DDL verbatim.
    async with db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='instances'"
    ) as cur:
        row = await cur.fetchone()
    if row and "whisparr_v3" in (row[0] or ""):
        return

    # Detect whether v16 has already renamed the columns.  In incremental
    # migrations from a real v10 database this is False and the rebuild uses
    # the original column names.  In the self-heal path on a corrupted v10
    # database, _run_migrations applies v11..v16 first, the column rename
    # in v16 has run, and the rebuild must use the new names.
    v16_already_applied = await _column_exists(db, "instances", "whisparr_v2_search_mode")
    new_col = "whisparr_v2_search_mode" if v16_already_applied else "whisparr_search_mode"
    new_upgrade_col = (
        "upgrade_whisparr_v2_search_mode" if v16_already_applied else "upgrade_whisparr_search_mode"
    )

    # Flush any pending transaction so PRAGMA foreign_keys=OFF actually takes
    # effect.  Without this, v6's UPDATE keeps a transaction open through
    # v7..v9, the PRAGMA below silently no-ops, and the DROP TABLE instances
    # CASCADE-wipes every cooldowns row.
    await db.commit()
    await db.execute("PRAGMA foreign_keys=OFF")

    # Guard: clean up any leftover temp tables from a partial previous run.
    await db.execute("DROP TABLE IF EXISTS instances_new")
    await db.execute("DROP TABLE IF EXISTS cooldowns_new")
    await db.execute("DROP TABLE IF EXISTS search_log_new")

    # -- 1) Recreate instances with expanded type CHECK + rename whisparr ------
    # The v10 instance-type snapshot locks the CHECK clause to what this
    # migration introduced; later renames live in their own migrations.
    await db.execute(  # nosem
        f"""
        CREATE TABLE instances_new (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            name                 TEXT    NOT NULL,
            type                 TEXT    NOT NULL CHECK(type IN ({_INSTANCE_TYPES_V10})),
            url                  TEXT    NOT NULL,
            encrypted_api_key    TEXT    NOT NULL DEFAULT '',
            batch_size           INTEGER NOT NULL DEFAULT 2,
            sleep_interval_mins  INTEGER NOT NULL DEFAULT 30,
            hourly_cap           INTEGER NOT NULL DEFAULT 4,
            cooldown_days        INTEGER NOT NULL DEFAULT 14,
            post_release_grace_hrs INTEGER NOT NULL DEFAULT 6,
            queue_limit            INTEGER NOT NULL DEFAULT 0,
            cutoff_enabled         INTEGER NOT NULL DEFAULT 0,
            cutoff_batch_size    INTEGER NOT NULL DEFAULT 1,
            cutoff_cooldown_days INTEGER NOT NULL DEFAULT 21,
            cutoff_hourly_cap    INTEGER NOT NULL DEFAULT 1,
            sonarr_search_mode   TEXT    NOT NULL DEFAULT 'episode'
                                        CHECK(sonarr_search_mode IN ('episode', 'season_context')),
            lidarr_search_mode   TEXT    NOT NULL DEFAULT 'album'
                                        CHECK(lidarr_search_mode IN ('album', 'artist_context')),
            readarr_search_mode  TEXT    NOT NULL DEFAULT 'book'
                                        CHECK(readarr_search_mode IN ('book', 'author_context')),
            {new_col} TEXT    NOT NULL DEFAULT 'episode'
                                 CHECK({new_col}
                                       IN ('episode', 'season_context')),
            upgrade_enabled      INTEGER NOT NULL DEFAULT 0,
            upgrade_batch_size   INTEGER NOT NULL DEFAULT 1,
            upgrade_cooldown_days INTEGER NOT NULL DEFAULT 90,
            upgrade_hourly_cap   INTEGER NOT NULL DEFAULT 1,
            upgrade_sonarr_search_mode  TEXT NOT NULL DEFAULT 'episode'
                                        CHECK(upgrade_sonarr_search_mode
                                              IN ('episode', 'season_context')),
            upgrade_lidarr_search_mode  TEXT NOT NULL DEFAULT 'album'
                                        CHECK(upgrade_lidarr_search_mode
                                              IN ('album', 'artist_context')),
            upgrade_readarr_search_mode TEXT NOT NULL DEFAULT 'book'
                                        CHECK(upgrade_readarr_search_mode
                                              IN ('book', 'author_context')),
            {new_upgrade_col} TEXT NOT NULL DEFAULT 'episode'
                                        CHECK({new_upgrade_col}
                                              IN ('episode', 'season_context')),
            upgrade_item_offset  INTEGER NOT NULL DEFAULT 0,
            upgrade_series_offset INTEGER NOT NULL DEFAULT 0,
            missing_page_offset  INTEGER NOT NULL DEFAULT 1,
            cutoff_page_offset   INTEGER NOT NULL DEFAULT 1,
            enabled              INTEGER NOT NULL DEFAULT 1,
            created_at           TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            updated_at           TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """  # nosec
    )
    await db.execute(  # nosem
        f"""
        INSERT INTO instances_new
        SELECT id, name,
               CASE WHEN type='whisparr' THEN 'whisparr_v2' ELSE type END,
               url, encrypted_api_key,
               batch_size, sleep_interval_mins, hourly_cap, cooldown_days,
               post_release_grace_hrs, queue_limit, cutoff_enabled,
               cutoff_batch_size, cutoff_cooldown_days, cutoff_hourly_cap,
               sonarr_search_mode, lidarr_search_mode, readarr_search_mode,
               {new_col},
               upgrade_enabled, upgrade_batch_size, upgrade_cooldown_days,
               upgrade_hourly_cap,
               upgrade_sonarr_search_mode, upgrade_lidarr_search_mode,
               upgrade_readarr_search_mode, {new_upgrade_col},
               upgrade_item_offset, upgrade_series_offset,
               missing_page_offset, cutoff_page_offset,
               enabled, created_at, updated_at
        FROM instances
        """,  # noqa: S608  # nosec
    )
    await db.execute("DROP TABLE instances")
    await db.execute("ALTER TABLE instances_new RENAME TO instances")

    # -- 2) Recreate cooldowns with expanded item_type CHECK -------------------
    # v10 snapshot still allows 'whisparr_episode'; v16 is the migration that
    # renames it.  Keeping that responsibility in one place keeps each
    # migration's intent clear.
    await db.execute(  # nosem
        f"""
        CREATE TABLE cooldowns_new (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
            item_id     INTEGER NOT NULL,
            item_type   TEXT    NOT NULL CHECK(item_type IN ({_ITEM_TYPES_V10})),
            searched_at TEXT    NOT NULL,
            UNIQUE(instance_id, item_id, item_type)
        )
        """
    )
    await db.execute(
        """
        INSERT INTO cooldowns_new (id, instance_id, item_id, item_type, searched_at)
        SELECT id, instance_id, item_id, item_type, searched_at
        FROM cooldowns
        """
    )
    await db.execute("DROP TABLE cooldowns")
    await db.execute("ALTER TABLE cooldowns_new RENAME TO cooldowns")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_cooldowns_lookup"
        " ON cooldowns(instance_id, item_type, searched_at)"
    )

    # -- 3) Recreate search_log with expanded item_type CHECK ------------------
    await db.execute(  # nosem
        f"""
        CREATE TABLE search_log_new (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            instance_id INTEGER REFERENCES instances(id) ON DELETE SET NULL,
            item_id     INTEGER,
            item_type   TEXT    CHECK(item_type IN ({_ITEM_TYPES_V10})),
            search_kind TEXT,
            cycle_id    TEXT,
            cycle_trigger TEXT CHECK(cycle_trigger IN ('scheduled', 'run_now', 'system')),
            item_label  TEXT,
            action      TEXT    NOT NULL CHECK(action IN ('searched', 'skipped', 'error', 'info')),
            reason      TEXT,
            message     TEXT,
            timestamp   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """
    )
    await db.execute(
        """
        INSERT INTO search_log_new (
            id, instance_id, item_id, item_type, search_kind,
            cycle_id, cycle_trigger, item_label, action,
            reason, message, timestamp
        )
        SELECT
            id, instance_id, item_id, item_type,
            search_kind, cycle_id, cycle_trigger, item_label, action,
            reason, message, timestamp
        FROM search_log
        """
    )
    await db.execute("DROP TABLE search_log")
    await db.execute("ALTER TABLE search_log_new RENAME TO search_log")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_search_log_timestamp ON search_log(timestamp DESC)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_search_log_instance"
        " ON search_log(instance_id, timestamp DESC)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_search_log_cycle ON search_log(cycle_id, timestamp DESC)"
    )

    await db.execute("PRAGMA foreign_keys=ON")


async def _migrate_to_v11(db: aiosqlite.Connection) -> None:
    """Add ``allowed_time_window`` column for per-instance search schedules.

    Default is the empty string (always allowed; no gate).  When set to a
    non-empty spec like ``"09:00-23:00"`` or ``"09:00-12:00,18:00-22:00"``,
    the search loop skips scheduled cycles that fall outside the window.
    """
    if not await _column_exists(db, "instances", "allowed_time_window"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN allowed_time_window TEXT NOT NULL DEFAULT ''"
        )


async def _migrate_to_v12(db: aiosqlite.Connection) -> None:
    """Add ``search_order`` column for per-instance random search ordering.

    Fresh installs default to ``'random'`` (see ``_SCHEMA_SQL``); the
    migration keeps existing rows on ``'chronological'`` so upgrades do not
    silently change behaviour for instances that have been running for
    months.  New instances added via the UI always get the ``config.py``
    default (currently ``'random'``).  The ALTER below left out the CHECK
    clause ``_SCHEMA_SQL`` carries, so databases migrated through here
    accepted any string until :func:`_migrate_to_v23` rebuilt the table.
    """
    if not await _column_exists(db, "instances", "search_order"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN search_order TEXT NOT NULL DEFAULT 'chronological'"
        )


async def _migrate_to_v13(db: aiosqlite.Connection) -> None:
    """Add per-instance snapshot columns used by the redesigned dashboard.

    ``monitored_total`` and ``unreleased_count`` are populated by the
    supervisor's ``refresh_instance_snapshots`` task via each arr's
    ``/wanted/*?pageSize=1`` probes (or Whisparr v3's cached ``/movie``
    filter).  ``snapshot_refreshed_at`` records when the values were
    last written so stale snapshots are visible on the Settings page.
    """
    if not await _column_exists(db, "instances", "monitored_total"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN monitored_total INTEGER NOT NULL DEFAULT 0"
        )
    if not await _column_exists(db, "instances", "unreleased_count"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN unreleased_count INTEGER NOT NULL DEFAULT 0"
        )
    if not await _column_exists(db, "instances", "snapshot_refreshed_at"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN snapshot_refreshed_at TEXT NOT NULL DEFAULT ''"
        )


async def _migrate_to_v14(db: aiosqlite.Connection) -> None:
    """Stamp ``search_kind`` on cooldown rows at insert time.

    Previously ``cooldown_breakdown`` was derived at read time by joining
    every cooldown row to its most-recent ``search_log`` row and reading
    ``search_kind`` off that.  Two fragilities fall out of this: the
    classification flips whenever a later search kind is logged for the
    same item, and it quietly defaults to ``"missing"`` if the log row
    is absent (e.g. retention pruned it, or a migration truncated the
    table).  Also a correlated subquery per cooldown row per
    ``/api/status`` poll.

    Stamp the kind on the row itself at INSERT time so the cooldowns
    table carries its own classification.  Backfill existing rows from
    the newest ``searched`` log entry per item, defaulting to
    ``"missing"`` when no log match exists (preserving current read
    behaviour for pre-migration data).  A nullable-then-default dance
    is unnecessary because the column has a ``NOT NULL DEFAULT
    'missing'`` literal: rows added before backfill simply carry the
    default, which matches what the old read-path returned anyway.

    The ``(instance_id, item_id, item_type)`` UNIQUE constraint stays
    as-is: cooldowns are about pacing indexer requests per item, not
    per pass, so one row per item-per-instance is correct.  The
    stamped ``search_kind`` is the kind of the MOST RECENT search that
    updated that row, which is what the reconciliation path matches
    against the *arr's per-pass wanted sets.
    """
    if not await _column_exists(db, "cooldowns", "search_kind"):
        await db.execute(
            "ALTER TABLE cooldowns ADD COLUMN search_kind TEXT NOT NULL DEFAULT 'missing'"
        )
    # Materialise idx_search_log_lookup before the UPDATE so the correlated
    # subquery hits an index instead of full-scanning search_log per cooldown
    # row.  Without this the back-fill is O(N_cooldowns * N_search_log) and
    # blocks the lifespan past any reasonable Kubernetes liveness budget on
    # 30+-day databases (issue #586).
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_search_log_lookup "
        "ON search_log(instance_id, item_id, item_type, timestamp DESC)"
    )
    # Skip the back-fill if a previous boot already ran it to completion.
    # The marker lives in ``settings`` so the gate persists across upgrades
    # without a second schema bump; the row is created below right after
    # the UPDATE commits, so a crash mid-back-fill leaves the marker
    # absent and the next boot retries.  Even with the
    # ``cooldowns.search_kind = 'missing'`` WHERE filter, a row whose
    # latest search_log entry is also of kind ``'missing'`` would still
    # match and be rewritten to the same value on every boot, producing
    # bounded WAL write amplification on long-lived deployments; the
    # marker eliminates that re-write entirely.
    async with db.execute("SELECT 1 FROM settings WHERE key = 'v14_backfill_complete'") as cur:
        already_done = await cur.fetchone() is not None
    if already_done:
        return
    # Back-fill rows that still carry the literal default from the ALTER.
    # The leading ``cooldowns.search_kind = 'missing'`` filter short-circuits
    # the correlated EXISTS on rows the app has already stamped via
    # ``upsert_cooldown``; only the rows added before v14 (or by a
    # newly-installed instance whose search_log is empty) trigger the
    # EXISTS scan.
    await db.execute(
        """
        UPDATE cooldowns
           SET search_kind = (
                 SELECT sl.search_kind
                   FROM search_log sl
                  WHERE sl.instance_id = cooldowns.instance_id
                    AND sl.item_id     = cooldowns.item_id
                    AND sl.item_type   = cooldowns.item_type
                    AND sl.action      = 'searched'
                    AND sl.search_kind IN ('missing', 'cutoff', 'upgrade')
                  ORDER BY sl.timestamp DESC
                  LIMIT 1
               )
         WHERE cooldowns.search_kind = 'missing'
           AND EXISTS (
                 SELECT 1 FROM search_log sl2
                  WHERE sl2.instance_id = cooldowns.instance_id
                    AND sl2.item_id     = cooldowns.item_id
                    AND sl2.item_type   = cooldowns.item_type
                    AND sl2.action      = 'searched'
                    AND sl2.search_kind IN ('missing', 'cutoff', 'upgrade')
               )
        """
    )
    await db.execute(
        "INSERT INTO settings (key, value) VALUES ('v14_backfill_complete', '1')"
        " ON CONFLICT(key) DO NOTHING"
    )
    # idx_cooldowns_search_kind and idx_search_log_action_time are emitted by
    # _ensure_v3_indexes so fresh installs (which skip migrations) still get
    # them; the helper runs after both fresh DDL and the upgrade path.


async def _migrate_to_v15(db: aiosqlite.Connection) -> None:
    """Enforce the ``search_kind`` CHECK constraint on migrated databases.

    v14's ``ALTER TABLE ADD COLUMN`` set only the ``NOT NULL DEFAULT
    'missing'`` clause, and SQLite cannot add a CHECK to a column that
    already exists.  Fresh installs already carry
    the ``CHECK(search_kind IN ('missing', 'cutoff', 'upgrade'))``
    clause from ``_SCHEMA_SQL``, but databases that migrated through
    v14 silently accept any string in that column.  Re-create the
    table with the full CHECK clause and copy the rows across so
    every install enforces the same invariant.

    The rebuild is idempotent: the sentinel inspects
    ``sqlite_master.sql`` for the ``CHECK(search_kind IN`` token and
    returns immediately when the table already carries it.  Any row
    whose stamped kind falls outside the three allowed values is
    coerced to ``'missing'`` during the copy so the new CHECK does
    not reject pre-existing data; such rows should not exist in
    practice (the app writes only valid kinds) but defence-in-depth
    keeps the migration from failing on a corrupted snapshot.

    The item_type CHECK uses ``_ITEM_TYPES_V15``, the version-locked
    snapshot of the item-type list at v15's introduction, which still
    allows ``'whisparr_episode'``.  v16 is the migration that renames
    that value to ``'whisparr_v2_episode'``; binding v15 to the
    contemporaneous list means a later rename of ``_ITEM_TYPES``
    cannot retroactively reject pre-rename rows during this rebuild.
    """
    if await _cooldowns_has_search_kind_check(db):
        return

    # Flush any pending transaction so PRAGMA foreign_keys=OFF actually takes
    # effect.  v14's UPDATE leaves an open transaction; without this commit
    # the PRAGMA silently no-ops.  v15's DROP is on cooldowns (a child, not
    # a parent) so CASCADE is not the immediate concern, but committing here
    # also makes v11..v14's column adds durable on disk before the rebuild.
    await db.commit()
    await db.execute("PRAGMA foreign_keys=OFF")
    try:
        # Clean up any leftover temp table from a partial previous run.
        # Mirrors the same defence in v16; a CHECK violation on the COPY
        # below would otherwise leave cooldowns_new behind and break retry.
        await db.execute("DROP TABLE IF EXISTS cooldowns_new")

        await db.execute(  # nosem
            f"""
            CREATE TABLE cooldowns_new (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                instance_id INTEGER NOT NULL
                                    REFERENCES instances(id) ON DELETE CASCADE,
                item_id     INTEGER NOT NULL,
                item_type   TEXT    NOT NULL CHECK(item_type IN ({_ITEM_TYPES_V15})),
                search_kind TEXT    NOT NULL DEFAULT 'missing'
                                    CHECK(search_kind IN ('missing', 'cutoff', 'upgrade')),
                searched_at TEXT    NOT NULL,
                UNIQUE(instance_id, item_id, item_type)
            )
            """
        )
        await db.execute(
            """
            INSERT INTO cooldowns_new
                (id, instance_id, item_id, item_type, search_kind, searched_at)
            SELECT id,
                   instance_id,
                   item_id,
                   item_type,
                   CASE
                       WHEN search_kind IN ('missing', 'cutoff', 'upgrade')
                           THEN search_kind
                       ELSE 'missing'
                   END AS search_kind,
                   searched_at
              FROM cooldowns
            """
        )
        await db.execute("DROP TABLE cooldowns")
        await db.execute("ALTER TABLE cooldowns_new RENAME TO cooldowns")
        # Recreate every index that referenced the old table.  The
        # search_kind index is also emitted by _ensure_v3_indexes, but
        # the lookup index lived only in _SCHEMA_SQL so without this
        # line migrated databases would lose it.
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_cooldowns_lookup "
            "ON cooldowns(instance_id, item_type, searched_at)"
        )
    finally:
        await db.execute("PRAGMA foreign_keys=ON")


async def _migrate_to_v16(db: aiosqlite.Connection) -> None:
    """Disambiguate Whisparr v2 columns and item_type values from the family name.

    Renames the two ``instances`` columns ``whisparr_search_mode`` and
    ``upgrade_whisparr_search_mode`` to ``whisparr_v2_search_mode`` and
    ``upgrade_whisparr_v2_search_mode`` so the column names match the
    ``InstanceType.whisparr_v2`` row those modes apply to.  Renames the
    ``cooldowns`` and ``search_log`` ``item_type`` value
    ``'whisparr_episode'`` to ``'whisparr_v2_episode'`` for the same reason.

    The column renames use ``ALTER TABLE ... RENAME COLUMN`` (SQLite 3.25+,
    Python 3.12 ships ≥3.40 so this is safe) and skip when the new column
    name is already present so the migration is idempotent.

    Updating the ``item_type`` value requires a table rebuild because
    the existing CHECK constraint allows ``'whisparr_episode'`` but not
    ``'whisparr_v2_episode'``.  The rebuild mirrors the v15 ``cooldowns``
    rebuild and the v10 ``search_log`` rebuild: drop into the temp
    ``*_new`` table with the v16 CHECK clause, copy rows while
    rewriting the value, then ``DROP`` and ``RENAME``.  Idempotent via
    a sentinel that inspects ``sqlite_master.sql`` for the ``v2_episode``
    token.
    """
    # Column renames on instances (skip when already migrated).
    if not await _column_exists(db, "instances", "whisparr_v2_search_mode"):
        await db.execute(
            "ALTER TABLE instances RENAME COLUMN whisparr_search_mode TO whisparr_v2_search_mode"
        )
    if not await _column_exists(db, "instances", "upgrade_whisparr_v2_search_mode"):
        await db.execute(
            "ALTER TABLE instances RENAME COLUMN upgrade_whisparr_search_mode"
            " TO upgrade_whisparr_v2_search_mode"
        )

    # Table rebuilds for cooldowns + search_log if the v16 item_type is not
    # yet allowed by their CHECK clauses.
    if await _cooldowns_has_v2_item_type_check(db):
        return

    # Flush any pending transaction so PRAGMA foreign_keys=OFF actually takes
    # effect (it is a no-op inside a transaction).  v15 above ran a rebuild
    # in the same connection if v14 had pending DML; without this commit the
    # PRAGMA below would silently no-op.
    await db.commit()
    await db.execute("PRAGMA foreign_keys=OFF")
    try:
        # Clean up any leftover temp tables from a partial previous run.
        await db.execute("DROP TABLE IF EXISTS cooldowns_new")
        await db.execute("DROP TABLE IF EXISTS search_log_new")

        # cooldowns rebuild with the v16 item_type CHECK + UPDATE rows.
        # Use the v16 snapshot: this migration is the rename, so it pins
        # the post-rename list and is unaffected by future changes to the
        # current _ITEM_TYPES alias.
        await db.execute(  # nosem
            f"""
            CREATE TABLE cooldowns_new (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                instance_id INTEGER NOT NULL
                                    REFERENCES instances(id) ON DELETE CASCADE,
                item_id     INTEGER NOT NULL,
                item_type   TEXT    NOT NULL CHECK(item_type IN ({_ITEM_TYPES_V16})),
                search_kind TEXT    NOT NULL DEFAULT 'missing'
                                    CHECK(search_kind IN ('missing', 'cutoff', 'upgrade')),
                searched_at TEXT    NOT NULL,
                UNIQUE(instance_id, item_id, item_type)
            )
            """
        )
        await db.execute(
            """
            INSERT INTO cooldowns_new
                (id, instance_id, item_id, item_type, search_kind, searched_at)
            SELECT id,
                   instance_id,
                   item_id,
                   CASE
                       WHEN item_type = 'whisparr_episode' THEN 'whisparr_v2_episode'
                       ELSE item_type
                   END AS item_type,
                   search_kind,
                   searched_at
              FROM cooldowns
            """
        )
        await db.execute("DROP TABLE cooldowns")
        await db.execute("ALTER TABLE cooldowns_new RENAME TO cooldowns")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_cooldowns_lookup "
            "ON cooldowns(instance_id, item_type, searched_at)"
        )

        # search_log rebuild with the v16 item_type CHECK + UPDATE rows.
        await db.execute(  # nosem
            f"""
            CREATE TABLE search_log_new (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                instance_id INTEGER REFERENCES instances(id) ON DELETE SET NULL,
                item_id     INTEGER,
                item_type   TEXT    CHECK(item_type IN ({_ITEM_TYPES_V16})),
                search_kind TEXT,
                cycle_id    TEXT,
                cycle_trigger TEXT CHECK(cycle_trigger IN ('scheduled', 'run_now', 'system')),
                item_label  TEXT,
                action      TEXT    NOT NULL
                                    CHECK(action IN ('searched', 'skipped', 'error', 'info')),
                reason      TEXT,
                message     TEXT,
                timestamp   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
            """
        )
        await db.execute(
            """
            INSERT INTO search_log_new (
                id, instance_id, item_id, item_type, search_kind,
                cycle_id, cycle_trigger, item_label, action,
                reason, message, timestamp
            )
            SELECT
                id, instance_id, item_id,
                CASE
                    WHEN item_type = 'whisparr_episode' THEN 'whisparr_v2_episode'
                    ELSE item_type
                END AS item_type,
                search_kind, cycle_id, cycle_trigger, item_label, action,
                reason, message, timestamp
            FROM search_log
            """
        )
        await db.execute("DROP TABLE search_log")
        await db.execute("ALTER TABLE search_log_new RENAME TO search_log")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_search_log_timestamp ON search_log(timestamp DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_search_log_instance"
            " ON search_log(instance_id, timestamp DESC)"
        )
    finally:
        await db.execute("PRAGMA foreign_keys=ON")


async def _cooldowns_has_v2_item_type_check(db: aiosqlite.Connection) -> bool:
    """Return whether ``cooldowns`` already lists ``whisparr_v2_episode`` in CHECK.

    Used by :func:`_migrate_to_v16` to skip the rebuild on a database that
    has already migrated.  The fresh-install DDL emits the
    ``whisparr_v2_episode`` token directly; rebuilt tables carry the same
    literal.  Whitespace varies between SQLite versions, so the check
    looks for the token in the stored ``CREATE TABLE`` SQL with no
    normalisation needed (the token contains no whitespace).
    """
    async with db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='cooldowns'"
    ) as cur:
        row = await cur.fetchone()
    if row is None:
        return False
    return "whisparr_v2_episode" in str(row[0] or "")


async def _cooldowns_has_search_kind_check(db: aiosqlite.Connection) -> bool:
    """Return whether the ``cooldowns`` table carries the v15 CHECK clause.

    The fresh-install DDL emits ``CHECK(search_kind IN ('missing', ...))``
    (sqlite stores whatever whitespace was used).  Strip all whitespace
    from the stored SQL and look for the compact form so either
    formatting path is recognised.
    """
    async with db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='cooldowns'"
    ) as cur:
        row = await cur.fetchone()
    if row is None:
        return False
    compact = "".join(str(row[0] or "").split())
    return "CHECK(search_kindIN" in compact


async def _ensure_v3_indexes(db: aiosqlite.Connection) -> None:
    """Create indexes that depend on post-v2 columns.

    Runs after the main schema DDL and after any migrations, so every
    column each index references is guaranteed to exist.  Kept under
    the ``v3`` name for historical continuity; in practice it now
    carries any post-schema index that cannot live in ``_SCHEMA_SQL``
    because its column was added by a later migration.
    """
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_search_log_cycle ON search_log(cycle_id, timestamp DESC)"
    )
    # search_kind arrived in v14; the column will exist here whether
    # this DB came in fresh (the DDL in _SCHEMA_SQL creates it) or
    # migrated up (_migrate_to_v14 adds it via ALTER TABLE).
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_cooldowns_search_kind "
        "ON cooldowns(instance_id, search_kind)"
    )
    # idx_search_log_lookup and idx_search_log_action_time are also emitted
    # by _SCHEMA_SQL on fresh installs; re-running CREATE INDEX IF NOT EXISTS
    # here picks up databases that migrated through earlier schema versions
    # before these indexes existed (issue #586).
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_search_log_lookup "
        "ON search_log(instance_id, item_id, item_type, timestamp DESC)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_search_log_action_time "
        "ON search_log(instance_id, action, timestamp DESC)"
    )


async def _migrate_to_v17(db: aiosqlite.Connection) -> None:
    """Add ``upgrade_series_window_size`` for per-instance Sonarr/Whisparr-v2 tuning.

    Sonarr and Whisparr v2 use a windowed series rotation in the upgrade
    pool fetcher: each cycle samples up to N monitored series, advancing
    the offset by N every cycle.  N was a module constant (5) until this
    migration.  Exposing it as a per-instance column lets users with very
    large libraries trade per-cycle *arr load for faster rotation
    coverage without forking the code.

    Default of 5 preserves the old behaviour for every existing instance.
    The fresh DDL caps the value at 1 to 100 with a CHECK so a runaway
    value cannot fetch every series in one cycle; the ALTER below left
    that CHECK out, which :func:`_migrate_to_v23` restores.
    """
    if not await _column_exists(db, "instances", "upgrade_series_window_size"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN upgrade_series_window_size INTEGER NOT NULL DEFAULT 5"
        )


async def _migrate_to_v18(db: aiosqlite.Connection) -> None:
    """Add ``missing_enabled`` so the missing-search pass becomes opt-out.

    Mirrors the existing ``cutoff_enabled`` and ``upgrade_enabled``
    master switches on the cutoff and upgrade passes.  The column
    defaults to ``1`` so every existing instance keeps its current
    behaviour after migration; only operators who uncheck the new
    "Enable missing search" toggle in the settings form opt out.
    Closes #619.
    """
    if not await _column_exists(db, "instances", "missing_enabled"):
        await db.execute(
            "ALTER TABLE instances ADD COLUMN missing_enabled INTEGER NOT NULL DEFAULT 1"
        )


async def _migrate_to_v19(db: aiosqlite.Connection) -> None:
    """Add the single-row Houndarr API key table for widget access."""
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS widget_api_key (
            id           INTEGER PRIMARY KEY CHECK(id = 1),
            hash         TEXT    NOT NULL CHECK(length(hash) = 64 AND hash NOT GLOB '*[^0-9a-f]*'),
            created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            last_used_at TEXT
        )
        """
    )


async def _migrate_to_v20(db: aiosqlite.Connection) -> None:
    """Add tag include / exclude filter columns on the instances table.

    Issue #637.  Both columns hold comma-separated tag labels and default to
    empty so existing instances after migration behave identically to today.
    Resolution from label to numeric tag ID happens at engine-cycle time
    against the live ``/tag`` endpoint of each *arr instance.
    """
    if not await _column_exists(db, "instances", _V20_TAG_FILTER_INCLUDE_COLUMN):
        await db.execute(
            f"ALTER TABLE instances ADD COLUMN {_V20_TAG_FILTER_INCLUDE_COLUMN} "
            "TEXT NOT NULL DEFAULT ''"
        )
    if not await _column_exists(db, "instances", _V20_TAG_FILTER_EXCLUDE_COLUMN):
        await db.execute(
            f"ALTER TABLE instances ADD COLUMN {_V20_TAG_FILTER_EXCLUDE_COLUMN} "
            "TEXT NOT NULL DEFAULT ''"
        )


async def _migrate_to_v21(db: aiosqlite.Connection) -> None:
    """Add optional missing-pass hot retry controls on the instances table.

    Issue #630.  Both columns default to safe values (window=0 disables
    hot retry entirely; interval=2h is harmless when the window is off)
    so existing instances after migration behave identically to today.
    """
    if not await _column_exists(db, "instances", _V21_HOT_RETRY_WINDOW_COLUMN):
        await db.execute(
            f"ALTER TABLE instances ADD COLUMN {_V21_HOT_RETRY_WINDOW_COLUMN} "
            "INTEGER NOT NULL DEFAULT 0"
        )
    if not await _column_exists(db, "instances", _V21_HOT_RETRY_INTERVAL_COLUMN):
        await db.execute(
            f"ALTER TABLE instances ADD COLUMN {_V21_HOT_RETRY_INTERVAL_COLUMN} "
            "INTEGER NOT NULL DEFAULT 2"
        )


async def _migrate_to_v22(db: aiosqlite.Connection) -> None:
    """Add per-pass tag exclude columns on the instances table.

    Issue #833.  Each column holds comma-separated tag labels that the
    matching pass skips on top of ``tag_filter_exclude``.  They default
    to empty so existing instances after migration behave identically
    to today.
    """
    for column in (
        _V22_TAG_FILTER_MISSING_EXCLUDE_COLUMN,
        _V22_TAG_FILTER_CUTOFF_EXCLUDE_COLUMN,
        _V22_TAG_FILTER_UPGRADE_EXCLUDE_COLUMN,
    ):
        if not await _column_exists(db, "instances", column):
            await db.execute(f"ALTER TABLE instances ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")


_V23_RESET_WARNING = (
    "Schema v23: reset %s to %d on %d instance(s) whose stored value was outside %d-%d: %s"
)
_V23_RESET_MARKER_SQL = (
    "INSERT INTO settings (key, value) VALUES ('v23_range_reset_complete', '1')"
    " ON CONFLICT(key) DO NOTHING"
)


async def _reset_column_v23(
    db: aiosqlite.Connection,
    column: str,
    default: int | str,
    where: str,
    params: tuple[int, ...] = (),
) -> list[str]:
    """Set *column* to *default* on the rows *where* matches; describe each old value."""
    # The reset overwrites the only copy, so the log keeps what each instance had.
    async with db.execute(  # nosem
        f"SELECT id, name, {column} FROM instances WHERE {where} ORDER BY id",  # noqa: S608  # nosec
        params,
    ) as cur:
        rows = await cur.fetchall()
    if rows:
        await db.execute(  # nosem
            f"UPDATE instances SET {column} = ? WHERE {where}",  # noqa: S608  # nosec
            (default, *params),
        )
    return [f"id {row[0]} {row[1]!r} was {row[2]!r}" for row in rows]


def _warn_range_reset_v23(
    column: str, default: int, low: int, high: int, changed: list[str]
) -> None:
    logger.warning(_V23_RESET_WARNING, column, default, len(changed), low, high, ", ".join(changed))


async def _migrate_to_v23(db: aiosqlite.Connection) -> None:
    """Bring every ``instances`` table up to the fresh range checks.

    Issue #916.  v12 and v17 added ``search_order`` and
    ``upgrade_series_window_size`` with ``ALTER TABLE ADD COLUMN``
    statements that left out the CHECK clauses the fresh DDL carries, so
    databases created before those versions accept any value in either
    column.  A CHECK cannot be added to an existing column, so
    :func:`_rebuild_instances_v23` rebuilds the table, then
    :func:`_reset_out_of_range_settings_v23` resets, once, any other
    number setting stored outside the limits enforced on save from v23.

    Both steps are idempotent and run from the self-heal pass only.
    """
    await _rebuild_instances_v23(db)
    await _reset_out_of_range_settings_v23(db)


async def _rebuild_instances_v23(db: aiosqlite.Connection) -> None:
    """Rebuild ``instances`` from ``_INSTANCES_COLUMNS_V23`` when its CHECKs are missing.

    A series window outside 1 to 100 is reset to the default 5 and an
    unknown search order to ``'chronological'``, the value v12 gave
    existing rows, before every column is copied as stored.

    The rebuild runs with foreign keys off, so it also repairs the rows
    a connection left with foreign keys off could have orphaned (see
    :func:`init_db_migrations`): cooldowns whose instance is gone are
    deleted and search_log rows lose their instance id, as the
    ``ON DELETE`` actions would have done.  ``PRAGMA foreign_key_check``
    must then come back empty or the whole rebuild rolls back.  The
    AUTOINCREMENT high-water mark is carried over so a new instance
    never reuses a deleted instance's id.
    """
    async with db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='instances'"
    ) as cur:
        row = await cur.fetchone()
    compact = "".join(str(row[0] if row else "").split())
    if "CHECK(upgrade_series_window_size>=1" in compact and "CHECK(search_orderIN" in compact:
        return

    columns = ", ".join(_INSTANCES_COLUMN_NAMES_V23)

    # PRAGMA foreign_keys is a no-op inside a transaction, so flush first.
    await db.commit()
    await db.execute("PRAGMA foreign_keys=OFF")
    try:
        # Legacy isolation opens a transaction only before DML; BEGIN makes
        # the CREATE, DROP and RENAME roll back with the copy on failure.
        await db.execute("BEGIN")
        window_resets = await _reset_column_v23(
            db,
            "upgrade_series_window_size",
            5,
            "NOT (typeof(upgrade_series_window_size) = 'integer'"
            " AND upgrade_series_window_size BETWEEN ? AND ?)",
            (1, 100),
        )
        order_resets = await _reset_column_v23(
            db, "search_order", "chronological", "search_order NOT IN ('chronological', 'random')"
        )
        await db.execute("DROP TABLE IF EXISTS instances_new")
        await db.execute(f"CREATE TABLE instances_new ({_INSTANCES_COLUMNS_V23})")  # nosem
        await db.execute(  # nosem
            f"INSERT INTO instances_new ({columns}) SELECT {columns} FROM instances"  # noqa: S608  # nosec
        )
        async with db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'instances'") as cur:
            seq_row = await cur.fetchone()
        await db.execute("DROP TABLE instances")
        await db.execute("ALTER TABLE instances_new RENAME TO instances")
        if seq_row is not None:
            cur = await db.execute(
                "UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'instances'",
                (seq_row[0],),
            )
            if cur.rowcount == 0:
                await db.execute(
                    "INSERT INTO sqlite_sequence (name, seq) VALUES ('instances', ?)",
                    (seq_row[0],),
                )
        cur = await db.execute(
            "DELETE FROM cooldowns WHERE instance_id NOT IN (SELECT id FROM instances)"
        )
        orphan_cooldowns = cur.rowcount
        cur = await db.execute(
            "UPDATE search_log SET instance_id = NULL"
            " WHERE instance_id IS NOT NULL AND instance_id NOT IN (SELECT id FROM instances)"
        )
        orphan_logs = cur.rowcount
        async with db.execute("PRAGMA foreign_key_check") as cur:
            violations = [tuple(r) for r in await cur.fetchall()]
        if violations:
            msg = f"Schema v23: foreign key check failed after the repair: {violations[:5]}"
            raise RuntimeError(msg)
        await db.commit()
    finally:
        if db.in_transaction:
            await db.rollback()
        await db.execute("PRAGMA foreign_keys=ON")

    logger.info("Schema v23: rebuilt the instances table with its range checks")
    if window_resets:
        _warn_range_reset_v23("upgrade_series_window_size", 5, 1, 100, window_resets)
    if order_resets:
        logger.warning(
            "Schema v23: reset search_order to chronological on %d instance(s)"
            " whose stored value was neither chronological nor random: %s",
            len(order_resets),
            ", ".join(order_resets),
        )
    if orphan_cooldowns:
        logger.warning(
            "Schema v23: deleted %d cooldown row(s) whose instance no longer exists",
            orphan_cooldowns,
        )
    if orphan_logs:
        logger.warning(
            "Schema v23: cleared instance_id on %d search_log row(s)"
            " whose instance no longer exists",
            orphan_logs,
        )


async def _reset_out_of_range_settings_v23(db: aiosqlite.Connection) -> None:
    """Reset, once, number settings stored outside the limits enforced on save from v23.

    Before v23 the server checked only some lower bounds, so a save could
    store a value below the form's minimum (a crafted request) or above
    a limit the form never declared, such as a 5000-day cooldown.  Each
    such value goes back to its default; values inside the limits are
    never touched.  A ``settings`` marker makes this a one-time pass, as
    the v14 back-fill does, and a fresh install writes it too, so a later
    change to the limits cannot re-run it.  The bounds and defaults are
    written out here, locked to v23, for the same reason.
    """
    async with db.execute("SELECT 1 FROM settings WHERE key = 'v23_range_reset_complete'") as cur:
        if await cur.fetchone() is not None:
            return

    bounds = (
        ("batch_size", 1, 250, 2),
        ("sleep_interval_mins", 1, 525600, 30),
        ("hourly_cap", 0, 10000, 4),
        ("cooldown_days", 0, 3650, 14),
        ("post_release_grace_hrs", 0, 8760, 6),
        ("missing_hot_retry_window_hrs", 0, 8760, 0),
        ("missing_hot_retry_interval_hrs", 0, 8760, 2),
        ("queue_limit", 0, 10000, 0),
        ("cutoff_batch_size", 1, 250, 1),
        ("cutoff_cooldown_days", 0, 3650, 21),
        ("cutoff_hourly_cap", 0, 10000, 1),
        ("upgrade_batch_size", 1, 250, 1),
        ("upgrade_cooldown_days", 7, 3650, 90),
        ("upgrade_hourly_cap", 0, 10000, 1),
    )
    resets: list[tuple[str, int, int, int, list[str]]] = []
    for column, low, high, default in bounds:
        changed = await _reset_column_v23(
            db,
            column,
            default,
            f"NOT (typeof({column}) = 'integer' AND {column} BETWEEN ? AND ?)",
            (low, high),
        )
        if changed:
            resets.append((column, default, low, high, changed))
    # As on save, the interval's 1-hour minimum applies only while the window is on.
    interval_resets = await _reset_column_v23(
        db,
        "missing_hot_retry_interval_hrs",
        2,
        "missing_hot_retry_window_hrs > 0 AND missing_hot_retry_interval_hrs < 1",
    )
    await db.execute(_V23_RESET_MARKER_SQL)
    await db.commit()

    for reset in resets:
        _warn_range_reset_v23(*reset)
    if interval_resets:
        logger.warning(
            "Schema v23: reset missing_hot_retry_interval_hrs to 2 on %d instance(s) whose"
            " interval was below 1 while the hot retry window was on: %s",
            len(interval_resets),
            ", ".join(interval_resets),
        )


async def _migrate_to_v24(db: aiosqlite.Connection) -> None:
    """Add the cutoff pass's per-app search modes to the instances table.

    Issue #1002.  Each column defaults to the item-level mode, so existing
    instances search as before.
    """
    for column, definition in _V24_CUTOFF_MODE_COLUMNS.items():
        if not await _column_exists(db, "instances", column):
            await db.execute(f"ALTER TABLE instances ADD COLUMN {column} {definition}")


async def _column_exists(db: aiosqlite.Connection, table_name: str, column_name: str) -> bool:
    """Return whether *column_name* exists on *table_name*."""
    async with db.execute(  # nosec  # nosem
        f"PRAGMA table_info({table_name})"
    ) as cur:
        rows = await cur.fetchall()
    return any(row[1] == column_name for row in rows)
