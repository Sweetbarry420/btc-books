# satledger: cost-basis lot ledger (v0.1)

This is the lot ledger from the *Sat-Native Bitcoin Accounting Software* spec. It keeps cost
basis per lot, separate from UTXOs, matches lots by FIFO, LIFO, HIFO or specific ID, handles
change outputs and fees, and writes a US gain/loss report laid out like Form 8949.

It is plain Python 3.11+ with no dependencies. Tests: `python -m pytest` (24 tests).

```
python -m satledger examples/sample_events.json --year 2025 \
    --out form8949.csv --lots lots.csv --mapping mapping.csv
```

## How it works

| Spec item | Where it lives | Notes |
|---|---|---|
| `Lot` | `models.Lot` | Adds `remaining_msat` and `remaining_basis`, so partial use is exact |
| `Lot_UTXO_Mapping` | `LedgerState.mapping` (container → lot → msat) | A "container" is a UTXO, an exchange account or (later) an LN channel |
| FIFO / LIFO / HIFO / specific ID | `LotLedger._select` | HIFO sorts by highest USD cost per BTC |
| Change outputs | `LotLedger._rebalance` | Change inherits the lots left on the inputs |
| Fees | `spend_tx`, `sell`, `withdraw` | See "Fees" below |
| Gain/loss report | `report.py` | Form 8949 columns (a) to (h), boxes G to L |

**Amounts** are integer millisatoshis everywhere (1 BTC = 10^11 msat), so there is no floating
point. USD is `Decimal`, rounded to cents. When a lot is used up, its last piece takes all of the
basis that's left, so the pieces always add up to the lot's cost. Proceeds are split across lot
pieces with a largest-remainder rule, so they add up to the exact cent.

**The event log is the source of truth.** The ledger state is rebuilt by replaying events in
order (`events.py`), so the same input always gives the same books. Each event is all-or-nothing:
a bad event changes nothing. `check_invariants()` proves two things on every load: each
container's lots add up to its value, and each lot's pieces add up to what's left of it.

### Lots vs UTXOs (the key design choice)

The spec says "coin selection is not an accounting event." Since Jan 1, 2025, US rules let you
identify **any units in the same wallet**, whichever UTXO actually moved
([Treas. Reg. 1.1012-1(j)](https://www.law.cornell.edu/cfr/text/26/1.1012-1)). So by default
(`id_scope="wallet"`), the method picks lots from the whole wallet.

If a chosen lot sits on a UTXO that wasn't spent, the mapping **swaps**: that UTXO gives up the
chosen lot and takes an equal amount of the spent inputs' lots. Totals never change.
`id_scope="inputs"` is the stricter reading of the spec, where only lots on the spent inputs can
be used.

### Fees (per [Treas. Reg. 1.1001-7](https://www.law.cornell.edu/cfr/text/26/1.1001-7) and [IRS FAQ 81](https://www.irs.gov/individuals/international-taxpayers/frequently-asked-questions-on-digital-asset-transactions))

* **Buying:** fees are added to basis.
* **Paying someone on-chain:** the payment units and the fee units are both disposed of.
  Proceeds equal the value of what the payee got, so the fee reduces the gain.
* **Moving coins to yourself or consolidating:** only the fee units are disposed of, at market
  value. That's a small gain or loss on every such transaction, with no de minimis exemption.
* **Exchange sale fee in USD:** reduces proceeds.
* **Exchange withdrawal fee withheld in BTC:** those units are disposed of.

### Identification timing

A per-transaction choice (a method, or specific lots) counts only if it was recorded **no later
than** the transaction (`identified_at`). If none is given, the choice is treated as made at the
transaction time. A late choice is ignored and logged as a warning, and the wallet's standing
order applies instead. A standing order covers only disposals after its `effective_from`. With
nothing recorded, the default is FIFO (earliest acquired), per wallet.

### Report

Each lot piece is one Form 8949 row. Column (a) reads "0.02901200 BTC". The boxes follow the
[2025 Form 8949 instructions](https://www.irs.gov/instructions/i8949):

* Short-term: G (Form 1099-DA, basis reported), H (Form 1099-DA, basis not reported) or
  I (no Form 1099-DA, which is the case for self-custody wallets).
* Long-term: J, K or L, matching G, H and I.

Long-term means sold *after* the one-year anniversary of acquisition. Dates use the taxpayer's
local date (default America/Chicago).

## Guesses I made (please confirm or correct)

1. **Wallet-wide identification is the default** instead of the spec's "change inherits from
   inputs." Both are built; the setting is `id_scope`.
2. **Transfers between your own wallets use the same method as disposals.** With HIFO, moving
   coins to your hot wallet sends your highest-basis lots there. That is a real tax-planning
   lever, and the IRS rules say identification covers transfers too.
3. **When a tx both pays and transfers, the payment picks its lots first** and the transfer
   picks from what's left.
4. **Proceeds for paying a vendor** = the invoice's USD amount (`proceeds_usd`) when you have
   it, otherwise the BTC paid × the payment service's rate.
5. **Tax dates use America/Chicago time.**
6. **Income lots** (mined, received, earned, fee refunds) get basis = USD market value at
   receipt. Recognizing that income belongs to the GL, not this module.
7. **Gifts and inherited coins** (carryover or stepped-up basis) and **wash-sale rules** are not
   handled. Crypto isn't under wash-sale rules today.

## Open question that only a CPA or the IRS can settle

For **self-custody** wallets, the rule says you identify units "in your books and records" by the
date and time of the sale. A HIFO or LIFO standing order recorded in this software beforehand
very likely meets that, but the rule's standing-order wording is written for brokers. The safe
design is to record the specific lots when the transaction is **built**, before it's broadcast,
not when it confirms. That needs a hook in the wallet or signing step. Until then, FIFO is the
safe default for self-custody.

## Not built yet

* A database. This version keeps everything in memory, with a linear scan for the swap step.
  That's fine for tens of thousands of lots. Millions of transactions need Postgres or SQLite and
  a lot-to-container index.
* Lightning channels as containers. The `ln:` container kind is reserved, and msat precision is
  already supported.
* The link to the BTC general ledger. Disposals and income should post GL entries.
* Pulling transactions from a node, and Rev. Proc. 2024-28 opening-balance import tooling. For
  now, opening lots go in as `origin: "opening"`.

## Files

```
satledger/units.py    msat/BTC/sats parsing, USD rounding, exact cent splitting
satledger/models.py   Lot, Container, Wallet, Disposal, Output
satledger/ledger.py   the engine: acquire, spend_tx, sell, withdraw, selection, mapping swap
satledger/report.py   Form 8949-style rows, holding period, CSV, summary
satledger/events.py   JSON event log -> ledger
examples/             a sample year (exchange buys, withdrawal, transfer, vendor payment, sale)
tests/                24 tests
```
