"""Bridge: copy posted on-chain journals into the core ledger engine (btcledger, sibling module).

Each btcacct journal (one txid) becomes one btcledger Entry with balanced lines.
Account mapping [GUESS, edit to taste]:
  On-Chain Wallet: <name>          -> new account 11xx under "1100 On-Chain Wallets" (whole sats)
  Expense: Network Fees            -> 5200
  Revenue: Mining                  -> 4300 Mining Revenue
  Suspense: Unclassified On-Chain  -> new account 1950 under "1000 Assets"
Safe to re-run: txids already in the ledger are skipped (btcledger refuses duplicates).
"""
from btcledger.ledger import LedgerError
from btcledger.models import Account, AccountType, Entry, Line, ReferenceKind

FIXED = {"network_fees": "5200", "mining_revenue": "4300"}


def _target(ledger, store, account_id, cache):
    if account_id in cache:
        return cache[account_id]
    row = store.db.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
    by_name = {a.name: a for a in ledger.accounts()}
    if row["system_key"] in FIXED:
        acct = ledger.account_by_code(FIXED[row["system_key"]])
    elif row["name"] in by_name:
        acct = by_name[row["name"]]
    else:
        codes = {a.code for a in ledger.accounts()}
        if row["system_key"] == "suspense":
            parent, code = ledger.account_by_code("1000"), "1950"
        else:
            parent = ledger.account_by_code("1100")
            code = next(str(c) for c in range(1130, 1200) if str(c) not in codes)
        acct = ledger.add_account(Account(code=code, name=row["name"], type=AccountType(row["type"]),
                                          parent_id=parent.account_id, whole_sats_only=True))
    cache[account_id] = acct.account_id
    return acct.account_id


def push(store, ledger) -> tuple[int, int]:
    """Returns (posted, skipped)."""
    cache, posted, skipped = {}, 0, 0
    for j in store.db.execute("SELECT * FROM journals ORDER BY block_height, posted_at").fetchall():
        lines = []
        for e in store.db.execute("SELECT * FROM entries WHERE journal_id=? ORDER BY rowid", (j["journal_id"],)):
            lines.append(Line.debit(_target(ledger, store, e["debit_account"], cache), e["amount_msat"], e["memo"]))
            lines.append(Line.credit(_target(ledger, store, e["credit_account"], cache), e["amount_msat"], e["memo"]))
        if not lines:
            skipped += 1
            continue
        memo = j["kind"] + (" [REVIEW] " + (j["note"] or "") if j["needs_review"] else "")
        try:
            ledger.post(Entry(lines=lines, occurred_at=j["block_time"], reference_kind=ReferenceKind.TXID,
                              reference=j["reference"], memo=memo, block_height=j["block_height"]))
            posted += 1
        except LedgerError as ex:
            if "already posted" not in str(ex):
                raise
            skipped += 1
    return posted, skipped
