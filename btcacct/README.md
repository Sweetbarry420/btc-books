# btcacct: watch-only on-chain import (v0.1)

First module of the sat-native accounting system in `Untitled document.pdf`. It reads an
account-level xpub/ypub/zpub (or a taproot xpub) through **your own Electrum server or Bitcoin
Core node**, waits for a set number of confirmations, and books each transaction as a
double-entry journal in BTC. txid and block height are stored on every entry as the audit
reference. Network fees are booked to **Expense: Network Fees** automatically.

No private keys, ever: `xprv` keys are refused. Pure Python 3.10+, no dependencies.

## Quick start

```bash
pip install .            # or run with: python -m btcacct.cli
btcacct add-wallet ops zpub6r...  --min-conf 6
#  -> prints the first receive address: compare it with your wallet app before going on
btcacct sync --public    # no node: free mempool.space API, cross-checked with blockstream.info
# later, with your own infrastructure:
btcacct sync --electrum ssl://your-node.local:50002      # Fulcrum / electrs / ElectrumX
# or
btcacct sync --core http://rpcuser:rpcpass@127.0.0.1:8332 # Bitcoin Core 25+
btcacct journal          # entries, grouped by txid
btcacct balances         # trial balance (default unit sats; --unit btc|msats)
btcacct utxos            # UTXO registry
btcacct journal --review # items that need a human
btcacct export entries.csv
```
Run `sync` on a schedule (cron). It is idempotent: a tx is posted once, keyed by txid.

## No node yet? Use `--public`
`--public` reads the chain from the free Esplora APIs at mempool.space, and checks every block
hash against blockstream.info as a second source. No account or API key is needed. You can also
pick sources yourself with `--esplora URL` (repeat it to cross-check).

**What you give up: privacy.** The API operators see every address in the wallet and the IP
address asking for them. They don't get the xpub, but because the addresses are queried
together they can link them as one owner and watch your future activity. That is the same
exposure as pasting each address into a block explorer. Ways to limit it:
* Use a wallet that holds business funds only, so personal coins aren't linked to it.
* Route through a VPN or an HTTPS proxy (set `HTTPS_PROXY`).
* Move to your own node (below). Your books carry over: entries already posted are kept, and
  the importer just continues from the new source.

**What you don't give up: correctness.** The API is never trusted on its word. Raw transactions
are hashed locally and must match their txid. Each one is proven into its block with a merkle
proof, and that block's header is checked for proof-of-work. Both providers must agree on every
block hash. In tests, a source that lies about a block is caught and the sync stops.

Limits: mempool.space doesn't publish its rate limit (it answers HTTP 429 when it is exceeded).
blockstream.info allows about 50 requests a second. The client spaces requests 0.25 s apart and
backs off on 429. Expect a first sync of a busy wallet to take minutes, not seconds.

## Upgrade path to your own node
1. **Free, on a computer you already have:** Bitcoin Core with `prune=550` uses about 9–11 GB of
   disk, versus about 742 GB (plan 1 TB+) for a full copy. The first sync takes a day or more.
   Then use `btcacct sync --core ...`. A pruned node's wallet can only rescan back to the
   oldest block it kept. So point it at a **new** business wallet created after the node
   finished syncing, or keep using `--public` for older wallets.
2. **Later, dedicated hardware:** an unpruned node running an Electrum server (Fulcrum or electrs)
   gives full history, full privacy, and the `--electrum` option.

## Posting rules

| Chain event | Entries |
|---|---|
| Receive (no inputs are ours) | Dr Wallet / Cr Suspense |
| Coinbase to our address | Dr Wallet / Cr Revenue: Mining |
| Payment (all inputs ours) | Dr Suspense / Cr Wallet (amount sent) + Dr Network Fees / Cr Wallet (fee) |
| Self transfer (change only) | Dr Network Fees / Cr Wallet |
| Between two imported wallets | Dr Wallet B / Cr Wallet A + Dr Network Fees / Cr Wallet A |
| Some inputs not ours (coinjoin, payjoin) | Net change vs Suspense, flagged **REVIEW** (our share of the fee can't be read from the chain) |
| OP_RETURN outputs | Not an asset; noted on the journal for audit |

fee = sum of inputs − sum of outputs. Entries keep the spec's shape (one debit account, one
credit account, positive amount); a *journal* groups the entries of one txid, which fixes the
spec's "one tx can't hold payment + fee" gap without changing the Entry record.

## Trust and verification
* **Electrum:** every tx's txid is recomputed from raw bytes, and its inclusion is proven with a
  merkle branch against the block header, whose proof-of-work is checked. The header chain is
  not validated back to genesis, so point it at **your own** server (a public server also
  learns all your addresses).
* **Bitcoin Core:** a watch-only descriptor wallet `btcacct-<name>` is created on your node and
  the receive/change descriptors are imported. Set `--birthday YYYY-MM-DD` on `add-wallet` to
  avoid a rescan from genesis.
* **Reorgs:** if a posted tx later shows a different height (or disappears), an alert is raised
  (`btcacct alerts`). Nothing is auto-reversed.
* Invariant tested on every run of the suite: each wallet's GL balance equals the sum of its
  unspent UTXOs, and total debits equal total credits.

## Feeding the core ledger (btc-ledger)
`btcacct.to_btcledger.push(store, ledger)` copies each posted txid into the `btcledger` engine
(sibling folder `btc-ledger/`) as one multi-line Entry, mapping fees to 5200 and mining to 4300,
and creating wallet (11xx) and Suspense (1950) accounts as needed. Re-running skips txids already
there. Tested: the result passes btcledger's trial balance and accounting-equation checks.

## Storage
SQLite. Amounts are INTEGER millisatoshis = exactly the spec's decimal(18,11) BTC.
Balances are computed from entries, never stored, so they can't drift.

## Guesses made in v0.1 (change if wrong)
1. Unexplained receipts and payments go to **Suspense: Unclassified On-Chain** until someone
   says what they were. The spec's channel table posts straight to Revenue/Expense; the chain
   alone can't tell a sale from an owner deposit.
2. Default confirmation depth **6**, per wallet (`--min-conf`). A tx touching several wallets
   uses the highest.
3. Gap limit **20** (BIP44 standard).
4. Single-sig only (p2pkh, p2sh-p2wpkh, p2wpkh, p2tr key-path). Multisig and timelocked
   scripts (spec "jointly controlled" / "restricted" classes) come next.
5. No fiat values yet: lots, cost basis and FX rates belong to the lot-ledger module.

## Tests
`python -m pytest` runs 19 tests: official BIP32/49/84/86/173/350 vectors, and end-to-end runs
against a simulated chain (real serialization, merkle trees, PoW) served by a fake Electrum
server over TCP, a fake Esplora HTTP API (including a lying provider) and a fake Core RPC, plus the hand-off into btcledger. Not yet run against live mainnet data: the build sandbox blocks mempool.space and blockstream.info, so the first real run is yours (see the README steps).
