"""Network for the hosted web version (Pyodide inside a Web Worker).

urllib can't open sockets in a browser, so Esplora requests go through the
browser's own XMLHttpRequest, synchronously (allowed in a worker). Everything
else, including every integrity check (txid hash, merkle proof, proof-of-work,
cross-checking two providers), is btcacct's unchanged code.
mempool.space and blockstream.info send Access-Control-Allow-Origin: *.
"""
from __future__ import annotations

import json
import time

from btcacct.backends.esplora import EsploraBackend, EsploraClient, EsploraError


def _wait(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:   # time.sleep may not block in Pyodide; this does
        pass


class XHRClient(EsploraClient):
    def get(self, path: str, as_json=True):
        from js import XMLHttpRequest  # only exists in the browser
        url = self.base + path
        for attempt in range(self.retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                _wait(wait)
            self._last = time.monotonic()
            req = XMLHttpRequest.new()
            try:
                req.open("GET", url, False)
                req.send()
                status = req.status
            except Exception as ex:   # network error or CORS refusal
                if attempt < self.retries - 1:
                    _wait(2 ** attempt)
                    continue
                raise EsploraError(f"GET {url}: {ex}") from None
            if status == 200:
                body = str(req.responseText)
                return json.loads(body) if as_json else body.strip()
            if status in (0, 429, 500, 502, 503, 504) and attempt < self.retries - 1:
                _wait(2 ** attempt * 2)
                continue
            raise EsploraError(f"GET {url}: HTTP {status or 'blocked (network or CORS)'}")


def esplora_backend(urls: list[str]) -> EsploraBackend:
    return EsploraBackend(urls, clients=[XHRClient(u) for u in urls])
