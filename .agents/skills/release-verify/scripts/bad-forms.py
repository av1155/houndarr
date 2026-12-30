"""Send forms a browser would never send to a Houndarr with no account yet, and judge the answers.

    python bad-forms.py BASE ARR
    python bad-forms.py --rules

BASE is Houndarr's address (rv_url OFFSET) on a new volume, before any setup. ARR is a fault
runner as Houndarr reaches it (http://ALIAS:9100) that has the rules --rules prints:
    rv_mcall RUNNER PUT /__rules__ "$(python bad-forms.py --rules)"
Needs RV_PASS, which is the account's password when the script ends.

Covers passwords bcrypt can't take, a file or an accent where text belongs, an id past 64 bits,
the CSRF token as a form field, and what the connection test says about each kind of answer.
Prints one line per case, "ok" or "FAIL", and a last line bad-forms: PASS|FAIL. It prints no
password. Against an image from before the checks it must end in FAIL: that is its control.
Exit: 0 PASS, 1 FAIL, 2 bad arguments.
"""

import html
import http.client
import json
import os
import re
import secrets
import sys
from urllib.parse import urlencode, urlsplit

RULES = [
    {
        "match": "^/host/",
        "status": 400,
        "body": "<h2>Bad Request - Invalid Hostname</h2>",
        "content_type": "text/html",
    },
    {
        "match": "^/tls/",
        "status": 400,
        "body": "<title>400 The plain HTTP request was sent to HTTPS port</title>",
        "content_type": "text/html",
    },
    {"match": "^/s401/", "status": 401},
    {"match": "^/s302/", "status": 302, "location": "/login"},
    {"match": "^/s404/", "status": 404},
    {"match": "^/s503/", "status": 503},
]
FORM = "application/x-www-form-urlencoded"
PAST_64_BITS = 2**63
LOGIN_SECRET = "rvbad" + secrets.token_hex(6)
# bcrypt reads 72 bytes; an accented letter takes two.
LONG_ASCII, LONG_ACCENTED, FITS = "a" * 73, "é" * 37, "é" * 36
TOO_LONG = "must be at most 72 characters. Accented letters and emoji count as more than one."

Answer = tuple[int, str, str]


class Client:
    """One visitor: cookies kept, redirects not followed."""

    def __init__(self, base: str) -> None:
        self.address = urlsplit(base)
        self.cookies: dict[str, str] = {}
        self.leaks = 0

    def send(
        self,
        method: str,
        path: str,
        body: bytes = b"",
        headers: dict[str, str | bytes] | None = None,
    ) -> Answer:
        conn = http.client.HTTPConnection(
            self.address.hostname or "", self.address.port, timeout=60
        )
        sent: dict[str, str | bytes] = dict(headers or {})
        if self.cookies:
            sent["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        conn.request(method, path, body or None, sent)
        answer = conn.getresponse()
        text = answer.read().decode(errors="replace")
        for line in answer.headers.get_all("set-cookie") or []:
            name, _, rest = line.partition("=")
            self.cookies[name.strip()] = rest.split(";")[0]
        conn.close()
        self.leaks += LOGIN_SECRET in text
        return answer.status, answer.headers.get("location", ""), text

    def token(self) -> str:
        return self.cookies.get("houndarr_csrf", "")

    def form(self, path: str, fields: dict[str, str], *, by: str = "header") -> Answer:
        """Post a form with the token as the header htmx sends, as a field, or not at all."""
        headers: dict[str, str | bytes] = {"Content-Type": FORM}
        if by == "header":
            headers |= {"X-CSRF-Token": self.token(), "HX-Request": "true"}
        elif by == "field":
            fields = {**fields, "csrf_token": self.token()}
        return self.send("POST", path, urlencode(fields).encode(), headers)

    def multipart(self, path: str, fields: dict[str, str], file_field: str = "") -> Answer:
        """Post multipart parts; *file_field* goes as a file."""
        parts = [
            f'--rvbad\r\nContent-Disposition: form-data; name="{name}"'
            + ('; filename="a.txt"' if name == file_field else "")
            + f"\r\n\r\n{value}\r\n"
            for name, value in fields.items()
        ]
        body = ("".join(parts) + "--rvbad--\r\n").encode()
        return self.send(
            "POST", path, body, {"Content-Type": "multipart/form-data; boundary=rvbad"}
        )


class Judge:
    """Prints each case and counts the failed ones."""

    def __init__(self) -> None:
        self.cases = 0
        self.failed = 0

    def say(self, case: str, good: bool, seen: str) -> None:
        self.cases += 1
        self.failed += not good
        print(f"{'ok  ' if good else 'FAIL'}  {case}: {seen}", flush=True)

    def answer(self, case: str, got: Answer, status: int, *, text: str = "", to: str = "") -> bool:
        page = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", got[2])).split())
        page = page.replace(os.environ["RV_PASS"], "<RV_PASS>").replace(LOGIN_SECRET, "<secret>")
        good = got[0] == status and text in page and got[1] == to
        seen = f"{got[0]}{f' to {got[1]}' if got[1] else ''}"
        if good:
            self.say(case, True, f"{seen} {text}".strip())
        else:
            self.say(case, False, f"{seen}, page {page[:160]!r}; want {status} {to} {text!r}")
        return good


def changelog_switch(client: Client) -> bool:
    page = client.send("GET", "/settings")[2]
    at = page.index('hx-post="/settings/changelog/preferences"')
    box = re.search(r'<input\s+type="checkbox".*?/>', page[at:], re.DOTALL)
    return box is not None and re.search(r"\bchecked\b", box[0]) is not None


def account_cases(c: Client, judge: Judge, final: str) -> None:
    def account(password: str) -> dict[str, str]:
        return {"username": "admin", "password": password, "password_confirm": password}

    def change(new: str) -> dict[str, str]:
        return {"current_password": FITS, "new_password": new, "new_password_confirm": new}

    long_setup, long_change = f"Password {TOO_LONG}", f"New password {TOO_LONG}"
    show = judge.answer
    show(
        "setup, 73 letters", c.form("/setup", account(LONG_ASCII), by="none"), 422, text=long_setup
    )
    show(
        "setup, 37 accented letters",
        c.form("/setup", account(LONG_ACCENTED), by="none"),
        422,
        text=long_setup,
    )
    show("nothing was stored: sign-in leads to setup", c.send("GET", "/login"), 302, to="/setup")
    show("setup, user name as a file", c.multipart("/setup", account(final), "username"), 422)
    show(
        "setup, 36 accented letters",
        c.form("/setup", account(FITS), by="none"),
        303,
        to="/login",
    )
    login = {"username": "admin", "password": FITS}
    show("sign-in, user name as a file", c.multipart("/login", login, "username"), 422)
    show(
        "sign-in, 73 letters",
        c.form("/login", {**login, "password": LONG_ASCII}, by="none"),
        401,
        text="Invalid credentials.",
    )
    show("sign-in, 36 accented letters", c.form("/login", login, by="none"), 303, to="/")
    path = "/settings/account/password"
    show("password change, 73 letters", c.form(path, change(LONG_ASCII)), 422, text=long_change)
    show(
        "password change, 37 accented letters",
        c.form(path, change(LONG_ACCENTED)),
        422,
        text=long_change,
    )
    dismiss = "/settings/changelog/dismiss"
    accent: dict[str, str | bytes] = {"X-CSRF-Token": "é".encode()}
    show("token header with an accent", c.send("POST", dismiss, headers=accent), 403)
    show("token field with an accent", c.form(dismiss, {"csrf_token": "é"}, by="none"), 403)
    for number in (99, PAST_64_BITS):
        show(f"Edit of instance {number}", c.send("GET", f"/settings/instances/{number}/edit"), 404)
        show(f"Run now of instance {number}", c.form(f"/api/instances/{number}/run-now", {}), 404)

    popups = "/settings/changelog/preferences"
    c.form(popups, {})
    judge.say("switch off, token as the header", not changelog_switch(c), "off is the control")
    c.form(popups, {"enabled": "on"}, by="field")
    judge.say("switch on, token as a field", changelog_switch(c), "read from the page")
    c.form(popups, {})
    c.multipart(popups, {"enabled": "on", "csrf_token": c.token()})
    judge.say("switch on, token as a multipart field", changelog_switch(c), "read from the page")

    by_field = c.form(path, change(final), by="field")
    if not show("password change, token as a field", by_field, 303, to="/settings"):
        c.form(path, change(final))
    login = {"username": "admin", "password": final}
    show("sign-in with the new password", c.form("/login", login, by="none"), 303, to="/")


def connection_cases(c: Client, judge: Judge, arr: str) -> None:
    parts = urlsplit(arr)
    host = parts.hostname
    with_login = f"{parts.scheme}://rvuser:{LOGIN_SECRET}@{parts.netloc}"
    failed = "Connection failed: HTTP"
    plain = "Connection failed. Check URL/API key and try again."
    sonarr_hosts = (
        f'{failed} 400. Sonarr refused the hostname "{host}". In Sonarr, add it to Allowed Hosts '
        "under Settings > General, then restart Sonarr."
    )
    # Chaptarr is added as Readarr and has the setting, Readarr itself does not.
    readarr_hosts = (
        f'{failed} 400. The app refused the hostname "{host}". If it has Allowed Hosts under '
        "Settings > General, as Chaptarr does, add it there, then restart the app."
    )
    for case, kind, url, key, want in (
        ("refused hostname", "sonarr", f"{arr}/host", "k", sonarr_hosts),
        ("refused hostname, login in the URL", "sonarr", f"{with_login}/host", "k", sonarr_hosts),
        ("refused hostname, Readarr", "readarr", f"{arr}/host", "k", readarr_hosts),
        (
            "another 400",
            "sonarr",
            f"{arr}/tls",
            "k",
            f"{failed} 400. Check the URL, including http or https, and any reverse proxy in "
            "front of Sonarr.",
        ),
        ("401", "radarr", f"{arr}/s401", "k", f"{failed} 401. Check URL/API key and try again."),
        ("302", "lidarr", f"{arr}/s302", "k", f"{failed} 302. Check URL/API key and try again."),
        (
            "404",
            "readarr",
            f"{arr}/s404",
            "k",
            f"{failed} 404. Check the URL, and that the type matches the app.",
        ),
        (
            "503",
            "whisparr_v3",
            f"{arr}/s503",
            "k",
            f"{failed} 503. Whisparr v3, or a proxy in front of it, cannot answer right now. "
            "Try again shortly.",
        ),
        ("nothing listens", "sonarr", f"{parts.scheme}://{host}:9999", "k", plain),
        ("API key with an accent", "sonarr", f"{arr}/s401", "ké", plain),
    ):
        fields = {"type": kind, "url": url, "api_key": key}
        got = c.form("/settings/instances/test-connection", fields)
        judge.answer(f"connection test, {case}", got, 422, text=want)
    judge.say("answers that held the URL's password", c.leaks == 0, str(c.leaks))


def main() -> int:
    if sys.argv[1:] == ["--rules"]:
        print(json.dumps(RULES))
        return 0
    if len(sys.argv) != 3 or not os.environ.get("RV_PASS"):
        print(__doc__, file=sys.stderr)
        return 2
    client, judge = Client(sys.argv[1].rstrip("/")), Judge()
    account_cases(client, judge, os.environ["RV_PASS"])
    connection_cases(client, judge, sys.argv[2].rstrip("/"))
    verdict = f"FAIL ({judge.failed} of {judge.cases})" if judge.failed else f"PASS ({judge.cases})"
    print(f"bad-forms: {verdict}")
    return 1 if judge.failed else 0


if __name__ == "__main__":
    sys.exit(main())
