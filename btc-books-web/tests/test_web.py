"""End to end: real HTTP server -> API -> engines, with a simulated chain
served by the fake Electrum server from btcacct's test suite."""
import io
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))
from btcbooks.paths import ROOT, add_engines_to_path  # noqa: E402

add_engines_to_path()
sys.path.insert(0, str(ROOT / "btcacct" / "tests"))

from btcacct.keys import AccountDeriver  # noqa: E402
from btcbooks.server import App, make_handler  # noqa: E402
from btcbooks.services import Books  # noqa: E402
from chainsim import Chain, FakeElectrumServer, make_tx  # noqa: E402
from test_keys import ZPUB  # noqa: E402

W1 = AccountDeriver(ZPUB)


def spk(chain, idx):
    return W1.derive(chain, idx)[0]


@pytest.fixture
def env(tmp_path):
    c = Chain()
    c.mine()
    funding = make_tx([(c.blocks[0][1][0].txid, 0)], [(100_000, spk(0, 0)), (4_999_000_000, c.foreign_script(1))])
    c.mine([funding])
    pay = make_tx([(funding.txid, 0)], [(30_000, c.foreign_script(2)), (69_000, spk(1, 0))])
    c.mine([pay])
    selfx = make_tx([(pay.txid, 1)], [(68_500, spk(0, 1))])
    c.mine([selfx])
    for _ in range(6):
        c.mine()
    srv = FakeElectrumServer(c)
    books = Books(tmp_path / "data")
    app = App(books, 0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = httpd.server_address[1]
    app.port = port
    app.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield {"base": f"http://127.0.0.1:{port}", "app": app, "electrum": srv.url, "books": books,
           "txids": dict(funding=funding.txid, pay=pay.txid, selfx=selfx.txid)}
    httpd.shutdown()
    srv.shutdown()


def call(env, path, body=None, token=True, host=None, raw=False):
    req = urllib.request.Request(env["base"] + path)
    if token:
        req.add_header("X-BTCBooks-Token", env["app"].token)
    if host:
        req.add_header("Host", host)
    if body is not None:
        req.data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as r:
            data = r.read()
            return r.status, (data if raw else json.loads(data))
    except urllib.error.HTTPError as e:
        data = e.read()
        try:
            return e.code, json.loads(data)
        except ValueError:
            return e.code, data


def test_security(env):
    s, html = call(env, "/", token=False, raw=True)
    assert s == 200 and env["app"].token.encode() in html
    assert call(env, "/api/status", token=False)[0] == 403
    assert call(env, "/api/status", host="evil.example:80")[0] == 403          # DNS rebinding
    assert call(env, "/", token=False, host="evil.example")[0] == 403
    assert call(env, "/../services.py", token=False)[0] == 404
    assert call(env, "/api/status")[0] == 200


def test_full_flow(env):
    # 1. refuse private keys, preview, add wallet
    s, r = call(env, "/api/wallets/preview", {"xpub": "xprv9s21ZrQH143K3QTDL4LXw2F7HEK3wJUD2nW2nRk4stbPy6cq3jPPqjiChkVvvNKmPGJxWUtg6LnF5kejMRNNU3TGtRBeJgk33yuGBxrMPHi"})
    assert s == 400 and "PRIVATE" in r["error"]
    s, r = call(env, "/api/wallets/preview", {"xpub": ZPUB})
    assert s == 200 and r["receive"][0] == W1.derive(0, 0)[1] and r["script_type"] == "p2wpkh"
    assert call(env, "/api/wallets", {"name": "ops", "xpub": ZPUB, "min_conf": "6", "gap": "20"})[0] == 200
    assert call(env, "/api/wallets", {"name": "ops", "xpub": ZPUB})[0] == 400       # duplicate name

    # 2. sync in the background, then poll
    s, r = call(env, "/api/sync", {"source": "electrum", "url": env["electrum"]})
    assert s == 200 and r["state"] == "running"
    for _ in range(200):
        s, j = call(env, "/api/sync")
        if j["state"] != "running":
            break
        time.sleep(0.1)
    assert j["state"] == "done", j["log"]
    assert any("3 new transaction" in l for l in j["log"])

    # 3. ledger matches the chain: 100,000 - 30,000 - 1,000 fee - 500 fee
    d = call(env, "/api/dashboard")[1]
    assert d["balanced"] and d["equation_holds"]
    assert [w["msat"] for w in d["wallets"]] == [str(68_500 * 1000)]
    assert d["suspense_open"] == 2
    w = call(env, "/api/wallets")[1]
    assert w[0]["msat"] == str(68_500 * 1000)

    # 4. categorize: receipt -> sales, payment -> other expense
    items = call(env, "/api/gl/suspense")[1]
    by_dir = {i["direction"]: i for i in items}
    assert by_dir["in"]["reference"] == env["txids"]["funding"] and by_dir["in"]["suspense_msat"] == "100000000"
    assert by_dir["out"]["reference"] == env["txids"]["pay"] and by_dir["out"]["suspense_msat"] == "30000000"
    assert call(env, "/api/gl/reclassify", {"id": by_dir["in"]["id"], "account": "4100", "memo": "INV-1"})[0] == 200
    assert call(env, "/api/gl/reclassify", {"id": by_dir["out"]["id"], "account": "5900"})[0] == 200
    assert call(env, "/api/gl/reclassify", {"id": by_dir["out"]["id"], "account": "5900"})[0] == 400  # once only
    accts = {a["code"]: a for a in call(env, "/api/gl/accounts")[1]}
    assert accts["1950"]["msat"] == "0"
    assert accts["4100"]["msat"] == "100000000"
    assert accts["5900"]["msat"] == "30000000"
    assert accts["5200"]["msat"] == "1500000"
    assert call(env, "/api/gl/suspense")[1] == []

    # 5. manual entry: unbalanced refused, balanced posts, reverse works
    bad = {"date": "2026-01-05", "memo": "x", "lines": [
        {"account": "5500", "side": "D", "amount": "1000", "unit": "sats"},
        {"account": "3100", "side": "C", "amount": "999", "unit": "sats"}]}
    s, r = call(env, "/api/gl/entries", bad)
    assert s == 400 and "does not balance" in r["error"]
    good = dict(bad, lines=[bad["lines"][0], dict(bad["lines"][1], amount="0.00001", unit="btc")])
    s, r = call(env, "/api/gl/entries", good)
    assert s == 200
    assert call(env, "/api/gl/reverse", {"id": r["id"]})[0] == 200
    assert call(env, "/api/gl/reverse", {"id": r["id"]})[0] == 400
    tb = call(env, "/api/gl/trial-balance")[1]
    assert tb["balanced"] and tb["equation_holds"]
    s, csv_bytes = call(env, "/api/export/gl.csv", raw=True)
    assert s == 200 and b"reclass:" in csv_bytes

    # 6. idempotent re-sync
    call(env, "/api/sync", {"source": "electrum", "url": env["electrum"]})
    for _ in range(200):
        j = call(env, "/api/sync")[1]
        if j["state"] != "running":
            break
        time.sleep(0.1)
    assert j["state"] == "done" and any("0 new transaction" in l for l in j["log"])
    assert call(env, "/api/dashboard")[1]["entry_count"] == d["entry_count"] + 4


def test_lots(env):
    sample = json.loads((ROOT / "lot-ledger" / "examples" / "sample_events.json").read_text())
    assert call(env, "/api/lots/import", sample)[0] == 200
    st = call(env, "/api/lots")[1]
    assert "error" not in st and st["years"] == [2025]
    # same numbers as the library's own Form 8949 example output
    s, got = call(env, "/api/export/form8949.csv?year=2025", raw=True)
    expected = (ROOT / "lot-ledger" / "examples" / "form8949_2025.csv").read_bytes()
    assert got.replace(b"\r\n", b"\n").strip() == expected.replace(b"\r\n", b"\n").strip()

    # an event from the browser form (local time, no offset) is stored with the Chicago offset
    ev = {"type": "acquire", "time": "2025-12-01T10:00", "wallet": "exchange", "container": "acct:exchange",
          "btc": "0.01", "origin": "purchased", "cost_usd": "900", "fee_usd": "", "ref": "order-2000"}
    assert call(env, "/api/lots/events", ev)[0] == 200
    st = call(env, "/api/lots")[1]
    assert st["events"][-1]["time"] == "2025-12-01T10:00:00-06:00"
    # an impossible event is refused and nothing is saved
    n = len(st["events"])
    s, r = call(env, "/api/lots/events", {"type": "sell", "time": "2025-12-02T10:00", "ref": "x",
                                          "container": "acct:exchange", "btc": "50", "proceeds_usd": "1"})
    assert s == 400 and len(call(env, "/api/lots")[1]["events"]) == n
    # deleting an event that later events depend on is refused
    s, r = call(env, "/api/lots/events/delete", {"index": 1})
    assert s == 400
    assert call(env, "/api/lots/events/delete", {"index": n - 1})[0] == 200

    s, z = call(env, "/api/export/backup.zip", raw=True)
    names = set(zipfile.ZipFile(io.BytesIO(z)).namelist())
    assert names == {"onchain.sqlite", "ledger.sqlite", "lots.json", "settings.json"}
