"""Starter chart of accounts for a BTC-denominated business.

[GUESS] Codes and names are a sensible default built from the accounts the
spec mentions (on-chain wallet, LN channels, network fees, routing fees,
restricted/jointly controlled/contingent assets, FX). Edit freely: nothing
in the engine depends on these codes except the helper functions below.
"""
from __future__ import annotations

from .ledger import Ledger
from .models import Account, AccountType as T

# (code, name, type, parent_code, flags)
DEFAULT_CHART: list[tuple[str, str, T, str | None, dict]] = [
    ("1000", "Assets", T.ASSET, None, {"is_placeholder": True}),
    ("1100", "On-Chain Wallets", T.ASSET, "1000", {"is_placeholder": True}),
    ("1110", "On-Chain Wallet: Operating", T.ASSET, "1100", {"whole_sats_only": True}),
    ("1120", "On-Chain Wallet: Treasury", T.ASSET, "1100", {"whole_sats_only": True}),
    ("1200", "Lightning Channels", T.ASSET, "1000", {"is_placeholder": True, "is_l2": True}),
    ("1300", "Restricted Assets (Timelocked)", T.ASSET, "1000", {"whole_sats_only": True}),
    ("1400", "Jointly Controlled Assets (Multisig)", T.ASSET, "1000", {"whole_sats_only": True}),
    ("1500", "Contingent Assets (Pending HTLCs)", T.ASSET, "1000", {}),
    ("1600", "Fiat Accounts (Foreign Currency)", T.ASSET, "1000", {"is_placeholder": True}),
    ("1700", "Accounts Receivable", T.ASSET, "1000", {}),
    ("1800", "Fixed Assets", T.ASSET, "1000", {}),
    ("1890", "Accumulated Depreciation", T.ASSET, "1000", {}),
    ("2000", "Liabilities", T.LIABILITY, None, {"is_placeholder": True}),
    ("2100", "Accounts Payable", T.LIABILITY, "2000", {}),
    ("2200", "Contingent Liabilities (Pending HTLCs)", T.LIABILITY, "2000", {}),
    ("2300", "Taxes Payable", T.LIABILITY, "2000", {}),
    ("3000", "Equity", T.EQUITY, None, {"is_placeholder": True}),
    ("3100", "Owner Contributions", T.EQUITY, "3000", {}),
    ("3200", "Retained Earnings", T.EQUITY, "3000", {}),
    ("4000", "Revenue", T.REVENUE, None, {"is_placeholder": True}),
    ("4100", "Sales Revenue", T.REVENUE, "4000", {}),
    ("4200", "Revenue: Routing Fees", T.REVENUE, "4000", {}),
    ("4300", "Mining Revenue", T.REVENUE, "4000", {}),
    ("4900", "FX Gain/Loss (Fiat Revaluation)", T.REVENUE, "4000", {}),
    ("5000", "Expenses", T.EXPENSE, None, {"is_placeholder": True}),
    ("5100", "Cost of Goods Sold", T.EXPENSE, "5000", {}),
    ("5200", "Expense: Network Fees", T.EXPENSE, "5000", {}),
    ("5300", "Expense: Lightning Fees", T.EXPENSE, "5000", {}),
    ("5400", "Payroll", T.EXPENSE, "5000", {}),
    ("5500", "Rent and Utilities", T.EXPENSE, "5000", {}),
    ("5600", "Depreciation", T.EXPENSE, "5000", {}),
    ("5900", "Other Operating Expenses", T.EXPENSE, "5000", {}),
]


def seed_default_chart(ledger: Ledger) -> dict[str, Account]:
    """Create the default chart. Returns {code: Account}."""
    by_code: dict[str, Account] = {}
    for code, name, typ, parent_code, flags in DEFAULT_CHART:
        parent_id = by_code[parent_code].account_id if parent_code else None
        by_code[code] = ledger.add_account(
            Account(code=code, name=name, type=typ, parent_id=parent_id, **flags)
        )
    return by_code


def add_ln_channel_account(ledger: Ledger, peer_alias: str, channel_id: int) -> Account:
    """Create a Lightning channel sub-account under 1200 (spec: channels are
    sub-accounts). Code is 1200-<channel_id>."""
    parent = ledger.account_by_code("1200")
    return ledger.add_account(
        Account(
            code=f"1200-{channel_id}",
            name=f"LN Channel: {peer_alias}",
            type=T.ASSET,
            parent_id=parent.account_id,
            is_l2=True,
        )
    )
