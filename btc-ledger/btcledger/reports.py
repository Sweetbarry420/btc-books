"""Plain-text reports."""
from __future__ import annotations

from .ledger import Ledger
from .units import DisplayPrefs, format_amount


def trial_balance_text(
    ledger: Ledger, prefs: DisplayPrefs | None = None, as_of: int | None = None
) -> str:
    tb = ledger.trial_balance(as_of=as_of)
    fmt = lambda v: format_amount(v, prefs) if v else ""
    rows = [("Code", "Account", "Debit", "Credit")]
    for r in tb.rows:
        n = r.net_debit_msat
        rows.append((r.account.code, r.account.name, fmt(max(n, 0)), fmt(max(-n, 0))))
    rows.append(("", "TOTAL", fmt(tb.total_debit_balances_msat), fmt(tb.total_credit_balances_msat)))
    w = [max(len(row[i]) for row in rows) for i in range(4)]
    out = []
    for i, (c, a, d, cr) in enumerate(rows):
        out.append(f"{c:<{w[0]}}  {a:<{w[1]}}  {d:>{w[2]}}  {cr:>{w[3]}}")
        if i == 0 or i == len(rows) - 2:
            out.append("-" * (sum(w) + 6))
    out.append("Balanced" if tb.is_balanced else "NOT BALANCED")
    return "\n".join(out)
