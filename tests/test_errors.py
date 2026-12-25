"""Tests for the houndarr.errors hierarchy."""

from __future__ import annotations

import httpx
import pytest

from houndarr.errors import (
    AuthRejectedError,
    ClientError,
    ClientHTTPError,
    ClientTransportError,
    ClientUnreachableError,
    ClientValidationError,
    CooldownStateError,
    CsrfValidationError,
    EngineDispatchError,
    EngineError,
    EngineOffsetPersistError,
    EnginePoolFetchError,
    EngineQueueProbeError,
    HoundarrError,
    InstanceValidationError,
    RouteError,
    ServiceError,
    TimeWindowSpecError,
    failure_reason,
    redact_url_credentials,
    redact_url_password,
)


class TestRootInheritance:
    @pytest.mark.parametrize(
        "cls",
        [
            ClientError,
            EngineError,
            ServiceError,
            RouteError,
        ],
    )
    def test_layer_bases_inherit_root(self, cls: type[Exception]) -> None:
        assert issubclass(cls, HoundarrError)
        assert issubclass(cls, Exception)


class TestClientBranch:
    @pytest.mark.parametrize(
        "cls",
        [
            ClientHTTPError,
            ClientTransportError,
            ClientValidationError,
            ClientUnreachableError,
        ],
    )
    def test_concretes_inherit_client_error(self, cls: type[Exception]) -> None:
        assert issubclass(cls, ClientError)
        assert issubclass(cls, HoundarrError)


class TestEngineBranch:
    @pytest.mark.parametrize(
        "cls",
        [
            EngineDispatchError,
            EnginePoolFetchError,
            EngineOffsetPersistError,
            EngineQueueProbeError,
        ],
    )
    def test_concretes_inherit_engine_error(self, cls: type[Exception]) -> None:
        assert issubclass(cls, EngineError)
        assert issubclass(cls, HoundarrError)


class TestServiceBranch:
    @pytest.mark.parametrize(
        "cls",
        [
            InstanceValidationError,
            CooldownStateError,
            TimeWindowSpecError,
        ],
    )
    def test_concretes_inherit_service_error(self, cls: type[Exception]) -> None:
        assert issubclass(cls, ServiceError)
        assert issubclass(cls, HoundarrError)


class TestRouteBranch:
    @pytest.mark.parametrize("cls", [CsrfValidationError, AuthRejectedError])
    def test_concretes_inherit_route_error(self, cls: type[Exception]) -> None:
        assert issubclass(cls, RouteError)
        assert issubclass(cls, HoundarrError)


class TestRaiseAndCatch:
    def test_catch_by_layer_base(self) -> None:
        with pytest.raises(EngineError):
            raise EngineDispatchError("dispatch boom")

    def test_catch_by_root(self) -> None:
        with pytest.raises(HoundarrError):
            raise ClientTransportError("network down")

    def test_does_not_catch_framework_exception(self) -> None:
        """Built-in ``ValueError`` is NOT a HoundarrError."""
        assert not issubclass(ValueError, HoundarrError)


_CREDENTIAL_TEXT_CASES = [
    ("http://admin:hunter2@sonarr:8989", "http://admin:[secure]@sonarr:8989"),
    ("http://admin:p@ss@sonarr:8989/api/v3", "http://admin:[secure]@sonarr:8989/api/v3"),
    ("http://:s3cret@sonarr:8989", "http://:[secure]@sonarr:8989"),
    (
        "http://admin:pw@sonarr:8989/x?mail=a@b.c",
        "http://admin:[secure]@sonarr:8989/x?mail=a@b.c",
    ),
    (
        "http://admin:pw@sonarr:8989?mail=a@b.c",
        "http://admin:[secure]@sonarr:8989?mail=a@b.c",
    ),
    ("http://sonarr:8989/api?x=1", "http://sonarr:8989/api?x=1"),
    ("http://sonarr:8989?x=a@b", "http://sonarr:8989?x=a@b"),
    ("http://sonarr:8989/x?a=b:c@d", "http://sonarr:8989/x?a=b:c@d"),
    (
        "Could not reach http://me@example.com:s3cret@sonarr:8989/sonarr",
        "Could not reach http://me@example.com:[secure]@sonarr:8989/sonarr",
    ),
    (
        "'n' (http://me@example.com:s3cret@h:8989) is reachable again",
        "'n' (http://me@example.com:[secure]@h:8989) is reachable again",
    ),
    (
        "Could not reach http://admin:[secure]@ss@sonarr:8989/sonarr",
        "Could not reach http://admin:[secure]@sonarr:8989/sonarr",
    ),
    (
        "a http://u:one@h1:1/x then https://:two@h2:2/y",
        "a http://u:[secure]@h1:1/x then https://:[secure]@h2:2/y",
    ),
    ("http://user@host:8989,x@y", "http://user@host:[secure]@y"),
    (
        "'n' (http://sonarr:8989) is reachable again",
        "'n' (http://sonarr:8989) is reachable again",
    ),
    ("", ""),
]
_CREDENTIAL_TEXT_IDS = [
    "plain",
    "at-in-password",
    "no-username",
    "at-in-query",
    "at-in-query-no-path",
    "no-credential",
    "no-credential-at-in-query",
    "no-credential-colon-and-at-in-query",
    "at-in-username",
    "at-in-username-in-parentheses",
    "partial-mask-from-1.13.4",
    "two-urls",
    "accepted-over-mask",
    "no-credential-in-parentheses",
    "empty",
]


@pytest.mark.parametrize(("text", "masked"), _CREDENTIAL_TEXT_CASES, ids=_CREDENTIAL_TEXT_IDS)
def test_redact_url_credentials_masks_every_password(text: str, masked: str) -> None:
    assert redact_url_credentials(text) == masked


@pytest.mark.parametrize(("text", "masked"), _CREDENTIAL_TEXT_CASES, ids=_CREDENTIAL_TEXT_IDS)
def test_redact_url_credentials_is_idempotent(text: str, masked: str) -> None:
    assert redact_url_credentials(masked) == masked


_URL_CASES = [
    ("http://:s3cret@host:8989/sonarr", "http://:[secure]@host:8989/sonarr"),
    ("http://admin:p@ss@host:8989/sonarr", "http://admin:[secure]@host:8989/sonarr"),
    (
        "http://me@example.com:s3cret@host:8989/sonarr",
        "http://me@example.com:[secure]@host:8989/sonarr",
    ),
    ("http://admin:my pass@sonarr:8989", "http://admin:[secure]@sonarr:8989"),
    ("https://admin:pa:ss@sonarr:8989/", "https://admin:[secure]@sonarr:8989/"),
    ("http://admin:@sonarr:8989", "http://admin:[secure]@sonarr:8989"),
    ("http://admin:pw@[::1]:8989/x", "http://admin:[secure]@[::1]:8989/x"),
    (
        "http://admin:pw@sonarr:8989/x?mail=a@b.c",
        "http://admin:[secure]@sonarr:8989/x?mail=a@b.c",
    ),
    ("http://token@sonarr:8989", "http://token@sonarr:8989"),
    ("http://sonarr:8989/sonarr", "http://sonarr:8989/sonarr"),
    ("http://sonarr:8989/x?a=b:c@d", "http://sonarr:8989/x?a=b:c@d"),
    ("http://admin:pw\t@sonarr:8989", "http://admin:[secure]@sonarr:8989"),
    ("http://admin:pw@[::1", "http://admin:[secure]@[::1"),
]
_URL_IDS = [
    "no-username",
    "at-in-password",
    "at-in-username",
    "space-in-password",
    "colon-in-password",
    "empty-password",
    "ipv6-host",
    "at-in-query",
    "username-only",
    "no-credential",
    "no-credential-colon-and-at-in-query",
    "tab-in-password",
    "unparseable-falls-back-to-text-mask",
]


@pytest.mark.parametrize(("url", "masked"), _URL_CASES, ids=_URL_IDS)
def test_redact_url_password_masks_the_userinfo_password(url: str, masked: str) -> None:
    assert redact_url_password(url) == masked
    assert redact_url_password(masked) == masked


@pytest.mark.parametrize(
    "url",
    # Free text cannot show where a password holding whitespace ends.
    [url for url, _ in _URL_CASES if not any(ch.isspace() for ch in url)],
)
def test_redact_url_password_agrees_with_the_text_mask(url: str) -> None:
    assert redact_url_password(url) == redact_url_credentials(url)


def test_the_reason_for_an_http_status_error_is_one_line_without_host_or_query() -> None:
    request = httpx.Request("GET", "http://user:pw@sonarr:8989/base/api/v3/wanted/cutoff?page=1")
    error = httpx.HTTPStatusError(
        "Client error '401 Unauthorized' for url '...'\nFor more information check: ...",
        request=request,
        response=httpx.Response(401, request=request),
    )

    assert failure_reason(error) == "HTTP 401 from /base/api/v3/wanted/cutoff"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RuntimeError("one line"), "one line"),
        (RuntimeError("\n  \nfirst line\nsecond line"), "first line"),
        (
            RuntimeError("no route to //me:s3cret@sonarr:8989"),
            "no route to //me:[secure]@sonarr:8989",
        ),
        (httpx.ReadTimeout(""), "ReadTimeout"),
        (RuntimeError("\n"), "RuntimeError"),
    ],
    ids=["one-line", "first-line", "masked", "no-message", "blank-message"],
)
def test_the_reason_for_any_other_error_is_its_first_line(error: Exception, reason: str) -> None:
    assert failure_reason(error) == reason
