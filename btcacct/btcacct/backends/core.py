"""Bitcoin Core backend, using a watch-only descriptor wallet on your own node.

URL form:  http://user:pass@host:8332      (or pass cookie_file=~/.bitcoin/.cookie)
For each imported account the backend creates (or loads) a Core wallet named
"btcacct-<wallet name>" with private keys disabled, and imports the receive/change
descriptors. Core then finds the transactions itself; no xpub leaves your network.
Needs Bitcoin Core 25+ (prevout data in getrawtransaction verbosity 2). Works on a pruned
node only if the wallet birthday is after the prune height.
"""
import base64
import json
import urllib.request
from decimal import Decimal
from urllib.parse import urlparse

from ..keys import descriptor_for
from ..tx import parse_tx
from .base import Backend


class CoreError(RuntimeError):
    pass


def btc_to_sats(v) -> int:
    d = Decimal(str(v)) * 100_000_000
    if d != d.to_integral_value():
        raise CoreError(f"amount {v} is not a whole number of sats")
    return int(d)


class CoreRPC:
    def __init__(self, url: str, cookie_file: str | None = None, timeout=600):
        u = urlparse(url)
        self.base = f"{u.scheme}://{u.hostname}:{u.port or 8332}"
        if cookie_file:
            with open(cookie_file) as f:
                auth = f.read().strip()
        else:
            auth = f"{u.username or ''}:{u.password or ''}"
        self.auth = "Basic " + base64.b64encode(auth.encode()).decode()
        self.timeout = timeout

    def call(self, method, *params, wallet=None):
        url = self.base + (f"/wallet/{wallet}" if wallet else "/")
        body = json.dumps({"jsonrpc": "1.0", "id": "btcacct", "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json", "Authorization": self.auth})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                msg = json.loads(r.read(), parse_float=Decimal)
        except urllib.error.HTTPError as e:  # Core returns errors with HTTP 500 + JSON body
            try:
                msg = json.loads(e.read(), parse_float=Decimal)
            except ValueError:
                raise CoreError(f"{method}: HTTP {e.code}") from None
        if msg.get("error"):
            raise CoreError(f"{method}: {msg['error'].get('message')} (code {msg['error'].get('code')})")
        return msg["result"]


class CoreBackend(Backend):
    needs_scripts = False

    def __init__(self, url: str, cookie_file: str | None = None, rpc=None):
        self.rpc = rpc or CoreRPC(url, cookie_file)
        self._blockhash = {}
        self._wallet_for_tx = {}

    @staticmethod
    def core_wallet_name(wallet):
        return f"btcacct-{wallet.name}"

    def prepare(self, wallet):
        name = self.core_wallet_name(wallet)
        if name not in self.rpc.call("listwallets"):
            try:
                self.rpc.call("loadwallet", name)
            except CoreError:
                self.rpc.call("createwallet", name, True, True, "", False, True)  # watch-only, blank, descriptors
        existing = {d["desc"].split("#")[0] for d in
                    self.rpc.call("listdescriptors", wallet=name)["descriptors"]}
        reqs = []
        for chain in (0, 1):
            desc = descriptor_for(wallet.deriver.xpub, wallet.script_type, chain)
            checked = self.rpc.call("getdescriptorinfo", desc)["descriptor"]
            if checked.split("#")[0] in existing:
                continue
            reqs.append({"desc": checked, "active": True, "internal": chain == 1,
                         "range": [0, max(wallet.gap_limit * 5, 1000)],
                         "timestamp": wallet.birthday if wallet.birthday is not None else 0})
        if reqs:
            for res in self.rpc.call("importdescriptors", reqs, wallet=name):
                if not res.get("success"):
                    raise CoreError(f"importdescriptors failed: {res}")

    def tip_height(self):
        return self.rpc.call("getblockcount")

    def history(self, wallet, scripts):
        name = self.core_wallet_name(wallet)
        res = {}
        for t in self.rpc.call("listsinceblock", "", 1, True, False, wallet=name)["transactions"]:
            h = t.get("blockheight")
            res[t["txid"]] = h if h and t.get("confirmations", 0) > 0 else None
            if t.get("blockhash"):
                self._blockhash[t["txid"]] = t["blockhash"]
            self._wallet_for_tx[t["txid"]] = name
        return res

    def get_tx(self, txid, height):
        bh = self._blockhash.get(txid)
        if bh is None and height:
            bh = self.rpc.call("getblockhash", height)
        v = self.rpc.call("getrawtransaction", txid, 2, bh) if bh else self.rpc.call("getrawtransaction", txid, 2)
        tx = parse_tx(bytes.fromhex(v["hex"]))
        if tx.txid != txid:
            raise CoreError(f"node returned wrong transaction for {txid}")
        for i, vin in zip(tx.inputs, v["vin"]):
            p = vin.get("prevout")
            if p:
                i.prev_value = btc_to_sats(p["value"])
                i.prev_script = bytes.fromhex(p["scriptPubKey"]["hex"])
        if bh and height:
            hdr = self.rpc.call("getblockheader", bh)
            tx.height, tx.block_hash, tx.block_time, tx.verified = hdr["height"], bh, hdr["time"], "full-node"
        return tx

    def resolve_inputs(self, tx):
        for i in tx.inputs:
            if i.is_coinbase or i.prev_value is not None:
                continue
            # Fallback for nodes without prevout data: our own funding txs are in the wallet.
            wallet = self._wallet_for_tx.get(i.prev_txid)
            raw = (self.rpc.call("gettransaction", i.prev_txid, True, wallet=wallet)["hex"] if wallet
                   else self.rpc.call("getrawtransaction", i.prev_txid))  # needs -txindex
            o = parse_tx(bytes.fromhex(raw)).outputs[i.prev_vout]
            i.prev_value, i.prev_script = o.value, o.script
