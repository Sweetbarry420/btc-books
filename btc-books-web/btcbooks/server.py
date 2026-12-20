"""Local web server: JSON API + the browser UI. Python standard library only.

Security model (a local app still has to defend itself, because any website
you visit can try to talk to localhost):
  * Listens on 127.0.0.1 only, so other computers on your network can't reach it.
  * Checks the Host header, which blocks DNS-rebinding attacks.
  * Every /api call needs a random token created at each launch. The token is
    only in the page this server serves, which other websites can't read, so
    they can't forge requests (CSRF).
  * Strict Content-Security-Policy: the page loads nothing from the internet.
To host it later, put this same API behind real logins and HTTPS; the
browser code already talks to it only through /api.
"""
from __future__ import annotations

import json
import mimetypes
import secrets
import sys
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import api
from .services import Books, UserError

STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY = 10 * 1024 * 1024


class App:
    def __init__(self, books: Books, port: int):
        self.books = books
        self.port = port
        self.token = secrets.token_urlsafe(32)
        self.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}

    def routes(self):
        return api.routes(self.books)

    def downloads(self):
        return api.downloads(self.books)


def make_handler(app: App):
    routes = app.routes()
    downloads = app.downloads()

    class Handler(BaseHTTPRequestHandler):
        server_version = "BTCBooks"
        sys_version = ""

        def log_message(self, fmt, *args):   # quiet: never log query strings
            pass

        # ---------------------------------------------------------- helpers
        def _security_headers(self):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self._security_headers()
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, payload):
            self._send(status, json.dumps(payload).encode(), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in app.allowed_hosts

        def _token_ok(self, query: dict) -> bool:
            tok = self.headers.get("X-BTCBooks-Token") or query.get("token", "")
            return secrets.compare_digest(tok, app.token)

        # ---------------------------------------------------------- dispatch
        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def _dispatch(self, method: str):
            if not self._host_ok():
                return self._send(403, b"Forbidden host", "text/plain")
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            path = url.path
            if not path.startswith("/api/"):
                if method != "GET":
                    return self._send(405, b"", "text/plain")
                return self._static(path)
            if not self._token_ok(query):
                return self._json(403, {"error": "Missing or wrong session token. Reload the page."})
            try:
                if method == "GET" and path in downloads:
                    body, name, ctype = downloads[path](query)
                    if isinstance(body, str):
                        body = body.encode("utf-8")
                    return self._send(200, body, ctype,
                                      {"Content-Disposition": f'attachment; filename="{name}"'})
                fn = routes.get((method, path))
                if fn is None:
                    return self._json(404, {"error": "not found"})
                data = {}
                if method == "POST":
                    if "application/json" not in self.headers.get("Content-Type", ""):
                        return self._json(415, {"error": "send JSON"})
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > MAX_BODY:
                        return self._json(413, {"error": "too large"})
                    data = json.loads(self.rfile.read(n) or b"{}")
                result = fn(query, data)
                self._json(200, {"ok": True} if result is None else result)
            except UserError as ex:
                self._json(400, {"error": str(ex)})
            except json.JSONDecodeError:
                self._json(400, {"error": "bad JSON"})
            except Exception as ex:
                traceback.print_exc(file=sys.stderr)
                self._json(500, {"error": f"{type(ex).__name__}: {ex}"})

        def _static(self, path: str):
            if path in ("/", "/index.html"):
                html = (STATIC / "index.html").read_text(encoding="utf-8")
                html = html.replace("__TOKEN__", app.token)
                return self._send(200, html.encode(), "text/html; charset=utf-8")
            name = path.lstrip("/")
            f = (STATIC / name).resolve()
            if STATIC not in f.parents or not f.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            return self._send(200, f.read_bytes(), ctype)

    return Handler


def serve(books: Books, port: int = 8765, open_browser: bool = True) -> None:
    app = App(books, port)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"BTC Books {books.status()['version']} is running at {url}")
    print(f"Your books are stored in: {books.dir}")
    print("Keep this window open while you use the app. Press Ctrl+C to stop.")
    if open_browser:
        import threading
        import webbrowser
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
