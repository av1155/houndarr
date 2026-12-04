r"""Seeded mock *arr plus fault rules: what rv_faults runs.

    rv_faults NAME NETWORK ALIAS [flags]

rv_faults starts it inside RV_IMAGE as python /rv/fault_runner.py --port 9100 [flags], with the
worktree's tests/ on PYTHONPATH, so it serves tests/mock_arr at the commit under test.

Flags (the mock's own, with the same defaults and the same --items arithmetic as
tests/mock_arr/server.py's main(), plus --radarr-movies):
    --seed 42  --items 500  --missing-ratio 0.5  --cutoff-ratio 0.2  --shuffle-dates
    --readarr-cutoff-files 1  --log-level info
    --radarr-movies N   Radarr's movie count, set after --items (default: --items)
    --host 0.0.0.0  --port 9100

It serves the mock's six apps and every mock route (/__commands__, /__page_log__, /__queue__,
/__tags__, /__faults__ and /__reset__ per app), plus /__rules__:
    PUT /__rules__ '<JSON list>'   replace every rule; answers the list with hit counts.
                                   '[]' clears them. A bad rule answers 400 and keeps the old list.
    GET /__rules__                 the rules with their hit counts
Call it from inside the container: rv_mcall NAME PUT /__rules__ '<JSON list>'.

A rule is an object; only match is required:
    match         regular expression searched in "<path>?<query>" (just the path when there is
                  no query), such as "/radarr/api/v3/movie" or, as JSON, "/cutoff\\?.*page=2"
    method        only requests with this method, such as "GET" (default: any)
    status        answer with this status instead of the mock (default 200 when body is set)
    body          answer with this text (default empty when status is set)
    content_type  the answer's media type (default "application/json")
    location      a Location header for the answer, such as "/login" with status 302
    delay         seconds to wait first; with no status or body the mock then answers
    rewrite       an object merged into the mock's JSON answer (into each object of a JSON list)
    times         match at most this many requests (0 or absent: no limit)
The first rule that matches answers; one that has used up its times is passed over. Rules never
apply to /__ paths, and a rule matches every app on the runner, so put the app's path in match.

Examples, as typed inside rv_mcall's single quotes:
    [{"match": "/radarr/api/v3/movie", "status": 401, "body": "{\"message\":\"Unauthorized\"}"}]
    [{"match": "/radarr/api/v3/movie", "status": 302, "location": "/login"}]
    [{"match": "/radarr/api/v3/movie", "status": 503}]
    [{"match": "/radarr/api/v3/movie", "delay": 35}]
    [{"match": "/sonarr/api/v3/queue/status", "body": "<html>login</html>",
      "content_type": "text/html"}]
    [{"match": "/sonarr/api/v3/episode", "method": "GET", "status": 500, "times": 1}]
    [{"match": "/sonarr/api/v3/wanted/missing", "rewrite": {"sortKey": "title"}}]
    [{"match": "/system/status", "delay": 8}]

Ready when its log shows uvicorn's startup line:
    rv_wait NAME 'Application startup complete' 60
Every request, rule answers included, appears in uvicorn's access lines in docker logs NAME 2>&1.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from typing import Any

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response
from starlette.types import ASGIApp
from tests.mock_arr.server import SeedConfig, create_app

RULE_FIELDS = frozenset(
    {"match", "method", "status", "body", "content_type", "location", "delay", "rewrite", "times"}
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seeded mock *arr with /__rules__ faults.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--items", type=int, default=500)
    parser.add_argument("--missing-ratio", type=float, default=0.5)
    parser.add_argument("--cutoff-ratio", type=float, default=0.2)
    parser.add_argument("--shuffle-dates", action="store_true")
    parser.add_argument("--readarr-cutoff-files", type=int, default=1)
    parser.add_argument("--radarr-movies", type=int, default=None)
    parser.add_argument("--log-level", default="info")
    return parser.parse_args(argv)


def seed_config(args: argparse.Namespace) -> SeedConfig:
    # Same counts as main() in tests/mock_arr/server.py, which only runs uvicorn.
    parents = max(10, args.items // 10)
    leaves_per_parent = max(1, args.items // parents)
    return SeedConfig(
        seed=args.seed,
        sonarr_series=parents,
        sonarr_episodes_per_series=leaves_per_parent,
        radarr_movies=args.items if args.radarr_movies is None else args.radarr_movies,
        lidarr_artists=parents,
        lidarr_albums_per_artist=leaves_per_parent,
        readarr_authors=parents,
        readarr_books_per_author=leaves_per_parent,
        whisparr_v2_series=max(10, parents // 2),
        whisparr_v2_episodes_per_series=leaves_per_parent,
        whisparr_v3_movies=args.items,
        missing_ratio=args.missing_ratio,
        cutoff_ratio=args.cutoff_ratio,
        shuffle_dates=args.shuffle_dates,
        readarr_cutoff_files=args.readarr_cutoff_files,
    )


def checked_rules(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for index, rule in enumerate(raw):
        fields = set(rule) - {"hits"}
        unknown = sorted(fields - RULE_FIELDS)
        if unknown:
            raise ValueError(
                f"rule {index}: unknown field(s) {unknown}; known: {sorted(RULE_FIELDS)}"
            )
        if not isinstance(rule.get("match"), str):
            raise ValueError(f"rule {index}: match must be a string")
        try:
            re.compile(rule["match"])
        except re.error as exc:
            raise ValueError(f"rule {index}: match is not a regular expression: {exc}") from exc
        if "rewrite" in rule and not isinstance(rule["rewrite"], dict):
            raise ValueError(f"rule {index}: rewrite must be an object")
        for name, kind in (("times", int), ("status", int), ("delay", (int, float))):
            value = rule.get(name)
            if name in rule and (isinstance(value, bool) or not isinstance(value, kind)):
                raise ValueError(f"rule {index}: {name} must be a number")
        rules.append({**{k: v for k, v in rule.items() if k != "hits"}, "hits": 0})
    return rules


def matching_rule(rules: list[dict[str, Any]], request: Request) -> dict[str, Any] | None:
    target = request.url.path + ("?" + request.url.query if request.url.query else "")
    for rule in rules:
        if str(rule.get("method", request.method)).upper() != request.method:
            continue
        if rule.get("times") and rule["hits"] >= rule["times"]:
            continue
        if re.search(rule["match"], target):
            rule["hits"] += 1
            return rule
    return None


def rewritten(data: Any, changes: dict[str, Any]) -> Any:
    if isinstance(data, dict):
        return {**data, **changes}
    if isinstance(data, list):
        return [{**item, **changes} if isinstance(item, dict) else item for item in data]
    return data


class Faults(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, rules: list[dict[str, Any]]) -> None:
        super().__init__(app)
        self.rules = rules

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path.startswith("/__"):
            return await call_next(request)
        rule = matching_rule(self.rules, request)
        if rule is None:
            return await call_next(request)
        if rule.get("delay"):
            await asyncio.sleep(float(rule["delay"]))
        if "status" in rule or "body" in rule:
            headers = {"Location": str(rule["location"])} if rule.get("location") else None
            return Response(
                str(rule.get("body", "")),
                status_code=int(rule.get("status", 200)),
                media_type=str(rule.get("content_type", "application/json")),
                headers=headers,
            )
        response = await call_next(request)
        chunks = getattr(response, "body_iterator", None)
        if not rule.get("rewrite") or chunks is None:
            return response
        raw = b"".join([chunk async for chunk in chunks])
        return Response(
            json.dumps(rewritten(json.loads(raw), rule["rewrite"])),
            status_code=response.status_code,
            media_type="application/json",
        )


def build(args: argparse.Namespace) -> FastAPI:
    app = create_app(seed_config(args))
    rules: list[dict[str, Any]] = []

    @app.put("/__rules__")
    async def set_rules(raw: list[dict[str, Any]] = Body(default_factory=list)) -> dict[str, Any]:
        try:
            new = checked_rules(raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        rules[:] = new
        return {"rules": rules}

    @app.get("/__rules__")
    async def get_rules() -> dict[str, Any]:
        return {"rules": rules}

    app.add_middleware(Faults, rules=rules)
    return app


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    uvicorn.run(build(args), host=args.host, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":
    sys.exit(main())
