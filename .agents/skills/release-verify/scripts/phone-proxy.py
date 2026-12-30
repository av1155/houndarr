"""Stand between a phone and Houndarr: sign the phone in, delay chosen answers, and write down
what the page shows, so a check on the phone can read numbers beside its pictures.

    python phone-proxy.py PORT TARGET LOGFILE

TARGET is Houndarr's base URL, set up with RV_PASS. The phone opens http://127.0.0.1:PORT/rv/go,
which signs it in and leads to Settings (?to=/logs leads elsewhere). ?delay=MS on that address
delays every later POST answer by MS, as a slower server would, and &fill=1 fills in the password
form with new passwords that differ as soon as a finger touches one of its fields, after opening
Admin with Safari's address bar left at full size. /rv/out signs it out and leads to the sign-in.
/rv/answered tells the last answer htmx got to a GET: the status and the address.

Each page gets a script that only reads. Whenever one of these changes it reports the path, when
the page was opened, the height of its visible part (it shrinks while the keyboard is up), how many
points the page is wider than the window, where the controls are, which of them show from edge to
edge (whole), and the boxes of the header, the element in use, the refused password message and an
open dialog, with the points of that dialog that only scrolling reaches (cutOff).
LOGFILE gets one JSON line per report. Stop it with SIGTERM.
"""

import http.client
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

REPORTER = b"""<script>
(() => {
  const shown = (selector) => [...document.querySelectorAll(selector)]
    .find((e) => e.getClientRects().length);
  const box = (selector) => {
    const element = shown(selector);
    if (!element) return null;
    const r = element.getBoundingClientRect();
    return [Math.round(r.top), Math.round(r.bottom), Math.round(r.left), Math.round(r.right)];
  };
  const inUse = () => {
    const e = document.activeElement;
    if (!e || e === document.body) return null;
    const r = e.getBoundingClientRect();
    return [Math.round(r.top), Math.round(r.bottom)];
  };
  const name = (e) => (e.getAttribute('aria-label') || e.labels?.[0]?.textContent || e.placeholder
    || e.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 40);
  // A button cut through the middle still takes a tap at its centre.
  const isWhole = (e, r, view) => {
    const frame = e.closest('[data-modal-scroll], dialog[open]')?.getBoundingClientRect();
    const top = Math.max(0, frame?.top ?? 0);
    const bottom = Math.min(view.height, frame?.bottom ?? view.height);
    return r.top >= top - 1 && r.bottom <= bottom + 1;
  };
  // Centre points of the controls a finger could hit now, in points from the visible part's corner.
  // Safari on iOS counts every position from that corner already, also with the keyboard up.
  const kinds = 'button, a[href], select, input:not([type=hidden])';
  const controls = (view) => {
    const found = {};
    const whole = [];
    for (const e of document.querySelectorAll(kinds)) {
      const r = e.getBoundingClientRect();
      const [x, y] = [r.left + r.width / 2, r.top + r.height / 2];
      const top = r.width && document.elementFromPoint(x, y);
      if (!top || !(e === top || e.contains(top)) || y < 0 || y > view.height) continue;
      const label = name(e);
      if (!label || label in found) continue;
      found[label] = [Math.round(x * view.scale), Math.round(y * view.scale)];
      if (isWhole(e, r, view)) whole.push(label);
    }
    return { controls: found, whole };
  };
  const cutOff = () => {
    const e = shown('dialog[open] [data-modal-scroll]');
    return e ? Math.max(0, e.scrollHeight - e.clientHeight) : 0;
  };
  // A spot without a control, to tap for measuring where the page starts on the screen.
  const blank = () => {
    for (let y = window.visualViewport.height * 0.75; y > 0; y -= 12) {
      const e = document.elementFromPoint(6, y);
      if (e && !e.closest('button, a, input, label, select, summary')) return [6, Math.round(y)];
    }
    return null;
  };
  let touch = null;
  let taps = 0;
  addEventListener('touchstart', (event) => {
    const [finger] = event.touches;
    taps += 1;
    touch = [Math.round(finger.clientX), Math.round(finger.clientY)];
  }, { capture: true, passive: true });
  let last = '';
  setInterval(() => {
    const view = window.visualViewport;
    const now = JSON.stringify({
      born: performance.timeOrigin,
      path: location.pathname,
      page: [innerWidth, innerHeight, Math.round(scrollY)],
      height: Math.round(view.height),
      zoom: Math.round(view.scale * 100) / 100,
      // innerWidth keeps the screen's width when the content runs past it.
      wider: Math.max(0, document.documentElement.scrollWidth - innerWidth),
      header: box('header'),
      message: box('#admin-security .alert'),
      inUse: inUse(),
      // The confirm prompt's own element covers the window; what one sees of it is its panel.
      dialog: box('dialog[open]:not(.confirm-dialog), .confirm-dialog__panel'),
      scrolled: Math.round(shown('[data-modal-scroll]')?.scrollTop ?? 0),
      cutOff: cutOff(),
      ...controls(view),
      blank: blank(),
      touch,
      taps,
    });
    if (now === last) return;
    last = now;
    navigator.sendBeacon('/rv/report', now);
  }, 150);
})();
</script>"""

# New passwords that differ: refused every time, and with the right current one no failed sign-in
# is counted.
FILL = """<script>
document.addEventListener('focusin', (event) => {
  const form = event.target.closest?.('#admin-security form');
  if (!form) return;
  form.current_password.value = CURRENT;
  form.new_password.value = 'NewValidPass1!';
  form.new_password_confirm.value = 'OtherValidPass1!';
});
// Scrolled by a script and not by a finger, Safari keeps its address bar at full size.
addEventListener('load', () => setTimeout(() => {
  document.querySelector('#admin-toggle')?.click();
  setTimeout(() => {
    document.querySelector('#new-password')?.scrollIntoView({ block: 'center' });
  }, 500);
}, 300));
</script>"""

COOKIES = ("houndarr_session", "houndarr_csrf")
HOP = {"connection", "transfer-encoding", "content-length", "content-encoding", "keep-alive"}


class Proxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    target = ""
    log_path = ""
    delay = 0.0
    fill = b""
    answered = ""
    lock = threading.Lock()

    def answer(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.send_response(status)
        for name, value in headers:
            if name.lower() not in HOP:
                # A line break, as ?to= can hold one, would start a header of its own.
                name, value = (part.replace("\r", "").replace("\n", "") for part in (name, value))
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def ask(self, method: str, path: str, body: bytes, headers: dict[str, str]) -> tuple:
        link = http.client.HTTPConnection(self.target, timeout=30)
        link.request(method, path, body or None, headers)
        reply = link.getresponse()
        data = reply.read()
        link.close()
        return reply.status, reply.getheaders(), data

    def sign_in(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        Proxy.delay = int(query.get("delay", ["0"])[0]) / 1000
        password = os.environ["RV_PASS"]
        current = json.dumps(password).replace("<", "\\u003c")
        Proxy.fill = FILL.replace("CURRENT", current).encode() if "fill" in query else b""
        form = urlencode({"username": "admin", "password": password}).encode()
        kind = {"Content-Type": "application/x-www-form-urlencoded"}
        _, headers, _ = self.ask("POST", "/login", form, kind)
        cookies = [(n, v) for n, v in headers if n.lower() == "set-cookie"]
        to = query.get("to", ["/settings"])[0]
        self.answer(302, [*cookies, ("Location", to), ("Cache-Control", "no-store")], b"")

    def handle_any(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        if self.path.startswith("/rv/go"):
            try:
                self.sign_in()
            except OSError:
                self.answer(502, [], b"")
            return
        if self.path == "/rv/out":
            gone = [("Set-Cookie", f"{name}=; Path=/; Max-Age=0") for name in COOKIES]
            self.answer(302, [*gone, ("Location", "/login"), ("Cache-Control", "no-store")], b"")
            return
        if self.path == "/rv/answered":
            said = json.dumps(self.answered).encode()
            self.answer(200, [("Content-Type", "application/json")], said)
            return
        if self.path == "/rv/report":
            with self.lock, open(self.log_path, "a") as log:
                log.write(json.dumps({"t": round(time.time(), 2)} | json.loads(body)) + "\n")
            self.answer(204, [], b"")
            return
        headers = {n: v for n, v in self.headers.items() if n.lower() not in HOP}
        headers.pop("Accept-Encoding", None)
        if self.command == "POST":
            time.sleep(self.delay)
        try:
            status, reply, data = self.ask(self.command, self.path, body, headers)
        except OSError:
            self.answer(502, [], b"")
            return
        if self.command == "GET" and self.headers.get("HX-Request"):
            Proxy.answered = f"{status} {self.path}"
        kind = dict(reply).get("content-type", "")
        if kind.startswith("text/html") and b"</body>" in data:
            data = data.replace(b"</body>", REPORTER + self.fill + b"</body>", 1)
        self.answer(status, reply, data)

    do_GET = do_POST = do_DELETE = do_PUT = handle_any  # noqa: N815

    def log_message(self, *args: object) -> None:
        pass


def main() -> int:
    if len(sys.argv) != 4 or not os.environ.get("RV_PASS"):
        print("usage: RV_PASS=... python phone-proxy.py PORT TARGET LOGFILE", file=sys.stderr)
        return 2
    Proxy.target = urlsplit(sys.argv[2]).netloc
    Proxy.log_path = sys.argv[3]
    server = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Proxy)
    print(f"phone-proxy: http://127.0.0.1:{sys.argv[1]}/rv/go", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
