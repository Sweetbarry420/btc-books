"""Electrum protocol backend (ElectrumX, Fulcrum, electrs).

URL forms:  tcp://host:50001   ssl://host:50002   (ssl+noverify://host:50002 for self-signed certs)
Every transaction is checked locally: its txid is recomputed from the raw bytes, and its inclusion
in the block is proven with the server's merkle branch against a header whose proof-of-work is
checked. (The header chain itself is not validated back to genesis: use your own server.)
"""
import json
import socket
import ssl
from hashlib import sha256
from urllib.parse import urlparse

from ..tx import merkle_root_from_branch, parse_header, parse_tx
from .base import Backend


class ElectrumError(RuntimeError):
    pass


class ElectrumClient:
    def __init__(self, url: str, timeout=30):
        u = urlparse(url)
        if u.scheme not in ("tcp", "ssl", "ssl+noverify"):
            raise ValueError("electrum url must start with tcp://, ssl:// or ssl+noverify://")
        sock = socket.create_connection((u.hostname, u.port or (50001 if u.scheme == "tcp" else 50002)),
                                        timeout=timeout)
        if u.scheme.startswith("ssl"):
            ctx = ssl.create_default_context()
            if u.scheme == "ssl+noverify":
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            sock = ctx.wrap_socket(sock, server_hostname=u.hostname)
        self.sock = sock
        self.f = sock.makefile("rb")
        self.next_id = 0
        self.call("server.version", "btcacct 0.1", "1.4")

    def _send(self, payload):
        self.sock.sendall(json.dumps(payload).encode() + b"\n")

    def _read(self):
        while True:
            line = self.f.readline()
            if not line:
                raise ElectrumError("connection closed by server")
            msg = json.loads(line)
            if isinstance(msg, dict) and "method" in msg and "id" not in msg:
                continue  # subscription notification; ignored
            return msg

    def call(self, method, *params):
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": list(params)})
        msg = self._read()
        if msg.get("error"):
            raise ElectrumError(f"{method}: {msg['error']}")
        return msg["result"]

    def call_many(self, method, param_list, chunk=100):
        """Batch requests; falls back to one-by-one if the server rejects batches."""
        out = []
        for k in range(0, len(param_list), chunk):
            part = param_list[k:k + chunk]
            base = self.next_id + 1
            self.next_id += len(part)
            reqs = [{"jsonrpc": "2.0", "id": base + j, "method": method, "params": list(p)}
                    for j, p in enumerate(part)]
            self._send(reqs)
            resp = self._read()
            if not isinstance(resp, list):
                out.extend(self.call(method, *p) for p in part)
                continue
            by_id = {m["id"]: m for m in resp}
            for j, p in enumerate(part):
                m = by_id[base + j]
                if m.get("error"):
                    raise ElectrumError(f"{method}{tuple(p)}: {m['error']}")
                out.append(m["result"])
        return out

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def scripthash(script: bytes) -> str:
    return sha256(script).digest()[::-1].hex()


class ElectrumBackend(Backend):
    needs_scripts = True

    def __init__(self, url: str, client=None):
        self.c = client or ElectrumClient(url)
        self._raw = {}
        self._headers = {}

    def tip_height(self):
        return self.c.call("blockchain.headers.subscribe")["height"]

    def history(self, wallet, scripts):
        res = {}
        hists = self.c.call_many("blockchain.scripthash.get_history", [(scripthash(s),) for s in scripts])
        for h in hists:
            for item in h:
                height = item["height"]
                res[item["tx_hash"]] = height if height > 0 else None
        return res

    def _raw_tx(self, txid):
        if txid not in self._raw:
            raw = bytes.fromhex(self.c.call("blockchain.transaction.get", txid))
            tx = parse_tx(raw)
            if tx.txid != txid:
                raise ElectrumError(f"server returned wrong transaction for {txid}")
            self._raw[txid] = tx
        return self._raw[txid]

    def _header(self, height):
        if height not in self._headers:
            hdr = parse_header(bytes.fromhex(self.c.call("blockchain.block.header", height)))
            if not hdr.pow_ok():
                raise ElectrumError(f"header at {height} fails proof-of-work check")
            self._headers[height] = hdr
        return self._headers[height]

    def get_tx(self, txid, height):
        tx = self._raw_tx(txid)
        if height:
            hdr = self._header(height)
            m = self.c.call("blockchain.transaction.get_merkle", txid, height)
            if merkle_root_from_branch(txid, m["merkle"], m["pos"]) != hdr.merkle_root:
                raise ElectrumError(f"merkle proof for {txid} does not match block {height}")
            tx.height, tx.block_hash, tx.block_time, tx.verified = height, hdr.hash, hdr.time, "merkle"
        return tx

    def resolve_inputs(self, tx):
        for i in tx.inputs:
            if i.is_coinbase or i.prev_value is not None:
                continue
            prev = self._raw_tx(i.prev_txid)
            o = prev.outputs[i.prev_vout]
            i.prev_value, i.prev_script = o.value, o.script

    def close(self):
        self.c.close()
