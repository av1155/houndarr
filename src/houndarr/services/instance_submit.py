"""Instance submit service: orchestration for create + update routes.

Owns the full validation, connection-test, and persistence
orchestration for :mod:`houndarr.routes.settings.instances` so the
route handlers stay pure form-parse-and-render shells.  Each service
function performs the same sequence of steps:

1. Parse the raw ``type`` string into :class:`InstanceType`.
2. Run the URL / time-window / cutoff-control / upgrade-control
   validators and surface the first failure as
   :class:`~houndarr.errors.InstanceValidationError`.
3. Gate on the ``connection_verified`` flag (the UI requires a
   green "test connection" before save).
4. Run a live connection test via :func:`check_connection` and
   :func:`type_mismatch_message`, refusing to persist when the
   remote app is unreachable or reports the wrong type.
5. Resolve each pass's per-app ``*_search_mode`` form values into a
   :class:`SearchModes`.
6. Parse the ``search_order`` form value into :class:`SearchOrder`.
7. Persist via :func:`create_instance` / :func:`update_instance` and
   return the resulting :class:`Instance`.

Errors carry a human-readable message that the route renders into
the connection-status guard banner via
:func:`connection_guard_response`.  The service raises rather than
returning a tagged tuple so the caller's happy path stays linear.

The static validators, :data:`API_KEY_UNCHANGED`, and
:func:`check_connection` live in
:mod:`houndarr.services.instance_validation`; this module depends
only on neighbouring services instead of reaching back across the
route boundary.
"""

from __future__ import annotations

from dataclasses import dataclass

from houndarr.engine.search_loop import forget_chronological_walks
from houndarr.errors import InstanceValidationError
from houndarr.services.instance_validation import (
    API_KEY_MISSING_MESSAGE,
    API_KEY_UNCHANGED,
    STORED_KEY_UNREADABLE_MESSAGE,
    SearchModes,
    check_connection,
    resolve_search_modes,
    type_mismatch_message,
    validate_cutoff_controls,
    validate_missing_controls,
    validate_missing_hot_retry_controls,
    validate_tag_filter,
    validate_upgrade_controls,
)
from houndarr.services.instances import (
    Instance,
    InstanceType,
    SearchOrder,
    WhisparrV2SearchMode,
    create_instance,
    get_instance,
    update_instance,
)
from houndarr.services.time_window import (
    format_ranges,
    parse_time_window,
    validate_allowed_time_window,
)
from houndarr.services.url_validation import validate_instance_url


class InstanceNotFoundError(InstanceValidationError):
    """Raised by :func:`submit_update` when the target instance id is missing.

    The route shows it in the dialog like a connection refusal, since an
    instance deleted elsewhere can no longer be saved.  Inherits from
    :class:`~houndarr.errors.InstanceValidationError` (and therefore
    :class:`~houndarr.errors.ServiceError`) so the broader
    error-handling discipline still applies.
    """


class InstanceSettingsError(InstanceValidationError):
    """Raised when a search setting is refused, as opposed to the connection.

    The route answers it without the connection-failure trigger, so the
    dialog keeps a tested connection verified and Save enabled while the
    user fixes the setting.
    """


def _parse_type(raw: str) -> InstanceType:
    """Parse the form's raw ``type`` string into :class:`InstanceType`."""
    try:
        return InstanceType(raw)
    except ValueError as exc:
        raise InstanceValidationError("Invalid instance type.") from exc


def _parse_search_order(raw: str) -> SearchOrder:
    """Parse the form's raw ``search_order`` string into :class:`SearchOrder`."""
    try:
        return SearchOrder(raw)
    except ValueError as exc:
        raise InstanceSettingsError("Invalid search order.") from exc


@dataclass(frozen=True, slots=True)
class _FormCanonical:
    """Canonical form values returned by :func:`_validate_form`.

    Keeps the validator's return shape extensible: previously the
    function returned a single canonical-time-window string, which
    forced new canonical values (tag-filter lists) to be re-validated
    at the call site.  Bundling them here lets the call site read each
    field by name and avoids parameter sprawl when the next form
    control gets added.
    """

    allowed_time_window: str
    tag_filter_include: str
    tag_filter_exclude: str
    tag_filter_missing_exclude: str
    tag_filter_cutoff_exclude: str
    tag_filter_upgrade_exclude: str


def _canonical_tag_labels(raw: str, field_label: str) -> str:
    """Return canonical labels for one tag field or raise its validation error."""
    error, canonical = validate_tag_filter(raw, field_label=field_label)
    if error is not None:
        raise InstanceSettingsError(error)
    return canonical


async def _validate_form(
    *,
    url: str,
    allowed_time_window: str,
    batch_size: int,
    sleep_interval_mins: int,
    hourly_cap: int,
    cooldown_days: int,
    post_release_grace_hrs: int,
    queue_limit: int,
    cutoff_batch_size: int,
    cutoff_cooldown_days: int,
    cutoff_hourly_cap: int,
    missing_hot_retry_window_hrs: int,
    missing_hot_retry_interval_hrs: int,
    upgrade_batch_size: int,
    upgrade_cooldown_days: int,
    upgrade_hourly_cap: int,
    upgrade_series_window_size: int,
    tag_filter_include: str,
    tag_filter_exclude: str,
    tag_filter_missing_exclude: str,
    tag_filter_cutoff_exclude: str,
    tag_filter_upgrade_exclude: str,
) -> _FormCanonical:
    """Run every static validator and return canonical form values.

    Raises:
        InstanceValidationError: The URL failed; message is the
            form-level string the user sees in the guard banner.
        InstanceSettingsError: The first failing search setting.
    """
    url_error = await validate_instance_url(url)
    if url_error is not None:
        raise InstanceValidationError(url_error)

    window_error = validate_allowed_time_window(allowed_time_window)
    if window_error is not None:
        raise InstanceSettingsError(window_error)

    missing_error = validate_missing_controls(
        batch_size=batch_size,
        sleep_interval_mins=sleep_interval_mins,
        hourly_cap=hourly_cap,
        cooldown_days=cooldown_days,
        post_release_grace_hrs=post_release_grace_hrs,
        queue_limit=queue_limit,
    )
    if missing_error is not None:
        raise InstanceSettingsError(missing_error)

    cutoff_error = validate_cutoff_controls(
        cutoff_batch_size, cutoff_cooldown_days, cutoff_hourly_cap
    )
    if cutoff_error is not None:
        raise InstanceSettingsError(cutoff_error)

    hot_retry_error = validate_missing_hot_retry_controls(
        missing_hot_retry_window_hrs,
        missing_hot_retry_interval_hrs,
    )
    if hot_retry_error is not None:
        raise InstanceSettingsError(hot_retry_error)

    upgrade_error = validate_upgrade_controls(
        upgrade_batch_size, upgrade_cooldown_days, upgrade_hourly_cap, upgrade_series_window_size
    )
    if upgrade_error is not None:
        raise InstanceSettingsError(upgrade_error)

    # Keyword arguments evaluate in order, so the first failing field wins.
    return _FormCanonical(
        allowed_time_window=format_ranges(parse_time_window(allowed_time_window)),
        tag_filter_include=_canonical_tag_labels(tag_filter_include, "Tag Filter · Include"),
        tag_filter_exclude=_canonical_tag_labels(tag_filter_exclude, "Tag Filter · Exclude"),
        tag_filter_missing_exclude=_canonical_tag_labels(
            tag_filter_missing_exclude, "Missing Tag Exclude"
        ),
        tag_filter_cutoff_exclude=_canonical_tag_labels(
            tag_filter_cutoff_exclude, "Cutoff Tag Exclude"
        ),
        tag_filter_upgrade_exclude=_canonical_tag_labels(
            tag_filter_upgrade_exclude, "Upgrade Tag Exclude"
        ),
    )


async def _verify_remote(
    instance_type: InstanceType, url: str, api_key: str, *, blocked_message: str
) -> None:
    """Run the live connection test and refuse on unreachable / type mismatch.

    Raises:
        InstanceValidationError: When the remote rejects the request,
            the URL is unreachable, or the remote's app name and
            version do not match *instance_type*.
    """
    check = await check_connection(instance_type, url, api_key)
    if not check.reachable:
        raise InstanceValidationError(blocked_message)
    mismatch = type_mismatch_message(check, instance_type)
    if mismatch is not None:
        raise InstanceValidationError(mismatch)


def _resolve_modes_or_raise(
    instance_type: InstanceType,
    sonarr: str,
    lidarr: str,
    readarr: str,
    # Left out for the cutoff pass, where Whisparr v2 has no mode to choose.
    whisparr_v2: str = WhisparrV2SearchMode.episode,
) -> SearchModes:
    """Resolve the four per-app mode values to enum instances.

    Returns the :class:`SearchModes` bundle the caller can destructure
    field-by-field.  Re-raises any validation error string from
    :func:`resolve_search_modes` as
    :class:`InstanceSettingsError` so the route always sees the
    typed surface.
    """
    bundle = resolve_search_modes(instance_type, sonarr, lidarr, readarr, whisparr_v2)
    if isinstance(bundle, str):
        raise InstanceSettingsError(bundle)
    return bundle


async def submit_create(
    *,
    master_key: bytes,
    name: str,
    type: str,
    url: str,
    api_key: str,
    missing_enabled: bool,
    batch_size: int,
    sleep_interval_mins: int,
    hourly_cap: int,
    cooldown_days: int,
    post_release_grace_hrs: int,
    missing_hot_retry_window_hrs: int,
    missing_hot_retry_interval_hrs: int,
    queue_limit: int,
    cutoff_enabled: bool,
    cutoff_batch_size: int,
    cutoff_cooldown_days: int,
    cutoff_hourly_cap: int,
    cutoff_sonarr_search_mode: str,
    cutoff_lidarr_search_mode: str,
    cutoff_readarr_search_mode: str,
    sonarr_search_mode: str,
    lidarr_search_mode: str,
    readarr_search_mode: str,
    whisparr_v2_search_mode: str,
    upgrade_enabled: bool,
    upgrade_batch_size: int,
    upgrade_cooldown_days: int,
    upgrade_hourly_cap: int,
    upgrade_sonarr_search_mode: str,
    upgrade_lidarr_search_mode: str,
    upgrade_readarr_search_mode: str,
    upgrade_whisparr_v2_search_mode: str,
    upgrade_series_window_size: int,
    allowed_time_window: str,
    search_order: str,
    tag_filter_include: str,
    tag_filter_exclude: str,
    tag_filter_missing_exclude: str,
    tag_filter_cutoff_exclude: str,
    tag_filter_upgrade_exclude: str,
    connection_verified: bool,
) -> Instance:
    """Validate + persist a new instance, returning the populated row.

    The route layer feeds in the raw form values; the service does
    every check, every coercion, and every connection test before the
    INSERT lands.  ``connection_verified`` reflects the form's hidden
    flag set by the JS-driven test-connection click; the live HTTP
    test then runs again here so the gate cannot be forged by a
    direct POST that flips the flag.

    Args:
        master_key: Fernet key for the resulting INSERT.
        name / type / url / api_key / ...: Raw form fields.  Booleans
            are passed in already converted (the route maps the
            string ``"on"`` to ``True``).
        tag_filter_include / tag_filter_exclude: Raw comma-separated
            tag-label strings from the per-instance filter form.  The
            service canonicalises and persists; the engine resolves
            labels to numeric IDs at cycle time (issue #637).
        tag_filter_missing_exclude / tag_filter_cutoff_exclude /
            tag_filter_upgrade_exclude: Raw labels one pass also skips,
            on top of *tag_filter_exclude* (issue #833).
        connection_verified: Whether the UI's test-connection step
            previously succeeded.  Required ``True`` to proceed.

    Returns:
        The created :class:`Instance` with its database-assigned id.

    Raises:
        InstanceValidationError: For any validation, connection-test,
            or type-resolution failure.  ``str(exc)`` is the message
            the route renders into the guard banner.
    """
    instance_type = _parse_type(type)
    canonical = await _validate_form(
        url=url,
        allowed_time_window=allowed_time_window,
        batch_size=batch_size,
        sleep_interval_mins=sleep_interval_mins,
        hourly_cap=hourly_cap,
        cooldown_days=cooldown_days,
        post_release_grace_hrs=post_release_grace_hrs,
        queue_limit=queue_limit,
        cutoff_batch_size=cutoff_batch_size,
        cutoff_cooldown_days=cutoff_cooldown_days,
        cutoff_hourly_cap=cutoff_hourly_cap,
        missing_hot_retry_window_hrs=missing_hot_retry_window_hrs,
        missing_hot_retry_interval_hrs=missing_hot_retry_interval_hrs,
        upgrade_batch_size=upgrade_batch_size,
        upgrade_cooldown_days=upgrade_cooldown_days,
        upgrade_hourly_cap=upgrade_hourly_cap,
        upgrade_series_window_size=upgrade_series_window_size,
        tag_filter_include=tag_filter_include,
        tag_filter_exclude=tag_filter_exclude,
        tag_filter_missing_exclude=tag_filter_missing_exclude,
        tag_filter_cutoff_exclude=tag_filter_cutoff_exclude,
        tag_filter_upgrade_exclude=tag_filter_upgrade_exclude,
    )

    if not api_key.strip():
        raise InstanceValidationError(API_KEY_MISSING_MESSAGE)

    if not connection_verified:
        raise InstanceValidationError("Test connection successfully before adding.")

    cleaned_url = url.rstrip("/")
    await _verify_remote(
        instance_type,
        cleaned_url,
        api_key,
        blocked_message="Connection test failed. Re-test before adding.",
    )

    modes = _resolve_modes_or_raise(
        instance_type,
        sonarr_search_mode,
        lidarr_search_mode,
        readarr_search_mode,
        whisparr_v2_search_mode,
    )
    cutoff_modes = _resolve_modes_or_raise(
        instance_type,
        cutoff_sonarr_search_mode,
        cutoff_lidarr_search_mode,
        cutoff_readarr_search_mode,
    )
    upgrade_modes = _resolve_modes_or_raise(
        instance_type,
        upgrade_sonarr_search_mode,
        upgrade_lidarr_search_mode,
        upgrade_readarr_search_mode,
        upgrade_whisparr_v2_search_mode,
    )

    parsed_search_order = _parse_search_order(search_order)

    return await create_instance(
        master_key=master_key,
        name=name,
        type=instance_type,
        url=cleaned_url,
        api_key=api_key,
        enabled=True,
        missing_enabled=missing_enabled,
        batch_size=batch_size,
        sleep_interval_mins=sleep_interval_mins,
        hourly_cap=hourly_cap,
        cooldown_days=cooldown_days,
        post_release_grace_hrs=post_release_grace_hrs,
        missing_hot_retry_window_hrs=missing_hot_retry_window_hrs,
        missing_hot_retry_interval_hrs=missing_hot_retry_interval_hrs,
        queue_limit=queue_limit,
        cutoff_enabled=cutoff_enabled,
        cutoff_batch_size=cutoff_batch_size,
        cutoff_cooldown_days=cutoff_cooldown_days,
        cutoff_hourly_cap=cutoff_hourly_cap,
        cutoff_sonarr_search_mode=cutoff_modes.sonarr,
        cutoff_lidarr_search_mode=cutoff_modes.lidarr,
        cutoff_readarr_search_mode=cutoff_modes.readarr,
        sonarr_search_mode=modes.sonarr,
        lidarr_search_mode=modes.lidarr,
        readarr_search_mode=modes.readarr,
        whisparr_v2_search_mode=modes.whisparr_v2,
        upgrade_enabled=upgrade_enabled,
        upgrade_batch_size=upgrade_batch_size,
        upgrade_cooldown_days=upgrade_cooldown_days,
        upgrade_hourly_cap=upgrade_hourly_cap,
        upgrade_sonarr_search_mode=upgrade_modes.sonarr,
        upgrade_lidarr_search_mode=upgrade_modes.lidarr,
        upgrade_readarr_search_mode=upgrade_modes.readarr,
        upgrade_whisparr_v2_search_mode=upgrade_modes.whisparr_v2,
        upgrade_series_window_size=upgrade_series_window_size,
        allowed_time_window=canonical.allowed_time_window,
        search_order=parsed_search_order,
        tag_filter_include=canonical.tag_filter_include,
        tag_filter_exclude=canonical.tag_filter_exclude,
        tag_filter_missing_exclude=canonical.tag_filter_missing_exclude,
        tag_filter_cutoff_exclude=canonical.tag_filter_cutoff_exclude,
        tag_filter_upgrade_exclude=canonical.tag_filter_upgrade_exclude,
    )


async def submit_update(
    instance_id: int,
    *,
    master_key: bytes,
    name: str,
    type: str,
    url: str,
    api_key: str,
    missing_enabled: bool,
    batch_size: int,
    sleep_interval_mins: int,
    hourly_cap: int,
    cooldown_days: int,
    post_release_grace_hrs: int,
    missing_hot_retry_window_hrs: int,
    missing_hot_retry_interval_hrs: int,
    queue_limit: int,
    cutoff_enabled: bool,
    cutoff_batch_size: int,
    cutoff_cooldown_days: int,
    cutoff_hourly_cap: int,
    cutoff_sonarr_search_mode: str,
    cutoff_lidarr_search_mode: str,
    cutoff_readarr_search_mode: str,
    sonarr_search_mode: str,
    lidarr_search_mode: str,
    readarr_search_mode: str,
    whisparr_v2_search_mode: str,
    upgrade_enabled: bool,
    upgrade_batch_size: int,
    upgrade_cooldown_days: int,
    upgrade_hourly_cap: int,
    upgrade_sonarr_search_mode: str,
    upgrade_lidarr_search_mode: str,
    upgrade_readarr_search_mode: str,
    upgrade_whisparr_v2_search_mode: str,
    upgrade_series_window_size: int,
    allowed_time_window: str,
    search_order: str,
    tag_filter_include: str,
    tag_filter_exclude: str,
    tag_filter_missing_exclude: str,
    tag_filter_cutoff_exclude: str,
    tag_filter_upgrade_exclude: str,
    connection_verified: bool,
) -> Instance:
    """Validate + persist an instance update, returning the refreshed row.

    Mirrors :func:`submit_create` plus three update-only steps:

    - Look up the current row via :func:`get_instance`; raise
      :class:`InstanceNotFoundError` when the id is unknown so the
      dialog says the instance is gone.
    - Resolve the API key sentinel (``API_KEY_UNCHANGED``) by
      substituting the current row's plaintext key when the form
      indicates the operator did not edit it, and refuse it when that
      key cannot be decrypted with the current master key.
    - Reset ``upgrade_item_offset`` and ``upgrade_series_offset`` to
      ``0`` when the upgrade pass is being toggled off, so a future
      re-enable starts from a clean position.

    Args:
        instance_id: Primary key of the row to update.
        master_key: Fernet key for the UPDATE round trip.
        Other args mirror :func:`submit_create`.

    Returns:
        The refreshed :class:`Instance` after persistence.

    Raises:
        InstanceNotFoundError: When *instance_id* does not exist.
        InstanceValidationError: For any validation, connection-test,
            or type-resolution failure.
    """
    current = await get_instance(instance_id, master_key=master_key)
    if current is None:
        raise InstanceNotFoundError("Instance not found.")

    instance_type = _parse_type(type)
    canonical = await _validate_form(
        url=url,
        allowed_time_window=allowed_time_window,
        batch_size=batch_size,
        sleep_interval_mins=sleep_interval_mins,
        hourly_cap=hourly_cap,
        cooldown_days=cooldown_days,
        post_release_grace_hrs=post_release_grace_hrs,
        queue_limit=queue_limit,
        cutoff_batch_size=cutoff_batch_size,
        cutoff_cooldown_days=cutoff_cooldown_days,
        cutoff_hourly_cap=cutoff_hourly_cap,
        missing_hot_retry_window_hrs=missing_hot_retry_window_hrs,
        missing_hot_retry_interval_hrs=missing_hot_retry_interval_hrs,
        upgrade_batch_size=upgrade_batch_size,
        upgrade_cooldown_days=upgrade_cooldown_days,
        upgrade_hourly_cap=upgrade_hourly_cap,
        upgrade_series_window_size=upgrade_series_window_size,
        tag_filter_include=tag_filter_include,
        tag_filter_exclude=tag_filter_exclude,
        tag_filter_missing_exclude=tag_filter_missing_exclude,
        tag_filter_cutoff_exclude=tag_filter_cutoff_exclude,
        tag_filter_upgrade_exclude=tag_filter_upgrade_exclude,
    )

    if api_key == API_KEY_UNCHANGED:
        # Keeping a key the master key cannot decrypt would save it as ''.
        if current.core.api_key_unreadable:
            raise InstanceValidationError(STORED_KEY_UNREADABLE_MESSAGE)
        resolved_api_key = current.core.api_key
    elif not api_key.strip():
        raise InstanceValidationError(API_KEY_MISSING_MESSAGE)
    else:
        resolved_api_key = api_key

    if not connection_verified:
        raise InstanceValidationError("Test connection successfully before saving changes.")

    cleaned_url = url.rstrip("/")
    await _verify_remote(
        instance_type,
        cleaned_url,
        resolved_api_key,
        blocked_message="Connection test failed. Re-test before saving changes.",
    )

    modes = _resolve_modes_or_raise(
        instance_type,
        sonarr_search_mode,
        lidarr_search_mode,
        readarr_search_mode,
        whisparr_v2_search_mode,
    )
    cutoff_modes = _resolve_modes_or_raise(
        instance_type,
        cutoff_sonarr_search_mode,
        cutoff_lidarr_search_mode,
        cutoff_readarr_search_mode,
    )
    upgrade_modes = _resolve_modes_or_raise(
        instance_type,
        upgrade_sonarr_search_mode,
        upgrade_lidarr_search_mode,
        upgrade_readarr_search_mode,
        upgrade_whisparr_v2_search_mode,
    )

    parsed_search_order = _parse_search_order(search_order)

    # No ``enabled``: the form never sets it, so a toggle during the remote check stands.
    update_kwargs: dict[str, object] = {
        "name": name,
        "type": instance_type,
        "url": cleaned_url,
        "api_key": resolved_api_key,
        "missing_enabled": missing_enabled,
        "batch_size": batch_size,
        "sleep_interval_mins": sleep_interval_mins,
        "hourly_cap": hourly_cap,
        "cooldown_days": cooldown_days,
        "post_release_grace_hrs": post_release_grace_hrs,
        "missing_hot_retry_window_hrs": missing_hot_retry_window_hrs,
        "missing_hot_retry_interval_hrs": missing_hot_retry_interval_hrs,
        "queue_limit": queue_limit,
        "cutoff_enabled": cutoff_enabled,
        "cutoff_batch_size": cutoff_batch_size,
        "cutoff_cooldown_days": cutoff_cooldown_days,
        "cutoff_hourly_cap": cutoff_hourly_cap,
        "cutoff_sonarr_search_mode": cutoff_modes.sonarr,
        "cutoff_lidarr_search_mode": cutoff_modes.lidarr,
        "cutoff_readarr_search_mode": cutoff_modes.readarr,
        "sonarr_search_mode": modes.sonarr,
        "lidarr_search_mode": modes.lidarr,
        "readarr_search_mode": modes.readarr,
        "whisparr_v2_search_mode": modes.whisparr_v2,
        "upgrade_enabled": upgrade_enabled,
        "upgrade_batch_size": upgrade_batch_size,
        "upgrade_cooldown_days": upgrade_cooldown_days,
        "upgrade_hourly_cap": upgrade_hourly_cap,
        "upgrade_sonarr_search_mode": upgrade_modes.sonarr,
        "upgrade_lidarr_search_mode": upgrade_modes.lidarr,
        "upgrade_readarr_search_mode": upgrade_modes.readarr,
        "upgrade_whisparr_v2_search_mode": upgrade_modes.whisparr_v2,
        "upgrade_series_window_size": upgrade_series_window_size,
        "missing_page_offset": 1,
        "cutoff_page_offset": 1,
        "allowed_time_window": canonical.allowed_time_window,
        "search_order": parsed_search_order,
        "tag_filter_include": canonical.tag_filter_include,
        "tag_filter_exclude": canonical.tag_filter_exclude,
        "tag_filter_missing_exclude": canonical.tag_filter_missing_exclude,
        "tag_filter_cutoff_exclude": canonical.tag_filter_cutoff_exclude,
        "tag_filter_upgrade_exclude": canonical.tag_filter_upgrade_exclude,
    }
    # Reset offsets when upgrade is toggled off so a future re-enable
    # starts from a clean position rather than picking up halfway
    # through the page rotation cycle.
    if current.upgrade.upgrade_enabled and not upgrade_enabled:
        update_kwargs["upgrade_item_offset"] = 0
        update_kwargs["upgrade_series_offset"] = 0

    updated = await update_instance(instance_id, master_key=master_key, **update_kwargs)
    if updated is None:
        # update_instance returns None only if the row vanished between
        # the initial get_instance and the UPDATE; treat as not-found
        # so the route answers as it would for the original lookup miss.
        raise InstanceNotFoundError("Instance not found.")
    forget_chronological_walks(instance_id)
    return updated
