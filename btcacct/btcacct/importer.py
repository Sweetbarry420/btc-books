"""Watch-only on-chain importer: chain -> double-entry journals.

Posting rules (per confirmed transaction, posted once, keyed by txid):
  * receipt  (no inputs are ours)       Dr Wallet            Cr Suspense (or Revenue: Mining for coinbase)
  * payment  (all inputs are ours)      Dr Suspense          Cr Wallet     [amount sent to outsiders]
                                        Dr Network Fees      Cr Wallet     [fee = inputs - outputs]
  * self / internal transfer            Dr Wallet B          Cr Wallet A   (between imported wallets)
                                        Dr Network Fees      Cr Wallet A
  * collaborative (some inputs ours,    net change in our wallets vs Suspense, flagged needs_review,
    some not: coinjoin, payjoin)        because our share of the fee cannot be known from the chain
"Suspense: Unclassified On-Chain" holds payments/receipts until someone says what they were
(revenue, a vendor bill, owner contribution...). Entries keep the spec's shape: one debit
account, one credit account, positive amount; a journal groups the entries of one txid.
"""
import time
import uuid
from dataclasses import dataclass, field

from .keys import AccountDeriver
from .tx import classify_script

MSAT = 1000


@dataclass
class WatchWallet:
    wallet_id: str
    name: str
    account_id: str
    script_type: str
    min_conf: int
    gap_limit: int
    birthday: int | None
    deriver: AccountDeriver
    scripts: dict = field(default_factory=dict)  # script_hex -> (chain, idx, address)


@dataclass
class SyncReport:
    tip: int = 0
    posted: list = field(default_factory=list)      # (txid, kind, height)
    pending: list = field(default_factory=list)     # (txid, confirmations, needed)
    alerts: list = field(default_factory=list)


def load_wallet(store, row) -> WatchWallet:
    w = WatchWallet(row["wallet_id"], row["name"], row["account_id"], row["script_type"], row["min_conf"],
                    row["gap_limit"], row["birthday"], AccountDeriver(row["xpub"], row["script_type"]))
    for a in store.addresses(w.wallet_id):
        w.scripts[a["script_hex"]] = (a["chain"], a["idx"], a["address"])
    return w


def _used_max(store, w, chain):
    r = store.db.execute("SELECT MAX(idx) FROM addresses WHERE wallet_id=? AND chain=? AND used=1",
                         (w.wallet_id, chain)).fetchone()[0]
    return -1 if r is None else r


def _derive_to(store, w, chain, last_idx):
    have = [v[1] for v in w.scripts.values() if v[0] == chain]
    start = max(have) + 1 if have else 0
    new = []
    for i in range(start, last_idx + 1):
        spk, addr = w.deriver.derive(chain, i)
        store.save_address(w.wallet_id, chain, i, spk, addr)
        w.scripts[spk.hex()] = (chain, i, addr)
        new.append(spk)
    return new


def scan_wallet(store, backend, w: WatchWallet, txcache: dict, hard_limit=10_000) -> dict:
    """Find every tx touching the wallet, extending derivation until `gap_limit` unused
    addresses follow the last used one on each chain. Returns {txid: height}."""
    backend.prepare(w)
    hist = {}
    for chain in (0, 1):
        _derive_to(store, w, chain, _used_max(store, w, chain) + w.gap_limit)
    pending_scripts = [bytes.fromhex(s) for s in w.scripts]  # re-check all: old addresses get new txs
    while True:
        found = backend.history(w, pending_scripts)
        hist.update(found)
        for txid, height in found.items():
            if store.is_posted(txid):
                continue  # already booked; its addresses are already marked used
            if txid not in txcache:
                txcache[txid] = backend.get_tx(txid, height)
            for o in txcache[txid].outputs:
                hit = w.scripts.get(o.script.hex())
                if hit:
                    store.mark_used(w.wallet_id, hit[0], hit[1])
        pending_scripts = []
        for chain in (0, 1):
            pending_scripts += _derive_to(store, w, chain,
                                          min(_used_max(store, w, chain) + w.gap_limit, hard_limit))
        if not backend.needs_scripts:
            # Core tracks the wallet itself. If it reports a tx we can't attribute, our local
            # derivation is behind Core's: derive further before classifying.
            def unknown():
                return [t for t in hist if t in txcache and not any(o.script.hex() in w.scripts for o in txcache[t].outputs)
                        and not any(i.prev_script is not None and i.prev_script.hex() in w.scripts
                                    for i in txcache[t].inputs)]
            grown = 0
            while unknown() and grown < 5:
                for chain in (0, 1):
                    n = max(v[1] for v in w.scripts.values() if v[0] == chain)
                    _derive_to(store, w, chain, min(n + 200, hard_limit))
                grown += 1
                for t in hist:
                    for o in (txcache[t].outputs if t in txcache else ()):
                        hit = w.scripts.get(o.script.hex())
                        if hit:
                            store.mark_used(w.wallet_id, hit[0], hit[1])
            store.commit()
            return hist
        store.commit()
        if not pending_scripts:
            return hist


def _topo_sort(txs):
    """Parents before children (needed when a tx spends an output created in the same block)."""
    ids = {t.txid for t in txs}
    done, out = set(), []
    remaining = sorted(txs, key=lambda t: (t.height, t.txid))
    while remaining:
        progressed = False
        for t in list(remaining):
            if all(i.prev_txid not in ids or i.prev_txid in done for i in t.inputs):
                out.append(t)
                done.add(t.txid)
                remaining.remove(t)
                progressed = True
        if not progressed:
            raise RuntimeError("cycle in transaction graph (should be impossible)")
    return out


def _pair_legs(legs):
    """Split balanced signed legs {account: msat (debit +)} into one-debit/one-credit entries."""
    debits = [[a, v] for a, v in legs if v > 0]
    credits = [[a, -v] for a, v in legs if v < 0]
    out = []
    while debits and credits:
        d, c = debits[0], credits[0]
        amt = min(d[1], c[1])
        out.append((d[0], c[0], amt))
        d[1] -= amt
        c[1] -= amt
        if d[1] == 0:
            debits.pop(0)
        if c[1] == 0:
            credits.pop(0)
    assert not debits and not credits, "legs do not balance"
    return out


def post_tx(store, backend, tx, owners: dict, wallets_by_id: dict):
    """owners: script_hex -> WatchWallet across all imported wallets."""
    suspense = store.system_account("suspense")
    fees_acct = store.system_account("network_fees")
    legs = {}  # account_id -> signed msat, insertion-ordered

    def add(acct, msat):
        legs[acct] = legs.get(acct, 0) + msat

    owned_out = []
    for vout, o in enumerate(tx.outputs):
        w = owners.get(o.script.hex())
        if w:
            owned_out.append((vout, o, w))
    owned_in = []
    for i in tx.inputs:
        r = store.db.execute("SELECT wallet_id, value_sat FROM utxos WHERE txid=? AND vout=?",
                             (i.prev_txid, i.prev_vout)).fetchone()
        if r:
            owned_in.append((i, wallets_by_id[r["wallet_id"]], r["value_sat"]))

    seen_in = {(i.prev_txid, i.prev_vout) for i, _, _ in owned_in}
    orphan = [i for i in tx.inputs if (i.prev_txid, i.prev_vout) not in seen_in
              and i.prev_script is not None and i.prev_script.hex() in owners]
    for i, w, v in owned_in:
        add(w.account_id, -v * MSAT)
    for vout, o, w in owned_out:
        add(w.account_id, o.value * MSAT)

    fee = None
    review = False
    notes = []
    ext_out = sum(o.value for o in tx.outputs if o.script.hex() not in owners)
    n_opret = sum(1 for o in tx.outputs if classify_script(o.script) == "op_return")
    if n_opret:
        notes.append(f"{n_opret} OP_RETURN output(s): non-asset, kept for audit only")

    if not owned_in:
        recv = sum(o.value for _, o, _ in owned_out)
        if tx.is_coinbase:
            kind = "mined"
            add(store.system_account("mining_revenue"), -recv * MSAT)
        else:
            kind = "receive"
            add(suspense, -recv * MSAT)
    elif len(owned_in) == len(tx.inputs):
        fee = sum(v for _, _, v in owned_in) - sum(o.value for o in tx.outputs)
        if fee < 0:
            raise RuntimeError(f"{tx.txid}: outputs exceed inputs")
        if ext_out:
            add(suspense, ext_out * MSAT)
            kind = "send"
        else:
            kind = "internal-transfer" if len({w.wallet_id for _, _, w in owned_out}
                                              | {w.wallet_id for _, w, _ in owned_in}) > 1 else "self-transfer"
        add(fees_acct, fee * MSAT)
    else:
        kind = "collaborative"
        review = True
        backend.resolve_inputs(tx)
        total_fee = sum(i.prev_value for i in tx.inputs) - sum(o.value for o in tx.outputs)
        net = sum(legs.values())
        add(suspense, -net)
        notes.append(f"Some inputs belong to others (coinjoin/payjoin?). Total tx fee {total_fee} sats; "
                     f"our share can't be read from the chain, so the net change is in Suspense.")

    if orphan:
        review = True
        notes.append(f"{len(orphan)} input(s) spend our coins that were never booked "
                     f"(wallet birthday too late, or history incomplete). Fix before trusting this entry.")
    assert sum(legs.values()) == 0
    jid = str(uuid.uuid4())
    store.db.execute("INSERT INTO journals VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (jid, tx.txid, kind, tx.height, tx.block_hash, tx.block_time, tx.verified, fee,
                      int(review), "; ".join(notes) or None, int(time.time())))
    fee_msat = (fee or 0) * MSAT
    for d, c, amt in _pair_legs([(a, v) for a, v in legs.items() if v]):
        memo = "Network fee" if d == fees_acct and amt == fee_msat else kind.replace("-", " ").capitalize()
        store.db.execute("INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)",
                         (str(uuid.uuid4()), jid, tx.height, "block_height", tx.txid, d, c, amt, memo))

    # UTXO registry
    for i, w, v in owned_in:
        store.db.execute("UPDATE utxos SET status='spent', spent_txid=? WHERE txid=? AND vout=?",
                         (tx.txid, i.prev_txid, i.prev_vout))
    for vout, o, w in owned_out:
        store.db.execute("INSERT OR IGNORE INTO utxos VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (tx.txid, vout, w.wallet_id, o.value, classify_script(o.script), o.script.hex(),
                          w.scripts[o.script.hex()][2], tx.height, "confirmed", None, None, None))
    return kind


def sync(store, backend, only_wallet: str | None = None) -> SyncReport:
    rep = SyncReport()
    rep.tip = backend.tip_height()
    rows = [r for r in store.wallets() if not only_wallet or r["name"] == only_wallet]
    if not rows:
        raise RuntimeError("no wallets to sync")
    # All wallets are loaded so transfers between them are recognized as internal.
    all_wallets = {r["wallet_id"]: load_wallet(store, r) for r in store.wallets()}
    txcache, history = {}, {}
    touched_by = {}
    for r in rows:
        w = all_wallets[r["wallet_id"]]
        h = scan_wallet(store, backend, w, txcache)
        history.update(h)
        for t in h:
            touched_by.setdefault(t, set()).add(w.wallet_id)
    owners = {s: w for w in all_wallets.values() for s in w.scripts}

    # Reorg / disappearance check on recently posted txs (only meaningful when all wallets synced).
    if not only_wallet:
        for j in store.db.execute("SELECT reference, block_height FROM journals WHERE block_height >= ?",
                                  (rep.tip - 144,)):
            cur = history.get(j["reference"], "missing")
            if cur != j["block_height"]:
                msg = (f"Posted tx {j['reference']} was at height {j['block_height']}, chain now says {cur}. "
                       f"Possible reorg: review before closing the period.")
                store.alert("reorg", j["reference"], msg)
                rep.alerts.append(msg)

    ready = []
    for txid, height in history.items():
        if store.is_posted(txid):
            continue
        need = max(all_wallets[w].min_conf for w in touched_by[txid])
        conf = rep.tip - height + 1 if height else 0
        if conf >= need:
            ready.append(txcache[txid])
        else:
            rep.pending.append((txid, conf, need))
    for tx in _topo_sort(ready):
        kind = post_tx(store, backend, tx, owners, all_wallets)
        rep.posted.append((tx.txid, kind, tx.height))
    store.commit()
    return rep
