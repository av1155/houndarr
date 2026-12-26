"""Admin service layer for bulk destructive operations.

Three top-level helpers back the routes under ``/settings/admin``:

* :func:`reset_all_instance_policy`: revert every instance's policy
  columns and pagination cursors to their defaults while preserving
  identity, snapshot and tag-filter columns.
* :func:`clear_all_search_logs`: truncate the ``search_log`` table and
  leave a single audit breadcrumb.
* :func:`factory_reset`: stop the supervisor, delete the SQLite
  database and master-key files, re-initialise fresh state, and reset
  the in-memory auth caches. Used by the Danger zone action. If the
  in-process re-init raises after the on-disk wipe, the route layer
  falls back to a delayed process exit so the orchestrator restarts
  the container; on next boot ``init_db`` + ``ensure_master_key``
  resume from the empty data directory exactly as on first run.

The first two write their rows and the audit breadcrumb in one
transaction, so a failure changes nothing and surfaces as
:class:`~houndarr.errors.ServiceError`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from houndarr.auth import periodic_rate_limit_sweep, reset_auth_caches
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
from houndarr.crypto import ensure_master_key
from houndarr.database import get_db, init_db
from houndarr.engine.search_loop import forget_chronological_walks
from houndarr.engine.supervisor import Supervisor
from houndarr.errors import ServiceError
from houndarr.repositories.instances import InstanceUpdate
from houndarr.repositories.instances import update_instance as update_instance_row
from houndarr.repositories.search_log import (
    delete_all_logs,
    insert_admin_audit,
)
from houndarr.services.instances import (
    LidarrSearchMode,
    ReadarrSearchMode,
    SearchOrder,
    SonarrSearchMode,
    WhisparrV2SearchMode,
    list_instances,
)

logger = logging.getLogger(__name__)


def _policy_defaults() -> dict[str, Any]:
    """Return the column -> default-value dict used by a policy reset.

    Holds every ``instances`` column except identity, timestamps,
    snapshot counters and tag filters, each at the value a newly added
    instance starts with.
    """
    return {
        "missing_enabled": True,
        "batch_size": DEFAULT_BATCH_SIZE,
        "sleep_interval_mins": DEFAULT_SLEEP_INTERVAL_MINUTES,
        "hourly_cap": DEFAULT_HOURLY_CAP,
        "cooldown_days": DEFAULT_COOLDOWN_DAYS,
        "post_release_grace_hrs": DEFAULT_POST_RELEASE_GRACE_HOURS,
        "missing_hot_retry_window_hrs": DEFAULT_MISSING_HOT_RETRY_WINDOW_HOURS,
        "missing_hot_retry_interval_hrs": DEFAULT_MISSING_HOT_RETRY_INTERVAL_HOURS,
        "queue_limit": DEFAULT_QUEUE_LIMIT,
        "cutoff_enabled": False,
        "cutoff_batch_size": DEFAULT_CUTOFF_BATCH_SIZE,
        "cutoff_cooldown_days": DEFAULT_CUTOFF_COOLDOWN_DAYS,
        "cutoff_hourly_cap": DEFAULT_CUTOFF_HOURLY_CAP,
        "cutoff_sonarr_search_mode": SonarrSearchMode(DEFAULT_CUTOFF_SONARR_SEARCH_MODE),
        "cutoff_lidarr_search_mode": LidarrSearchMode(DEFAULT_CUTOFF_LIDARR_SEARCH_MODE),
        "cutoff_readarr_search_mode": ReadarrSearchMode(DEFAULT_CUTOFF_READARR_SEARCH_MODE),
        "sonarr_search_mode": SonarrSearchMode(DEFAULT_SONARR_SEARCH_MODE),
        "lidarr_search_mode": LidarrSearchMode(DEFAULT_LIDARR_SEARCH_MODE),
        "readarr_search_mode": ReadarrSearchMode(DEFAULT_READARR_SEARCH_MODE),
        "whisparr_v2_search_mode": WhisparrV2SearchMode(DEFAULT_WHISPARR_V2_SEARCH_MODE),
        "upgrade_enabled": False,
        "upgrade_batch_size": DEFAULT_UPGRADE_BATCH_SIZE,
        "upgrade_cooldown_days": DEFAULT_UPGRADE_COOLDOWN_DAYS,
        "upgrade_hourly_cap": DEFAULT_UPGRADE_HOURLY_CAP,
        "upgrade_sonarr_search_mode": SonarrSearchMode(DEFAULT_UPGRADE_SONARR_SEARCH_MODE),
        "upgrade_lidarr_search_mode": LidarrSearchMode(DEFAULT_UPGRADE_LIDARR_SEARCH_MODE),
        "upgrade_readarr_search_mode": ReadarrSearchMode(DEFAULT_UPGRADE_READARR_SEARCH_MODE),
        "upgrade_whisparr_v2_search_mode": WhisparrV2SearchMode(
            DEFAULT_UPGRADE_WHISPARR_V2_SEARCH_MODE,
        ),
        "upgrade_series_window_size": DEFAULT_UPGRADE_SERIES_WINDOW_SIZE,
        "allowed_time_window": DEFAULT_ALLOWED_TIME_WINDOW,
        "search_order": SearchOrder(DEFAULT_SEARCH_ORDER),
        # Pagination + upgrade-pool cursors: reset so the next cycle walks
        # the library from the top under the fresh cadence, which is the
        # user expectation after pressing a big "reset" button.
        "missing_page_offset": 1,
        "cutoff_page_offset": 1,
        "upgrade_item_offset": 0,
        "upgrade_series_offset": 0,
    }


async def reset_all_instance_policy(
    *,
    master_key: bytes,
    supervisor: Supervisor | None,
) -> int:
    """Revert every instance's policy columns to :mod:`houndarr.config` defaults.

    Identity (name, type, url, api_key, enabled), ``created_at``, and
    snapshot counters are preserved.  Tag filters are preserved too: clearing a
    protective exclude would widen what the next cycle searches.  Every
    row and the audit breadcrumb commit in one transaction, so a failure
    leaves every instance as it was.  After the commit the supervisor is
    reconciled per row, which starts a loop for an enabled instance that
    has none; running loops re-read the row each cycle.  A cycle already
    in progress keeps the policy it read, but its offset writes skip a
    row the reset changed, so the reset's offsets stand.  A reconcile
    failure is logged and the remaining rows are still reconciled,
    because the reset itself has already committed.

    Args:
        master_key: Fernet master key used to decrypt the stored api_key
            when listing instances.
        supervisor: Running supervisor from ``app.state`` (may be ``None``
            during tests). When present, ``reconcile_instance`` is called
            once per row after the commit.

    Returns:
        Number of instances that were reset.

    Raises:
        ServiceError: Listing or writing failed; nothing was changed.
            The original exception is attached on ``__cause__``.
    """
    payload = InstanceUpdate(**_policy_defaults())
    try:
        instances = await list_instances(master_key=master_key)
        async with get_db() as db:
            for instance in instances:
                await update_instance_row(instance.core.id, payload, master_key=master_key, db=db)
            await insert_admin_audit(
                f"Policy settings reset to defaults for {len(instances)} instance(s) by admin",
                db=db,
            )
            await db.commit()
    except Exception as exc:
        raise ServiceError(f"instance policy reset failed: {exc}") from exc
    forget_chronological_walks()

    if supervisor is not None:
        for instance in instances:
            try:
                await supervisor.reconcile_instance(instance.core.id)
            except Exception:
                logger.exception(
                    "Policy reset: could not start or stop the search loop for instance id=%d",
                    instance.core.id,
                )
    return len(instances)


async def clear_all_search_logs() -> int:
    """Truncate the ``search_log`` table, leaving a single audit breadcrumb.

    The DELETE and the breadcrumb commit in one transaction, so a
    failure keeps every row.

    Returns:
        Number of rows that were removed (excluding the breadcrumb).

    Raises:
        ServiceError: The DELETE or the breadcrumb failed; nothing was
            removed.  The original exception is attached on ``__cause__``.
    """
    try:
        async with get_db() as db:
            removed = await delete_all_logs(db=db)
            await insert_admin_audit(f"Audit log cleared by admin ({removed} rows removed)", db=db)
            await db.commit()
    except Exception as exc:
        raise ServiceError(f"clearing search logs failed: {exc}") from exc
    return removed


async def factory_reset(*, app: FastAPI, data_dir: str) -> None:
    """Wipe Houndarr back to first-run state.

    Stops the running supervisor, deletes the SQLite database files and
    the master-key file under ``data_dir``, re-initialises an empty
    schema, rotates the master key, resets the auth caches, and spins up
    a fresh supervisor with zero instances.

    Any failure raised by the in-process reset pipeline is surfaced
    to the caller as :class:`~houndarr.errors.ServiceError` with the
    original exception on ``__cause__``; file-deletion failures and
    post-deletion re-init failures both land on the same typed
    surface so the route layer can catch it narrowly and fall back
    to a delayed process exit.  The orchestrator restarts the
    container, and on next boot ``init_db`` plus ``ensure_master_key``
    resume from the empty data directory exactly as on first run, so
    no sentinel coordination is required.  On a successful
    in-process re-init the app is in the same state as on first
    boot.

    Args:
        app: The FastAPI application; ``app.state.supervisor`` is replaced
            and ``app.state.master_key`` is rotated.
        data_dir: Directory containing ``houndarr.db*`` and
            ``houndarr.masterkey``. Must match the path the app was
            launched with.

    Raises:
        ServiceError: Any failure raised by the in-process pipeline.
            The original exception is attached on ``__cause__``.
    """
    try:
        await _factory_reset_impl(app=app, data_dir=data_dir)
    except ServiceError:
        # Already typed by an inner boundary (e.g. file deletion); keep
        # the richer message.
        raise
    except Exception as exc:
        logger.exception("Factory reset: unhandled error in re-init")
        raise ServiceError(f"factory reset re-init failed: {exc}") from exc


async def _factory_reset_impl(*, app: FastAPI, data_dir: str) -> None:
    """Factory-reset pipeline; wrapped by :func:`factory_reset`.

    Extracted so the public entrypoint can own the typed-error surface
    without indenting the body inside a top-level try block.  Not
    intended for direct callers outside this module.
    """
    data_path = Path(data_dir)
    db_path = data_path / "houndarr.db"
    paths_to_delete = [
        db_path,
        db_path.with_suffix(".db-wal"),
        db_path.with_suffix(".db-shm"),
        data_path / "houndarr.masterkey",
    ]

    # Stop every background task that touches the database before the
    # on-disk wipe, so none of them race a half-deleted file or wake up
    # on a schema that has not been recreated yet.  The lifespan shutdown
    # stops the same state, so both share one routine.  Imported here so
    # loading the service layer does not load houndarr.app.
    from houndarr.app import _stop_background_work

    await _stop_background_work(app)
    app.state.supervisor = None
    app.state.retention_task = None
    app.state.rate_limit_sweep_task = None

    # app.state.master_key is deliberately not nulled here. Keeping the old
    # key in memory prevents any inflight request that reads it (e.g. the
    # dashboard poll) from hitting ``decrypt(None)`` during the few hundred
    # milliseconds the DB is being rebuilt. The key is atomically replaced
    # once the new one is ready.

    # Close every pooled connection before unlinking the DB files.  On
    # Unix, an unlinked file with an open fd survives as an orphaned
    # inode that subsequent writes through that fd land on; if we leave
    # the pool alive across the unlink, the recreated houndarr.db is an
    # empty file and the running connections still write to the ghost.
    # close_all_pools is idempotent and safe to call before the files are
    # deleted.
    from houndarr.database import close_all_pools

    await close_all_pools()

    try:
        for path in paths_to_delete:
            try:
                path.unlink()
            except FileNotFoundError:
                continue
    except Exception as exc:
        logger.exception("Factory reset: file deletion failed")
        raise ServiceError(f"factory reset file deletion failed: {exc}") from exc

    # On-disk state is wiped at this point. Failures below are wrapped
    # by the outer :func:`factory_reset` entrypoint into ServiceError
    # for the route to catch; the orchestrator restart drops into
    # first-run on the empty data dir.
    await init_db()
    new_key = ensure_master_key(str(data_path))
    app.state.master_key = new_key
    reset_auth_caches()
    forget_chronological_walks()
    new_supervisor = Supervisor(master_key=new_key)
    # Published first, as in the lifespan, so shutdown also stops a partial start.
    app.state.supervisor = new_supervisor
    await new_supervisor.start()
    # Respawn the log-retention loop we cancelled above. Without this,
    # an operator who stays in the same container process after the
    # reset gets unbounded search_log growth until the next restart.
    # Imported here so loading the service layer does not load houndarr.app.
    from houndarr.app import _periodic_log_retention
    from houndarr.config import get_settings

    retention_days = get_settings().log_retention_days
    if retention_days > 0:
        app.state.retention_task = asyncio.create_task(
            _periodic_log_retention(retention_days),
            name="log-retention-loop",
        )
    else:
        app.state.retention_task = None

    # Respawn the rate-limit sweep cancelled above so the bounded-memory
    # guarantee from issue #632 survives an in-process factory reset.
    app.state.rate_limit_sweep_task = asyncio.create_task(
        periodic_rate_limit_sweep(),
        name="rate-limit-sweep-loop",
    )

    # Drop every cached dashboard aggregate from the wiped DB so the
    # next /api/status poll repopulates against the empty schema.
    # invalidate_dashboard_cache is a no-op when no cache is attached
    # (for tests that bypass create_app's lifespan).
    from houndarr.services.metrics import invalidate_dashboard_cache

    invalidate_dashboard_cache(app.state)


def request_process_exit() -> None:
    """Exit the container so the orchestrator can restart from scratch.

    Indirected so tests can patch this out (and so we don't accidentally
    wire a forced exit into a hot path). Used only when
    :func:`factory_reset` raises and the hybrid fallback kicks in.
    """
    logger.warning("Factory reset fallback: exiting process for orchestrator restart")
    os._exit(0)
