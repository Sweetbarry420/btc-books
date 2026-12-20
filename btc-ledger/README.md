# btcledger v0.1: core ledger engine

Sat-native double-entry general ledger. 1 BTC is the unit of account. Every
amount is stored as an **integer number of millisatoshis** (no floats, no
rounding). Python 3.11+, standard library only, SQLite storage.

## Run the tests

```
cd btc-ledger
python3 -m unittest discover -s tests -t . -v
```

## What's in it

| File | What it does |
|---|---|
| `btcledger/units.py` | BTC / sat / msat conversion and exact parsing; display in BTC, sats or msats with a configurable symbol (default "324 sats") |
| `btcledger/models.py` | Account, Entry (header + lines), Line, TrialBalance |
| `btcledger/ledger.py` | SQLite ledger: add accounts, validate and post entries, reversals, balances (with sub-account rollup and as-of date), trial balance |
| `btcledger/chart.py` | Starter chart of accounts and Lightning channel sub-accounts |
| `btcledger/reports.py` | Plain-text trial balance |

## Rules the engine enforces

- Every entry has 2+ lines, and debits equal credits to the msat.
- Amounts are positive integers in msat; the side (debit/credit) carries direction.
- No posting to group (placeholder) accounts or closed accounts.
- On-chain wallet accounts only accept whole sats (the chain has no msats).
- On-chain entries need a valid 64-hex txid and a block height; a txid can only be posted once.
- Posted entries cannot be edited or deleted (enforced by database triggers). Fix mistakes with `ledger.reverse(...)`.
- Trial balance checks debits = credits and Assets = Liabilities + Equity + Revenue − Expenses.

## Fixes to the spec

1. **Satoshi size.** Spec says 1 sat = 10⁻¹¹ BTC. Correct: 1 sat = 10⁻⁸ BTC; 10⁻¹¹ BTC is a millisat.
2. **Entry shape.** Spec's Entry has one debit account, one credit account and one amount, so it can't record a payment plus its network fee. Here an Entry is a header with any number of balanced lines.
3. **Exchange-rate example.** Spec says the vendor rate was "3,512,000,000 sats/USD". Paying 0.00002847 BTC for $100 actually means **28.47 sats per USD** (about $3.51M per BTC).
4. **Column size.** `decimal(18,11)` leaves only 7 digits before the decimal point, so it tops out at 9,999,999.99999999999 BTC, under the 21M supply. This engine stores BIGINT msat instead (21M BTC = 2.1×10¹⁸ msat, fits in 64 bits). If a NUMERIC column is ever needed, use `decimal(19,11)` or wider.

## Guesses (marked `[GUESS]` in the code)

- On-chain wallet, timelocked and multisig accounts are whole-sats-only; Lightning, revenue and expense accounts can hold msats.
- Group accounts (Assets, Lightning Channels, ...) can't be posted to directly.
- Every entry keeps a unix timestamp for reporting; on-chain entries also keep block height (spec says one or the other).
- One txid = one entry.
- Sub-sat amounts in sats display show decimals ("1,234.567 sats") rather than being hidden.
- The starter chart of accounts codes and names.
- Dust msats left in a Lightning channel at close are expensed (see the Lightning test). Needs an accountant's call.

## Not built yet

Lot ledger and cost basis (FIFO/LIFO/HIFO/specific ID), UTXO registry, fiat subledger and period-end revaluation, node integrations (Bitcoin Core, LND, Core Lightning), period close, financial statements, UI.
