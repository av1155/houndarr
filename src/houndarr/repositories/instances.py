"""Instances aggregate: SQL boundary for the ``instances`` table.

The read path (:func:`list_instances`, :func:`get_instance`) plus
:func:`_row_to_instance` and the tolerant column readers keep pre-v13
test rows loadable under the current sub-struct
:class:`~houndarr.services.instances.Instance`.  The write path
(:class:`InstanceInsert`, :class:`InstanceUpdate`,
:func:`insert_instance`, :func:`update_instance`,
:func:`delete_instance`, :func:`update_instance_snapshot`,
:func:`update_instance_offset`) covers every column the service and
the search loop write today.

The :class:`~houndarr.services.instances.Instance` domain dataclass
and the :class:`enum.StrEnum` search-mode classes live in the service
module; this repository imports them so the row mapper can return the
same types callers already consume.  Service writes delegate here via
local imports to avoid an import-time cycle.

API keys are encrypted at rest: every write accepts plaintext, and
the repository runs :func:`houndarr.crypto.encrypt` before touching
SQL.  Every read decrypts via :func:`_row_to_instance`, which flags a
key it cannot decrypt instead of raising.  Payload dataclasses
therefore carry plaintext in their ``api_key`` field; the encrypted
blob never escapes this module.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from enum import StrEnum
from typing import Any

import aiosqlite

from houndarr.config import (
    DEFAULT_ALLOWED_TIME_WINDOW,
    DEFAULT_BATCH_SIZE,
    DEFAULT_COOLDOWN_DAYS,
    DEFAULT_CUTOFF_BATCH_SIZE,
    DEFAULT_CUTOFF_COOLDOWN_DAYS,
    DEFAULT_CUTOFF_HOURLY_CAP,
    DEFAULT_CUTOFF_LIDARR_SEARCH_MODE,
    DEFAULT_CUTOFF_READARR_SEARCH_MODE,
    DEFAULT_CUTOFF_SONARR_SEARCH_MODE,
    DEFAULT_HOURLY_CAP,
    DEFAULT_LIDARR_SEARCH_MODE,
    DEFAULT_MISSING_HOT_RETRY_INTERVAL_HOURS,
    DEFAULT_MISSING_HOT_RETRY_WINDOW_HOURS,
    DEFAULT_POST_RELEASE_GRACE_HOURS,
    DEFAULT_QUEUE_LIMIT,
    DEFAULT_READARR_SEARCH_MODE,
    DEFAULT_SEARCH_ORDER,
    DEFAULT_SLEEP_INTERVAL_MINUTES,
    DEFAULT_SONARR_SEARCH_MODE,
    DEFAULT_UPGRADE_BATCH_SIZE,
    DEFAULT_UPGRADE_COOLDOWN_DAYS,
    DEFAULT_UPGRADE_HOURLY_CAP,
    DEFAULT_UPGRADE_LIDARR_SEARCH_MODE,
    DEFAULT_UPGRADE_READARR_SEARCH_MODE,
    DEFAULT_UPGRADE_SERIES_WINDOW_SIZE,
    DEFAULT_UPGRADE_SONARR_SEARCH_MODE,
    DEFAULT_UPGRADE_WHISPARR_V2_SEARCH_MODE,
    DEFAULT_WHISPARR_V2_SEARCH_MODE,
)
from houndarr.crypto import InvalidToken, decrypt, encrypt
from houndarr.database import get_db
from houndarr.services.instances import (
    CutoffPolicy,
    Instance,
    InstanceCore,
    InstanceTimestamps,
    InstanceType,
    LidarrSearchMode,
    MissingPolicy,
    OffsetColumn,
    ReadarrSearchMode,
    RuntimeSnapshot,
    SchedulePolicy,
    SearchOrder,
    SonarrSearchMode,
    TagFilterPolicy,
    UpgradePolicy,
    WhisparrV2SearchMode,
)


def _parse_tag_labels(value: str) -> tuple[str, ...]:
    """Split a comma-separated tag-label column into a normalised tuple.

    Empty entries are dropped; remaining labels are stripped and
    lowercased so the engine's filter comparison is case-insensitive
    against operator-typed input.  Issue #637.
    """
    if not value:
        return ()
    seen: list[str] = []
    for raw in value.split(","):
        label = raw.strip().lower()
        if label and label not in seen:
            seen.append(label)
    return tuple(seen)


def _serialise_tag_labels(labels: tuple[str, ...]) -> str:
    """Inverse of :func:`_parse_tag_labels`: tuple -> comma-joined string.

    Empty tuple -> empty string, which matches the column default in
    the v20 migration.
    """
    return ",".join(labels)


def _optional_row_int(row: aiosqlite.Row, key: str) -> int:
    """Return ``row[key]`` coerced to int, or ``0`` when the column is absent.

    Some tests seed the ``instances`` table with the pre-v13 column
    set (no ``monitored_total`` / ``unreleased_count`` /
    ``snapshot_refreshed_at``); this helper keeps those rows readable
    against the current dataclass without a migration.

    Args:
        row: aiosqlite row, typically from a ``SELECT *`` against
            the ``instances`` table.
        key: Column name to read.

    Returns:
        The column's value as an int, or ``0`` when the column or
        value is absent (``None``).
    """
    try:
        val = row[key]
    except (IndexError, KeyError):
        return 0
    return int(val) if val is not None else 0


def _optional_row_str(row: aiosqlite.Row, key: str) -> str:
    """Return ``row[key]`` coerced to str, or ``''`` when the column is absent.

    Args:
        row: aiosqlite row, typically from a ``SELECT *`` against
            the ``instances`` table.
        key: Column name to read.

    Returns:
        The column's value as a string, or ``''`` when the column
        or value is absent (``None``).
    """
    try:
        val = row[key]
    except (IndexError, KeyError):
        return ""
    return str(val) if val is not None else ""


def _row_to_instance(row: aiosqlite.Row, master_key: bytes) -> Instance:
    """Map an aiosqlite row to a decrypted :class:`Instance`.

    Decrypts ``encrypted_api_key`` with *master_key* and coerces each
    ``*_search_mode`` / ``search_order`` column through the matching
    :class:`enum.StrEnum`.  ``monitored_total`` / ``unreleased_count``
    / ``snapshot_refreshed_at`` route through the tolerant optional
    helpers so older test fixtures keep deserialising.

    A key encrypted under another master key reads as ``''`` with
    ``api_key_unreadable`` set, so one lost ``houndarr.masterkey`` never
    hides the instance from the pages where its key can be entered again.

    Args:
        row: ``SELECT *`` row from the ``instances`` table.
        master_key: Fernet key used to decrypt ``encrypted_api_key``.

    Returns:
        A fully-populated :class:`Instance` with a plaintext
        ``api_key``, or a flagged empty one.
    """
    try:
        api_key = decrypt(row["encrypted_api_key"], master_key)
        unreadable = False
    except InvalidToken:
        api_key = ""
        unreadable = True
    return Instance(
        core=InstanceCore(
            id=row["id"],
            name=row["name"],
            type=InstanceType(row["type"]),
            url=row["url"],
            api_key=api_key,
            enabled=bool(row["enabled"]),
            api_key_unreadable=unreadable,
        ),
        missing=MissingPolicy(
            missing_enabled=bool(row["missing_enabled"]),
            batch_size=row["batch_size"],
            sleep_interval_mins=row["sleep_interval_mins"],
            hourly_cap=row["hourly_cap"],
            cooldown_days=row["cooldown_days"],
            post_release_grace_hrs=row["post_release_grace_hrs"],
            missing_hot_retry_window_hrs=row["missing_hot_retry_window_hrs"],
            missing_hot_retry_interval_hrs=row["missing_hot_retry_interval_hrs"],
            queue_limit=row["queue_limit"],
            sonarr_search_mode=SonarrSearchMode(row["sonarr_search_mode"]),
            lidarr_search_mode=LidarrSearchMode(row["lidarr_search_mode"]),
            readarr_search_mode=ReadarrSearchMode(row["readarr_search_mode"]),
            whisparr_v2_search_mode=WhisparrV2SearchMode(row["whisparr_v2_search_mode"]),
        ),
        cutoff=CutoffPolicy(
            cutoff_enabled=bool(row["cutoff_enabled"]),
            cutoff_batch_size=row["cutoff_batch_size"],
            cutoff_cooldown_days=row["cutoff_cooldown_days"],
            cutoff_hourly_cap=row["cutoff_hourly_cap"],
            cutoff_sonarr_search_mode=SonarrSearchMode(row["cutoff_sonarr_search_mode"]),
            cutoff_lidarr_search_mode=LidarrSearchMode(row["cutoff_lidarr_search_mode"]),
            cutoff_readarr_search_mode=ReadarrSearchMode(row["cutoff_readarr_search_mode"]),
        ),
        upgrade=UpgradePolicy(
            upgrade_enabled=bool(row["upgrade_enabled"]),
            upgrade_batch_size=row["upgrade_batch_size"],
            upgrade_cooldown_days=row["upgrade_cooldown_days"],
            upgrade_hourly_cap=row["upgrade_hourly_cap"],
            upgrade_sonarr_search_mode=SonarrSearchMode(row["upgrade_sonarr_search_mode"]),
            upgrade_lidarr_search_mode=LidarrSearchMode(row["upgrade_lidarr_search_mode"]),
            upgrade_readarr_search_mode=ReadarrSearchMode(row["upgrade_readarr_search_mode"]),
            upgrade_whisparr_v2_search_mode=WhisparrV2SearchMode(
                row["upgrade_whisparr_v2_search_mode"]
            ),
            upgrade_item_offset=row["upgrade_item_offset"],
            upgrade_series_offset=row["upgrade_series_offset"],
            upgrade_series_window_size=row["upgrade_series_window_size"],
        ),
        schedule=SchedulePolicy(
            allowed_time_window=row["allowed_time_window"],
            search_order=SearchOrder(row["search_order"]),
            missing_page_offset=row["missing_page_offset"],
            cutoff_page_offset=row["cutoff_page_offset"],
        ),
        tag_filter=TagFilterPolicy(
            include=_parse_tag_labels(_optional_row_str(row, "tag_filter_include")),
            exclude=_parse_tag_labels(_optional_row_str(row, "tag_filter_exclude")),
            missing_exclude=_parse_tag_labels(_optional_row_str(row, "tag_filter_missing_exclude")),
            cutoff_exclude=_parse_tag_labels(_optional_row_str(row, "tag_filter_cutoff_exclude")),
            upgrade_exclude=_parse_tag_labels(_optional_row_str(row, "tag_filter_upgrade_exclude")),
        ),
        snapshot=RuntimeSnapshot(
            monitored_total=_optional_row_int(row, "monitored_total"),
            unreleased_count=_optional_row_int(row, "unreleased_count"),
            snapshot_refreshed_at=_optional_row_str(row, "snapshot_refreshed_at"),
        ),
        timestamps=InstanceTimestamps(
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        ),
    )


def is_possible_id(instance_id: int) -> bool:
    """Return True when SQLite can hold *instance_id*; binding a larger number raises."""
    return -(2**63) <= instance_id < 2**63


async def get_instance(instance_id: int, *, master_key: bytes) -> Instance | None:
    """Fetch one instance row by primary key.

    Args:
        instance_id: Primary key of the row to read.
        master_key: Fernet key used to decrypt the stored API key.

    Returns:
        Decrypted :class:`Instance`, or ``None`` when no row exists
        for *instance_id*.
    """
    if not is_possible_id(instance_id):
        return None
    async with get_db() as db:
        async with db.execute("SELECT * FROM instances WHERE id = ?", (instance_id,)) as cur:
            row = await cur.fetchone()
    if row is None:
        return None
    return _row_to_instance(row, master_key)


async def list_instances(*, master_key: bytes) -> list[Instance]:
    """Return every instance row in stable id order.

    Args:
        master_key: Fernet key used to decrypt each stored API key.

    Returns:
        List of decrypted :class:`Instance` objects (may be empty);
        sort order is ``id ASC`` so the UI's row ordering matches
        insertion order.
    """
    async with get_db() as db:
        async with db.execute("SELECT * FROM instances ORDER BY id ASC") as cur:
            rows = await cur.fetchall()
    return [_row_to_instance(r, master_key) for r in rows]


@dataclass(frozen=True, slots=True)
class InstanceInsert:
    """Payload for :func:`insert_instance`.

    Mirrors the columns written by the concrete SQL.  ``api_key`` is
    the plaintext value; :func:`insert_instance` encrypts it before
    the row lands.  Every field carries a default that matches the
    ``instances`` table DDL, so the three identifying fields
    (``name`` / ``type`` / ``url``) plus ``api_key`` are the only
    mandatory inputs for the common UI-driven create path.
    ``created_at`` and ``updated_at`` are not exposed here because
    SQLite fills them from the ``DEFAULT strftime(...)`` column spec.
    """

    name: str
    type: InstanceType
    url: str
    api_key: str
    enabled: bool = True
    missing_enabled: bool = True
    batch_size: int = DEFAULT_BATCH_SIZE
    sleep_interval_mins: int = DEFAULT_SLEEP_INTERVAL_MINUTES
    hourly_cap: int = DEFAULT_HOURLY_CAP
    cooldown_days: int = DEFAULT_COOLDOWN_DAYS
    post_release_grace_hrs: int = DEFAULT_POST_RELEASE_GRACE_HOURS
    missing_hot_retry_window_hrs: int = DEFAULT_MISSING_HOT_RETRY_WINDOW_HOURS
    missing_hot_retry_interval_hrs: int = DEFAULT_MISSING_HOT_RETRY_INTERVAL_HOURS
    queue_limit: int = DEFAULT_QUEUE_LIMIT
    cutoff_enabled: bool = False
    cutoff_batch_size: int = DEFAULT_CUTOFF_BATCH_SIZE
    cutoff_cooldown_days: int = DEFAULT_CUTOFF_COOLDOWN_DAYS
    cutoff_hourly_cap: int = DEFAULT_CUTOFF_HOURLY_CAP
    cutoff_sonarr_search_mode: SonarrSearchMode = SonarrSearchMode(
        DEFAULT_CUTOFF_SONARR_SEARCH_MODE
    )
    cutoff_lidarr_search_mode: LidarrSearchMode = LidarrSearchMode(
        DEFAULT_CUTOFF_LIDARR_SEARCH_MODE
    )
    cutoff_readarr_search_mode: ReadarrSearchMode = ReadarrSearchMode(
        DEFAULT_CUTOFF_READARR_SEARCH_MODE
    )
    sonarr_search_mode: SonarrSearchMode = SonarrSearchMode(DEFAULT_SONARR_SEARCH_MODE)
    lidarr_search_mode: LidarrSearchMode = LidarrSearchMode(DEFAULT_LIDARR_SEARCH_MODE)
    readarr_search_mode: ReadarrSearchMode = ReadarrSearchMode(DEFAULT_READARR_SEARCH_MODE)
    whisparr_v2_search_mode: WhisparrV2SearchMode = WhisparrV2SearchMode(
        DEFAULT_WHISPARR_V2_SEARCH_MODE
    )
    upgrade_enabled: bool = False
    upgrade_batch_size: int = DEFAULT_UPGRADE_BATCH_SIZE
    upgrade_cooldown_days: int = DEFAULT_UPGRADE_COOLDOWN_DAYS
    upgrade_hourly_cap: int = DEFAULT_UPGRADE_HOURLY_CAP
    upgrade_sonarr_search_mode: SonarrSearchMode = SonarrSearchMode(
        DEFAULT_UPGRADE_SONARR_SEARCH_MODE
    )
    upgrade_lidarr_search_mode: LidarrSearchMode = LidarrSearchMode(
        DEFAULT_UPGRADE_LIDARR_SEARCH_MODE
    )
    upgrade_readarr_search_mode: ReadarrSearchMode = ReadarrSearchMode(
        DEFAULT_UPGRADE_READARR_SEARCH_MODE
    )
    upgrade_whisparr_v2_search_mode: WhisparrV2SearchMode = WhisparrV2SearchMode(
        DEFAULT_UPGRADE_WHISPARR_V2_SEARCH_MODE
    )
    upgrade_series_window_size: int = DEFAULT_UPGRADE_SERIES_WINDOW_SIZE
    allowed_time_window: str = DEFAULT_ALLOWED_TIME_WINDOW
    search_order: SearchOrder = SearchOrder(DEFAULT_SEARCH_ORDER)
    # Comma-separated, lowercased tag labels.  Empty string means no filter.
    # Resolved to numeric tag IDs at engine-cycle time (issue #637).
    tag_filter_include: str = ""
    tag_filter_exclude: str = ""
    tag_filter_missing_exclude: str = ""
    tag_filter_cutoff_exclude: str = ""
    tag_filter_upgrade_exclude: str = ""


@dataclass(frozen=True, slots=True)
class InstanceUpdate:
    """Payload for :func:`update_instance`.

    Every field is optional with ``None`` as the "do not touch"
    sentinel.  This is safe because every updatable column is
    non-nullable at the schema level, so no field's domain includes
    ``None`` legitimately.  ``api_key``, when supplied, is plaintext;
    :func:`update_instance` re-encrypts it.  The three snapshot
    columns are included so the update surface matches the table
    schema exactly, even though the supervisor's snapshot refresh
    writes them through :func:`update_instance_snapshot`.  The four
    offset columns are written here by the Edit save and the policy
    reset; a search cycle writes them through
    :func:`update_instance_offset`.
    """

    name: str | None = None
    type: InstanceType | None = None
    url: str | None = None
    api_key: str | None = None
    enabled: bool | None = None
    missing_enabled: bool | None = None
    batch_size: int | None = None
    sleep_interval_mins: int | None = None
    hourly_cap: int | None = None
    cooldown_days: int | None = None
    post_release_grace_hrs: int | None = None
    missing_hot_retry_window_hrs: int | None = None
    missing_hot_retry_interval_hrs: int | None = None
    queue_limit: int | None = None
    cutoff_enabled: bool | None = None
    cutoff_batch_size: int | None = None
    cutoff_cooldown_days: int | None = None
    cutoff_hourly_cap: int | None = None
    cutoff_sonarr_search_mode: SonarrSearchMode | None = None
    cutoff_lidarr_search_mode: LidarrSearchMode | None = None
    cutoff_readarr_search_mode: ReadarrSearchMode | None = None
    sonarr_search_mode: SonarrSearchMode | None = None
    lidarr_search_mode: LidarrSearchMode | None = None
    readarr_search_mode: ReadarrSearchMode | None = None
    whisparr_v2_search_mode: WhisparrV2SearchMode | None = None
    upgrade_enabled: bool | None = None
    upgrade_batch_size: int | None = None
    upgrade_cooldown_days: int | None = None
    upgrade_hourly_cap: int | None = None
    upgrade_sonarr_search_mode: SonarrSearchMode | None = None
    upgrade_lidarr_search_mode: LidarrSearchMode | None = None
    upgrade_readarr_search_mode: ReadarrSearchMode | None = None
    upgrade_whisparr_v2_search_mode: WhisparrV2SearchMode | None = None
    upgrade_item_offset: int | None = None
    upgrade_series_offset: int | None = None
    upgrade_series_window_size: int | None = None
    missing_page_offset: int | None = None
    cutoff_page_offset: int | None = None
    allowed_time_window: str | None = None
    search_order: SearchOrder | None = None
    tag_filter_include: str | None = None
    tag_filter_exclude: str | None = None
    tag_filter_missing_exclude: str | None = None
    tag_filter_cutoff_exclude: str | None = None
    tag_filter_upgrade_exclude: str | None = None
    monitored_total: int | None = None
    unreleased_count: int | None = None
    snapshot_refreshed_at: str | None = None


# Columns whose value maps through ``StrEnum.value`` on the write path.
# Declared once so _sql_value_for stays table-driven instead of a
# long if / elif ladder that drifts as columns are added.
_ENUM_UPDATE_FIELDS: frozenset[str] = frozenset(
    {
        "type",
        "sonarr_search_mode",
        "lidarr_search_mode",
        "readarr_search_mode",
        "whisparr_v2_search_mode",
        "cutoff_sonarr_search_mode",
        "cutoff_lidarr_search_mode",
        "cutoff_readarr_search_mode",
        "upgrade_sonarr_search_mode",
        "upgrade_lidarr_search_mode",
        "upgrade_readarr_search_mode",
        "upgrade_whisparr_v2_search_mode",
        "search_order",
    }
)

# Columns stored as INTEGER that the dataclass exposes as bool.
_BOOL_UPDATE_FIELDS: frozenset[str] = frozenset(
    {
        "enabled",
        "missing_enabled",
        "cutoff_enabled",
        "upgrade_enabled",
    }
)

# Columns whose write-side database column name differs from the
# dataclass field name.  Only ``api_key`` differs today; the rest
# map 1:1.
_FIELD_TO_COLUMN: dict[str, str] = {"api_key": "encrypted_api_key"}


def _sql_column_for(field_name: str) -> str:
    """Return the SQL column name for a payload field."""
    return _FIELD_TO_COLUMN.get(field_name, field_name)


def _sql_value_for(field_name: str, value: Any, master_key: bytes) -> Any:
    """Coerce a payload value to the form SQLite wants.

    Handles the three divergences between the Pythonic payload field
    type and the SQLite column type:

    - ``api_key`` is encrypted before storage.
    - ``StrEnum`` values flatten to their underlying string.
    - ``bool`` becomes ``int`` (SQLite stores 0 / 1 for BOOLEAN
      columns declared as INTEGER).
    """
    if field_name == "api_key":
        return encrypt(str(value), master_key)
    if field_name in _ENUM_UPDATE_FIELDS and isinstance(value, StrEnum):
        return value.value
    if field_name in _BOOL_UPDATE_FIELDS:
        return int(bool(value))
    return value


async def insert_instance(payload: InstanceInsert, *, master_key: bytes) -> int:
    """Insert a new instance row and return the assigned primary key.

    Args:
        payload: Fully-populated :class:`InstanceInsert` describing
            the new row.  ``api_key`` is plaintext; this function
            encrypts it with *master_key* before the INSERT.
        master_key: Fernet key used to encrypt ``api_key``.

    Returns:
        The ``id`` SQLite assigned to the new row.
    """
    encrypted = encrypt(payload.api_key, master_key)
    async with get_db() as db:
        cur = await db.execute(
            """
            INSERT INTO instances (
                name, type, url, encrypted_api_key,
                enabled, missing_enabled, batch_size, sleep_interval_mins,
                hourly_cap, cooldown_days, post_release_grace_hrs,
                missing_hot_retry_window_hrs, missing_hot_retry_interval_hrs, queue_limit,
                cutoff_enabled, cutoff_batch_size, cutoff_cooldown_days, cutoff_hourly_cap,
                cutoff_sonarr_search_mode, cutoff_lidarr_search_mode,
                cutoff_readarr_search_mode,
                sonarr_search_mode, lidarr_search_mode, readarr_search_mode,
                whisparr_v2_search_mode,
                upgrade_enabled, upgrade_batch_size, upgrade_cooldown_days,
                upgrade_hourly_cap,
                upgrade_sonarr_search_mode, upgrade_lidarr_search_mode,
                upgrade_readarr_search_mode, upgrade_whisparr_v2_search_mode,
                upgrade_series_window_size,
                allowed_time_window, search_order,
                tag_filter_include, tag_filter_exclude, tag_filter_missing_exclude,
                tag_filter_cutoff_exclude, tag_filter_upgrade_exclude
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?
            )
            """,
            (
                payload.name,
                payload.type.value,
                payload.url,
                encrypted,
                int(payload.enabled),
                int(payload.missing_enabled),
                payload.batch_size,
                payload.sleep_interval_mins,
                payload.hourly_cap,
                payload.cooldown_days,
                payload.post_release_grace_hrs,
                payload.missing_hot_retry_window_hrs,
                payload.missing_hot_retry_interval_hrs,
                payload.queue_limit,
                int(payload.cutoff_enabled),
                payload.cutoff_batch_size,
                payload.cutoff_cooldown_days,
                payload.cutoff_hourly_cap,
                payload.cutoff_sonarr_search_mode.value,
                payload.cutoff_lidarr_search_mode.value,
                payload.cutoff_readarr_search_mode.value,
                payload.sonarr_search_mode.value,
                payload.lidarr_search_mode.value,
                payload.readarr_search_mode.value,
                payload.whisparr_v2_search_mode.value,
                int(payload.upgrade_enabled),
                payload.upgrade_batch_size,
                payload.upgrade_cooldown_days,
                payload.upgrade_hourly_cap,
                payload.upgrade_sonarr_search_mode.value,
                payload.upgrade_lidarr_search_mode.value,
                payload.upgrade_readarr_search_mode.value,
                payload.upgrade_whisparr_v2_search_mode.value,
                payload.upgrade_series_window_size,
                payload.allowed_time_window,
                payload.search_order.value,
                payload.tag_filter_include,
                payload.tag_filter_exclude,
                payload.tag_filter_missing_exclude,
                payload.tag_filter_cutoff_exclude,
                payload.tag_filter_upgrade_exclude,
            ),
        )
        await db.commit()
        row_id = cur.lastrowid
        assert row_id is not None
        return row_id


async def update_instance(
    instance_id: int,
    payload: InstanceUpdate,
    *,
    master_key: bytes,
    db: aiosqlite.Connection | None = None,
) -> None:
    """Partially update the instance row for *instance_id*.

    Every non-``None`` field in *payload* becomes a ``column = ?``
    assignment.  The SQL also bumps ``updated_at`` to ``now``
    whenever at least one field is supplied, mirroring the pre-D.4
    behaviour.  When every payload field is ``None`` this function is
    a no-op (no SQL is executed), so callers can pass a blank
    :class:`InstanceUpdate` cheaply.

    Args:
        instance_id: Primary key of the row to update.
        payload: :class:`InstanceUpdate` describing the partial
            update.  ``api_key``, when set, is plaintext.
        master_key: Fernet key used to re-encrypt ``api_key`` when
            it is part of the update.
        db: Connection of a transaction the caller owns.  The update
            runs on it uncommitted; without it, the update commits on
            its own pooled connection.
    """
    assignments: list[str] = []
    values: list[Any] = []

    for field in fields(payload):
        value = getattr(payload, field.name)
        if value is None:
            continue
        assignments.append(f"{_sql_column_for(field.name)} = ?")
        values.append(_sql_value_for(field.name, value, master_key))

    if not assignments:
        return

    assignments.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')")
    values.append(instance_id)
    sql = f"UPDATE instances SET {', '.join(assignments)} WHERE id = ?"  # noqa: S608  # nosec
    if db is not None:
        await db.execute(sql, values)  # nosem
        return
    async with get_db() as conn:
        await conn.execute(sql, values)  # nosem
        await conn.commit()


async def delete_instance(instance_id: int) -> bool:
    """Delete the instance row for *instance_id*.

    Cooldown rows cascade via the FK declaration; ``search_log`` rows
    set their ``instance_id`` to NULL per ``ON DELETE SET NULL``.

    Args:
        instance_id: Primary key of the row to delete.

    Returns:
        ``True`` when a row was removed, ``False`` when no row
        matched the id.
    """
    if not is_possible_id(instance_id):
        return False
    async with get_db() as db:
        cur = await db.execute("DELETE FROM instances WHERE id = ?", (instance_id,))
        await db.commit()
        return (cur.rowcount or 0) > 0


async def update_instance_snapshot(
    instance_id: int,
    *,
    monitored_total: int,
    unreleased_count: int,
) -> None:
    """Write the three snapshot columns for *instance_id*.

    Kept as a dedicated function rather than routed through
    :func:`update_instance` because the supervisor refreshes
    snapshots on a hot path and writing the literal ``strftime``
    for ``snapshot_refreshed_at`` is clearer as a one-shot SQL
    statement than as a payload transformation.  ``updated_at`` is
    refreshed alongside so downstream ``last_modified`` displays
    stay coherent.

    Args:
        instance_id: Primary key of the row to update.
        monitored_total: New value for ``monitored_total``.
        unreleased_count: New value for ``unreleased_count``.
    """
    async with get_db() as db:
        await db.execute(
            "UPDATE instances SET"
            " monitored_total = ?,"
            " unreleased_count = ?,"
            " snapshot_refreshed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),"
            " updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
            " WHERE id = ?",
            (int(monitored_total), int(unreleased_count), instance_id),
        )
        await db.commit()


# The mode check catches a reset or a mode-changing save that wrote back the cycle's start value.
_OFFSET_UPDATE_SQL: dict[OffsetColumn, str] = {
    "missing_page_offset": (
        "UPDATE instances SET missing_page_offset = ?,"
        " updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
        " WHERE id = ? AND missing_page_offset = ?"
        " AND search_order = 'chronological' AND missing_enabled <> 0"
    ),
    "cutoff_page_offset": (
        "UPDATE instances SET cutoff_page_offset = ?,"
        " updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
        " WHERE id = ? AND cutoff_page_offset = ?"
        " AND search_order = 'chronological' AND cutoff_enabled <> 0"
    ),
    "upgrade_item_offset": (
        "UPDATE instances SET upgrade_item_offset = ?,"
        " updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
        " WHERE id = ? AND upgrade_item_offset = ?"
        " AND search_order = 'chronological' AND upgrade_enabled <> 0"
    ),
    "upgrade_series_offset": (
        "UPDATE instances SET upgrade_series_offset = ?,"
        " updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
        " WHERE id = ? AND upgrade_series_offset = ? AND upgrade_enabled <> 0"
    ),
}


async def update_instance_offset(
    instance_id: int,
    column: OffsetColumn,
    *,
    expected: int,
    value: int,
) -> bool:
    """Write a search cycle's advanced offset only if the row still matches the cycle.

    The row must still hold *expected* in *column*, and still have the
    pass on and the search order that advance *column* (the series offset
    rotates in either order).  A reset (which turns those modes off), an
    Edit save that moved the offset or turned that pass or Chronological
    order off, and a newer cycle that moved the offset therefore keep
    their value.  A row that holds the cycle's start value and mode
    again, such as after a save that wrote page 1 back and kept the mode,
    cannot be told apart from an unchanged one, so the cycle's value
    lands, as if the change had come just before the cycle.
    ``updated_at`` is bumped on a write.

    Args:
        instance_id: Primary key of the row to update.
        column: The offset column the cycle advanced.
        expected: The value the cycle read for *column*.
        value: The advanced value to store.

    Returns:
        ``True`` when the row matched and was written, ``False`` when it
        no longer holds *expected* or that mode, or no longer exists.

    Raises:
        KeyError: *column* is not one of the four offset columns.
    """
    sql = _OFFSET_UPDATE_SQL[column]
    async with get_db() as db:
        cur = await db.execute(sql, (value, instance_id, expected))
        await db.commit()
        return (cur.rowcount or 0) > 0
