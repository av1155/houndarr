"""Cooldowns aggregate: SQL boundary for the ``cooldowns`` table.

Five functions cover the full surface:

- :func:`exists_active_cooldown`: the SELECT that decides whether
  an item is still inside its cooldown window.
- :func:`fetch_active_cooldown_searched_at`: the active-window read of the
  missing and cutoff passes, which returns the stored timestamp and passes
  over a row only the upgrade pass waits on.
- :func:`fetch_last_searches`: the date and the pass of every item's last
  search, for the upgrade pass to take the oldest first.
- :func:`upsert_cooldown`: the ``INSERT ... ON CONFLICT ... DO
  UPDATE`` that records a freshly-searched item.
- :func:`delete_cooldowns_for_instance`: the admin "reset cooldowns"
  cascade for a single instance.

The in-memory skip-log sentinel (``should_log_skip`` and
``_reset_skip_log_cache``) stays in the service module: it guards
log writes, not the cooldowns table.  The repository is
function-based with no class.

Timestamps are serialised in the SQLite-native ISO-8601 format
(``strftime('%Y-%m-%dT%H:%M:%S.%f') + 'Z'``) so ``searched_at``
values compare lexicographically against both existing rows and
fresh writes.  The format string is duplicated here intentionally:
the ``search_log`` table uses a slightly different format
(``%f`` is milliseconds there) and mixing the two is a debugging
footgun when the column names are the same shape.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from houndarr.database import get_db
from houndarr.value_objects import ItemRef


def _now_utc() -> datetime:
    """Return the current UTC moment.

    Wrapped in a helper so tests can ``monkeypatch`` time without
    touching every SQL call site.  Used by active cooldown reads for
    cutoff computation and by :func:`upsert_cooldown` for timestamp writes.
    """
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    """Format a datetime in the cooldowns column's storage format.

    The output is lexicographically comparable against existing
    ``searched_at`` values stored in the same format.

    Args:
        dt: Datetime to render.  The caller is responsible for
            passing a UTC value; no timezone conversion is applied.
    """
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


async def exists_active_cooldown(ref: ItemRef, cooldown_days: int) -> bool:
    """Return ``True`` when *ref* is still inside its cooldown window.

    Any row counts, whichever pass sent the search: the upgrade pass
    waits after a missing or cutoff search too.

    Short-circuits to ``False`` without touching the database when
    *cooldown_days* is zero or negative: disabling cooldowns is a
    common config, so the cheap path stays cheap.  Otherwise the
    cutoff is ``now - cooldown_days`` rendered with :func:`_iso`,
    and a row is active iff its ``searched_at`` sits strictly after
    the cutoff.

    Args:
        ref: The (instance, item_id, item_type) triple to check.
        cooldown_days: Length of the cooldown window in days.  Pass
            a non-positive value to disable.
    """
    if cooldown_days <= 0:
        return False

    cutoff = _iso(_now_utc() - timedelta(days=cooldown_days))
    async with (
        get_db() as db,
        db.execute(
            """
            SELECT 1 FROM cooldowns
            WHERE instance_id = ?
              AND item_id     = ?
              AND item_type   = ?
              AND searched_at > ?
            LIMIT 1
            """,
            (ref.instance_id, ref.item_id, ref.item_type.value, cutoff),
        ) as cur,
    ):
        return await cur.fetchone() is not None


async def fetch_active_cooldown_searched_at(ref: ItemRef, cooldown_days: int) -> str | None:
    """Return ``searched_at`` of the cooldown the missing and cutoff passes wait on.

    An upgrade row holds these passes only when the item's newest search
    in the log is an upgrade one.  Otherwise the reconciler moved the row
    from a missing or cutoff search, for the upgrade pass alone to wait
    on: a season stays in the upgrade pool when its next episode airs, and
    that episode must not wait for it (issue #1040).  With the log rows
    gone neither can be told apart, and an early search costs less than a
    late episode.

    Args:
        ref: The (instance, item_id, item_type) triple to check.
        cooldown_days: Length of the cooldown window in days. Pass a
            non-positive value to disable cooldowns.

    Returns:
        Stored ``searched_at`` timestamp when the cooldown is active,
        otherwise ``None``.
    """
    if cooldown_days <= 0:
        return None

    cutoff = _iso(_now_utc() - timedelta(days=cooldown_days))
    async with (
        get_db() as db,
        db.execute(
            """
            SELECT c.searched_at FROM cooldowns c
            WHERE c.instance_id = ?
              AND c.item_id     = ?
              AND c.item_type   = ?
              AND c.searched_at > ?
              AND (
                    c.search_kind <> 'upgrade'
                    OR 'upgrade' = (
                        SELECT sl.search_kind FROM search_log sl
                        WHERE sl.instance_id = c.instance_id
                          AND sl.item_id     = c.item_id
                          AND sl.item_type   = c.item_type
                          AND sl.action      = 'searched'
                        ORDER BY sl.timestamp DESC, sl.id DESC
                        LIMIT 1
                    )
              )
            """,
            (ref.instance_id, ref.item_id, ref.item_type.value, cutoff),
        ) as cur,
    ):
        row = await cur.fetchone()
    return str(row["searched_at"]) if row else None


async def fetch_last_searches(instance_id: int) -> dict[tuple[str, int], tuple[str, str]]:
    """Return the last search of every cooldown row of an instance, expired ones too.

    The reconciler moves the row of a missing or cutoff search to the
    upgrade pass, so the log says which pass sent the search.  A row whose
    log entry is gone (retention, or Clear all logs) says it itself.

    Args:
        instance_id: Owning instance primary key.

    Returns:
        Map of ``(item_type, item_id)`` to the date of the item's last search
        and its ``search_kind``.  An item without a row was never searched,
        or its row was deleted since.
    """
    async with (
        get_db() as db,
        db.execute(
            """
            SELECT c.item_type, c.item_id, c.searched_at,
                   COALESCE(
                       (SELECT sl.search_kind
                          FROM search_log sl
                         WHERE sl.instance_id = c.instance_id
                           AND sl.item_id     = c.item_id
                           AND sl.item_type   = c.item_type
                           AND sl.action      = 'searched'
                         ORDER BY sl.timestamp DESC, sl.id DESC
                         LIMIT 1),
                       c.search_kind
                   ) AS search_kind
              FROM cooldowns c
             WHERE c.instance_id = ?
            """,
            (instance_id,),
        ) as cur,
    ):
        return {
            (row["item_type"], row["item_id"]): (row["searched_at"], row["search_kind"])
            async for row in cur
        }


async def upsert_cooldown(ref: ItemRef, search_kind: str) -> None:
    """Record *ref* as just-searched, upserting any existing row.

    Uses ``INSERT ... ON CONFLICT(instance_id, item_id, item_type) DO
    UPDATE SET searched_at = excluded.searched_at, search_kind =
    excluded.search_kind`` so repeated searches slide both the
    timestamp AND the classification forward.  One row per
    (instance_id, item_id, item_type) carries the kind of the most
    recent search, unless the reconciliation path has since moved the
    row to the upgrade pass; that path reads the column directly
    instead of re-deriving it from search_log.

    Args:
        ref: The (instance, item_id, item_type) triple that was just
            searched.  ``item_type`` serialises through
            :attr:`~enum.StrEnum.value`.
        search_kind: Which pass dispatched the search: ``"missing"``,
            ``"cutoff"``, or ``"upgrade"``.  Required, non-default on
            purpose: callers always know which pass they are in, and
            a default would silently miscategorise cutoff / upgrade
            searches as missing.  The DB CHECK constraint enforces
            the allowed values; passing anything else raises at
            write time.
    """
    now = _iso(_now_utc())
    async with get_db() as db:
        await db.execute(
            """
            INSERT INTO cooldowns (instance_id, item_id, item_type, search_kind, searched_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(instance_id, item_id, item_type)
            DO UPDATE SET
                searched_at = excluded.searched_at,
                search_kind = excluded.search_kind
            """,
            (ref.instance_id, ref.item_id, ref.item_type.value, search_kind, now),
        )
        await db.commit()


async def delete_cooldowns_for_instance(instance_id: int) -> int:
    """Delete every cooldown row for *instance_id*.

    Used by the admin "reset cooldowns" action.  FK-cascaded deletes
    from the instance row are handled at the schema level; this
    function is for the explicit per-instance reset that leaves the
    instance row itself intact.

    Args:
        instance_id: Owning instance primary key.

    Returns:
        Number of rows removed.  ``0`` is valid (the instance never
        had any cooldown records).
    """
    async with get_db() as db:
        cur = await db.execute(
            "DELETE FROM cooldowns WHERE instance_id = ?",
            (instance_id,),
        )
        await db.commit()
        return cur.rowcount or 0
