"""Search-log aggregate: SQL boundary for the ``search_log`` table.

Implements the :class:`houndarr.protocols.SearchLogRepository`
contract plus the retention purge.  The engine's ``_write_log``
helper in :mod:`houndarr.engine.search_loop` delegates to
:func:`insert_log_row`; the golden-log characterisation test in
``tests/test_engine/test_golden_search_log.py`` pins the column
ordering and NULL-vs-value handling so the insert shape stays
byte-equal.  The ``/api/logs`` route is backed by
:mod:`houndarr.services.log_query`, which composes
:func:`fetch_log_rows` with the filter and pagination logic the
route needs.

Timestamps: the ``search_log.timestamp`` column is a ``DEFAULT
strftime(...)`` at the schema level, so inserts leave it untouched
and SQLite assigns the value atomically at commit time.  This
repository does not accept or return a timestamp on the insert path:
every other call site that needs a row's timestamp reads it back
via :func:`fetch_log_rows`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import aiosqlite

from houndarr.database import get_db
from houndarr.errors import redact_url_credentials, redact_url_password

# The supervisor's outage rows name the instance URL in these two shapes.
# Mirrors supervisor._UNREACHABLE_PREFIX; repositories must not import the engine.
OUTAGE_PREFIX = "Could not reach "
# The leading repr()'d name is matched whole, so a URL inside the name is not taken for the URL.
_RECOVERY_ROW = re.compile(
    r"""(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*") \((?P<url>\w+://.*?)\) is reachable again"""
)


def mask_stored_text(text: str) -> str:
    """Return a stored ``reason`` or ``message`` with every URL password masked.

    Releases before insert-time masking stored the password in clear.
    Free text cannot show where a password with a space in it ends, so
    the instance URL in an outage row is masked as a URL first.
    """
    if text.startswith(OUTAGE_PREFIX):
        text = OUTAGE_PREFIX + redact_url_password(text.removeprefix(OUTAGE_PREFIX))
    if match := _RECOVERY_ROW.match(text):
        start, end = match.span("url")
        text = text[:start] + redact_url_password(match["url"]) + text[end:]
    return redact_url_credentials(text)


# Columns the fetch query is allowed to filter on.  Declared once so the
# dynamic WHERE builder in :func:`fetch_log_rows` stays table-driven and
# only accepts parameter names that map directly to real columns; the
# allowlist closes the SQL-injection surface that a free-form kwargs map
# would otherwise open.
_FETCH_FILTER_COLUMNS: frozenset[str] = frozenset(
    {"instance_id", "action", "search_kind", "cycle_id"}
)


async def insert_log_row(
    *,
    instance_id: int | None,
    item_id: int | None,
    item_type: str | None,
    action: str,
    search_kind: str | None = None,
    cycle_id: str | None = None,
    cycle_trigger: str | None = None,
    item_label: str | None = None,
    reason: str | None = None,
    message: str | None = None,
) -> None:
    """Insert a single row into ``search_log``.

    The column list is fixed and matches the v13 schema exactly.
    ``timestamp`` is not a parameter: the column has a ``DEFAULT
    strftime(...)`` spec that SQLite resolves on commit, which keeps
    the write path side-effect-free w.r.t. the clock.

    Args:
        instance_id: Owning instance primary key, or ``None`` for
            system-scope rows (cycle-level info / error messages that
            are not tied to a specific instance).
        item_id: Item primary key as reported by the *arr, or ``None``
            for cycle-scope rows.
        item_type: One of the :class:`~houndarr.enums.ItemType` string
            values, or ``None``.  The column has a CHECK constraint
            that rejects unknown values, so callers that pass arbitrary
            strings here will see a constraint violation at commit.
        action: One of the :class:`~houndarr.enums.SearchAction` string
            values (``"searched"`` / ``"skipped"`` / ``"error"`` /
            ``"info"``).  Column has a CHECK constraint.
        search_kind: ``"missing"`` / ``"cutoff"`` / ``"upgrade"``, or
            ``None`` for cycle-scope rows.
        cycle_id: Shared identifier joining all rows from one cycle,
            or ``None`` for out-of-cycle writes.
        cycle_trigger: ``"scheduled"`` / ``"run_now"`` / ``"system"``,
            or ``None``.
        item_label: Human-readable label for the item, or ``None``.
        reason: Structured skip reason for ``action='skipped'`` rows.
        message: Free-form detail for ``action='error'`` / ``'info'``
            rows.  A ``//user:password@`` credential in ``reason`` or
            ``message`` is masked here rather than at each call site, so
            a future writer cannot reintroduce the leak.  Free text cannot
            show where a password with a space in it ends, so a writer
            that pastes in the instance URL masks the URL first.
    """
    if reason is not None:
        reason = redact_url_credentials(reason)
    if message is not None:
        message = redact_url_credentials(message)
    async with get_db() as db:
        await db.execute(
            """
            INSERT INTO search_log
                (
                    instance_id,
                    item_id,
                    item_type,
                    search_kind,
                    cycle_id,
                    cycle_trigger,
                    item_label,
                    action,
                    reason,
                    message
                )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                instance_id,
                item_id,
                item_type,
                search_kind,
                cycle_id,
                cycle_trigger,
                item_label,
                action,
                reason,
                message,
            ),
        )
        await db.commit()


async def fetch_log_rows(
    *,
    instance_id: int | None = None,
    action: str | None = None,
    search_kind: str | None = None,
    cycle_id: str | None = None,
    limit: int = 100,
    after_id: int | None = None,
) -> list[dict[str, Any]]:
    """Return a filtered page of ``search_log`` rows.

    Each filter defaults to ``None`` (no restriction).  ``after_id``
    acts as a descending cursor: pass the ``id`` of the last row from
    a previous page to fetch the next chunk.  Rows sort by
    ``timestamp DESC, id DESC`` so the newest row is always first,
    which matches the UI's reverse-chronological listing.

    The cycle-aggregate subqueries used by the ``/api/logs`` route
    live in the route module for now; this repository returns the
    raw column values.  D.9 will introduce a log-query service that
    layers the aggregates on top of this primitive.

    Args:
        instance_id: Filter to rows owned by this instance id.
        action: Filter to rows with this action string.
        search_kind: Filter to rows with this search-kind string.
        cycle_id: Filter to rows with this cycle identifier.
        limit: Maximum number of rows to return.  Caller-enforced
            positive integer; there is no server-side cap.
        after_id: Return rows with ``id < after_id`` (for forward
            pagination through a reverse-chronological page).

    Returns:
        List of dict rows; each dict has the column names as keys.
    """
    candidate_filters: dict[str, Any] = {
        "instance_id": instance_id,
        "action": action,
        "search_kind": search_kind,
        "cycle_id": cycle_id,
    }
    conditions: list[str] = []
    values: list[Any] = []
    for column, value in candidate_filters.items():
        if value is None:
            continue
        if column not in _FETCH_FILTER_COLUMNS:
            continue
        conditions.append(f"{column} = ?")
        values.append(value)

    if after_id is not None:
        conditions.append("id < ?")
        values.append(after_id)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    values.append(int(limit))

    sql = f"SELECT * FROM search_log {where_clause} ORDER BY timestamp DESC, id DESC LIMIT ?"  # noqa: S608  # nosec
    async with get_db() as db:
        async with db.execute(sql, values) as cur:  # nosem
            rows = await cur.fetchall()
    return [dict(row) for row in rows]


async def fetch_recent_searches(
    instance_id: int,
    *,
    search_kind: str,
    within_seconds: int,
) -> int:
    """Count ``action='searched'`` rows in the trailing window.

    Used by the engine's hourly-cap gate: every pass counts how many
    search commands have landed for the same (instance, kind) pair in
    the trailing ``within_seconds`` and stops early once the cap is
    reached.  The query is parameterised so callers can reuse the
    boundary for short-window throttles too; the current engine path
    passes ``3600``.

    Args:
        instance_id: Owning instance primary key.
        search_kind: ``"missing"`` / ``"cutoff"`` / ``"upgrade"``.
        within_seconds: Trailing window length in seconds.  Non-positive
            values return ``0`` without touching the database.

    Returns:
        Number of ``searched`` rows for the (instance, search_kind)
        pair inside the window.
    """
    if within_seconds <= 0:
        return 0

    cutoff = datetime.now(UTC) - timedelta(seconds=within_seconds)
    cutoff_iso = cutoff.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"

    async with get_db() as db:
        async with db.execute(
            """
            SELECT COUNT(*)
            FROM search_log
            WHERE instance_id = ?
              AND action = 'searched'
              AND search_kind = ?
              AND timestamp > ?
            """,
            (instance_id, search_kind, cutoff_iso),
        ) as cur:
            row = await cur.fetchone()
    return int(row[0]) if row else 0


async def has_rows_for_cycle(cycle_id: str) -> bool:
    """Return whether any ``search_log`` row was written for *cycle_id*.

    Used by the engine's run-now epilogue: a manual cycle that wrote no
    rows at all (empty wanted list, or every pass disabled) would
    otherwise finish invisibly, so the engine probes this and writes a
    single info row explaining there was nothing to evaluate.  The
    equality lookup rides ``idx_search_log_cycle``.

    Args:
        cycle_id: Shared cycle identifier stamped on every row of one
            cycle.

    Returns:
        ``True`` when at least one row carries *cycle_id*.
    """
    async with get_db() as db:
        async with db.execute(
            "SELECT 1 FROM search_log WHERE cycle_id = ? LIMIT 1",
            (cycle_id,),
        ) as cur:
            row = await cur.fetchone()
    return row is not None


async def has_error_for_cycle(cycle_id: str) -> bool:
    """Return whether any ``error`` row was written for *cycle_id*.

    A failed search does not end its pass, so a later row of the same
    cycle can be newer than the error.  Rides ``idx_search_log_cycle``.
    """
    async with get_db() as db:
        async with db.execute(
            "SELECT 1 FROM search_log WHERE cycle_id = ? AND action = 'error' LIMIT 1",
            (cycle_id,),
        ) as cur:
            row = await cur.fetchone()
    return row is not None


async def fetch_latest_missing_reason(
    instance_id: int,
    item_id: int,
    item_type: str,
) -> str | None:
    """Return the ``reason`` from the most recent missing-pass log for *ref*.

    Used by the release-timing retry branch in the engine search loop
    to decide whether an item currently on cooldown should be retried
    (because the last logged skip reason was pre-release or
    post-release-grace, both of which can now have elapsed) or left
    alone.

    Only the rows the release gate itself wrote inform the decision,
    plus dispatch outcomes (``searched`` / ``error``).  Skips from the
    scheduling and filter gates are passed over, because they say
    nothing about release state and would otherwise cancel or trigger
    a retry by accident: the hourly-cap gate runs before the cooldown
    check, and in season, artist, or author mode a queue or cooldown
    row can come from a sibling of the item that needs the retry.

    Of the release-gate reasons, only ``not yet released`` and
    ``post-release grace`` arm a retry.  The per-app availability ones,
    Whisparr v2's ``no series linked`` orphan guard and Whisparr v3's
    ``no release date`` cancel it.

    Args:
        instance_id: Owning instance primary key.
        item_id: *arr per-type item identifier.
        item_type: ``ItemType`` string value (``"episode"``,
            ``"season"``, ``"movie"``, ``"album"``, ``"book"``,
            ``"author"``, ``"series"``, ``"artist"``).

    Returns:
        The ``reason`` column value from the newest row that informs
        the retry, or ``None`` when no such missing-pass row exists or
        the row's reason is NULL.
    """
    async with get_db() as db:
        async with db.execute(
            """
            SELECT reason
            FROM search_log
            WHERE instance_id = ?
              AND item_id = ?
              AND item_type = ?
              AND search_kind = 'missing'
              AND (
                    action IN ('searched', 'error')
                    OR (
                        action = 'skipped'
                        AND (
                            reason IN (
                                'not yet released',
                                'radarr reports not available',
                                'radarr status indicates unreleased',
                                'whisparr v3 reports not available',
                                'whisparr v3 status indicates unreleased',
                                'future title not yet available',
                                'no series linked',
                                'no release date'
                            )
                            OR reason LIKE 'post-release grace%'
                        )
                    )
              )
            ORDER BY timestamp DESC, id DESC
            LIMIT 1
            """,
            (instance_id, item_id, item_type),
        ) as cur:
            row = await cur.fetchone()
    return str(row[0]) if row and row[0] is not None else None


async def fetch_last_missing_grace_skip_since_dispatch(
    instance_id: int,
    item_id: int,
    item_type: str,
) -> str | None:
    """Return the newest post-release-grace skip timestamp since the last dispatch.

    A grace skip proves the record it was written for had already been
    released when the row landed, so that record leaves its grace
    window at the latest ``post_release_grace_hrs`` after this
    timestamp.  The caller passes the current setting, so raising or
    lowering it keeps the bound correct either way.  Taking the newest
    row bounds every record that logged one,
    which the oldest row would not: records reaching their release at
    different times enter the window one after another, and each new
    row pushes the bound out again.  The engine uses that bound in
    season, artist, and author modes, where the rows carry the
    parent's synthetic id and a sibling still inside its grace window
    would otherwise re-arm the parent's retry on every cycle.

    The bound stops moving once the rows stop landing.  Rows land on
    the cycles that reach the record, so the bound sits about one
    window past the last such row: a parent whose records keep entering
    grace closer than about two windows apart can stop taking an early
    retry altogether, and wait for its ordinary cooldown instead.

    Args:
        instance_id: Owning instance primary key.
        item_id: *arr per-type item identifier.
        item_type: ``ItemType`` string value.

    Returns:
        The ``timestamp`` of the newest grace skip newer than the
        newest ``searched`` / ``error`` row, or ``None`` when no such
        row exists.
    """
    async with get_db() as db:
        # MAX stops at the newest qualifying row.  When a dispatch outranks
        # every grace row none qualify, so the subquery re-runs per candidate.
        async with db.execute(
            """
            SELECT MAX(g.timestamp)
            FROM search_log AS g
            WHERE g.instance_id = ?
              AND g.item_id = ?
              AND g.item_type = ?
              AND g.search_kind = 'missing'
              AND g.action = 'skipped'
              AND g.reason LIKE 'post-release grace%'
              AND NOT EXISTS (
                    SELECT 1
                    FROM search_log AS d
                    WHERE d.instance_id = g.instance_id
                      AND d.item_id = g.item_id
                      AND d.item_type = g.item_type
                      AND d.search_kind = 'missing'
                      AND d.action IN ('searched', 'error')
                      AND (d.timestamp > g.timestamp
                           OR (d.timestamp = g.timestamp AND d.id > g.id))
              )
            """,
            (instance_id, item_id, item_type),
        ) as cur:
            row = await cur.fetchone()
    return str(row[0]) if row and row[0] is not None else None


async def fetch_latest_missing_grace_skip(
    instance_id: int,
    item_id: int,
    item_type: str,
) -> tuple[str, str] | None:
    """Return the latest post-release-grace missing skip reason and timestamp.

    Unlike :func:`fetch_latest_missing_reason`, this helper intentionally
    ignores newer ``searched`` rows so the hot retry window can stay anchored
    to the post-grace skip that opened it.

    Args:
        instance_id: Owning instance primary key.
        item_id: *arr per-type item identifier.
        item_type: ``ItemType`` string value.

    Returns:
        ``(reason, timestamp)`` from the newest matching skip row, or
        ``None`` when no post-release-grace missing skip exists.
    """
    async with get_db() as db:
        async with db.execute(
            """
            SELECT reason, timestamp
            FROM search_log
            WHERE instance_id = ?
              AND item_id = ?
              AND item_type = ?
              AND search_kind = 'missing'
              AND action = 'skipped'
              AND reason LIKE 'post-release grace%'
            ORDER BY timestamp DESC, id DESC
            LIMIT 1
            """,
            (instance_id, item_id, item_type),
        ) as cur:
            row = await cur.fetchone()
    if row is None or row[0] is None or row[1] is None:
        return None
    return str(row[0]), str(row[1])


@dataclass(frozen=True, slots=True)
class NewestLogRow:
    """The fields of an instance's newest ``search_log`` row its health rests on."""

    action: str
    cycle_id: str | None
    message: str | None


async def fetch_newest_log_row(instance_id: int) -> NewestLogRow | None:
    """Return *instance_id*'s newest ``search_log`` row, or ``None`` when it has none.

    Ordered like the dashboard's latest-row query (``timestamp`` then
    ``id``), so the supervisor judges an instance's state from the same
    row the dashboard and settings page show.  Rides
    ``idx_search_log_instance``.
    """
    async with get_db() as db:
        async with db.execute(
            """
            SELECT action, cycle_id, message FROM search_log
            WHERE instance_id = ?
            ORDER BY timestamp DESC, id DESC
            LIMIT 1
            """,
            (instance_id,),
        ) as cur:
            return _newest_log_row(await cur.fetchone())


async def fetch_newest_log_row_under_errors(
    instance_id: int, error_prefix: str
) -> NewestLogRow | None:
    """Return *instance_id*'s newest row that is not an error starting with *error_prefix*.

    While the newest rows are such errors, this is the row they were
    written over.  Ordered like :func:`fetch_newest_log_row`.
    """
    async with get_db() as db:
        async with db.execute(
            """
            SELECT action, cycle_id, message FROM search_log
            WHERE instance_id = ?
              AND NOT (action = 'error' AND instr(COALESCE(message, ''), ?) = 1)
            ORDER BY timestamp DESC, id DESC
            LIMIT 1
            """,
            (instance_id, error_prefix),
        ) as cur:
            return _newest_log_row(await cur.fetchone())


def _newest_log_row(row: aiosqlite.Row | None) -> NewestLogRow | None:
    if row is None:
        return None
    return NewestLogRow(action=row["action"], cycle_id=row["cycle_id"], message=row["message"])


async def fetch_active_error_instance_ids() -> set[int]:
    """Return the set of instance IDs whose newest log row is an error.

    Used by the settings page to paint the per-row status dot red.  The
    rule matches the dashboard banner's: no time window, because an
    unreachable instance writes its ``Could not reach`` row once per
    outage, so a window would clear a long outage on the settings page
    while the dashboard still shows it.  Walking ``instances`` keeps the
    rows of deleted instances (``instance_id`` NULL) out of the answer.

    Returns:
        Set of instance IDs whose newest ``search_log`` row has
        ``action='error'``.  Empty set when no instance is failing.
    """
    # Left to itself the planner picks the covering (instance_id, action,
    # timestamp) index and sorts every row of the instance; this one reads
    # the newest timestamps first and stops.
    sql = """
    SELECT i.id FROM instances AS i
    WHERE (
        SELECT sl.action FROM search_log AS sl INDEXED BY idx_search_log_instance
        WHERE sl.instance_id = i.id
        ORDER BY sl.timestamp DESC, sl.id DESC
        LIMIT 1
    ) = 'error'
    """
    async with get_db() as db:
        async with db.execute(sql) as cur:
            rows = await cur.fetchall()
    return {int(row["id"]) for row in rows}


async def delete_logs_for_instance(instance_id: int) -> int:
    """Delete every ``search_log`` row for *instance_id*.

    The table's ``instance_id`` FK uses ``ON DELETE SET NULL`` so
    deleting the owning instance row leaves the log rows intact with
    ``instance_id = NULL``.  This function is the explicit per-instance
    purge: intended for a future admin "clear history" flow.  No
    current caller exercises it; the method is implemented to match
    the :class:`~houndarr.protocols.SearchLogRepository` Protocol
    surface.

    Args:
        instance_id: Owning instance primary key.

    Returns:
        Number of rows deleted.
    """
    async with get_db() as db:
        cur = await db.execute(
            "DELETE FROM search_log WHERE instance_id = ?",
            (instance_id,),
        )
        await db.commit()
        return cur.rowcount or 0


async def delete_all_logs(*, db: aiosqlite.Connection | None = None) -> int:
    """Truncate the ``search_log`` table and return the removed row count.

    Backs the Admin > Maintenance > Clear all logs action, which passes
    its own connection so the DELETE and the audit breadcrumb written
    by :func:`insert_admin_audit` commit together or not at all.

    Args:
        db: Connection of a transaction the caller owns.  The DELETE
            runs on it uncommitted; without it, the DELETE commits on
            its own pooled connection.

    Returns:
        Number of rows that were removed (excluding the breadcrumb,
        which is written by the caller afterwards).
    """
    if db is not None:
        cur = await db.execute("DELETE FROM search_log")
        return cur.rowcount or 0
    async with get_db() as conn:
        cur = await conn.execute("DELETE FROM search_log")
        await conn.commit()
        return cur.rowcount or 0


async def insert_admin_audit(message: str, *, db: aiosqlite.Connection | None = None) -> None:
    """Insert a single system-audit row into ``search_log``.

    Used by admin operations (policy reset, log clear, factory reset)
    to leave a breadcrumb on the Activity logs page
    (e.g. "Policy settings reset to defaults by admin").  The row is
    attributed to ``cycle_trigger='system'`` and ``action='info'`` so
    it sorts alongside the scheduler's lifecycle events rather than a
    real search result.  ``instance_id`` is NULL because these are
    library-wide operations, not per-instance.

    Args:
        message: Free-text audit message written to the ``message``
            column verbatim.
        db: Connection of a transaction the caller owns.  The INSERT
            runs on it uncommitted; without it, the INSERT commits on
            its own pooled connection.
    """
    sql = (
        "INSERT INTO search_log (instance_id, cycle_trigger, action, message)"
        " VALUES (NULL, 'system', 'info', ?)"
    )
    if db is not None:
        await db.execute(sql, (message,))
        return
    async with get_db() as conn:
        await conn.execute(sql, (message,))
        await conn.commit()


async def purge_old_logs(retention_days: int) -> int:
    """Delete ``search_log`` rows older than *retention_days* days.

    Called by the app lifespan at startup and by
    ``_periodic_log_retention`` on a 24-hour cadence to prevent
    unbounded log growth on long-running instances.  Living in the
    repository layer (alongside every other ``search_log`` SQL writer)
    keeps the table's SQL entirely owned here.

    Args:
        retention_days: Rows with a ``timestamp`` older than this many
            days are deleted.  Pass ``0`` or a negative value to
            disable purging; the function then returns ``0`` without
            issuing any SQL.

    Returns:
        Number of rows deleted (``0`` when retention is disabled or
        nothing matched the cut-off).
    """
    if retention_days <= 0:
        return 0

    async with get_db() as db:
        cur = await db.execute(
            "DELETE FROM search_log WHERE timestamp < datetime('now', ? || ' days')",
            (f"-{retention_days}",),
        )
        await db.commit()
        return cur.rowcount or 0
