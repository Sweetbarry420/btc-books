# BTC Books

Sat-native bitcoin accounting for a small business: 1 BTC is the unit of account, every amount is
an integer number of millisatoshis, and the books are double-entry.

**Use it in your browser:** the web version is served from `docs/` by GitHub Pages. It runs
entirely in your browser (the Python engine runs via Pyodide/WebAssembly). There is no server:
your wallets and books are saved in your own browser, and wallet sync goes straight from your
browser to mempool.space and blockstream.info. Download a backup now and then from
**Backup & data**.

| Folder | What it is |
|---|---|
| `btc-ledger/` | Core double-entry general ledger (SQLite, append-only, reversals, trial balance) |
| `lot-ledger/` | Cost-basis lots (FIFO/LIFO/HIFO/specific ID), Form 8949 report |
| `btcacct/` | Watch-only xpub/ypub/zpub import with local txid, merkle and proof-of-work checks |
| `btc-books-web/` | The app: pages, API, installed local version, and the browser builds |
| `docs/` | Built web version (from `python btc-books-web/browser/build.py hosted docs`) |

**Installed version** (works offline; can also sync from your own Electrum server or Bitcoin
Core node): see `btc-books-web/README.md`.

Not tax or legal advice. Have a CPA review your reports.
