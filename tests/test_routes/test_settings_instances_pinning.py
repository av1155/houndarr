"""Pin the pure validation helpers behind /settings/instances.

The ``settings/_helpers.py`` module is the thin request-shaping
layer over :mod:`houndarr.services.instance_validation`.  These
tests lock the exact error messages, return shapes, and branch
logic the 422 paths in ``settings/instances.py`` depend on so
later edits to the service or helper layers cannot drift them
apart.
"""

from __future__ import annotations

import pytest

from houndarr.routes.settings._helpers import (
    ConnectionCheck,
    SearchModes,
    connection_guard_response,
    connection_status_response,
    resolve_search_modes,
    type_mismatch_message,
    validate_cutoff_controls,
    validate_missing_hot_retry_controls,
    validate_upgrade_controls,
)
from houndarr.services.instance_validation import validate_missing_controls, validate_tag_filter
from houndarr.services.instances import (
    InstanceType,
    LidarrSearchMode,
    ReadarrSearchMode,
    SonarrSearchMode,
    WhisparrV2SearchMode,
)

pytestmark = pytest.mark.pinning


# validate_cutoff_controls


class TestValidateCutoffControls:
    def test_valid_inputs_return_none(self) -> None:
        assert validate_cutoff_controls(1, 0, 0) is None
        assert validate_cutoff_controls(5, 30, 3) is None

    def test_batch_size_below_one_rejected(self) -> None:
        msg = validate_cutoff_controls(0, 0, 0)
        assert msg == "Cutoff Batch must be at least 1."

    def test_cooldown_days_negative_rejected(self) -> None:
        msg = validate_cutoff_controls(1, -1, 0)
        assert msg == "Cutoff Cooldown must be 0 or greater."

    def test_hourly_cap_negative_rejected(self) -> None:
        msg = validate_cutoff_controls(1, 0, -1)
        assert msg == "Cutoff Cap must be 0 or greater."

    def test_upper_limits_accepted(self) -> None:
        assert validate_cutoff_controls(250, 3650, 10000) is None

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            ((251, 0, 0), "Cutoff Batch must be 250 or less."),
            ((1, 3651, 0), "Cutoff Cooldown must be 3650 or less."),
            ((1, 0, 10001), "Cutoff Cap must be 10000 or less."),
        ],
    )
    def test_values_above_the_limit_rejected(
        self, args: tuple[int, int, int], expected: str
    ) -> None:
        assert validate_cutoff_controls(*args) == expected


# validate_missing_controls


_MISSING_OK = {
    "batch_size": 2,
    "sleep_interval_mins": 30,
    "hourly_cap": 4,
    "cooldown_days": 14,
    "post_release_grace_hrs": 6,
    "queue_limit": 0,
}


class TestValidateMissingControls:
    def test_valid_inputs_return_none(self) -> None:
        assert validate_missing_controls(**_MISSING_OK) is None
        lows = {**_MISSING_OK, "batch_size": 1, "sleep_interval_mins": 1, "hourly_cap": 0}
        assert validate_missing_controls(**lows) is None
        highs = {
            "batch_size": 250,
            "sleep_interval_mins": 525600,
            "hourly_cap": 10000,
            "cooldown_days": 3650,
            "post_release_grace_hrs": 8760,
            "queue_limit": 10000,
        }
        assert validate_missing_controls(**highs) is None

    @pytest.mark.parametrize(
        ("field", "value", "expected"),
        [
            ("batch_size", 0, "Batch Size must be at least 1."),
            ("batch_size", 251, "Batch Size must be 250 or less."),
            ("sleep_interval_mins", 0, "Sleep (minutes) must be at least 1."),
            ("sleep_interval_mins", 525601, "Sleep (minutes) must be 525600 or less."),
            ("hourly_cap", -1, "Hourly Cap must be 0 or greater."),
            ("hourly_cap", 10001, "Hourly Cap must be 10000 or less."),
            ("cooldown_days", -1, "Cooldown (days) must be 0 or greater."),
            ("cooldown_days", 3651, "Cooldown (days) must be 3650 or less."),
            ("post_release_grace_hrs", -1, "Post-Release Grace (hrs) must be 0 or greater."),
            ("post_release_grace_hrs", 8761, "Post-Release Grace (hrs) must be 8760 or less."),
            ("queue_limit", -1, "Queue Limit must be 0 or greater."),
            ("queue_limit", 10001, "Queue Limit must be 10000 or less."),
        ],
    )
    def test_out_of_range_rejected(self, field: str, value: int, expected: str) -> None:
        assert validate_missing_controls(**{**_MISSING_OK, field: value}) == expected


# validate_missing_hot_retry_controls


class TestValidateMissingHotRetryControls:
    def test_valid_inputs_return_none(self) -> None:
        assert validate_missing_hot_retry_controls(0, 0) is None
        assert validate_missing_hot_retry_controls(24, 2) is None
        assert validate_missing_hot_retry_controls(8760, 8760) is None

    def test_window_negative_rejected(self) -> None:
        msg = validate_missing_hot_retry_controls(-1, 2)
        assert msg == "Hot Retry Window (hrs) must be 0 or greater."

    def test_interval_below_one_rejected_when_window_enabled(self) -> None:
        msg = validate_missing_hot_retry_controls(24, 0)
        assert msg == (
            "Hot Retry Interval (hrs) must be at least 1 while Hot Retry Window (hrs) is above 0."
        )

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            ((8761, 2), "Hot Retry Window (hrs) must be 8760 or less."),
            ((0, 8761), "Hot Retry Interval (hrs) must be 8760 or less."),
            ((0, -1), "Hot Retry Interval (hrs) must be 0 or greater."),
        ],
    )
    def test_limits_apply_whether_or_not_the_window_is_on(
        self, args: tuple[int, int], expected: str
    ) -> None:
        assert validate_missing_hot_retry_controls(*args) == expected


# validate_upgrade_controls


class TestValidateUpgradeControls:
    def test_valid_inputs_return_none(self) -> None:
        assert validate_upgrade_controls(1, 7, 0, 1) is None
        assert validate_upgrade_controls(3, 90, 2, 5) is None
        assert validate_upgrade_controls(250, 3650, 10000, 100) is None

    def test_batch_size_below_one_rejected(self) -> None:
        msg = validate_upgrade_controls(0, 7, 0, 5)
        assert msg == "Upgrade Batch must be at least 1."

    def test_cooldown_below_seven_rejected(self) -> None:
        msg = validate_upgrade_controls(1, 6, 0, 5)
        assert msg == "Upgrade Cooldown (days) must be at least 7."

    def test_hourly_cap_negative_rejected(self) -> None:
        msg = validate_upgrade_controls(1, 7, -1, 5)
        assert msg == "Upgrade Hourly Cap must be 0 or greater."

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            ((251, 7, 0, 5), "Upgrade Batch must be 250 or less."),
            ((1, 3651, 0, 5), "Upgrade Cooldown (days) must be 3650 or less."),
            ((1, 7, 10001, 5), "Upgrade Hourly Cap must be 10000 or less."),
            ((1, 7, 0, 0), "Upgrade Series Window (per cycle) must be at least 1."),
            ((1, 7, 0, 101), "Upgrade Series Window (per cycle) must be 100 or less."),
        ],
    )
    def test_out_of_range_rejected(self, args: tuple[int, int, int, int], expected: str) -> None:
        assert validate_upgrade_controls(*args) == expected


# validate_tag_filter (issue #637)


class TestValidateTagFilter:
    """Lock the comma-separated-label parser used by the settings form.

    Each test asserts the ``(error, canonical)`` pair so the route layer
    can render the canonical value back into the form on success and
    surface a clear message on failure.
    """

    def test_empty_input_returns_empty_canonical(self) -> None:
        assert validate_tag_filter("", field_label="Tag filter include") == (None, "")
        assert validate_tag_filter("   ", field_label="Tag filter exclude") == (None, "")

    def test_strips_lowercases_and_dedupes(self) -> None:
        err, canonical = validate_tag_filter(
            "  1080p, 4K ,1080p ,kids", field_label="Tag filter include"
        )
        assert err is None
        assert canonical == "1080p,4k,kids"

    def test_label_too_long_rejected(self) -> None:
        too_long = "a" * 65
        err, canonical = validate_tag_filter(too_long, field_label="Tag filter include")
        assert err is not None
        assert "include" in err
        assert canonical == ""

    def test_too_many_entries_rejected(self) -> None:
        labels = ",".join(f"tag{i}" for i in range(33))
        err, canonical = validate_tag_filter(labels, field_label="Tag filter exclude")
        assert err is not None
        assert "exclude" in err
        assert canonical == ""

    def test_field_label_names_the_per_pass_field(self) -> None:
        """The label prefixes the error so the operator sees which field tripped."""
        assert validate_tag_filter("a" * 65, field_label="Cutoff tag exclude") == (
            "Cutoff tag exclude: each label must be 64 characters or fewer.",
            "",
        )
        too_many = ",".join(f"tag{i}" for i in range(33))
        assert validate_tag_filter(too_many, field_label="Upgrade tag exclude") == (
            "Upgrade tag exclude: at most 32 tags allowed.",
            "",
        )

    def test_canonical_form_ignores_the_label(self) -> None:
        raw = " No-Upgrade , sd-keep,no-upgrade"
        assert validate_tag_filter(raw, field_label="Missing tag exclude") == (
            None,
            "no-upgrade,sd-keep",
        )
        assert validate_tag_filter(raw, field_label="Tag filter exclude") == (
            None,
            "no-upgrade,sd-keep",
        )

    def test_exact_messages_for_instance_wide_fields(self) -> None:
        too_long = "a" * 65
        too_many = ",".join(f"tag{i}" for i in range(33))
        assert validate_tag_filter(too_long, field_label="Tag filter include") == (
            "Tag filter include: each label must be 64 characters or fewer.",
            "",
        )
        assert validate_tag_filter(too_many, field_label="Tag filter include") == (
            "Tag filter include: at most 32 tags allowed.",
            "",
        )
        assert validate_tag_filter(too_long, field_label="Tag filter exclude") == (
            "Tag filter exclude: each label must be 64 characters or fewer.",
            "",
        )
        assert validate_tag_filter(too_many, field_label="Tag filter exclude") == (
            "Tag filter exclude: at most 32 tags allowed.",
            "",
        )


# resolve_search_modes


class TestResolveSearchModes:
    def test_sonarr_type_validates_sonarr_mode(self) -> None:
        """For InstanceType.sonarr the provided sonarr_raw is validated."""
        result = resolve_search_modes(
            InstanceType.sonarr,
            "season_context",
            "album",
            "book",
            "episode",
        )
        assert isinstance(result, SearchModes)
        assert result.sonarr == SonarrSearchMode.season_context

    def test_non_applicable_modes_default_when_type_mismatch(self) -> None:
        """For InstanceType.radarr the non-applicable modes default silently."""
        result = resolve_search_modes(InstanceType.radarr, "bogus", "", "", "")
        assert isinstance(result, SearchModes)
        assert result.sonarr == SonarrSearchMode.episode  # default, not validated
        assert result.lidarr == LidarrSearchMode.album
        assert result.readarr == ReadarrSearchMode.book
        assert result.whisparr_v2 == WhisparrV2SearchMode.episode

    def test_invalid_sonarr_mode_for_sonarr_type(self) -> None:
        result = resolve_search_modes(InstanceType.sonarr, "bogus", "", "", "")
        assert result == "Invalid Sonarr search mode."

    def test_invalid_lidarr_mode_for_lidarr_type(self) -> None:
        result = resolve_search_modes(InstanceType.lidarr, "", "bogus", "", "")
        assert result == "Invalid Lidarr search mode."

    def test_invalid_readarr_mode_for_readarr_type(self) -> None:
        result = resolve_search_modes(InstanceType.readarr, "", "", "bogus", "")
        assert result == "Invalid Readarr search mode."

    def test_invalid_whisparr_v2_mode_for_whisparr_v2(self) -> None:
        result = resolve_search_modes(InstanceType.whisparr_v2, "", "", "", "bogus")
        assert result == "Invalid Whisparr v2 search mode."


# type_mismatch_message


class TestTypeMismatchMessage:
    def test_matching_type_returns_none(self) -> None:
        check = ConnectionCheck(reachable=True, app_name="Sonarr", version="4.0.0")
        assert type_mismatch_message(check, InstanceType.sonarr) is None

    def test_mismatched_type_returns_string(self) -> None:
        check = ConnectionCheck(reachable=True, app_name="Radarr", version="5.0.0")
        msg = type_mismatch_message(check, InstanceType.sonarr)
        assert msg is not None
        assert "Radarr" in msg
        assert "Sonarr" in msg

    def test_mismatch_names_whisparr_as_the_form_does(self) -> None:
        """The selected type reads as in the form's type list, not as its stored value."""
        check = ConnectionCheck(reachable=True, app_name="Radarr", version="5.0.0")
        assert type_mismatch_message(check, InstanceType.whisparr_v3) == (
            "Type mismatch: this URL is running Radarr, not Whisparr v3."
        )

    def test_unknown_app_name_returns_none(self) -> None:
        """Unknown apps (Readarr fork, etc.) are allowed through."""
        check = ConnectionCheck(reachable=True, app_name="Bookshelf", version="0.1.0")
        assert type_mismatch_message(check, InstanceType.readarr) is None

    def test_whisparr_v3_selected_with_v2_url(self) -> None:
        check = ConnectionCheck(reachable=True, app_name="Whisparr", version="2.0.0")
        msg = type_mismatch_message(check, InstanceType.whisparr_v3)
        assert msg is not None
        assert "Whisparr v2" in msg

    def test_whisparr_v2_selected_with_v3_url(self) -> None:
        check = ConnectionCheck(reachable=True, app_name="Whisparr", version="3.0.0")
        msg = type_mismatch_message(check, InstanceType.whisparr_v2)
        assert msg is not None
        assert "Whisparr v3" in msg

    def test_whisparr_correct_pair_returns_none(self) -> None:
        check = ConnectionCheck(reachable=True, app_name="Whisparr", version="3.0.0")
        assert type_mismatch_message(check, InstanceType.whisparr_v3) is None

    @pytest.mark.parametrize(
        "selected",
        [t for t in InstanceType if t not in (InstanceType.whisparr_v2, InstanceType.whisparr_v3)],
    )
    @pytest.mark.parametrize(
        ("version", "running"),
        [("2.3.0.455", "Whisparr v2"), ("3.6.5.1886", "Whisparr v3"), (None, "Whisparr")],
    )
    def test_whisparr_is_refused_for_every_other_type(
        self, selected: InstanceType, version: str | None, running: str
    ) -> None:
        check = ConnectionCheck(reachable=True, app_name="Whisparr", version=version)
        assert type_mismatch_message(check, selected) == (
            f"Type mismatch: this URL is running {running}, not {selected.value.capitalize()}."
        )

    def test_missing_app_name_returns_none(self) -> None:
        check = ConnectionCheck(reachable=True, app_name=None, version=None)
        assert type_mismatch_message(check, InstanceType.sonarr) is None


# connection_status_response + connection_guard_response


class TestConnectionResponses:
    def test_success_status_response_shape(self) -> None:
        resp = connection_status_response("Connected", ok=True, status_code=200)
        assert resp.status_code == 200
        body = bytes(resp.body).decode("utf-8")
        assert "text-green-400" in body
        assert "Connected" in body
        assert resp.headers.get("HX-Trigger") == "houndarr-connection-test-success"

    def test_failure_status_response_shape(self) -> None:
        resp = connection_status_response("Failed", ok=False, status_code=422)
        assert resp.status_code == 422
        body = bytes(resp.body).decode("utf-8")
        assert "text-red-400" in body
        assert "Failed" in body
        assert resp.headers.get("HX-Trigger") == "houndarr-connection-test-failure"

    def test_status_response_escapes_message(self) -> None:
        resp = connection_status_response("<script>alert(1)</script>", ok=False, status_code=422)
        body = bytes(resp.body).decode("utf-8")
        assert "&lt;script&gt;" in body
        assert "<script>" not in body

    def test_guard_response_retargets_and_reswaps(self) -> None:
        resp = connection_guard_response("Verify first")
        assert resp.status_code == 422
        assert resp.headers.get("HX-Retarget") == "#instance-connection-status"
        assert resp.headers.get("HX-Reswap") == "innerHTML"
        assert resp.headers.get("HX-Trigger") == "houndarr-connection-test-failure"
        assert "Verify first" in bytes(resp.body).decode("utf-8")

    def test_guard_response_for_a_setting_keeps_the_connection_state(self) -> None:
        resp = connection_guard_response("Cooldown (days) must be 3650 or less.", connection=False)
        assert resp.status_code == 422
        assert resp.headers.get("HX-Retarget") == "#instance-connection-status"
        assert resp.headers.get("HX-Reswap") == "innerHTML"
        assert "HX-Trigger" not in resp.headers
        assert "Cooldown (days) must be 3650 or less." in bytes(resp.body).decode("utf-8")

    def test_guard_response_escapes_message(self) -> None:
        resp = connection_guard_response("<b>bold</b>")
        body = bytes(resp.body).decode("utf-8")
        assert "&lt;b&gt;bold&lt;/b&gt;" in body
        assert "<b>bold</b>" not in body
