"""Validation helpers, form-output dataclasses, and the live probe.

Owns the pure validation logic and the live connection probe that
:mod:`houndarr.services.instance_submit` composes into a single
orchestration.  Keeping the pure logic here means it can be tested
without the FastAPI machinery, and the HTTP-shaped helpers in
:mod:`houndarr.routes.settings._helpers` stay focused on request
plumbing (render, master_key lookup, connection-guard response
shaping).

Contents:

- :class:`ConnectionCheck` captures the result of the live
  connection probe (reachable flag plus the remote's identity, or
  the error that stopped the probe).
- :class:`SearchModes` captures the four resolved per-app enum
  values :func:`resolve_search_modes` returns.
- :data:`API_KEY_UNCHANGED` is the form-layer sentinel the
  edit-instance partial submits when the operator has not changed
  the stored key; the service substitutes the existing plaintext
  key when it sees the sentinel.
- :func:`build_client` routes a selected :class:`InstanceType` to
  its concrete client class.
- :func:`check_connection` opens a client, calls ``ping()``, and
  packages the result as a :class:`ConnectionCheck`.  This is the
  one non-pure function in the module: it makes a live HTTP request
  through the client layer.  Kept here rather than in a
  dedicated one-function module because it builds and consumes
  :class:`ConnectionCheck` directly, and splitting it out would
  force every caller to import from two neighbouring service
  modules instead of one.

Validators return ``str | None`` where the string is the user-facing
error message.  :mod:`houndarr.services.instance_submit` converts
non-``None`` returns into :class:`~houndarr.errors.InstanceValidationError`
so the route layer never sees the bare string contract.  The
sentinel-not-raise convention is intentional: the submit service
orchestrates multiple validators before rendering the guard banner,
and raising on the first failure would cascade into the template
flow the service owns.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from houndarr.clients.base import ArrClient
from houndarr.clients.lidarr import LidarrClient
from houndarr.clients.radarr import RadarrClient
from houndarr.clients.readarr import ReadarrClient
from houndarr.clients.sonarr import SonarrClient
from houndarr.clients.whisparr_v2 import WhisparrV2Client
from houndarr.clients.whisparr_v3 import WhisparrV3Client
from houndarr.errors import ClientError
from houndarr.services.instances import (
    InstanceType,
    LidarrSearchMode,
    ReadarrSearchMode,
    SonarrSearchMode,
    WhisparrV2SearchMode,
    get_instance,
)
from houndarr.services.url_validation import validate_instance_url

API_KEY_UNCHANGED = "__UNCHANGED__"
"""Sentinel sent back in the edit form to indicate the stored key is kept."""

STORED_KEY_UNREADABLE_MESSAGE = "The stored API key cannot be decrypted. Enter it again."
"""Shown for a stored key the master key cannot decrypt: in the Edit dialog, and when the
sentinel would keep it for a connection test or a save."""

API_KEY_MISSING_MESSAGE = "Provide an API key."


@dataclass(frozen=True, slots=True)
class ConnectionCheck:
    """Result of a connection test against an *arr instance.

    ``reachable`` is the only field that is always populated.
    ``app_name``, ``version`` and ``instance_name`` carry the remote's
    self-reported identity when the probe succeeded; ``error`` is what
    stopped it when it failed.
    """

    reachable: bool
    app_name: str | None = None
    version: str | None = None
    instance_name: str | None = None
    # An httpx error's text carries the URL, password included.
    error: Exception | None = field(default=None, repr=False)


_APP_NAME_TO_TYPE: dict[str, InstanceType] = {
    "radarr": InstanceType.radarr,
    "sonarr": InstanceType.sonarr,
    "lidarr": InstanceType.lidarr,
    "readarr": InstanceType.readarr,
    # Whisparr v2 and v3 both report appName "Whisparr"; version-based
    # disambiguation is handled in type_mismatch_message.
    "whisparr": InstanceType.whisparr_v2,
}


def _app_label(instance_type: InstanceType) -> str:
    """Return the app's name as the form's type list shows it, such as ``Whisparr v3``."""
    return instance_type.value.replace("_", " ").capitalize()


def _whisparr_version_major(version: str | None) -> int | None:
    """Extract the major version number from a Whisparr version string.

    Args:
        version: Remote-reported version string (e.g. ``"3.0.1.123"``),
            or ``None`` when the probe did not return one.

    Returns:
        The integer major version, or ``None`` when the input is
        missing or unparsable.
    """
    if not version:
        return None
    try:
        return int(version.split(".")[0])
    except (ValueError, IndexError):
        return None


def type_mismatch_message(check: ConnectionCheck, selected: InstanceType) -> str | None:
    """Return a human-readable mismatch message, or ``None`` when the type fits.

    The Whisparr family is the subtle case: v2 and v3 share the
    ``appName`` value ``"Whisparr"``, so the function disambiguates
    on the major-version number.  Any other app name is looked up
    against the lowercase map; an unknown app name (e.g. a Readarr
    fork that has renamed itself) is allowed through without a
    mismatch so operators can still adopt forks that self-report a
    novel name.

    Args:
        check: Result from a live :func:`check_connection` probe.
        selected: The :class:`InstanceType` the user picked in the
            form.

    Returns:
        The user-facing mismatch message, or ``None`` when the
        selected type is consistent with the remote's self-report.
    """
    if check.app_name is None:
        return None

    app_lower = check.app_name.lower()
    detected = _APP_NAME_TO_TYPE.get(app_lower)

    running = check.app_name
    if app_lower == "whisparr":
        major = _whisparr_version_major(check.version)
        if major is not None:
            running += " v3" if major >= 3 else " v2"
        if major is not None and major >= 3 and selected == InstanceType.whisparr_v2:
            return (
                f"Version mismatch: this URL runs Whisparr v3 ({check.version})."
                " Select 'Whisparr v3' as the instance type."
            )
        if major is not None and major < 3 and selected == InstanceType.whisparr_v3:
            return (
                f"Version mismatch: this URL runs Whisparr v2 ({check.version})."
                " Select 'Whisparr v2' as the instance type."
            )
        if selected in (InstanceType.whisparr_v2, InstanceType.whisparr_v3):
            return None

    if detected is None:
        return None
    if detected != selected:
        return f"Type mismatch: this URL is running {running}, not {_app_label(selected)}."
    return None


def _connection_failure_message(error: Exception | None, selected: InstanceType) -> str:
    """Return the user-facing reason a connection test failed.

    Args:
        error: What :func:`check_connection` caught.  Only an HTTP status
            changes the text; the body and the URL's login never reach it.
        selected: The :class:`InstanceType` the user picked in the form.
    """
    if not isinstance(error, httpx.HTTPStatusError):
        return "Connection failed. Check URL/API key and try again."

    app = _app_label(selected)
    status = error.response.status_code
    # ASP.NET Core's host filter writes this body.
    if status == 400 and b"Invalid Hostname" in error.response.content:
        host = error.request.url.host
        if selected == InstanceType.readarr:
            # Chaptarr is added as Readarr and has the setting; Readarr itself does not.
            advice = (
                f'The app refused the hostname "{host}". If it has Allowed Hosts under '
                "Settings > General, as Chaptarr does, add it there, then restart the app."
            )
        else:
            advice = (
                f'{app} refused the hostname "{host}". '
                f"In {app}, add it to Allowed Hosts under Settings > General, then restart {app}."
            )
    elif status == 400:
        advice = f"Check the URL, including http or https, and any reverse proxy in front of {app}."
    elif status == 404:
        # Lidarr and Readarr serve /api/v1, the other apps /api/v3, so a wrong type can be a 404.
        advice = "Check the URL, and that the type matches the app."
    elif status >= 500:
        advice = f"{app}, or a proxy in front of it, cannot answer right now. Try again shortly."
    else:
        advice = "Check URL/API key and try again."
    return f"Connection failed: HTTP {status}. {advice}"


# Upper limits for the instance number fields.  The batch and series-window
# limits match the form's max attributes; the rest have no form max and sit
# far above any useful setting (ten years of days, a year of minutes or hours),
# so a value SQLite cannot store gets a message instead of an HTTP 500.
_MAX_BATCH_SIZE = 250
_MAX_SERIES_WINDOW = 100
_MAX_MINUTES = 525_600
_MAX_HOURS = 8_760
_MAX_DAYS = 3_650
_MAX_COUNT = 10_000


def _first_out_of_range(*fields: tuple[str, int, int, int]) -> str | None:
    """Return the message for the first ``(label, value, low, high)`` outside its range."""
    for label, value, low, high in fields:
        if value < low:
            return (
                f"{label} must be 0 or greater." if low == 0 else f"{label} must be at least {low}."
            )
        if value > high:
            return f"{label} must be {high} or less."
    return None


def validate_missing_controls(
    *,
    batch_size: int,
    sleep_interval_mins: int,
    hourly_cap: int,
    cooldown_days: int,
    post_release_grace_hrs: int,
    queue_limit: int,
) -> str | None:
    """Validate the missing-pass and cycle numeric controls from form submissions.

    Returns:
        User-facing error string on the first failed bound, or
        ``None`` when every value is valid.
    """
    return _first_out_of_range(
        ("Batch Size", batch_size, 1, _MAX_BATCH_SIZE),
        ("Sleep (minutes)", sleep_interval_mins, 1, _MAX_MINUTES),
        ("Hourly Cap", hourly_cap, 0, _MAX_COUNT),
        ("Cooldown (days)", cooldown_days, 0, _MAX_DAYS),
        ("Post-Release Grace (hrs)", post_release_grace_hrs, 0, _MAX_HOURS),
        ("Queue Limit", queue_limit, 0, _MAX_COUNT),
    )


def validate_cutoff_controls(
    cutoff_batch_size: int,
    cutoff_cooldown_days: int,
    cutoff_hourly_cap: int,
) -> str | None:
    """Validate cutoff-specific numeric controls from form submissions.

    Returns:
        User-facing error string on the first failed bound, or
        ``None`` when every value is valid.
    """
    return _first_out_of_range(
        ("Cutoff Batch", cutoff_batch_size, 1, _MAX_BATCH_SIZE),
        ("Cutoff Cooldown", cutoff_cooldown_days, 0, _MAX_DAYS),
        ("Cutoff Cap", cutoff_hourly_cap, 0, _MAX_COUNT),
    )


def validate_missing_hot_retry_controls(
    window_hrs: int,
    interval_hrs: int,
) -> str | None:
    """Validate missing-pass hot retry controls from form submissions.

    The interval's 1-hour minimum applies only while the window is on;
    with the window off the interval is unused, so 0 is accepted.

    Returns:
        User-facing error string on the first failed bound, or
        ``None`` when every value is valid.
    """
    out_of_range = _first_out_of_range(
        ("Hot Retry Window (hrs)", window_hrs, 0, _MAX_HOURS),
        ("Hot Retry Interval (hrs)", interval_hrs, 0, _MAX_HOURS),
    )
    if out_of_range is not None:
        return out_of_range
    if window_hrs > 0 and interval_hrs < 1:
        return (
            "Hot Retry Interval (hrs) must be at least 1 while Hot Retry Window (hrs) is above 0."
        )
    return None


# Per issue #637.  Caps a single tag label and the total list length
# at sizes well beyond any realistic *arr install: tag labels are
# typically short (e.g. ``"1080p"``, ``"4k"``, ``"kids"``) and a
# single operator rarely curates more than a handful per instance.
# These bounds are defense in depth, blocking pathological CSV blobs
# from being persisted through the route.
_TAG_LABEL_MAX_LENGTH = 64
_TAG_LIST_MAX_ENTRIES = 32


def validate_tag_filter(raw: str, *, field_label: str) -> tuple[str | None, str]:
    """Validate and canonicalise a comma-separated tag-filter string.

    Splits *raw* on commas, strips and lowercases each entry, drops
    empties, and de-duplicates while preserving order.  Returns a
    ``(error, canonical)`` pair: when ``error`` is ``None`` the
    canonical comma-joined string is safe to persist; otherwise the
    error is a user-facing string suitable for the settings-form
    guard banner.

    Args:
        raw: The raw form value (empty string when the operator left
            the field blank).
        field_label: Name of the form field, such as ``"Tag Filter · Include"``
            or ``"Cutoff Tag Exclude"``; prefixes every error message so the
            operator can spot which field tripped the bound.

    Returns:
        ``(None, canonical)`` on success.  ``(error, "")`` on failure
        (canonical is the empty string, which is the safe default to
        write back into the form so a re-submit clears the bad value).
    """
    if not raw or not raw.strip():
        return None, ""

    seen: dict[str, None] = {}
    for entry in raw.split(","):
        label = entry.strip().lower()
        if not label:
            continue
        if len(label) > _TAG_LABEL_MAX_LENGTH:
            return (
                f"{field_label}: each label must be {_TAG_LABEL_MAX_LENGTH} characters or fewer."
            ), ""
        seen[label] = None

    if len(seen) > _TAG_LIST_MAX_ENTRIES:
        return (f"{field_label}: at most {_TAG_LIST_MAX_ENTRIES} tags allowed."), ""

    return None, ",".join(seen)


def validate_upgrade_controls(
    upgrade_batch_size: int,
    upgrade_cooldown_days: int,
    upgrade_hourly_cap: int,
    upgrade_series_window_size: int,
) -> str | None:
    """Validate upgrade-specific numeric controls from form submissions.

    The upgrade cooldown has a hard floor of 7 days (not 0) because
    upgrade searches target items that already have files on disk;
    a tighter cooldown would thrash the indexers for minimal
    benefit.  The route form enforces this with a ``min="7"``
    attribute; the service validator backs it up so a crafted POST
    cannot bypass the UI constraint.  The series window is checked for
    every instance type because the database rejects a value outside
    1 to 100 whichever type the row has.

    Returns:
        User-facing error string on the first failed bound, or
        ``None`` when every value is valid.
    """
    return _first_out_of_range(
        ("Upgrade Batch", upgrade_batch_size, 1, _MAX_BATCH_SIZE),
        ("Upgrade Cooldown (days)", upgrade_cooldown_days, 7, _MAX_DAYS),
        ("Upgrade Hourly Cap", upgrade_hourly_cap, 0, _MAX_COUNT),
        ("Upgrade Series Window (per cycle)", upgrade_series_window_size, 1, _MAX_SERIES_WINDOW),
    )


class SearchModes:
    """Resolved per-app search mode enum values.

    Kept as a plain class with ``__slots__`` (rather than a
    ``@dataclass``) because the four per-app
    :class:`enum.StrEnum` fields are the only state the
    instance-submit path reads back; adding dataclass machinery
    buys nothing here.
    """

    __slots__ = ("lidarr", "readarr", "sonarr", "whisparr_v2")

    def __init__(
        self,
        sonarr: SonarrSearchMode,
        lidarr: LidarrSearchMode,
        readarr: ReadarrSearchMode,
        whisparr_v2: WhisparrV2SearchMode,
    ) -> None:
        self.sonarr = sonarr
        self.lidarr = lidarr
        self.readarr = readarr
        self.whisparr_v2 = whisparr_v2


def resolve_search_modes(
    instance_type: InstanceType,
    sonarr_raw: str,
    lidarr_raw: str,
    readarr_raw: str,
    whisparr_v2_raw: str,
) -> SearchModes | str:
    """Validate and resolve per-app search mode strings into enum values.

    Non-applicable search modes default to their enum's first value
    so the resulting :class:`SearchModes` is always complete; the
    database write path needs a concrete value in every column even
    when the selected ``instance_type`` only consults one of them.

    Args:
        instance_type: The selected :class:`InstanceType`.  Drives
            which of the four raw strings actually gets parsed;
            the rest fall back to their enum default.
        sonarr_raw / lidarr_raw / readarr_raw / whisparr_v2_raw: Raw
            form values.

    Returns:
        :class:`SearchModes` when every value resolves cleanly, or
        a user-facing error string on the first invalid mode.
    """
    try:
        sonarr_mode = (
            SonarrSearchMode(sonarr_raw)
            if instance_type == InstanceType.sonarr
            else SonarrSearchMode.episode
        )
    except ValueError:
        return "Invalid Sonarr search mode."

    try:
        lidarr_mode = (
            LidarrSearchMode(lidarr_raw)
            if instance_type == InstanceType.lidarr
            else LidarrSearchMode.album
        )
    except ValueError:
        return "Invalid Lidarr search mode."

    try:
        readarr_mode = (
            ReadarrSearchMode(readarr_raw)
            if instance_type == InstanceType.readarr
            else ReadarrSearchMode.book
        )
    except ValueError:
        return "Invalid Readarr search mode."

    try:
        whisparr_v2_mode = (
            WhisparrV2SearchMode(whisparr_v2_raw)
            if instance_type == InstanceType.whisparr_v2
            else WhisparrV2SearchMode.episode
        )
    except ValueError:
        return "Invalid Whisparr v2 search mode."

    return SearchModes(
        sonarr=sonarr_mode,
        lidarr=lidarr_mode,
        readarr=readarr_mode,
        whisparr_v2=whisparr_v2_mode,
    )


_CLIENT_CONSTRUCTORS: dict[InstanceType, type[ArrClient]] = {
    InstanceType.radarr: RadarrClient,
    InstanceType.sonarr: SonarrClient,
    InstanceType.lidarr: LidarrClient,
    InstanceType.readarr: ReadarrClient,
    InstanceType.whisparr_v2: WhisparrV2Client,
    InstanceType.whisparr_v3: WhisparrV3Client,
}


def build_client(instance_type: InstanceType, url: str, api_key: str) -> ArrClient:
    """Construct the *arr client matching *instance_type*.

    Args:
        instance_type: The :class:`InstanceType` selected in the
            form.
        url: Base URL of the remote *arr.
        api_key: Plaintext API key for the remote.

    Returns:
        An unopened :class:`~houndarr.clients.base.ArrClient`; the
        caller enters it via ``async with``.

    Raises:
        ValueError: When *instance_type* has no registered client
            class.  The :class:`InstanceType` enum is the authority
            for valid values, so this only triggers on programmer
            error during future migrations.
    """
    client_cls = _CLIENT_CONSTRUCTORS.get(instance_type)
    if client_cls is None:
        msg = f"No client for instance type: {instance_type!r}"
        raise ValueError(msg)
    return client_cls(url=url, api_key=api_key)


@dataclass(frozen=True, slots=True)
class ConnectionTestOutcome:
    """Route-shaped result of the full test-connection orchestration.

    The three fields map 1:1 to what the settings route's status
    snippet renders: a reachable-or-not flag, the user-facing message,
    and the HTTP status code.  Wrapping them in a frozen dataclass
    lets the route stay a pure dispatch (one call, one render) without
    branching inside the handler body.
    """

    ok: bool
    message: str
    status_code: int


async def run_connection_test(
    *,
    master_key: bytes,
    type_value: str,
    url: str,
    api_key: str,
    instance_id: str = "",
) -> ConnectionTestOutcome:
    """Orchestrate the full test-connection flow, including the sentinel path.

    Wraps the four concerns the ``POST /settings/instances/test-connection``
    route used to carry inline: parse the form's type string into
    :class:`InstanceType`; SSRF-gate the URL via
    :func:`houndarr.services.url_validation.validate_instance_url`;
    resolve the edit-form ``__UNCHANGED__`` sentinel against the
    stored api_key (look up by ``instance_id`` and pull the already-
    decrypted value); call :func:`check_connection`; check type
    mismatch.

    Args:
        master_key: Fernet key used to decrypt the stored api_key
            when the sentinel path applies.
        type_value: Raw instance-type string from the form
            (``"sonarr"``, ``"radarr"``, ``"lidarr"``, ``"readarr"``,
            ``"whisparr_v2"``, ``"whisparr_v3"``).
        url: Raw URL string from the form.  Trailing slashes are
            stripped before the live probe so the client's base URL
            never double-joins.
        api_key: Raw api_key string from the form.  The
            :data:`API_KEY_UNCHANGED` sentinel triggers the stored-
            key lookup, refused when that key cannot be decrypted; a
            blank value is refused; any other value is used verbatim.
        instance_id: Optional raw instance_id string from the form.
            Required only when ``api_key`` is the sentinel; empty or
            non-numeric means the sentinel resolves to a 422.

    Returns:
        :class:`ConnectionTestOutcome` with the three fields the route
        plugs straight into :func:`connection_status_response`.
    """
    try:
        instance_type = InstanceType(type_value)
    except ValueError:
        return ConnectionTestOutcome(ok=False, message="Invalid instance type.", status_code=422)

    url_error = await validate_instance_url(url)
    if url_error is not None:
        return ConnectionTestOutcome(ok=False, message=url_error, status_code=422)

    if not api_key.strip():
        return ConnectionTestOutcome(ok=False, message=API_KEY_MISSING_MESSAGE, status_code=422)

    resolved_api_key = api_key
    if api_key == API_KEY_UNCHANGED:
        # A sentinel submission requires an instance_id so the service
        # can pull the stored plaintext key.  The add-instance form
        # never sends the sentinel; the edit form always populates
        # instance_id.  A hand-crafted POST that sends the sentinel
        # with no instance_id used to fall through and probe the
        # remote with the literal string, which the *arr rejected as
        # an invalid key and the user saw a generic "Connection
        # failed" message.  Return a specific 422 instead.
        if not instance_id:
            return ConnectionTestOutcome(
                ok=False,
                message=API_KEY_MISSING_MESSAGE,
                status_code=422,
            )
        try:
            iid = int(instance_id)
        except ValueError:
            return ConnectionTestOutcome(
                ok=False,
                message="Invalid instance ID for key lookup.",
                status_code=422,
            )
        existing = await get_instance(iid, master_key=master_key)
        if existing is None:
            return ConnectionTestOutcome(ok=False, message="Instance not found.", status_code=422)
        if existing.core.api_key_unreadable:
            return ConnectionTestOutcome(
                ok=False, message=STORED_KEY_UNREADABLE_MESSAGE, status_code=422
            )
        resolved_api_key = existing.core.api_key

    check = await check_connection(instance_type, url.rstrip("/"), resolved_api_key)
    if not check.reachable:
        return ConnectionTestOutcome(
            ok=False,
            message=_connection_failure_message(check.error, instance_type),
            status_code=422,
        )

    mismatch = type_mismatch_message(check, instance_type)
    if mismatch is not None:
        return ConnectionTestOutcome(ok=False, message=mismatch, status_code=422)

    # "save changes" is shown when editing an existing instance
    # (instance_id set); "add this instance" is shown when the form
    # is creating a new one.
    action = "save changes" if instance_id else "add this instance"
    # The remote's self-reported instance name is only shown when the
    # operator customised it: the factory default equals the app name, and
    # echoing that back is noise.  A custom name is the one signal that
    # tells apart same-app servers (a 4K container, an old stack) when the
    # user is unsure which one they just probed.
    named = ""
    display_name = (check.instance_name or "").strip()
    if display_name and check.app_name and display_name.lower() != check.app_name.strip().lower():
        named = f' (instance "{display_name}")'
    if check.app_name and check.version:
        message = f"Connected to {check.app_name} v{check.version}{named}. You can now {action}."
    elif check.app_name:
        message = f"Connected to {check.app_name}{named}. You can now {action}."
    else:
        message = f"Connection successful. You can now {action}."
    return ConnectionTestOutcome(ok=True, message=message, status_code=200)


async def check_connection(
    instance_type: InstanceType,
    url: str,
    api_key: str,
) -> ConnectionCheck:
    """Probe the remote *arr and return a :class:`ConnectionCheck`.

    Opens a client, calls ``ping()``, and converts the result into
    the service's :class:`ConnectionCheck` dataclass so every
    caller (the submit service and the route's explicit test
    connection button) speaks one shape.

    Args:
        instance_type: The :class:`InstanceType` selected in the
            form.  Drives which client class is instantiated.
        url: Base URL of the remote *arr.
        api_key: Plaintext API key for the remote.

    Returns:
        :class:`ConnectionCheck` with ``reachable=True`` plus the
        remote's self-reported identity on success, or
        ``reachable=False`` plus the ``error`` on any probe failure
        (transport, HTTP status, or an answer that is not a system
        status).
    """
    try:
        # httpx refuses a malformed URL or a non-ASCII key while the client is built.
        async with build_client(instance_type, url, api_key) as client:
            status = await client.ping()
    # Without uvloop, a port outside 0 to 65535 raises an ExceptionGroup on connect.
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, ClientError, ExceptionGroup) as exc:
        return ConnectionCheck(reachable=False, error=exc)
    return ConnectionCheck(
        reachable=True,
        app_name=status.app_name,
        version=status.version,
        instance_name=status.instance_name,
    )
