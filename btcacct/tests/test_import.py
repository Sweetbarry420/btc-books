"""End-to-end: simulated chain -> fake Electrum / Core -> importer -> journals."""
import pytest

from btcacct.backends.core import CoreBackend
from btcacct.backends.electrum import ElectrumBackend
from btcacct.cli import main as cli
from btcacct.importer import sync
from btcacct.keys import AccountDeriver
from btcacct.store import Store
from chainsim import Chain, FakeCoreRPC, FakeElectrumServer, make_tx

from test_keys import XPUB86, ZPUB

W1, W2 = AccountDeriver(ZPUB), AccountDeriver(XPUB86, "p2tr")


def spk(d, chain, idx):
    return d.derive(chain, idx)[0]


def entries(store, txid):
    return [(r["dn"], r["cn"], r["amount_msat"] // 1000) for r in store.db.execute("""
        SELECT e.amount_msat, (SELECT name FROM accounts WHERE account_id=e.debit_account) dn,
               (SELECT name FROM accounts WHERE account_id=e.credit_account) cn
        FROM entries e JOIN journals j USING(journal_id) WHERE j.reference=? ORDER BY e.rowid""", (txid,))]


def kind(store, txid):
    r = store.db.execute("SELECT kind, needs_review, fee_sat, verified, block_height FROM journals WHERE reference=?",
                         (txid,)).fetchone()
    return dict(r) if r else None


def check_invariants(store):
    # 1. double entry balances; 2. each wallet's GL balance == its unspent UTXOs
    bal = {r["name"]: r["net_debit_msat"] for r in store.balances()}
    assert sum(bal.values()) == 0
    for w in store.wallets():
        utxo = store.db.execute("SELECT COALESCE(SUM(value_sat),0) FROM utxos WHERE wallet_id=? AND status='confirmed'",
                                (w["wallet_id"],)).fetchone()[0]
        assert bal[f"On-Chain Wallet: {w['name']}"] == utxo * 1000, w["name"]


@pytest.fixture
def world(tmp_path):
    """Build a chain with every case the importer must handle."""
    c = Chain()
    c.mine()  # block 0
    funding = make_tx([(c.blocks[0][1][0].txid, 0)],
                      [(100_000, spk(W1, 0, 0)), (4_999_000_000, c.foreign_script(1))])
    c.mine([funding])  # 1: receive 100k to W1 receive/0
    pay = make_tx([(funding.txid, 0)], [(30_000, c.foreign_script(2)), (69_000, spk(W1, 1, 0))])
    c.mine([pay])  # 2: pay 30k out, change 69k, fee 1k
    far = make_tx([(funding.txid, 1)], [(5_000, spk(W1, 0, 15)), (4_998_990_000, c.foreign_script(3))])
    c.mine([far])  # 3: receive at index 15 (inside gap)
    farther = make_tx([(far.txid, 1)], [(7_000, spk(W1, 0, 30)), (4_998_980_000, c.foreign_script(4))])
    c.mine([farther])  # 4: receive at index 30 (only found after gap extends past 15)
    selfx = make_tx([(pay.txid, 1)], [(68_500, spk(W1, 0, 1))])
    c.mine([selfx])  # 5: self transfer, fee 500
    internal = make_tx([(selfx.txid, 0)], [(60_000, spk(W2, 0, 0)), (8_000, spk(W1, 1, 1))])
    c.mine([internal])  # 6: W1 -> W2 internal transfer 60k, fee 500
    opret = make_tx([(internal.txid, 0)], [(55_000, c.foreign_script(5)), (0, b"\x6a\x04test"),
                                           (4_000, spk(W2, 1, 0))])
    collab = make_tx([(far.txid, 0), (farther.txid, 1)],
                     [(4_000, spk(W1, 0, 2)), (4_998_900_000, c.foreign_script(6))])
    child = make_tx([(opret.txid, 2)], [(3_500, spk(W2, 0, 1))])  # spends parent in same block
    c.mine([opret, collab, child])  # 7
    mined_cb = make_tx([], [(50 * 10**8, spk(W1, 0, 3))], coinbase_height=8)
    c.mine_with_coinbase(mined_cb)  # 8: we mined a block
    for _ in range(5):
        c.mine()  # 9..13 ; tip 13
    late = make_tx([(farther.txid, 0)], [(6_000, spk(W2, 0, 2))])
    c.mine([late])  # 14: only 1 conf at tip 14 -> pending
    unconf = make_tx([(mined_cb.txid, 0)], [(1_000, c.foreign_script(9)), (4_999_998_000, spk(W1, 1, 2))])
    c.add_mempool(unconf)
    st = Store(str(tmp_path / "books.sqlite"))
    st.add_wallet("ops", ZPUB, "p2wpkh", "main", 6, 20, None)
    st.add_wallet("treasury", XPUB86, "p2tr", "main", 6, 20, None)
    names = dict(funding=funding, pay=pay, far=far, farther=farther, selfx=selfx, internal=internal,
                 opret=opret, collab=collab, child=child, mined=mined_cb, late=late, unconf=unconf)
    return c, st, names


def run_checks(c, st, t, rep):
    W = "On-Chain Wallet: ops"
    T = "On-Chain Wallet: treasury"
    S = "Suspense: Unclassified On-Chain"
    F = "Expense: Network Fees"
    assert rep.tip == 14
    assert entries(st, t["funding"].txid) == [(W, S, 100_000)]
    assert kind(st, t["funding"].txid)["kind"] == "receive"
    assert entries(st, t["pay"].txid) == [(S, W, 30_000), (F, W, 1_000)]
    assert kind(st, t["pay"].txid)["fee_sat"] == 1_000
    assert kind(st, t["farther"].txid)["kind"] == "receive"  # index 30 found via gap extension
    assert entries(st, t["selfx"].txid) == [(F, W, 500)]
    assert kind(st, t["selfx"].txid)["kind"] == "self-transfer"
    assert entries(st, t["internal"].txid) == [(T, W, 60_000), (F, W, 500)]
    assert kind(st, t["internal"].txid)["kind"] == "internal-transfer"
    assert entries(st, t["opret"].txid) == [(S, T, 55_000), (F, T, 1_000)]
    assert "OP_RETURN" in st.db.execute("SELECT note FROM journals WHERE reference=?", (t["opret"].txid,)).fetchone()[0]
    k = kind(st, t["collab"].txid)
    assert k["kind"] == "collaborative" and k["needs_review"] == 1
    assert entries(st, t["collab"].txid) == [(S, W, 1_000)]  # put in 5,000, got 4,000 back
    assert entries(st, t["child"].txid) == [(F, T, 500)]
    assert entries(st, t["mined"].txid) == [(W, "Revenue: Mining", 50 * 10**8)]
    assert kind(st, t["late"].txid) is None and kind(st, t["unconf"].txid) is None
    assert {p[0] for p in rep.pending} == {t["late"].txid, t["unconf"].txid}
    assert kind(st, t["pay"].txid)["block_height"] == 2
    check_invariants(st)


def test_electrum_end_to_end(world):
    c, st, t = world
    srv = FakeElectrumServer(c)
    be = ElectrumBackend(srv.url)
    rep = sync(st, be)
    run_checks(c, st, t, rep)
    assert kind(st, t["pay"].txid)["verified"] == "merkle"
    n = st.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    # idempotent: a second sync posts nothing new
    rep2 = sync(st, be)
    assert rep2.posted == [] and st.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == n
    # 5 more blocks -> 'late' reaches 6 confirmations and posts
    for _ in range(5):
        c.mine()
    rep3 = sync(st, be)
    assert [p[0] for p in rep3.posted] == [t["late"].txid]
    check_invariants(st)
    be.close()
    srv.shutdown()


def test_core_end_to_end(world):
    c, st, t = world
    mine = {f"btcacct-{n}": {spk(d, ch, i) for ch in (0, 1) for i in range(40)}
            for n, d in (("ops", W1), ("treasury", W2))}
    rpc = FakeCoreRPC(c, lambda wallet: mine[wallet])
    rep = sync(st, CoreBackend("http://x", rpc=rpc))
    run_checks(c, st, t, rep)
    assert kind(st, t["pay"].txid)["verified"] == "full-node"
    assert "importdescriptors" in rpc.calls and "createwallet" in rpc.calls
    sync(st, CoreBackend("http://x", rpc=rpc))  # second run must not re-import or duplicate
    assert rpc.calls.count("importdescriptors") == 2  # once per wallet
    check_invariants(st)


def test_reorg_is_flagged(world):
    c, st, t = world
    srv = FakeElectrumServer(c)
    be = ElectrumBackend(srv.url)
    for _ in range(6):
        c.mine()
    sync(st, be)  # 'late' (block 14) now posted
    c.blocks = c.blocks[:15]  # rewind to block 14 as tip...
    for k in [k for k, (_, h) in c.txs.items() if h is not None and h > 14]:
        del c.txs[k]
    c.reorg_last()  # ...then replace block 14; 'late' moves to 15
    rep = sync(st, be)
    assert any(t["late"].txid in a for a in rep.alerts)
    assert st.db.execute("SELECT COUNT(*) FROM alerts WHERE kind='reorg'").fetchone()[0] == 1
    srv.shutdown()


def test_tampered_merkle_rejected(world):
    c, st, t = world
    srv = FakeElectrumServer(c)
    be = ElectrumBackend(srv.url)
    real = be.c.call

    def lying(method, *p):
        r = real(method, *p)
        if method == "blockchain.transaction.get_merkle":
            r["pos"] ^= 1
        return r
    be.c.call = lying
    with pytest.raises(Exception, match="merkle"):
        sync(st, be)
    srv.shutdown()


def test_cli_smoke(world, tmp_path, capsys):
    c, st, t = world
    srv = FakeElectrumServer(c)
    db = str(tmp_path / "books.sqlite")
    cli(["--db", db, "sync", "--electrum", srv.url])
    cli(["--db", db, "balances"])
    cli(["--db", db, "--unit", "btc", "journal"])
    cli(["--db", db, "export", str(tmp_path / "e.csv")])
    out = capsys.readouterr().out
    assert "posted 10" in out and "Expense: Network Fees" in out and "[REVIEW]" in out
    assert (tmp_path / "e.csv").read_text().count("\n") > 10
    srv.shutdown()


def test_core_finds_address_beyond_gap(tmp_path):
    """Core's keypool reaches further than our gap limit; the importer derives ahead to attribute it."""
    c = Chain()
    c.mine()
    far = make_tx([(c.blocks[0][1][0].txid, 0)], [(12_345, spk(W1, 0, 150)), (10**9, c.foreign_script(1))])
    c.mine([far])
    for _ in range(6):
        c.mine()
    st = Store(str(tmp_path / "b.sqlite"))
    st.add_wallet("ops", ZPUB, "p2wpkh", "main", 6, 20, None)
    rpc = FakeCoreRPC(c, lambda wallet: {spk(W1, 0, 150)})
    rep = sync(st, CoreBackend("http://x", rpc=rpc))
    assert [p[0] for p in rep.posted] == [far.txid]
    assert entries(st, far.txid) == [("On-Chain Wallet: ops", "Suspense: Unclassified On-Chain", 12_345)]


def test_push_to_core_ledger(world):
    import sys
    sys.path.insert(0, "/mnt/project-files/btc-ledger")
    btcledger = pytest.importorskip("btcledger")
    from btcledger.chart import seed_default_chart
    from btcledger.ledger import Ledger
    from btcacct.to_btcledger import push
    c, st, t = world
    srv = FakeElectrumServer(c)
    sync(st, ElectrumBackend(srv.url))
    led = Ledger(":memory:")
    seed_default_chart(led)
    assert push(st, led) == (10, 0)
    assert push(st, led) == (0, 10)  # idempotent
    tb = led.trial_balance()
    assert tb.is_balanced and tb.equation_holds
    fees = led.balance(led.account_by_code("5200").account_id)
    assert fees == (1_000 + 500 + 500 + 1_000 + 500) * 1000
    srv.shutdown()


def _esplora(urls):
    from btcacct.backends.esplora import EsploraBackend, EsploraClient
    return EsploraBackend(urls, clients=[EsploraClient(u, min_interval=0, retries=1) for u in urls])


def test_esplora_public_api_end_to_end(world):
    """Free public API path (mempool.space + blockstream.info cross-check), no node."""
    from chainsim import FakeEsplora
    c, st, t = world
    a, b = FakeEsplora(c, page=2), FakeEsplora(c)  # page=2 forces pagination
    be = _esplora([a.url, b.url])
    rep = sync(st, be)
    run_checks(c, st, t, rep)
    assert kind(st, t["pay"].txid)["verified"] == "merkle+crosscheck"
    assert b.hits > 0  # second source was consulted
    a.shutdown(), b.shutdown()


def test_esplora_lying_source_caught(world):
    from chainsim import FakeEsplora
    c, st, t = world
    a, b = FakeEsplora(c), FakeEsplora(c)
    b.lie["/block-height/2"] = "00" * 32  # second provider disagrees about block 2
    with pytest.raises(Exception, match="disagree"):
        sync(st, _esplora([a.url, b.url]))
    a.lie["/block-height/2"] = "11" * 32  # single provider serving a fake block hash...
    a.lie["/block/" + "11" * 32 + "/header"] = c.blocks[2][0].hex()  # ...with a real header
    with pytest.raises(Exception, match="does not hash"):
        sync(st, _esplora([a.url]))
    a.shutdown(), b.shutdown()
