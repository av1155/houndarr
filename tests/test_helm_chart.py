"""Helm chart rendering: probes (#830), URL base (#918, #956), labels, ports, security (#1086).

Kubernetes gives a probe 1 s when ``timeoutSeconds`` is unset, while the Docker
HEALTHCHECK allows 10 s, so the chart sets every probe's timings explicitly.
``helm upgrade --reuse-values`` keeps the previous chart's values, so the
template also has to render when a probe block or key is missing.

An ``env.urlBase`` Houndarr refuses at start (a malformed path, or a first
segment Houndarr already serves) fails the render with Houndarr's own
message, since the pod would otherwise exit on start; the chart's path
pattern and reserved list have to stay equal to the app's.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from houndarr.config import (
    _URL_BASE_RE,
    _URL_BASE_RESERVED_SEGMENTS,
    _parse_url_base,
    _url_base_error,
)

_CHART = Path(__file__).resolve().parents[1] / "charts" / "houndarr"

# In CI a missing helm fails these tests instead of skipping them.
pytestmark = pytest.mark.skipif(
    shutil.which("helm") is None and not os.environ.get("CI"),
    reason="helm is not installed",
)

_DEFAULT_PROBES: dict[str, dict[str, int]] = {
    "startupProbe": {"failureThreshold": 60, "periodSeconds": 10, "timeoutSeconds": 5},
    "livenessProbe": {
        "initialDelaySeconds": 10,
        "periodSeconds": 30,
        "timeoutSeconds": 5,
        "failureThreshold": 3,
    },
    "readinessProbe": {
        "initialDelaySeconds": 5,
        "periodSeconds": 10,
        "timeoutSeconds": 5,
        "failureThreshold": 3,
    },
}


def _helm_template(*helm_args: str, chart: Path = _CHART) -> subprocess.CompletedProcess[str]:
    cmd = ["helm", "template", "houndarr", str(chart), *helm_args]
    return subprocess.run(cmd, capture_output=True, text=True)


def _render_all(*helm_args: str, chart: Path = _CHART) -> list[dict[str, Any]]:
    result = _helm_template(*helm_args, chart=chart)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc is not None]


def _render(kind: str, *helm_args: str) -> dict[str, Any]:
    return next(doc for doc in _render_all(*helm_args) if doc["kind"] == kind)


def _render_pod(*helm_args: str) -> dict[str, Any]:
    pod: dict[str, Any] = _render("StatefulSet", *helm_args)["spec"]["template"]["spec"]
    return pod


def _render_container(*set_args: str) -> dict[str, Any]:
    helm_args = [token for arg in set_args for token in ("--set", arg)]
    container: dict[str, Any] = _render_pod(*helm_args)["containers"][0]
    return container


def _render_probes(*set_args: str) -> dict[str, dict[str, Any]]:
    container = _render_container(*set_args)
    probes: dict[str, dict[str, Any]] = {}
    for name in _DEFAULT_PROBES:
        probe = dict(container[name])
        assert probe.pop("httpGet") == {"path": "/api/health", "port": "http"}
        probes[name] = probe
    return probes


def test_default_render_sets_every_probe_timeout() -> None:
    assert _render_probes() == _DEFAULT_PROBES


def test_values_yaml_lists_every_probe_default() -> None:
    """The template fallbacks would hide a block dropped from ``helm show values``."""
    values = yaml.safe_load((_CHART / "values.yaml").read_text())
    assert {name: values[name] for name in _DEFAULT_PROBES} == _DEFAULT_PROBES


@pytest.mark.parametrize(
    "set_args",
    [
        pytest.param(
            (
                "startupProbe.timeoutSeconds=null",
                "livenessProbe=null",
                "readinessProbe=null",
            ),
            id="chart-1.13.3-values",
        ),
        pytest.param(
            ("startupProbe=null", "livenessProbe=null", "readinessProbe=null"),
            id="no-probe-values",
        ),
    ],
)
def test_missing_probe_values_fall_back_to_the_values_yaml_defaults(
    set_args: tuple[str, ...],
) -> None:
    assert _render_probes(*set_args) == _DEFAULT_PROBES


def test_overrides_reach_the_rendered_probes() -> None:
    """Distinct values per field catch a mistyped key or a probe reading another's block."""
    expected = {
        name: {key: 100 + 10 * i + j for j, key in enumerate(fields)}
        for i, (name, fields) in enumerate(_DEFAULT_PROBES.items())
    }
    # An explicit 0 must survive; a sprig `default` fallback would turn it into 5.
    expected["readinessProbe"]["initialDelaySeconds"] = 0
    set_args = [
        f"{name}.{key}={value}"
        for name, fields in expected.items()
        for key, value in fields.items()
    ]

    assert _render_probes(*set_args) == expected


@pytest.mark.parametrize(
    ("set_args", "expected"),
    [
        pytest.param((), None, id="default"),
        pytest.param(("env.urlBase=/houndarr",), "/houndarr", id="set"),
        pytest.param(("env.urlBase=null",), None, id="reuse-values-without-key"),
    ],
)
def test_url_base_sets_env_only_when_configured(
    set_args: tuple[str, ...], expected: str | None
) -> None:
    env = {e["name"]: e.get("value") for e in _render_container(*set_args)["env"]}
    assert env.get("HOUNDARR_URL_BASE") == expected


@pytest.mark.parametrize(
    ("url_base", "expected"),
    [
        pytest.param(None, "/", id="default"),
        pytest.param("", "/", id="empty"),
        pytest.param("/", "/", id="slash"),
        pytest.param("/houndarr", "/houndarr", id="set"),
        pytest.param("houndarr/", "/houndarr", id="normalised"),
        pytest.param("/apps/houndarr/", "/apps/houndarr", id="nested"),
    ],
)
def test_ingress_path_follows_url_base(url_base: str | None, expected: str) -> None:
    helm_args = ["--set", "ingress.enabled=true"]
    if url_base is not None:
        helm_args += ["--set-string", f"env.urlBase={url_base}"]
    path = _render("Ingress", *helm_args)["spec"]["rules"][0]["http"]["paths"][0]
    assert path["path"] == expected
    assert path["pathType"] == "Prefix"


def _render_error(*helm_args: str) -> str:
    result = _helm_template(*helm_args)
    assert result.returncode != 0, result.stdout
    return result.stderr


def _container_env(*helm_args: str) -> dict[str, Any]:
    container = _render_pod(*helm_args)["containers"][0]
    return {e["name"]: e.get("value") for e in container["env"]}


def test_chart_reserved_url_base_segments_match_houndarr() -> None:
    helpers = (_CHART / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    match = re.search(r'\$reserved := list ((?:"[^"]+" ?)+)', helpers)
    assert match, "the reserved list moved out of the urlBase helper"
    segments = re.findall(r'"([^"]+)"', match.group(1))
    assert len(segments) == len(set(segments))
    assert set(segments) == _URL_BASE_RESERVED_SEGMENTS


def test_chart_url_base_pattern_matches_houndarr() -> None:
    helpers = (_CHART / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    match = re.search(r'regexMatch "([^"]+)" \$base', helpers)
    assert match, "the path pattern moved out of the urlBase helper"
    assert match.group(1) == f"^{_URL_BASE_RE.pattern}$"


@pytest.mark.parametrize(
    "url_base",
    [
        *(f"/{segment}" for segment in sorted(_URL_BASE_RESERVED_SEGMENTS)),
        "/Settings",
        "/API",
        "api/",
        "/api/foo",
    ],
)
@pytest.mark.parametrize("ingress", [False, True], ids=["no-ingress", "ingress"])
def test_reserved_url_base_fails_with_houndarrs_message(url_base: str, ingress: bool) -> None:
    expected = _url_base_error(_parse_url_base(url_base))
    assert expected is not None
    helm_args = ["--set-string", f"env.urlBase={url_base}"]
    if ingress:
        helm_args += ["--set", "ingress.enabled=true"]
    assert expected in _render_error(*helm_args)


@pytest.mark.parametrize(
    "url_base",
    ["/foo bar", "/..", "/.", "//", "//api", "/a/../b", "/hound%arr", "/api?x", "/a+b"],
)
def test_malformed_url_base_fails_with_houndarrs_message(url_base: str) -> None:
    expected = _url_base_error(_parse_url_base(url_base))
    assert expected is not None
    assert expected in _render_error("--set-string", f"env.urlBase={url_base}")


@pytest.mark.parametrize(
    "url_base", ["/apis", "/houndarr/api", "/houndarr", "houndarr/", "/", "/my-app_v1.2~x"]
)
def test_unreserved_url_base_renders_unchanged(url_base: str) -> None:
    assert _url_base_error(_parse_url_base(url_base)) is None
    env = _container_env("--set-string", f"env.urlBase={url_base}")
    assert env["HOUNDARR_URL_BASE"] == url_base


def test_numeric_url_base_renders() -> None:
    helm_args = ["--set", "env.urlBase=123", "--set", "ingress.enabled=true"]
    path = _render("Ingress", *helm_args)["spec"]["rules"][0]["http"]["paths"][0]
    assert path["path"] == "/123"
    assert _container_env(*helm_args)["HOUNDARR_URL_BASE"] == "123"


def test_labels_are_valid_for_a_chart_version_with_build_metadata(tmp_path: Path) -> None:
    """Flux ends the version of an OCI chart with ``+<digest>``; a label can't hold the ``+``."""
    package = ["helm", "package", str(_CHART), "--version", "1.15.0+0123456789ab"]
    subprocess.run([*package, "--destination", str(tmp_path)], check=True, capture_output=True)
    (chart,) = tmp_path.iterdir()

    for doc in _render_all("--set", "ingress.enabled=true", chart=chart):
        labels = doc["metadata"]["labels"]
        assert labels["helm.sh/chart"] == "houndarr-1.15.0_0123456789ab"
        for value in labels.values():
            assert re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9._-]{0,61}[A-Za-z0-9])?", value)


def test_nonroot_mode_meets_the_restricted_pod_security_standard() -> None:
    pod = _render_pod("--set", "securityMode=nonroot")
    assert pod["securityContext"] == {
        "runAsUser": 1000,
        "runAsGroup": 1000,
        "fsGroup": 1000,
        # Without it a new pod makes the master key readable for the group.
        "fsGroupChangePolicy": "OnRootMismatch",
        "runAsNonRoot": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert pod["containers"][0]["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
    }


def test_compat_mode_sets_no_security_context() -> None:
    pod = _render_pod()
    assert "securityContext" not in pod
    assert "securityContext" not in pod["containers"][0]


_PORT_9000 = ("--set", "extraEnv[0].name=HOUNDARR_PORT", "--set-string", "extraEnv[0].value=9000")
_PORT_FROM_SECRET = (
    *("--set", "extraEnv[0].name=HOUNDARR_PORT"),
    *("--set", "extraEnv[0].valueFrom.secretKeyRef.name=ports"),
    *("--set", "extraEnv[0].valueFrom.secretKeyRef.key=houndarr"),
)


@pytest.mark.parametrize(
    ("helm_args", "container_port", "service_port"),
    [
        pytest.param((), 8877, 8877, id="default"),
        pytest.param(("--set", "service.port=80"), 8877, 80, id="service-port"),
        pytest.param(_PORT_9000, 9000, 8877, id="houndarr-port"),
        pytest.param(("--set", "service.port=9000", *_PORT_9000), 9000, 9000, id="both"),
        pytest.param(
            ("--set", "service.port=9000", *_PORT_FROM_SECRET),
            9000,
            9000,
            id="houndarr-port-unread",
        ),
        pytest.param(
            (
                *("--set", "service.port=80", "--set", "extraEnv[0].name=HOUNDARR_PORT"),
                *("--set-string", "extraEnv[0].value="),
            ),
            8877,
            80,
            id="houndarr-port-empty",
        ),
    ],
)
def test_container_port_is_the_port_houndarr_listens_on(
    helm_args: tuple[str, ...], container_port: int, service_port: int
) -> None:
    documents = _render_all("--set", "ingress.enabled=true", *helm_args)
    specs = [(doc["kind"], doc["spec"]) for doc in documents]

    (pod,) = [spec["template"]["spec"] for kind, spec in specs if kind == "StatefulSet"]
    (port,) = pod["containers"][0]["ports"]
    assert (port["name"], port["containerPort"]) == ("http", container_port)

    services = [spec["ports"] for kind, spec in specs if kind == "Service"]
    assert services == [[{"name": "http", "port": service_port, "targetPort": "http"}]] * 2

    (rule,) = [spec["rules"][0] for kind, spec in specs if kind == "Ingress"]
    assert rule["http"]["paths"][0]["backend"]["service"]["port"] == {"number": service_port}


def test_notes_forward_to_the_port_of_the_service() -> None:
    cmd = ["helm", "install", "houndarr", str(_CHART), "--dry-run=client"]

    result = subprocess.run([*cmd, "--set", "service.port=80"], capture_output=True, text=True)

    assert " 8877:80\n" in result.stdout, result.stderr


def test_chart_passes_strict_lint() -> None:
    result = subprocess.run(
        ["helm", "lint", "--strict", str(_CHART)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
