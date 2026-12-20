"""Demo books: a made-up 2025 for a small Twin Cities business paid in bitcoin.

The wallet is the public BIP84 test-vector key (seed "abandon ... about"), so
no real person's coins are shown. The chain is simulated with real
serialization, merkle proofs and proof-of-work (btcacct's test chain), and
imported through the normal Bitcoin Core code path, so the demo exercises the
same importer, ledger and checks as a real sync.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .paths import ROOT

DEMO_ZPUB = ("zpub6rFR7y4Q2AijBEqTUquhVz398htDFrtymD9xYYfG1m4wAcvPhXNfE3EfH1r1ADqtfSdVCToUG868RvUUkgDKf31mGDtKsAYz2oz2AGutZYs")


def _chainsim():
    try:
        import chainsim  # bundled next to the engines in the browser version
    except ImportError:
        sys.path.insert(0, str(ROOT / "btcacct" / "tests"))
        import chainsim
    return chainsim


def _t(s: str) -> int:
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())


def build_chain():
    cs = _chainsim()
    from btcacct.keys import AccountDeriver
    d = AccountDeriver(DEMO_ZPUB)
    me = lambda chain, i: d.derive(chain, i)[0]   # noqa: E731
    c = cs.Chain()
    ext = c.foreign_script
    c.mine(time=_t("2025-01-02T15:00:00"))
    big = (c.blocks[0][1][0].txid, 0)              # outside money source (5,000,000,000 sats)

    def mine(txs, when):
        c.mine(txs, time=_t(when) - len(c.blocks) * 600)

    owner = cs.make_tx([big], [(2_000_000, me(0, 0)), (4_998_000_000, ext(1))])
    mine([owner], "2025-01-06T16:00:00")                      # owner puts in 0.02 BTC
    inv101 = cs.make_tx([(owner.txid, 1)], [(450_000, me(0, 1)), (4_997_549_000, ext(2))])
    mine([inv101], "2025-02-14T18:30:00")                     # customer pays INV-101
    contractor = cs.make_tx([(owner.txid, 0)], [(600_000, ext(3)), (1_398_600, me(1, 0))])
    mine([contractor], "2025-03-03T20:10:00")                 # pay a contractor, fee 1,400
    inv102 = cs.make_tx([(inv101.txid, 1)], [(320_000, me(0, 2)), (4_997_228_000, ext(4))])
    mine([inv102], "2025-04-22T14:45:00")                     # customer pays INV-102
    software = cs.make_tx([(inv101.txid, 0)], [(85_000, ext(5)), (364_100, me(1, 1))])
    mine([software], "2025-06-09T17:00:00")                   # software subscription, fee 900
    consolidate = cs.make_tx([(contractor.txid, 1), (inv102.txid, 0), (software.txid, 1)],
                             [(2_081_500, me(0, 3))])
    mine([consolidate], "2025-08-18T13:20:00")                # consolidate 3 coins, fee 1,200
    inv103 = cs.make_tx([(inv102.txid, 1)], [(275_000, me(0, 4)), (4_996_952_000, ext(6))])
    mine([inv103], "2025-10-30T19:05:00")                     # customer pays INV-103
    for i in range(6):
        c.mine(time=_t("2025-11-05T12:00:00") - len(c.blocks) * 600)
    scripts = {me(ch, i) for ch in (0, 1) for i in range(40)}
    return c, scripts


def load_demo(books) -> dict:
    """Wipe the books and fill them with the demo year."""
    cs = _chainsim()
    from btcacct.backends.core import CoreBackend
    books.reset()
    books.add_wallet({"name": "Operating", "xpub": DEMO_ZPUB, "min_conf": 6, "gap": 20})
    chain, scripts = build_chain()
    rpc = cs.FakeCoreRPC(chain, lambda wallet: scripts)
    job = books.run_sync_now(CoreBackend("http://demo", rpc=rpc), "demo chain (simulated)")
    sample = ROOT / "lot-ledger" / "examples" / "sample_events.json"
    books.import_lots(json.loads(sample.read_text(encoding="utf-8")))
    return job
