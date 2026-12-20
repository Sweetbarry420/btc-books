"""Command line:  python -m satledger EVENTS.json [--year 2025] [--out 8949.csv] [--lots lots.csv]"""
import argparse
import csv
import sys

from .events import load_file
from .report import build_rows, summary_text, to_csv
from .units import fmt_btc


def main(argv=None):
    ap = argparse.ArgumentParser(prog="satledger")
    ap.add_argument("events")
    ap.add_argument("--year", type=int)
    ap.add_argument("--tz", default="America/Chicago")
    ap.add_argument("--out", help="write Form 8949-style CSV here")
    ap.add_argument("--lots", help="write the lot register CSV here")
    ap.add_argument("--mapping", help="write the lot-to-UTXO mapping CSV here")
    a = ap.parse_args(argv)

    lg = load_file(a.events)
    rows = build_rows(lg, a.year, a.tz)
    if a.out:
        with open(a.out, "w", newline="", encoding="utf-8") as f:
            f.write(to_csv(rows))
    if a.lots:
        with open(a.lots, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["lot_id", "origin", "origin_ref", "origin_date", "quantity_btc",
                        "cost_usd", "remaining_btc", "remaining_basis_usd", "status", "purpose"])
            for l in lg.s.lots.values():
                w.writerow([l.lot_id, l.origin.value, l.origin_ref, l.origin_date.isoformat(),
                            fmt_btc(l.quantity_msat), f"{l.cost_usd:.2f}", fmt_btc(l.remaining_msat),
                            f"{l.remaining_basis:.2f}", l.status, l.purpose])
    if a.mapping:
        with open(a.mapping, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["container", "wallet", "lot_id", "quantity_btc"])
            for r in lg.mapping_rows():
                w.writerow([r["container"], lg.s.containers[r["container"]].wallet_id,
                            r["lot_id"], fmt_btc(r["quantity_msat"])])
    print(summary_text(lg, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
