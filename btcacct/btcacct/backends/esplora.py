"""Esplora HTTP backend: free public APIs (mempool.space, blockstream.info) or a self-hosted one.

No node needed. Privacy cost: the API operator sees every address of the wallet (not the xpub
itself, but the addresses are queried together from one IP, so they can link them) and can
tie them to your IP address. Use a self-hosted server or a VPN/Tor-routed HTTPS proxy
(HTTPS_PROXY env var) to reduce this.

Integrity: we do not trust the API's word for anything that matters.
  * raw tx bytes are hashed locally and must match the txid,
  * inclusion is proven with a merkle branch against the block header,
  * the header's hash and proof-of-work are checked locally,
  * with two sources (e.g. mempool.space + blockstream.info), every block hash used is
    cross-checked between them, so one lying provider is caught.
"""
import json
import time
import urllib.error
import urllib.request

from ..keys import address_for_script
from ..tx import merkle_root_from_branch, parse_header, parse_tx
from .base import Backend

PUBLIC = {
    "main": ["https://mempool.space/api", "https://blockstream.info/api"],
    "test": ["https://mempool.space/testnet/api", "https://blockstream.info/testnet/api"],
}


class EsploraError(RuntimeError):
    pass


class EsploraClient:
    def __init__(self, base: str, min_interval=0.25, timeout=30, retries=5):
        self.base = base.rstrip("/")
        self.min_interval, self.timeout, self.retries = min_interval, timeout, retries
        self._last = 0.0

    def get(self, path: str, as_json=True):
        for attempt in range(self.retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)  # be polite: public APIs answer HTTP 429 when hammered
            self._last = time.monotonic()
            req = urllib.request.Request(self.base + path, headers={"User-Agent": "btcacct/0.1"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    body = r.read().decode()
                return json.loads(body) if as_json else body.strip()
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < self.retries - 1:
                    time.sleep(2 ** attempt * 2)
                    continue
                raise EsploraError(f"GET {self.base}{path}: HTTP {e.code}") from None
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < self.retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                raise EsploraError(f"GET {self.base}{path}: {e}") from None


class EsploraBackend(Backend):
    needs_scripts = True

    def __init__(self, urls: list, clients=None):
        self.clients = clients or [EsploraClient(u) for u in urls]
        self.primary = self.clients[0]
        self._headers, self._raw = {}, {}

    @property
    def sources(self):
        return [c.base for c in self.clients]

    def tip_height(self):
        return int(self.primary.get("/blocks/tip/height", as_json=False))

    def _address_history(self, addr):
        txs = list(self.primary.get(f"/address/{addr}/txs/mempool"))
        last = None
        while True:
            page = self.primary.get(f"/address/{addr}/txs/chain" + (f"/{last}" if last else ""))
            txs += page
            if len(page) < 25:
                return txs
            last = page[-1]["txid"]

    def history(self, wallet, scripts):
        res = {}
        net = wallet.deriver.network
        for s in scripts:
            addr = address_for_script(s, net)
            if addr is None:
                raise EsploraError("script has no address form")
            for t in self._address_history(addr):
                st = t.get("status", {})
                res[t["txid"]] = st.get("block_height") if st.get("confirmed") else None
        return res

    def _block_hash(self, height):
        h = self.primary.get(f"/block-height/{height}", as_json=False)
        for other in self.clients[1:]:
            h2 = other.get(f"/block-height/{height}", as_json=False)
            if h2 != h:
                raise EsploraError(f"sources disagree on block {height}: {h} vs {h2} ({other.base}). "
                                   f"Possible reorg in progress or a bad source; try again later.")
        return h

    def _header(self, height):
        if height not in self._headers:
            bh = self._block_hash(height)
            hdr = parse_header(bytes.fromhex(self.primary.get(f"/block/{bh}/header", as_json=False)))
            if hdr.hash != bh:
                raise EsploraError(f"header served for block {height} does not hash to {bh}")
            if not hdr.pow_ok():
                raise EsploraError(f"header at {height} fails proof-of-work check")
            self._headers[height] = hdr
        return self._headers[height]

    def _raw_tx(self, txid):
        if txid not in self._raw:
            tx = parse_tx(bytes.fromhex(self.primary.get(f"/tx/{txid}/hex", as_json=False)))
            if tx.txid != txid:
                raise EsploraError(f"source returned wrong transaction for {txid}")
            self._raw[txid] = tx
        return self._raw[txid]

    def get_tx(self, txid, height):
        tx = self._raw_tx(txid)
        if height:
            hdr = self._header(height)
            m = self.primary.get(f"/tx/{txid}/merkle-proof")
            if m["block_height"] != height or \
                    merkle_root_from_branch(txid, m["merkle"], m["pos"]) != hdr.merkle_root:
                raise EsploraError(f"merkle proof for {txid} does not match block {height}")
            tx.height, tx.block_hash, tx.block_time = height, hdr.hash, hdr.time
            tx.verified = "merkle" + ("+crosscheck" if len(self.clients) > 1 else "")
        return tx

    def resolve_inputs(self, tx):
        for i in tx.inputs:
            if i.is_coinbase or i.prev_value is not None:
                continue
            # Fetch the funding tx's raw bytes and check its txid, instead of trusting
            # the API's "prevout" field.
            o = self._raw_tx(i.prev_txid).outputs[i.prev_vout]
            i.prev_value, i.prev_script = o.value, o.script
