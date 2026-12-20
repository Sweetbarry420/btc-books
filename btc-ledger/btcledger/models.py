"""Plain data types for the general ledger.

Spec fix: the source document models an Entry as one debit account, one
credit account and one amount. That cannot hold a real Bitcoin payment,
which is usually at least three lines (expense, network fee, wallet). Here
an Entry is a header with two or more Lines, and the Lines must balance.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum


class AccountType(str, Enum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    REVENUE = "revenue"
    EXPENSE = "expense"

    @property
    def normal_side(self) -> "Side":
        if self in (AccountType.ASSET, AccountType.EXPENSE):
            return Side.DEBIT
        return Side.CREDIT


class Side(str, Enum):
    DEBIT = "D"
    CREDIT = "C"


class ReferenceKind(str, Enum):
    """What the entry's audit reference points at (spec: Entry.reference)."""

    TXID = "txid"              # on-chain transaction id
    HTLC = "htlc"              # channel_id:htlc_id
    INVOICE = "invoice"        # Lightning or business invoice id
    MANUAL = "manual"          # journal entry typed by a person
    REVERSAL = "reversal"      # value = entry_id being reversed


def new_id() -> str:
    return str(uuid.uuid4())


@dataclass
class Account:
    code: str                       # human chart-of-accounts number, e.g. "1010"
    name: str
    type: AccountType
    parent_id: str | None = None
    is_l2: bool = False             # Lightning sub-account (spec field)
    # [GUESS] Accounts that mirror on-chain UTXOs can only move in whole
    # sats, because the chain has no msats. Lightning, revenue and expense
    # accounts can carry msats.
    whole_sats_only: bool = False
    # [GUESS] Placeholder (group) accounts only roll up children and
    # cannot be posted to directly. Standard practice in most GL software.
    is_placeholder: bool = False
    active: bool = True
    account_id: str = field(default_factory=new_id)


@dataclass
class Line:
    account_id: str
    side: Side
    amount_msat: int                # always > 0; side carries direction
    memo: str = ""

    @classmethod
    def debit(cls, account_id: str, amount_msat: int, memo: str = "") -> "Line":
        return cls(account_id, Side.DEBIT, amount_msat, memo)

    @classmethod
    def credit(cls, account_id: str, amount_msat: int, memo: str = "") -> "Line":
        return cls(account_id, Side.CREDIT, amount_msat, memo)


@dataclass
class Entry:
    lines: list[Line]
    occurred_at: int                # unix seconds; drives periods and reports
    reference_kind: ReferenceKind = ReferenceKind.MANUAL
    reference: str = ""
    memo: str = ""
    # [GUESS] The spec stores block_height OR unix time. Reports need a
    # date for every entry, so we always keep unix time and add the block
    # height for on-chain entries (txid + block_height = audit reference).
    block_height: int | None = None
    reverses_entry_id: str | None = None
    entry_id: str = field(default_factory=new_id)
    posted_seq: int | None = None   # set by the ledger on posting


@dataclass(frozen=True)
class TrialBalanceRow:
    account: Account
    debit_msat: int                 # total debits posted to the account
    credit_msat: int                # total credits posted to the account

    @property
    def net_debit_msat(self) -> int:
        return self.debit_msat - self.credit_msat

    @property
    def balance_msat(self) -> int:
        """Balance in the account's normal direction (positive = normal)."""
        if self.account.type.normal_side is Side.DEBIT:
            return self.net_debit_msat
        return -self.net_debit_msat


@dataclass(frozen=True)
class TrialBalance:
    rows: list[TrialBalanceRow]
    as_of: int | None

    @property
    def total_debit_balances_msat(self) -> int:
        return sum(r.net_debit_msat for r in self.rows if r.net_debit_msat > 0)

    @property
    def total_credit_balances_msat(self) -> int:
        return sum(-r.net_debit_msat for r in self.rows if r.net_debit_msat < 0)

    @property
    def is_balanced(self) -> bool:
        return self.total_debit_balances_msat == self.total_credit_balances_msat

    def total_for(self, account_type: AccountType) -> int:
        return sum(r.balance_msat for r in self.rows if r.account.type is account_type)

    @property
    def equation_holds(self) -> bool:
        """Assets = Liabilities + Equity + (Revenue - Expenses)."""
        t = self.total_for
        return t(AccountType.ASSET) == (
            t(AccountType.LIABILITY)
            + t(AccountType.EQUITY)
            + t(AccountType.REVENUE)
            - t(AccountType.EXPENSE)
        )
