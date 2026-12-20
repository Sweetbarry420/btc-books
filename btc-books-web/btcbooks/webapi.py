"""Bridge for the no-install browser version (Pyodide). The page calls
handle(method, url, body_json) instead of making HTTP requests, so the same
API routes and pages run with no server."""
from __future__ import annotations

import base64
import json
import traceback
import urllib.parse

from . import api
from .services import Books, UserError

_books: Books | None = None
_routes: dict = {}
_downloads: dict = {}


def boot(data_dir: str, mode: str = "browser") -> str:
    global _books, _routes, _downloads
    _books = Books(data_dir, mode=mode)
    _routes = api.routes(_books)
    _downloads = api.downloads(_books)
    return _books.status()["version"]


def handle(method: str, url: str, body_json: str | None = None) -> str:
    u = urllib.parse.urlsplit(url)
    q = dict(urllib.parse.parse_qsl(u.query))
    q.pop("token", None)
    try:
        if method == "GET" and u.path in _downloads:
            body, name, ctype = _downloads[u.path](q)
            if isinstance(body, str):
                body = body.encode("utf-8")
            return json.dumps({"status": 200, "download": {
                "name": name, "type": ctype, "b64": base64.b64encode(body).decode()}})
        fn = _routes.get((method, u.path))
        if fn is None:
            return json.dumps({"status": 404, "data": {"error": "not found"}})
        data = json.loads(body_json) if body_json else {}
        res = fn(q, data)
        return json.dumps({"status": 200, "data": {"ok": True} if res is None else res})
    except UserError as ex:
        return json.dumps({"status": 400, "data": {"error": str(ex)}})
    except Exception as ex:
        traceback.print_exc()
        return json.dumps({"status": 500, "data": {"error": f"{type(ex).__name__}: {ex}"}})
