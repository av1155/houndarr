"""One answer of a running install, beside what e2e-pass.py walks through. Standard library only.

    python install-probe.py BASE status PATH CODE [--header 'N: V']   one request answers CODE
    python install-probe.py BASE land PATH WANT      a browser opening PATH ends on WANT with 200
    python install-probe.py BASE signed PATH CODE    the same as status, signed in
    python install-probe.py BASE cookie TEXT         after sign-in the session cookie carries TEXT
    python install-probe.py BASE tries 'CODES' [--header 'N: V']
        as many wrong sign-ins as CODES has numbers, answered with those numbers
    python install-probe.py BASE rate separate|shared
        five wrong logins and the refusal of the sixth, then one from another X-Forwarded-For
        address: refused too when they share a counter (no trusted proxy), let through when they
        don't. Locks this address out of the sign-in for 60 s, so run it last.

BASE carries the URL base, if there is one. The password comes from RV_PASS and is never printed.
Prints one PASS or FAIL line. Exit: 0 PASS, 1 FAIL, 2 bad usage.
"""

import http.client
import os
import sys
from urllib.parse import urlencode, urlsplit

Answer = tuple[int, dict[str, str], str]


def call(
    base: str, method: str, path: str, headers: dict[str, str], form: dict[str, str] | None = None
) -> Answer:
    parts = urlsplit(base)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port or 80, timeout=20)
    send = {"Accept": "text/html,application/json", **headers}
    if form is not None:
        send["Content-Type"] = "application/x-www-form-urlencoded"
    conn.request(method, path, urlencode(form) if form is not None else None, send)
    answer = conn.getresponse()
    body = answer.read().decode("utf-8", "replace")
    cookies = "\n".join(v for k, v in answer.getheaders() if k.lower() == "set-cookie")
    head = {k.lower(): v for k, v in answer.getheaders()} | {"set-cookie": cookies}
    conn.close()
    return answer.status, head, body


def login(base: str, password: str, headers: dict[str, str]) -> Answer:
    path = urlsplit(base).path.rstrip("/") + "/login"
    return call(base, "POST", path, headers, {"username": "admin", "password": password})


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__, file=sys.stderr)
        return 2
    base, verb, rest = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3:]
    root = urlsplit(base).path
    password = os.environ.get("RV_PASS", "")
    ok, step, saw = False, f"{verb} {' '.join(rest)}", ""
    try:
        extra = dict([rest[-1].split(": ", 1)]) if "--header" in rest else {}
        if verb == "status":
            step = f"{rest[0]} answers {rest[1]}{' with the header' if extra else ''}"
            code, _, _ = call(base, "GET", root + rest[0], extra)
            ok, saw = code == int(rest[1]), str(code)
        elif verb == "land":
            step = f"{rest[0]} leads to {rest[1]}"
            path, code = rest[0], 0
            for _ in range(5):
                code, head, _ = call(base, "GET", path, {})
                if code not in (301, 302, 303, 307, 308):
                    break
                path = urlsplit(head.get("location", "")).path
            ok, saw = code == 200 and path == rest[1], f"{code} at {path}"
        elif verb in ("signed", "cookie"):
            code, head, _ = login(base, password, {})
            line = next(
                (c for c in head["set-cookie"].split("\n") if c.startswith("houndarr_session=")), ""
            )
            flags = line.partition(";")[2]
            if verb == "cookie":
                step = f"the session cookie carries {rest[0]}"
                ok, saw = (
                    rest[0].lower() in flags.lower(),
                    flags.strip() or f"no cookie, login {code}",
                )
            else:
                step = f"{rest[0]} answers {rest[1]} once signed in"
                cookie = line.partition(";")[0]
                got, _, _ = call(base, "GET", root + rest[0], {"Cookie": cookie})
                ok, saw = code == 303 and got == int(rest[1]), f"login {code}, then {got}"
        elif verb == "tries":
            step = f"wrong sign-ins answer {rest[0]}{' with the header' if extra else ''}"
            wants = rest[0].split()
            codes = [str(login(base, password + "x", extra)[0]) for _ in wants]
            ok, saw = codes == wants, " ".join(codes)
        elif verb == "rate" and rest[0] in ("separate", "shared"):
            step = f"login limit, {rest[0]} counters"
            wrong = password + "x"
            first = [login(base, wrong, {"X-Forwarded-For": "203.0.113.1"})[0] for _ in range(6)]
            other = login(base, wrong, {"X-Forwarded-For": "203.0.113.2"})[0]
            ok = first == [401] * 5 + [429] and other == (401 if rest[0] == "separate" else 429)
            saw = f"one address {' '.join(map(str, first))}, another {other}"
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (OSError, http.client.HTTPException) as exc:
        saw = f"{type(exc).__name__}: {exc}"
    print(f"{'PASS' if ok else 'FAIL'}  {step}: {saw}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
