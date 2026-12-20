"""Command line: btcacct --db books.sqlite <command> ..."""
import argparse
import csv
import datetime as dt
import os
import sys
from decimal import Decimal

from .importer import sync
from .keys import SCRIPT_TYPES, AccountDeriver
from .store import Store


def fmt(msat: int, unit: str) -> str:
    if unit == "msats":
        return f"{msat:,}"
    if unit == "btc":
        return f"{Decimal(msat) / Decimal(100_000_000_000):.11f}".rstrip("0").rstrip(".") or "0"
    sats = Decimal(msat) / 1000
    return f"{sats:,.3f}".rstrip("0").rstrip(".")


def make_backend(a, st=None):
    url = a.electrum or os.environ.get("BTCACCT_ELECTRUM")
    core = a.core or os.environ.get("BTCACCT_CORE")
    esplora = a.esplora or ([u for u in os.environ.get("BTCACCT_ESPLORA", "").split(",") if u] or None)
    if a.public:
        from .backends.esplora import PUBLIC
        nets = {w["network"] for w in st.wallets()} or {"main"}
        if len(nets) > 1:
            sys.exit("--public: wallets mix mainnet and testnet; sync them with --wallet one at a time")
        esplora = PUBLIC[nets.pop()]
    if sum(map(bool, (url, core, esplora))) != 1:
        sys.exit("choose one source: --public, --esplora URL, --electrum URL or --core URL")
    if esplora:
        from .backends.esplora import EsploraBackend
        print("note: this source sees all of this wallet's addresses and your IP address.", file=sys.stderr)
        return EsploraBackend(esplora)
    if url:
        from .backends.electrum import ElectrumBackend
        return ElectrumBackend(url)
    from .backends.core import CoreBackend
    return CoreBackend(core, a.cookie)


def main(argv=None):
    p = argparse.ArgumentParser(prog="btcacct", description="Sat-native books: watch-only on-chain import")
    p.add_argument("--db", default=os.environ.get("BTCACCT_DB", "books.sqlite"))
    p.add_argument("--unit", choices=["sats", "btc", "msats"], default="sats")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("add-wallet", help="register an xpub/ypub/zpub (account level) as a watch-only wallet")
    s.add_argument("name")
    s.add_argument("xpub")
    s.add_argument("--script-type", choices=SCRIPT_TYPES, help="override (needed for taproot: p2tr)")
    s.add_argument("--min-conf", type=int, default=6, help="confirmations before posting (default 6)")
    s.add_argument("--gap", type=int, default=20, help="gap limit (default 20)")
    s.add_argument("--birthday", help="YYYY-MM-DD first use; speeds up Bitcoin Core rescans")

    s = sub.add_parser("sync", help="fetch chain data and post confirmed transactions")
    s.add_argument("--wallet")
    for q in (s,):
        q.add_argument("--public", action="store_true",
                       help="free public APIs: mempool.space, cross-checked with blockstream.info (no node needed)")
        q.add_argument("--esplora", action="append",
                       help="Esplora API base URL; repeat to cross-check a second source")
        q.add_argument("--electrum", help="tcp://host:50001 | ssl://host:50002 | ssl+noverify://host:50002")
        q.add_argument("--core", help="http://user:pass@host:8332")
        q.add_argument("--cookie", help="path to Bitcoin Core .cookie file")

    sub.add_parser("wallets")
    s = sub.add_parser("addresses")
    s.add_argument("name")
    sub.add_parser("balances")
    s = sub.add_parser("journal")
    s.add_argument("--review", action="store_true", help="only entries flagged for review")
    s = sub.add_parser("utxos")
    s.add_argument("--all", action="store_true", help="include spent")
    sub.add_parser("alerts")
    s = sub.add_parser("export", help="write entries to CSV")
    s.add_argument("path")

    a = p.parse_args(argv)
    st = Store(a.db)
    u = a.unit

    if a.cmd == "add-wallet":
        d = AccountDeriver(a.xpub, a.script_type)
        bday = int(dt.datetime.strptime(a.birthday, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()) \
            if a.birthday else None
        st.add_wallet(a.name, a.xpub.strip(), d.script_type, d.network, a.min_conf, a.gap, bday)
        print(f"added {a.name}: {d.script_type} on {d.network}net; first receive address {d.derive(0, 0)[1]}")
        print("Check that address matches the first one your wallet shows before trusting the import.")

    elif a.cmd == "sync":
        be = make_backend(a, st)
        try:
            rep = sync(st, be, a.wallet)
        finally:
            be.close()
        print(f"chain tip {rep.tip}: posted {len(rep.posted)}, waiting {len(rep.pending)}")
        for txid, kind, h in rep.posted:
            print(f"  posted  {kind:<18} {txid} @ {h}")
        for txid, c, need in rep.pending:
            print(f"  waiting {c}/{need} conf  {txid}")
        for m in rep.alerts:
            print(f"  ALERT {m}")

    elif a.cmd == "wallets":
        for w in st.wallets():
            print(f"{w['name']:<16} {w['script_type']:<12} {w['network']:<5} min_conf={w['min_conf']} gap={w['gap_limit']}")

    elif a.cmd == "addresses":
        w = st.wallet(a.name)
        for r in st.addresses(w["wallet_id"]):
            print(f"{'change' if r['chain'] else 'receive'} {r['idx']:>4} {'used' if r['used'] else '    '} {r['address']}")

    elif a.cmd == "balances":
        for r in st.balances():
            v = r["net_debit_msat"]
            if r["type"] in ("liability", "equity", "revenue"):
                v = -v
            print(f"{r['type']:<9} {r['name']:<40} {fmt(v, u):>24} {u}")

    elif a.cmd == "journal":
        q = """SELECT j.*, e.debit_account, e.credit_account, e.amount_msat, e.memo,
                 (SELECT name FROM accounts WHERE account_id=e.debit_account) dn,
                 (SELECT name FROM accounts WHERE account_id=e.credit_account) cn
               FROM journals j LEFT JOIN entries e ON e.journal_id=j.journal_id"""
        q += " WHERE j.needs_review=1" if a.review else ""
        q += " ORDER BY j.block_height, j.reference"
        last = None
        for r in st.db.execute(q):
            if r["reference"] != last:
                when = dt.datetime.fromtimestamp(r["block_time"], dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") \
                    if r["block_time"] else "?"
                flag = "  [REVIEW]" if r["needs_review"] else ""
                print(f"\n{r['kind']} txid {r['reference']} block {r['block_height']} ({when}, "
                      f"verified: {r['verified']}){flag}")
                if r["note"]:
                    print(f"  note: {r['note']}")
                last = r["reference"]
            if r["amount_msat"]:
                print(f"  Dr {r['dn']:<36} Cr {r['cn']:<36} {fmt(r['amount_msat'], u):>18} {u}  {r['memo']}")

    elif a.cmd == "utxos":
        q = "SELECT u.*, w.name wn FROM utxos u JOIN wallets w USING(wallet_id)"
        q += "" if a.all else " WHERE status='confirmed'"
        for r in st.db.execute(q + " ORDER BY block_height"):
            print(f"{r['wn']:<12} {r['txid']}:{r['vout']:<3} {fmt(r['value_sat'] * 1000, u):>18} {u} "
                  f"{r['script_type']:<7} h={r['block_height']} {r['status']}")

    elif a.cmd == "alerts":
        for r in st.db.execute("SELECT * FROM alerts WHERE resolved=0"):
            print(f"[{r['kind']}] {r['message']}")

    elif a.cmd == "export":
        with open(a.path, "w", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["journal_kind", "txid", "block_height", "block_time_utc", "debit_account",
                         "credit_account", "amount_btc", "amount_sats", "memo", "needs_review"])
            for r in st.db.execute("""
                SELECT j.kind, j.reference, j.block_height, j.block_time, e.amount_msat, e.memo, j.needs_review,
                  (SELECT name FROM accounts WHERE account_id=e.debit_account) dn,
                  (SELECT name FROM accounts WHERE account_id=e.credit_account) cn
                FROM entries e JOIN journals j USING(journal_id) ORDER BY j.block_height"""):
                t = dt.datetime.fromtimestamp(r["block_time"], dt.timezone.utc).isoformat() if r["block_time"] else ""
                wr.writerow([r["kind"], r["reference"], r["block_height"], t, r["dn"], r["cn"],
                             fmt(r["amount_msat"], "btc"), fmt(r["amount_msat"], "sats").replace(",", ""),
                             r["memo"], r["needs_review"]])
        print(f"wrote {a.path}")


if __name__ == "__main__":
    main()
