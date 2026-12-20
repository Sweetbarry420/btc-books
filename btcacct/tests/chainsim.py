"""A tiny simulated blockchain with real serialization, merkle roots and proof-of-work,
plus fake Electrum (real TCP socket) and fake Bitcoin Core RPC front ends."""
import json
import socket
import socketserver
import threading
from decimal import Decimal
from hashlib import sha256

from btcacct.crypto import dsha256
from btcacct.tx import _varint, parse_tx

EASY_BITS = 0x207FFFFF  # regtest difficulty


def make_tx(inputs, outputs, coinbase_height=None, locktime=0):
    """inputs: [(txid, vout)], outputs: [(sats, script_bytes)]. Segwit serialization with dummy witness."""
    if coinbase_height is not None:
        ins = [b"\0" * 32 + b"\xff\xff\xff\xff" + _varint(4) + coinbase_height.to_bytes(4, "little") + b"\xff" * 4]
    else:
        ins = [bytes.fromhex(t)[::-1] + v.to_bytes(4, "little") + b"\x00" + b"\xfd\xff\xff\xff" for t, v in inputs]
    outs = [v.to_bytes(8, "little") + _varint(len(s)) + s for v, s in outputs]
    wit = b"".join(b"\x01\x08" + b"\x11" * 8 for _ in ins)
    raw = (b"\x02\x00\x00\x00" + b"\x00\x01" + _varint(len(ins)) + b"".join(ins) + _varint(len(outs)) +
           b"".join(outs) + wit + locktime.to_bytes(4, "little"))
    return parse_tx(raw)


def merkle_root(txids):
    layer = [bytes.fromhex(t)[::-1] for t in txids]
    while len(layer) > 1:
        if len(layer) % 2:
            layer.append(layer[-1])
        layer = [dsha256(layer[i] + layer[i + 1]) for i in range(0, len(layer), 2)]
    return layer[0]


def merkle_branch(txids, pos):
    layer = [bytes.fromhex(t)[::-1] for t in txids]
    branch = []
    while len(layer) > 1:
        if len(layer) % 2:
            layer.append(layer[-1])
        branch.append(layer[pos ^ 1][::-1].hex())
        layer = [dsha256(layer[i] + layer[i + 1]) for i in range(0, len(layer), 2)]
        pos >>= 1
    return branch


class Chain:
    def __init__(self):
        self.blocks = []  # list of (header_bytes, [Tx])
        self.txs = {}     # txid -> (Tx, height or None)
        self.mempool = []

    def foreign_script(self, n):
        return b"\x00\x14" + bytes([n]) * 20

    def mine(self, txs=(), time=1_700_000_000):
        height = len(self.blocks)
        cb = make_tx([], [(50 * 10**8, self.foreign_script(0xEE))], coinbase_height=height)
        return self.mine_with_coinbase(cb, txs, time)

    def mine_with_coinbase(self, cb, txs=(), time=1_700_000_000):
        height = len(self.blocks)
        block_txs = [cb] + list(txs)
        prev = bytes.fromhex(self.tip_hash())[::-1] if self.blocks else b"\0" * 32
        root = merkle_root([t.txid for t in block_txs])
        for nonce in range(1 << 32):
            hdr = (b"\x00\x00\x00\x20" + prev + root + (time + height * 600).to_bytes(4, "little") +
                   EASY_BITS.to_bytes(4, "little") + nonce.to_bytes(4, "little"))
            h = int(dsha256(hdr)[::-1].hex(), 16)
            if h <= (0x7FFFFF << (8 * (0x20 - 3))):
                break
        self.blocks.append((hdr, block_txs))
        for t in block_txs:
            self.txs[t.txid] = (t, height)
            if t in self.mempool:
                self.mempool.remove(t)
        return height

    def add_mempool(self, tx):
        self.mempool.append(tx)
        self.txs[tx.txid] = (tx, None)

    def tip_hash(self):
        return dsha256(self.blocks[-1][0])[::-1].hex()

    def tip(self):
        return len(self.blocks) - 1

    def history(self, script: bytes):
        out = []
        for txid, (tx, h) in self.txs.items():
            pays = any(o.script == script for o in tx.outputs)
            spends = any(not i.is_coinbase and i.prev_txid in self.txs and
                         self.txs[i.prev_txid][0].outputs[i.prev_vout].script == script for i in tx.inputs)
            if pays or spends:
                out.append({"tx_hash": txid, "height": h if h is not None else 0})
        return out

    def reorg_last(self, keep_txs_but_shift=True):
        """Drop the tip block; put its non-coinbase txs into the next mined block (they move +1 height)."""
        hdr, txs = self.blocks.pop()
        for t in txs:
            del self.txs[t.txid]
        self.mine()  # empty replacement at the same height
        return self.mine(txs[1:]) if keep_txs_but_shift else None


# --- fake Electrum server ---------------------------------------------------

class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        chain = self.server.chain
        for line in self.rfile:
            req = json.loads(line)
            reqs = req if isinstance(req, list) else [req]
            resps = [self.answer(chain, r) for r in reqs]
            out = resps if isinstance(req, list) else resps[0]
            self.wfile.write(json.dumps(out).encode() + b"\n")

    def answer(self, chain, r):
        m, p = r["method"], r["params"]
        try:
            if m == "server.version":
                res = ["fake", "1.4"]
            elif m == "blockchain.headers.subscribe":
                res = {"height": chain.tip(), "hex": chain.blocks[-1][0].hex()}
            elif m == "blockchain.scripthash.get_history":
                res = self.server.sh_hist(p[0])
            elif m == "blockchain.transaction.get":
                res = chain.txs[p[0]][0].raw.hex()
            elif m == "blockchain.block.header":
                res = chain.blocks[p[0]][0].hex()
            elif m == "blockchain.transaction.get_merkle":
                txids = [t.txid for t in chain.blocks[p[1]][1]]
                pos = txids.index(p[0])
                res = {"block_height": p[1], "merkle": merkle_branch(txids, pos), "pos": pos}
            else:
                return {"jsonrpc": "2.0", "id": r["id"], "error": {"code": -32601, "message": m}}
            return {"jsonrpc": "2.0", "id": r["id"], "result": res}
        except Exception as e:  # noqa
            return {"jsonrpc": "2.0", "id": r["id"], "error": {"code": 1, "message": repr(e)}}


class FakeElectrumServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, chain):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.chain = chain
        self.scripts = {}  # scripthash -> script, learned lazily
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def sh_hist(self, sh):
        # find the script for this scripthash by scanning outputs seen on chain
        for tx, _ in self.chain.txs.values():
            for o in tx.outputs:
                if sha256(o.script).digest()[::-1].hex() == sh:
                    return self.chain.history(o.script)
        return []

    @property
    def url(self):
        return f"tcp://127.0.0.1:{self.server_address[1]}"


# --- fake Bitcoin Core RPC ----------------------------------------------------

class FakeCoreRPC:
    """Implements just the RPCs CoreBackend uses. The 'wallet' tracks scripts given by a callback."""

    def __init__(self, chain, wallet_scripts_fn):
        self.chain = chain
        self.wallet_scripts_fn = wallet_scripts_fn  # (core wallet name) -> set of script bytes Core would consider mine
        self.wallets, self.descs = [], {}
        self.calls = []

    def call(self, method, *params, wallet=None):
        self.calls.append(method)
        c = self.chain
        if method == "listwallets":
            return self.wallets
        if method == "loadwallet":
            raise __import__("btcacct.backends.core", fromlist=["CoreError"]).CoreError("not found")
        if method == "createwallet":
            self.wallets.append(params[0])
            self.descs[params[0]] = []
            return {"name": params[0]}
        if method == "listdescriptors":
            return {"descriptors": [{"desc": d} for d in self.descs[wallet]]}
        if method == "getdescriptorinfo":
            return {"descriptor": params[0] + "#abcdefgh"}
        if method == "importdescriptors":
            self.descs[wallet] += [r["desc"] for r in params[0]]
            return [{"success": True} for _ in params[0]]
        if method == "getblockcount":
            return c.tip()
        if method == "listsinceblock":
            mine = self.wallet_scripts_fn(wallet)
            out = []
            for txid, (tx, h) in c.txs.items():
                touches = any(o.script in mine for o in tx.outputs) or any(
                    not i.is_coinbase and i.prev_txid in c.txs and
                    c.txs[i.prev_txid][0].outputs[i.prev_vout].script in mine for i in tx.inputs)
                if touches:
                    e = {"txid": txid, "confirmations": (c.tip() - h + 1) if h is not None else 0}
                    if h is not None:
                        e["blockheight"] = h
                        e["blockhash"] = dsha256(c.blocks[h][0])[::-1].hex()
                    out.append(e)
            return {"transactions": out}
        if method == "getblockhash":
            return dsha256(c.blocks[params[0]][0])[::-1].hex()
        if method == "getrawtransaction":
            tx, h = c.txs[params[0]]
            vin = []
            for i in tx.inputs:
                if i.is_coinbase:
                    vin.append({"coinbase": "00"})
                else:
                    po = c.txs[i.prev_txid][0].outputs[i.prev_vout]
                    vin.append({"prevout": {"value": Decimal(po.value) / 10**8,
                                            "scriptPubKey": {"hex": po.script.hex()}}})
            return {"hex": tx.raw.hex(), "vin": vin}
        if method == "getblockheader":
            for h, (hdr, _) in enumerate(c.blocks):
                if dsha256(hdr)[::-1].hex() == params[0]:
                    return {"height": h, "time": int.from_bytes(hdr[68:72], "little")}
        raise NotImplementedError(method)


# --- fake Esplora HTTP API ----------------------------------------------------

import http.server  # noqa: E402

from btcacct.keys import script_for_address  # noqa: E402


class FakeEsplora:
    """Serves the Esplora endpoints EsploraBackend uses, from a Chain. `lie` lets tests tamper."""

    def __init__(self, chain, page=25):
        self.chain, self.page, self.lie, self.hits = chain, page, {}, 0
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits += 1
                try:
                    code, body = outer.route(self.path.split("/api", 1)[1])
                except Exception as e:  # noqa
                    code, body = 500, repr(e)
                data = body if isinstance(body, str) else json.dumps(body)
                self.send_response(code)
                self.end_headers()
                self.wfile.write(data.encode())

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/api"

    def bhash(self, h):
        return dsha256(self.chain.blocks[h][0])[::-1].hex()

    def txjson(self, txid):
        tx, h = self.chain.txs[txid]
        st = {"confirmed": h is not None}
        if h is not None:
            st.update(block_height=h, block_hash=self.bhash(h))
        return {"txid": txid, "status": st}

    def route(self, p):
        c = self.chain
        if p in self.lie:
            return 200, self.lie[p]
        parts = p.strip("/").split("/")
        if p == "/blocks/tip/height":
            return 200, str(c.tip())
        if parts[0] == "block-height":
            return 200, self.bhash(int(parts[1]))
        if parts[0] == "block" and parts[2] == "header":
            for hdr, _ in c.blocks:
                if dsha256(hdr)[::-1].hex() == parts[1]:
                    return 200, hdr.hex()
        if parts[0] == "tx" and parts[2] == "hex":
            return 200, c.txs[parts[1]][0].raw.hex()
        if parts[0] == "tx" and parts[2] == "merkle-proof":
            _, h = c.txs[parts[1]]
            txids = [t.txid for t in c.blocks[h][1]]
            pos = txids.index(parts[1])
            return 200, {"block_height": h, "merkle": merkle_branch(txids, pos), "pos": pos}
        if parts[0] == "address":
            script = script_for_address(parts[1], "main")
            hist = c.history(script)
            if parts[3] == "mempool":
                return 200, [self.txjson(x["tx_hash"]) for x in hist if x["height"] == 0]
            conf = sorted((x for x in hist if x["height"] > 0), key=lambda x: (-x["height"], x["tx_hash"]))
            if len(parts) == 5:
                i = [x["tx_hash"] for x in conf].index(parts[4]) + 1
                conf = conf[i:]
            return 200, [self.txjson(x["tx_hash"]) for x in conf[:self.page]]
        return 404, "not found"

    def shutdown(self):
        self.srv.shutdown()
