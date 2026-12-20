"""The general ledger: chart of accounts, posting, balances, trial balance.

Storage is SQLite (Python standard library, nothing to install). Amounts
are stored as INTEGER msat. Posted entries are append-only: the database
itself refuses UPDATE and DELETE on entries and lines. Mistakes are fixed
with a reversing entry, as in any audited ledger.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Iterable

from .models import (
    Account,
    AccountType,
    Entry,
    Line,
    ReferenceKind,
    Side,
    TrialBalance,
    TrialBalanceRow,
    new_id,
)
from .units import MAX_SUPPLY_MSAT, is_whole_sat

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS accounts (
    account_id      TEXT PRIMARY KEY,
    code            TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    type            TEXT NOT NULL CHECK (type IN
                    ('asset','liability','equity','revenue','expense')),
    parent_id       TEXT REFERENCES accounts(account_id),
    is_l2           INTEGER NOT NULL DEFAULT 0,
    whole_sats_only INTEGER NOT NULL DEFAULT 0,
    is_placeholder  INTEGER NOT NULL DEFAULT 0,
    active          INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS entries (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id        TEXT NOT NULL UNIQUE,
    occurred_at     INTEGER NOT NULL,
    block_height    INTEGER,
    reference_kind  TEXT NOT NULL,
    reference       TEXT NOT NULL,
    memo            TEXT NOT NULL DEFAULT '',
    reverses_entry_id TEXT UNIQUE REFERENCES entries(entry_id)
);

CREATE TABLE IF NOT EXISTS lines (
    line_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id        TEXT NOT NULL REFERENCES entries(entry_id),
    line_no         INTEGER NOT NULL,
    account_id      TEXT NOT NULL REFERENCES accounts(account_id),
    side            TEXT NOT NULL CHECK (side IN ('D','C')),
    amount_msat     INTEGER NOT NULL CHECK (amount_msat > 0),
    memo            TEXT NOT NULL DEFAULT '',
    UNIQUE (entry_id, line_no)
);

CREATE INDEX IF NOT EXISTS lines_account ON lines(account_id);
CREATE INDEX IF NOT EXISTS entries_time ON entries(occurred_at);
-- [GUESS] One on-chain txid posts as one entry (with as many lines as it
-- needs). Stops the same transaction being imported twice.
CREATE UNIQUE INDEX IF NOT EXISTS entries_txid
    ON entries(reference) WHERE reference_kind = 'txid';

CREATE TRIGGER IF NOT EXISTS entries_no_update BEFORE UPDATE ON entries
BEGIN SELECT RAISE(ABORT, 'posted entries are immutable; post a reversal'); END;
CREATE TRIGGER IF NOT EXISTS entries_no_delete BEFORE DELETE ON entries
BEGIN SELECT RAISE(ABORT, 'posted entries are immutable; post a reversal'); END;
CREATE TRIGGER IF NOT EXISTS lines_no_update BEFORE UPDATE ON lines
BEGIN SELECT RAISE(ABORT, 'posted lines are immutable; post a reversal'); END;
CREATE TRIGGER IF NOT EXISTS lines_no_delete BEFORE DELETE ON lines
BEGIN SELECT RAISE(ABORT, 'posted lines are immutable; post a reversal'); END;
"""


class LedgerError(ValueError):
    """Raised when an account or entry breaks a ledger rule."""


class Ledger:
    def __init__(self, path: str = ":memory:") -> None:
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------ accounts
    def add_account(self, account: Account) -> Account:
        if account.parent_id is not None:
            parent = self.get_account(account.parent_id)
            if parent.type is not account.type:
                raise LedgerError(
                    f"{account.name}: child type {account.type.value} must "
                    f"match parent type {parent.type.value}"
                )
        try:
            with self.db:
                self.db.execute(
                    "INSERT INTO accounts VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        account.account_id, account.code, account.name,
                        account.type.value, account.parent_id,
                        int(account.is_l2), int(account.whole_sats_only),
                        int(account.is_placeholder), int(account.active),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise LedgerError(f"cannot add account {account.code}: {exc}") from exc
        return account

    def get_account(self, account_id: str) -> Account:
        row = self.db.execute(
            "SELECT * FROM accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        if row is None:
            raise LedgerError(f"unknown account {account_id}")
        return _account_from_row(row)

    def account_by_code(self, code: str) -> Account:
        row = self.db.execute(
            "SELECT * FROM accounts WHERE code = ?", (code,)
        ).fetchone()
        if row is None:
            raise LedgerError(f"unknown account code {code}")
        return _account_from_row(row)

    def accounts(self) -> list[Account]:
        rows = self.db.execute("SELECT * FROM accounts ORDER BY code").fetchall()
        return [_account_from_row(r) for r in rows]

    def deactivate_account(self, account_id: str) -> None:
        """Close an account to new postings. History stays."""
        with self.db:
            self.db.execute(
                "UPDATE accounts SET active = 0 WHERE account_id = ?", (account_id,)
            )

    def children_of(self, account_id: str) -> list[Account]:
        rows = self.db.execute(
            "SELECT * FROM accounts WHERE parent_id = ? ORDER BY code", (account_id,)
        ).fetchall()
        return [_account_from_row(r) for r in rows]

    def _descendant_ids(self, account_id: str) -> list[str]:
        rows = self.db.execute(
            """WITH RECURSIVE tree(id) AS (
                   SELECT ? UNION ALL
                   SELECT a.account_id FROM accounts a JOIN tree t ON a.parent_id = t.id)
               SELECT id FROM tree""",
            (account_id,),
        ).fetchall()
        return [r[0] for r in rows]

    # ------------------------------------------------------------- posting
    def validate(self, entry: Entry) -> None:
        """Raise LedgerError if the entry may not be posted."""
        if len(entry.lines) < 2:
            raise LedgerError("an entry needs at least two lines")
        debits = credits = 0
        for i, line in enumerate(entry.lines, 1):
            if not isinstance(line.amount_msat, int) or isinstance(line.amount_msat, bool):
                raise LedgerError(f"line {i}: amount must be integer msat")
            if line.amount_msat <= 0:
                raise LedgerError(f"line {i}: amount must be positive")
            if line.amount_msat > MAX_SUPPLY_MSAT:
                raise LedgerError(f"line {i}: amount exceeds 21M BTC")
            acct = self.get_account(line.account_id)
            if not acct.active:
                raise LedgerError(f"line {i}: account {acct.code} is closed")
            if acct.is_placeholder:
                raise LedgerError(
                    f"line {i}: {acct.code} {acct.name} is a group account; "
                    "post to one of its sub-accounts"
                )
            if acct.whole_sats_only and not is_whole_sat(line.amount_msat):
                raise LedgerError(
                    f"line {i}: {acct.code} {acct.name} is on-chain and only "
                    f"takes whole sats (got {line.amount_msat} msat)"
                )
            if line.side is Side.DEBIT:
                debits += line.amount_msat
            else:
                credits += line.amount_msat
        if debits != credits:
            raise LedgerError(
                f"entry does not balance: debits {debits} msat, "
                f"credits {credits} msat (off by {debits - credits})"
            )
        if entry.reference_kind is ReferenceKind.TXID:
            if not _is_txid(entry.reference):
                raise LedgerError("txid reference must be 64 hex characters")
            if entry.block_height is None:
                raise LedgerError("on-chain entries need a block height")
        if entry.reference_kind is not ReferenceKind.MANUAL and not entry.reference:
            raise LedgerError(f"{entry.reference_kind.value} entries need a reference")

    def post(self, entry: Entry) -> Entry:
        """Validate and write an entry atomically. Returns it with posted_seq."""
        self.validate(entry)
        ref = entry.reference.lower() if entry.reference_kind is ReferenceKind.TXID else entry.reference
        try:
            with self.db:
                cur = self.db.execute(
                    """INSERT INTO entries (entry_id, occurred_at, block_height,
                       reference_kind, reference, memo, reverses_entry_id)
                       VALUES (?,?,?,?,?,?,?)""",
                    (
                        entry.entry_id, entry.occurred_at, entry.block_height,
                        entry.reference_kind.value, ref, entry.memo,
                        entry.reverses_entry_id,
                    ),
                )
                self.db.executemany(
                    """INSERT INTO lines (entry_id, line_no, account_id, side,
                       amount_msat, memo) VALUES (?,?,?,?,?,?)""",
                    [
                        (entry.entry_id, n, l.account_id, l.side.value, l.amount_msat, l.memo)
                        for n, l in enumerate(entry.lines, 1)
                    ],
                )
        except sqlite3.IntegrityError as exc:
            msg = str(exc)
            if "entries.reference" in msg:
                raise LedgerError(f"txid {ref} is already posted") from exc
            if "reverses_entry_id" in msg:
                raise LedgerError("that entry has already been reversed") from exc
            raise LedgerError(f"could not post entry: {exc}") from exc
        entry.posted_seq = cur.lastrowid
        return entry

    def reverse(self, entry_id: str, occurred_at: int, memo: str = "") -> Entry:
        """Post the mirror image of an entry, cancelling it. One reversal max."""
        original = self.get_entry(entry_id)
        if original.reference_kind is ReferenceKind.REVERSAL:
            raise LedgerError("cannot reverse a reversal; post a new entry instead")
        flipped = [
            Line(
                l.account_id,
                Side.CREDIT if l.side is Side.DEBIT else Side.DEBIT,
                l.amount_msat,
                l.memo,
            )
            for l in original.lines
        ]
        return self.post(
            Entry(
                lines=flipped,
                occurred_at=occurred_at,
                reference_kind=ReferenceKind.REVERSAL,
                reference=entry_id,
                memo=memo or f"Reversal of {entry_id}",
                reverses_entry_id=entry_id,
            )
        )

    def get_entry(self, entry_id: str) -> Entry:
        row = self.db.execute(
            "SELECT * FROM entries WHERE entry_id = ?", (entry_id,)
        ).fetchone()
        if row is None:
            raise LedgerError(f"unknown entry {entry_id}")
        return self._entry_from_row(row)

    def entries(self, account_id: str | None = None) -> list[Entry]:
        if account_id is None:
            rows = self.db.execute("SELECT * FROM entries ORDER BY seq").fetchall()
        else:
            rows = self.db.execute(
                """SELECT DISTINCT e.* FROM entries e JOIN lines l USING (entry_id)
                   WHERE l.account_id = ? ORDER BY e.seq""",
                (account_id,),
            ).fetchall()
        return [self._entry_from_row(r) for r in rows]

    def _entry_from_row(self, row: sqlite3.Row) -> Entry:
        lines = [
            Line(r["account_id"], Side(r["side"]), r["amount_msat"], r["memo"])
            for r in self.db.execute(
                "SELECT * FROM lines WHERE entry_id = ? ORDER BY line_no",
                (row["entry_id"],),
            )
        ]
        return Entry(
            lines=lines,
            occurred_at=row["occurred_at"],
            reference_kind=ReferenceKind(row["reference_kind"]),
            reference=row["reference"],
            memo=row["memo"],
            block_height=row["block_height"],
            reverses_entry_id=row["reverses_entry_id"],
            entry_id=row["entry_id"],
            posted_seq=row["seq"],
        )

    # ------------------------------------------------------------ balances
    def _totals(self, as_of: int | None) -> dict[str, tuple[int, int]]:
        sql = """SELECT l.account_id,
                        SUM(CASE WHEN l.side='D' THEN l.amount_msat ELSE 0 END),
                        SUM(CASE WHEN l.side='C' THEN l.amount_msat ELSE 0 END)
                 FROM lines l JOIN entries e USING (entry_id)"""
        args: tuple = ()
        if as_of is not None:
            sql += " WHERE e.occurred_at <= ?"
            args = (as_of,)
        sql += " GROUP BY l.account_id"
        return {r[0]: (r[1], r[2]) for r in self.db.execute(sql, args)}

    def balance(
        self, account_id: str, *, include_children: bool = True, as_of: int | None = None
    ) -> int:
        """Balance in msat, positive in the account's normal direction.

        ``as_of`` is a unix time; entries at or before it count.
        """
        acct = self.get_account(account_id)
        ids = self._descendant_ids(account_id) if include_children else [account_id]
        totals = self._totals(as_of)
        net_debit = sum(totals.get(i, (0, 0))[0] - totals.get(i, (0, 0))[1] for i in ids)
        return net_debit if acct.type.normal_side is Side.DEBIT else -net_debit

    def trial_balance(self, as_of: int | None = None, include_zero: bool = False) -> TrialBalance:
        """Every postable account with its debit and credit totals."""
        totals = self._totals(as_of)
        rows = []
        for acct in self.accounts():
            d, c = totals.get(acct.account_id, (0, 0))
            if acct.is_placeholder:
                continue
            if not include_zero and d == 0 and c == 0:
                continue
            rows.append(TrialBalanceRow(acct, d, c))
        return TrialBalance(rows, as_of)

    def rollup(self, as_of: int | None = None) -> dict[str, int]:
        """account_id -> balance including all sub-accounts (for reports)."""
        totals = self._totals(as_of)
        accts = self.accounts()
        children: dict[str | None, list[Account]] = defaultdict(list)
        for a in accts:
            children[a.parent_id].append(a)
        out: dict[str, int] = {}

        def net(a: Account) -> int:
            d, c = totals.get(a.account_id, (0, 0))
            n = d - c + sum(net(ch) for ch in children[a.account_id])
            out[a.account_id] = n if a.type.normal_side is Side.DEBIT else -n
            return n

        for root in children[None]:
            net(root)
        return out


def _is_txid(s: str) -> bool:
    if len(s) != 64:
        return False
    try:
        int(s, 16)
    except ValueError:
        return False
    return True


def _account_from_row(row: sqlite3.Row) -> Account:
    return Account(
        code=row["code"],
        name=row["name"],
        type=AccountType(row["type"]),
        parent_id=row["parent_id"],
        is_l2=bool(row["is_l2"]),
        whole_sats_only=bool(row["whole_sats_only"]),
        is_placeholder=bool(row["is_placeholder"]),
        active=bool(row["active"]),
        account_id=row["account_id"],
    )


__all__ = ["Ledger", "LedgerError", "new_id"]
