"""SQLite storage: chart of accounts, journals/entries, wallets, addresses, UTXO registry.

Amounts are stored as INTEGER millisatoshis. That is exactly the spec's decimal(18,11) BTC
(1 msat = 10^-11 BTC) without floating point or decimal-type quirks.
Account balances are computed from entries, never stored, so they cannot drift.
"""
import sqlite3
import time
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  account_id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL,
  type TEXT NOT NULL CHECK (type IN ('asset','liability','equity','revenue','expense')),
  parent TEXT REFERENCES accounts(account_id), is_l2 INTEGER NOT NULL DEFAULT 0, system_key TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS wallets (
  wallet_id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, xpub TEXT NOT NULL, script_type TEXT NOT NULL,
  network TEXT NOT NULL, account_id TEXT NOT NULL REFERENCES accounts(account_id),
  min_conf INTEGER NOT NULL, gap_limit INTEGER NOT NULL, birthday INTEGER, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS addresses (
  wallet_id TEXT NOT NULL REFERENCES wallets(wallet_id), chain INTEGER NOT NULL, idx INTEGER NOT NULL,
  script_hex TEXT NOT NULL, address TEXT, used INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (wallet_id, chain, idx)
);
CREATE INDEX IF NOT EXISTS addresses_script ON addresses(script_hex);
CREATE TABLE IF NOT EXISTS journals (
  journal_id TEXT PRIMARY KEY, reference TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
  block_height INTEGER, block_hash TEXT, block_time INTEGER, verified TEXT,
  fee_sat INTEGER, needs_review INTEGER NOT NULL DEFAULT 0, note TEXT, posted_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
  entry_id TEXT PRIMARY KEY, journal_id TEXT NOT NULL REFERENCES journals(journal_id),
  timestamp INTEGER, timestamp_kind TEXT NOT NULL, reference TEXT NOT NULL,
  debit_account TEXT NOT NULL REFERENCES accounts(account_id),
  credit_account TEXT NOT NULL REFERENCES accounts(account_id),
  amount_msat INTEGER NOT NULL CHECK (amount_msat > 0), memo TEXT
);
CREATE INDEX IF NOT EXISTS entries_journal ON entries(journal_id);
CREATE TABLE IF NOT EXISTS utxos (
  txid TEXT NOT NULL, vout INTEGER NOT NULL, wallet_id TEXT NOT NULL REFERENCES wallets(wallet_id),
  value_sat INTEGER NOT NULL, script_type TEXT NOT NULL, script_hex TEXT NOT NULL, address TEXT,
  block_height INTEGER NOT NULL, status TEXT NOT NULL CHECK (status IN ('confirmed','spent')),
  spent_txid TEXT, restricted_until INTEGER, joint_with TEXT,
  PRIMARY KEY (txid, vout)
);
CREATE TABLE IF NOT EXISTS chain_seen (
  txid TEXT PRIMARY KEY, height INTEGER, block_hash TEXT, last_checked INTEGER
);
CREATE TABLE IF NOT EXISTS alerts (
  alert_id INTEGER PRIMARY KEY AUTOINCREMENT, created_at INTEGER NOT NULL, kind TEXT NOT NULL,
  reference TEXT, message TEXT NOT NULL, resolved INTEGER NOT NULL DEFAULT 0
);
"""

# Accounts the importer posts to. Names are editable; system_key is what code looks up.
SYSTEM_ACCOUNTS = {
    "network_fees": ("Expense: Network Fees", "expense"),
    "suspense": ("Suspense: Unclassified On-Chain", "asset"),
    "mining_revenue": ("Revenue: Mining", "revenue"),
}


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        for key, (name, typ) in SYSTEM_ACCOUNTS.items():
            if not self.db.execute("SELECT 1 FROM accounts WHERE system_key=?", (key,)).fetchone():
                self.db.execute("INSERT INTO accounts VALUES (?,?,?,?,?,?)",
                                (str(uuid.uuid4()), name, typ, None, 0, key))
        self.db.commit()

    # --- accounts ---
    def system_account(self, key):
        return self.db.execute("SELECT account_id FROM accounts WHERE system_key=?", (key,)).fetchone()[0]

    def add_account(self, name, typ, parent=None, is_l2=False):
        aid = str(uuid.uuid4())
        self.db.execute("INSERT INTO accounts VALUES (?,?,?,?,?,NULL)", (aid, name, typ, parent, int(is_l2)))
        return aid

    def balances(self):
        return self.db.execute("""
          SELECT a.name, a.type,
            COALESCE((SELECT SUM(amount_msat) FROM entries WHERE debit_account=a.account_id),0) -
            COALESCE((SELECT SUM(amount_msat) FROM entries WHERE credit_account=a.account_id),0) AS net_debit_msat
          FROM accounts a ORDER BY a.type, a.name""").fetchall()

    # --- wallets & addresses ---
    def add_wallet(self, name, xpub, script_type, network, min_conf, gap_limit, birthday):
        acct = self.add_account(f"On-Chain Wallet: {name}", "asset")
        wid = str(uuid.uuid4())
        self.db.execute("INSERT INTO wallets VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (wid, name, xpub, script_type, network, acct, min_conf, gap_limit, birthday,
                         int(time.time())))
        self.db.commit()
        return wid

    def wallets(self):
        return self.db.execute("SELECT * FROM wallets ORDER BY name").fetchall()

    def wallet(self, name):
        return self.db.execute("SELECT * FROM wallets WHERE name=?", (name,)).fetchone()

    def addresses(self, wallet_id):
        return self.db.execute("SELECT * FROM addresses WHERE wallet_id=? ORDER BY chain, idx",
                               (wallet_id,)).fetchall()

    def save_address(self, wallet_id, chain, idx, script, address):
        self.db.execute("INSERT OR IGNORE INTO addresses VALUES (?,?,?,?,?,0)",
                        (wallet_id, chain, idx, script.hex(), address))

    def mark_used(self, wallet_id, chain, idx):
        self.db.execute("UPDATE addresses SET used=1 WHERE wallet_id=? AND chain=? AND idx=?",
                        (wallet_id, chain, idx))

    # --- journals ---
    def is_posted(self, txid):
        return self.db.execute("SELECT 1 FROM journals WHERE reference=?", (txid,)).fetchone() is not None

    def alert(self, kind, reference, message):
        exists = self.db.execute("SELECT 1 FROM alerts WHERE kind=? AND reference=? AND resolved=0",
                                 (kind, reference)).fetchone()
        if not exists:
            self.db.execute("INSERT INTO alerts (created_at, kind, reference, message) VALUES (?,?,?,?)",
                            (int(time.time()), kind, reference, message))

    def commit(self):
        self.db.commit()
