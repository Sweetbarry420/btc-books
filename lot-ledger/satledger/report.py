"""US fiat gain/loss report, laid out like IRS Form 8949.

Form 8949 (2025 and later) has separate checkboxes for digital assets:
  Part I  (short-term): G = 1099-DA with basis reported, H = 1099-DA basis not
                        reported, I = no 1099-DA
  Part II (long-term):  J, K, L, matching G, H, I
Column (a) must name the asset and the exact units disposed of.
Source: https://www.irs.gov/instructions/i8949

Holding period: long-term if held more than one year. The holding period
starts the day after acquisition, so a sale on the one-year anniversary is
still short-term (IRS Pub. 544).
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from .ledger import LotLedger
from .models import Disposal, Report1099DA
from .tzfallback import get_tz
from .units import fmt_btc

DEFAULT_TZ = "America/Chicago"   # Twin Cities. Guess: dates are the taxpayer's local dates.

BOXES = {
    Report1099DA.BASIS_REPORTED: ("G", "J"),
    Report1099DA.BASIS_NOT_REPORTED: ("H", "K"),
    Report1099DA.NONE: ("I", "L"),
}


def local_date(t: datetime, tz: str = DEFAULT_TZ) -> date:
    if t.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return t.astimezone(get_tz(tz)).date()


def anniversary(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:            # acquired Feb 29
        return date(d.year + 1, 2, 28)


def is_long_term(acquired: date, sold: date) -> bool:
    return sold > anniversary(acquired)


@dataclass
class Row8949:
    part: str            # I (short) or II (long)
    box: str
    description: str     # column (a)
    date_acquired: date  # (b)
    date_sold: date      # (c)
    proceeds: Decimal    # (d)
    basis: Decimal       # (e)
    code: str            # (f)
    adjustment: Decimal  # (g)
    gain: Decimal        # (h)
    # audit trail, not on the form
    event_ref: str
    lot_id: str
    wallet_id: str
    kind: str
    method: str


def build_rows(ledger: LotLedger, year: int | None = None, tz: str = DEFAULT_TZ) -> list[Row8949]:
    rows = []
    for d in ledger.s.disposals:
        sold = local_date(d.event_time, tz)
        if year is not None and sold.year != year:
            continue
        acq = local_date(d.acquired, tz)
        lt = is_long_term(acq, sold)
        w = ledger.s.wallets[d.wallet_id]
        st_box, lt_box = BOXES[w.form_1099da]
        rows.append(Row8949(
            part="II" if lt else "I",
            box=lt_box if lt else st_box,
            description=f"{fmt_btc(d.qty_msat)} BTC",
            date_acquired=acq, date_sold=sold,
            proceeds=d.proceeds_usd, basis=d.basis_usd,
            code="", adjustment=Decimal("0.00"), gain=d.gain_usd,
            event_ref=d.event_ref, lot_id=d.lot_id, wallet_id=d.wallet_id,
            kind=d.kind, method=d.method_used.value,
        ))
    rows.sort(key=lambda r: (r.part, r.box, r.date_sold, r.event_ref, r.lot_id))
    return rows


def totals(rows: list[Row8949]) -> dict[tuple[str, str], dict[str, Decimal]]:
    out: dict[tuple[str, str], dict[str, Decimal]] = {}
    for r in rows:
        t = out.setdefault((r.part, r.box), {"proceeds": Decimal("0"), "basis": Decimal("0"),
                                             "adjustment": Decimal("0"), "gain": Decimal("0")})
        t["proceeds"] += r.proceeds
        t["basis"] += r.basis
        t["adjustment"] += r.adjustment
        t["gain"] += r.gain
    return out


HEADER = ["part", "box", "(a) description", "(b) date acquired", "(c) date sold",
          "(d) proceeds", "(e) cost basis", "(f) code", "(g) adjustment", "(h) gain or loss",
          "txid / ref", "lot id", "wallet", "event", "method"]


def to_csv(rows: list[Row8949]) -> str:
    buf = io.StringIO()
    wr = csv.writer(buf)
    wr.writerow(HEADER)
    for r in rows:
        wr.writerow([r.part, r.box, r.description, r.date_acquired.strftime("%m/%d/%Y"),
                     r.date_sold.strftime("%m/%d/%Y"), f"{r.proceeds:.2f}", f"{r.basis:.2f}",
                     r.code, f"{r.adjustment:.2f}", f"{r.gain:.2f}",
                     r.event_ref, r.lot_id, r.wallet_id, r.kind, r.method])
    for (part, box), t in sorted(totals(rows).items()):
        wr.writerow([part, box, "TOTAL", "", "", f"{t['proceeds']:.2f}", f"{t['basis']:.2f}",
                     "", f"{t['adjustment']:.2f}", f"{t['gain']:.2f}", "", "", "", "", ""])
    return buf.getvalue()


def summary_text(ledger: LotLedger, rows: list[Row8949]) -> str:
    lines = []
    st = sum((r.gain for r in rows if r.part == "I"), Decimal("0"))
    lt = sum((r.gain for r in rows if r.part == "II"), Decimal("0"))
    lines.append(f"Short-term gain/loss: ${st:,.2f}")
    lines.append(f"Long-term gain/loss:  ${lt:,.2f}")
    lines.append(f"Net:                  ${st + lt:,.2f}")
    for (part, box), t in sorted(totals(rows).items()):
        lines.append(f"  Part {part} box {box}: proceeds ${t['proceeds']:,.2f}, "
                     f"basis ${t['basis']:,.2f}, gain ${t['gain']:,.2f}")
    if ledger.s.warnings:
        lines.append("Warnings:")
        for w in ledger.s.warnings:
            lines.append(f"  {w.event_ref}: {w.message}")
    return "\n".join(lines)
