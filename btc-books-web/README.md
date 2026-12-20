# BTC Books (local web app) v0.3

A browser app for the sat-native bitcoin books. It runs **on your own computer** (Windows, Mac or
Linux) and you use it in any browser. Your wallet keys and books never leave your machine. Nothing
to install except Python, and nothing to pay for.

It puts one screen on top of the three engines built earlier:

| Page | What you do there | Engine |
|---|---|---|
| Wallets & sync | Add a watch-only wallet (xpub/ypub/zpub), check its addresses, sync from the chain | `btcacct` |
| Transactions | On-chain journal, review flags, UTXOs, reorg alerts | `btcacct` |
| Categorize | Say what each unexplained receipt or payment was (sale, owner deposit, expense…) | `btc-ledger` |
| Ledger | Chart of accounts, journal entries, manual entries, reversals, trial balance | `btc-ledger` |
| Tax lots | Buys, sales, withdrawals, standing orders, lots, Form 8949 by year, CSV | `lot-ledger` |
| Backup & data | Where your data is, backup, restore, demo data, erase | all |

## How to run it

1. **Install Python 3.11 or newer** (free): https://www.python.org/downloads/
   On Windows, tick "Add python.exe to PATH" in the installer.
2. **Unzip** `btc-books-v0.3.zip` anywhere. Keep the four folders together.
3. **Start it:**
   * Windows: double-click `btc-books-web\start-windows.bat`
   * Mac: double-click `btc-books-web/start-mac.command` (the first time, right-click > Open)
   * Linux: run `btc-books-web/start-linux.sh`
   * Or from a terminal anywhere: `python run.py` inside `btc-books-web`
4. Your browser opens at `http://127.0.0.1:8765/`. Keep the small black window open while you
   work; close it (or press Ctrl+C) to stop.

Options: `python run.py --port 9000 --data D:\Books --no-browser`

## First steps

1. **Wallets & sync > Add a wallet.** Paste the account's public key (xpub, ypub or zpub) from your
   wallet app. Click **Check addresses** and compare the three addresses with the first receive
   addresses your wallet app shows. Only add it if they match.
2. **Sync.** "Public APIs" works with no node. The trade-off: mempool.space and blockstream.info
   see this wallet's addresses and your IP address. Every transaction is still verified on your
   computer. When you have your own node, switch the source to Electrum or Bitcoin Core; your books
   carry over.
3. **Categorize.** Each receipt or payment the importer can't explain waits in 1950 Suspense. Pick
   what it was. That posts a reclassifying entry; the original stays for the audit trail.
4. **Tax lots.** Add your wallets and exchange accounts, then record buys, sales and withdrawals
   (with USD amounts), or import a JSON event log. Download the Form 8949 CSV for your CPA.

## No-install browser version

`browser/` builds the same app to run entirely inside a web page: the Python engine runs in the
browser through Pyodide (Python compiled to WebAssembly), and `browser/bridge.js` answers the
pages' `/api` calls in place of the server. Build with `python browser/build.py`, which writes
`browser/dist/index.html` and `browser/dist/engine.json`. It is published as a private Claude
artifact. Differences from the installed app: it can't sync from the blockchain (the page isn't
allowed to contact other sites), so it offers demo data and restoring a backup zip instead; books
are saved to the viewer's private Claude storage (or this browser's storage if that is unavailable).

## Where your data lives

Outside the program folder, so upgrading never touches it:

* Windows: `%APPDATA%\BTCBooks`
* Mac: `~/Library/Application Support/BTCBooks`
* Linux: `~/.local/share/btcbooks`

Files: `onchain.sqlite` (wallets, imported transactions), `ledger.sqlite` (general ledger),
`lots.json` (cost-basis event log, with automatic copies in `backups/` before every change).
**Backup & data > Download a full backup** zips all of it. Back it up somewhere safe: the xpubs inside
reveal your wallet's full history to anyone who gets them.

## Security

* Listens only on 127.0.0.1, so other devices on your network can't reach it.
* Blocks other websites from talking to it: Host-header check (stops DNS rebinding) plus a random
  token per launch on every API call (stops cross-site requests).
* The page loads nothing from the internet (strict Content-Security-Policy).
* Refuses private keys (xprv/zprv). Bitcoin Core passwords are used for one sync and never saved.

## Adding hosting later

The browser talks to the app only through a JSON API under `/api`. To host it, the same API goes
behind real logins, HTTPS and a server database. Nothing in the pages has to change. That brings
customer-data security and compliance work, which is why the local version comes first.

## Tests

```
cd btc-books-web
python -m pytest tests        # 3 end-to-end tests over real HTTP
```
They start the server, add a wallet, sync from a simulated chain through a fake Electrum server,
categorize Suspense items, post and reverse entries, check the trial balance, and confirm the
Form 8949 CSV matches the lot-ledger example byte for byte. A headless-Chrome run of every page
showed no console errors.

## Known limits (v0.3)

* Tax lots and the on-chain import are not linked yet: lots need USD prices, which the chain doesn't
  have. On-chain spends go in as JSON events for now. Next step: pull a price per transaction and
  draft lot events from synced transactions automatically.
* No Lightning, multisig or fiat revaluation yet (same as the engines).
* Single user, single computer. Use the backup zip to move to another machine.
* Not yet run against live mainnet data from here (this build sandbox blocks the public APIs). The
  first real sync will be yours.
