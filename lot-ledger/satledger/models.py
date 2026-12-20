"""Data model for the cost-basis lot ledger.

Maps to the spec's Lot and Lot_UTXO_Mapping, with these additions (each marked
in the README):
  * Container: anything that holds bitcoin for one wallet. A UTXO is one kind;
    a custodial exchange account or a Lightning channel are others. The spec's
    Lot_UTXO_Mapping becomes a Lot-to-Container mapping so the same rules work
    for exchanges and Lightning later.
  * Wallet: since 1 Jan 2025 US basis is tracked wallet by wallet
    (Treas. Reg. 1.1012-1(j)), so every container belongs to one wallet.
  * remaining_qty / remaining_basis on Lot, so partial consumption is exact.
  * Disposal: one row per lot piece that left the books in a taxable event.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum


class Method(str, Enum):
    FIFO = "fifo"
    LIFO = "lifo"
    HIFO = "hifo"
    SPECIFIC = "specific"


class Origin(str, Enum):
    PURCHASED = "purchased"
    MINED = "mined"
    RECEIVED = "received"        # payment received for goods/services
    EARNED = "earned"            # wages, rewards, routing fees
    FEE_REFUND = "fee_refund"
    OPENING = "opening"          # opening balance carried in (e.g. Rev. Proc. 2024-28 allocation)


class Custody(str, Enum):
    SELF = "self"                # unhosted wallet: you identify lots in your own books
    BROKER = "broker"            # exchange/custodian that issues Form 1099-DA


class Report1099DA(str, Enum):
    NONE = "none"                          # no 1099-DA -> Form 8949 box I / L
    BASIS_NOT_REPORTED = "basis_not_reported"  # box H / K
    BASIS_REPORTED = "basis_reported"      # box G / J


@dataclass
class Wallet:
    wallet_id: str
    name: str
    custody: Custody = Custody.SELF
    form_1099da: Report1099DA = Report1099DA.NONE


@dataclass
class Container:
    container_id: str            # "utxo:<txid>:<vout>" or "acct:<name>" or "ln:<channel_id>"
    wallet_id: str
    kind: str                    # utxo | account | ln_channel
    value_msat: int = 0
    spent: bool = False
    spent_by: str | None = None
    script_type: str | None = None


@dataclass
class Lot:
    lot_id: str
    origin: Origin
    origin_ref: str              # txid, invoice id, block height
    origin_date: datetime        # acquisition time; sets holding period
    quantity_msat: int           # original quantity
    cost_usd: Decimal            # original basis incl. acquisition fees
    purpose: str = "treasury"
    remaining_msat: int = 0
    remaining_basis: Decimal = Decimal("0")
    note: str = ""

    def __post_init__(self):
        if self.remaining_msat == 0 and self.remaining_basis == 0:
            self.remaining_msat = self.quantity_msat
            self.remaining_basis = self.cost_usd

    @property
    def status(self) -> str:
        if self.remaining_msat == self.quantity_msat:
            return "active"
        if self.remaining_msat == 0:
            return "fully_consumed"
        return "partially_consumed"

    @property
    def unit_cost(self) -> Decimal:
        """USD per BTC of what's left."""
        if self.remaining_msat == 0:
            return Decimal(0)
        return self.remaining_basis * 10**11 / self.remaining_msat


@dataclass
class Disposal:
    """One lot piece leaving the books in a taxable event."""
    event_ref: str               # txid or trade id
    event_time: datetime
    wallet_id: str
    lot_id: str
    qty_msat: int
    acquired: datetime
    basis_usd: Decimal
    proceeds_usd: Decimal
    kind: str                    # payment | sale | fee
    method_used: Method
    note: str = ""

    @property
    def gain_usd(self) -> Decimal:
        return self.proceeds_usd - self.basis_usd


@dataclass
class Output:
    """A transaction output from the spending wallet's point of view."""
    vout: int
    value_msat: int
    kind: str                    # external | change | transfer | burn
    to_wallet: str | None = None # for transfer: the receiving wallet (yours)
    to_container: str | None = None  # override, e.g. "acct:kraken" for a deposit


@dataclass
class Warning:
    event_ref: str
    message: str


@dataclass
class LedgerState:
    wallets: dict[str, Wallet] = field(default_factory=dict)
    containers: dict[str, Container] = field(default_factory=dict)
    lots: dict[str, Lot] = field(default_factory=dict)
    # container_id -> {lot_id: msat}; the spec's Lot_UTXO_Mapping
    mapping: dict[str, dict[str, int]] = field(default_factory=dict)
    disposals: list[Disposal] = field(default_factory=list)
    warnings: list[Warning] = field(default_factory=list)
    # wallet_id -> list of (effective_from, Method): standing orders
    standing_orders: dict[str, list[tuple[datetime, Method]]] = field(default_factory=dict)
