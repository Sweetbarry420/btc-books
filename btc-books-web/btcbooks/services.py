"""Application layer: everything the web pages can do, on top of the three engines.

Data lives in one folder (see paths.default_data_dir):
  onchain.sqlite   btcacct: wallets (xpubs), addresses, UTXOs, on-chain journals
  ledger.sqlite    btcledger: chart of accounts and the general ledger
  lots.json        satledger: cost-basis event log (the source of truth for lots)
  settings.json    display preferences and last sync source (never passwords)

Every request opens its own SQLite connections and closes them, so the
threaded web server never shares a connection between threads. Writes are
serialized with one lock; SQLite WAL mode lets pages read while a sync writes.

Amounts leave this module as strings of integer msat, so the browser never
rounds them (a JS number loses precision above ~90,000 BTC in msat).
"""
from __future__ import annotations

import copy
import csv
import io
import json
import os
import shutil
import sqlite3
import threading
import time
import traceback
import urllib.parse
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from btcledger.chart import seed_default_chart
from btcledger.ledger import Ledger, LedgerError
from btcledger.models import Account, AccountType, Entry, Line, ReferenceKind, Side
from btcledger.units import AmountError, to_msat

from btcacct.importer import sync as chain_sync
from btcacct.keys import SCRIPT_TYPES, AccountDeriver
from btcacct.store import Store
from btcacct.to_btcledger import push as push_to_gl

from satledger import events as lot_events
from satledger.report import build_rows, to_csv, totals
from satledger.tzfallback import get_tz
from satledger.units import fmt_btc

VERSION = "0.3.0"
TZ = "America/Chicago"
SUSPENSE_CODE = "1950"
EMPTY_LOTS = {"settings": {"id_scope": "wallet"}, "wallets": [], "standing_orders": [], "events": []}


class UserError(ValueError):
    """Something the person typed is wrong. Shown to them as is."""


def _s(msat: int | None) -> str:
    return str(int(msat or 0))


def _local_ts(day: str, hour: int = 12) -> int:
    """'YYYY-MM-DD' -> unix seconds at `hour`:00 Twin Cities time."""
    try:
        d = date.fromisoformat(day)
    except (TypeError, ValueError):
        raise UserError("date must be YYYY-MM-DD")
    return int(datetime(d.year, d.month, d.day, hour, tzinfo=get_tz(TZ)).timestamp())


def _iso_local(ts: int | None) -> str:
    if ts is None:
        return ""
    return datetime.fromtimestamp(ts, timezone.utc).astimezone(get_tz(TZ)).strftime("%Y-%m-%d %H:%M")


def _with_tz(s: str | None) -> str | None:
    """Datetime from a browser field ('2025-03-10T14:00') -> ISO with the
    Twin Cities offset. Values that already carry an offset are kept."""
    if not s:
        return None
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise UserError(f"not a date and time: {s}")
    if t.tzinfo is None:
        # zoneinfo picks the right offset for the wall time; the fallback is close enough
        t = t.replace(tzinfo=get_tz(TZ))
        t = datetime.fromtimestamp(t.timestamp(), timezone.utc).astimezone(get_tz(TZ))
    return t.isoformat()


def _redact(url: str) -> str:
    """Drop user:password from a URL before showing or saving it."""
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return "(hidden)"
    if p.username or p.password:
        host = p.hostname or ""
        if p.port:
            host += f":{p.port}"
        return urllib.parse.urlunsplit((p.scheme, host, p.path, p.query, p.fragment))
    return url


class Books:
    def __init__(self, data_dir: str | Path, mode: str = "server"):
        """mode "server": the local app (threads, WAL, live sync).
        mode "browser": running inside the page via Pyodide (no threads, no network).
        mode "hosted": the web version on a static site (Pyodide in a worker; Esplora sync only)."""
        self.mode = mode
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.onchain_path = self.dir / "onchain.sqlite"
        self.ledger_path = self.dir / "ledger.sqlite"
        self.lots_path = self.dir / "lots.json"
        self.settings_path = self.dir / "settings.json"
        self.lock = threading.RLock()
        self.job: dict = {"state": "idle", "log": []}
        self._job_thread: threading.Thread | None = None

        wal = "WAL" if mode == "server" else "DELETE"   # WAL needs shared memory a browser lacks
        with self.store() as st:
            st.db.execute(f"PRAGMA journal_mode={wal}")
        with self.ledger() as lg:
            lg.db.execute(f"PRAGMA journal_mode={wal}")
            if not lg.accounts():
                seed_default_chart(lg)
                lg.add_account(Account(code=SUSPENSE_CODE, name="Suspense: Unclassified On-Chain",
                                       type=AccountType.ASSET,
                                       parent_id=lg.account_by_code("1000").account_id))
        if not self.lots_path.exists():
            self._write_json(self.lots_path, EMPTY_LOTS)
        if not self.settings_path.exists():
            self._write_json(self.settings_path, {"unit": "sats"})

    # ------------------------------------------------------------ plumbing
    @contextmanager
    def store(self):
        st = Store(str(self.onchain_path))
        st.db.execute("PRAGMA busy_timeout=15000")
        try:
            yield st
        finally:
            st.db.close()

    @contextmanager
    def ledger(self):
        lg = Ledger(str(self.ledger_path))
        lg.db.execute("PRAGMA busy_timeout=15000")
        try:
            yield lg
        finally:
            lg.close()

    @staticmethod
    def _write_json(path: Path, data) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)

    def _read_json(self, path: Path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    # ------------------------------------------------------------ settings
    def settings(self) -> dict:
        return self._read_json(self.settings_path)

    def update_settings(self, data: dict) -> dict:
        with self.lock:
            s = self.settings()
            if "unit" in data:
                if data["unit"] not in ("sats", "btc", "msats"):
                    raise UserError("unit must be sats, btc or msats")
                s["unit"] = data["unit"]
            self._write_json(self.settings_path, s)
            return s

    def status(self) -> dict:
        return {"version": VERSION, "data_dir": str(self.dir), "mode": self.mode, "settings": self.settings(),
                "timezone": TZ, "job": self.job_status()}

    # ----------------------------------------------------------- dashboard
    def dashboard(self) -> dict:
        with self.ledger() as lg:
            tb = lg.trial_balance()
            roll = lg.rollup()
            accts = lg.accounts()
            by_code = {a.code: a for a in accts}
            onchain_parent = by_code.get("1100")
            used = {r[0] for r in lg.db.execute("SELECT DISTINCT account_id FROM lines")}
            wallets = [{"code": a.code, "name": a.name, "msat": _s(roll.get(a.account_id))}
                       for a in accts if onchain_parent and a.parent_id == onchain_parent.account_id
                       and a.account_id in used]
            types = {t.value: _s(tb.total_for(t)) for t in AccountType}
            susp = by_code.get(SUSPENSE_CODE)
            out = {
                "wallets": wallets,
                "totals": types,
                "suspense_msat": _s(roll.get(susp.account_id) if susp else 0),
                "suspense_open": len(self._suspense_items(lg)),
                "balanced": tb.is_balanced,
                "equation_holds": tb.equation_holds,
                "entry_count": lg.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0],
            }
        with self.store() as st:
            out["review_count"] = st.db.execute("SELECT COUNT(*) FROM journals WHERE needs_review=1").fetchone()[0]
            out["alert_count"] = st.db.execute("SELECT COUNT(*) FROM alerts WHERE resolved=0").fetchone()[0]
            out["watch_wallets"] = st.db.execute("SELECT COUNT(*) FROM wallets").fetchone()[0]
        lots = self.lots_state()
        year = datetime.now(get_tz(TZ)).year
        if str(year) not in lots.get("summary_by_year", {}) and lots.get("years"):
            year = lots["years"][0]          # latest year that has disposals
        out["tax_year"] = year
        out["lots_error"] = lots.get("error")
        out["realized"] = lots.get("summary_by_year", {}).get(str(year))
        out["last_sync"] = self.settings().get("last_sync")
        return out

    # ------------------------------------------------------------- wallets
    def preview_xpub(self, xpub: str, script_type: str | None) -> dict:
        xpub = (xpub or "").strip()
        if not xpub:
            raise UserError("paste an xpub, ypub or zpub")
        if xpub[1:4] == "prv":
            raise UserError("That is a PRIVATE key (it starts with ?prv). Never paste it anywhere. "
                            "Use the account's public key (xpub/ypub/zpub) instead.")
        try:
            d = AccountDeriver(xpub, script_type or None)
        except Exception as ex:
            raise UserError(f"not a valid extended public key: {ex}")
        return {"network": d.network, "script_type": d.script_type,
                "receive": [d.derive(0, i)[1] for i in range(3)],
                "change": [d.derive(1, 0)[1]]}

    def add_wallet(self, data: dict) -> dict:
        name = (data.get("name") or "").strip()
        if not name or len(name) > 40:
            raise UserError("give the wallet a short name (1 to 40 characters)")
        prev = self.preview_xpub(data.get("xpub", ""), data.get("script_type"))
        min_conf = int(data.get("min_conf") or 6)
        gap = int(data.get("gap") or 20)
        if not 1 <= min_conf <= 1000 or not 1 <= gap <= 1000:
            raise UserError("confirmations and gap limit must be between 1 and 1000")
        bday = _local_ts(data["birthday"], 0) if data.get("birthday") else None
        with self.lock, self.store() as st:
            if st.wallet(name):
                raise UserError(f"a wallet named {name} already exists")
            st.add_wallet(name, data["xpub"].strip(), prev["script_type"], prev["network"],
                          min_conf, gap, bday)
        return prev

    def wallets(self) -> list[dict]:
        with self.store() as st:
            bal = {r["name"]: r["net_debit_msat"] for r in st.balances()}
            out = []
            for w in st.wallets():
                n_utxo = st.db.execute("SELECT COUNT(*) FROM utxos WHERE wallet_id=? AND status='confirmed'",
                                       (w["wallet_id"],)).fetchone()[0]
                used = st.db.execute("SELECT COUNT(*) FROM addresses WHERE wallet_id=? AND used=1",
                                     (w["wallet_id"],)).fetchone()[0]
                out.append({"name": w["name"], "script_type": w["script_type"], "network": w["network"],
                            "min_conf": w["min_conf"], "gap": w["gap_limit"],
                            "xpub_short": w["xpub"][:12] + "…" + w["xpub"][-6:],
                            "msat": _s(bal.get(f"On-Chain Wallet: {w['name']}", 0)),
                            "utxos": n_utxo, "used_addresses": used})
            return out

    # ---------------------------------------------------------------- sync
    def job_status(self) -> dict:
        j = dict(self.job)
        j["log"] = list(self.job.get("log", []))[-200:]
        return j

    def _make_backend(self, data: dict, networks: set[str]):
        src = data.get("source", "public")
        if self.mode == "hosted":
            from btcacct.backends.esplora import PUBLIC
            from .browser_net import esplora_backend
            if src == "public":
                if len(networks) > 1:
                    raise UserError("wallets mix mainnet and testnet; sync one wallet at a time")
                return esplora_backend(PUBLIC[(networks or {"main"}).pop()]), "public APIs (mempool.space + blockstream.info)"
            if src == "esplora":
                urls = [u.strip() for u in (data.get("url") or "").split(",") if u.strip()]
                if not urls:
                    raise UserError("enter the Esplora address")
                return esplora_backend(urls), "Esplora " + ", ".join(urls)
            raise UserError("The web version can sync from public APIs or an Esplora server. "
                            "Electrum and Bitcoin Core need the installed app.")
        if src == "public":
            from btcacct.backends.esplora import PUBLIC, EsploraBackend
            if len(networks) > 1:
                raise UserError("wallets mix mainnet and testnet; sync one wallet at a time")
            return EsploraBackend(PUBLIC[(networks or {"main"}).pop()]), "public APIs (mempool.space + blockstream.info)"
        url = (data.get("url") or "").strip()
        if not url:
            raise UserError("enter the server address")
        if src == "esplora":
            from btcacct.backends.esplora import EsploraBackend
            urls = [u.strip() for u in url.split(",") if u.strip()]
            return EsploraBackend(urls), "Esplora " + ", ".join(urls)
        if src == "electrum":
            from btcacct.backends.electrum import ElectrumBackend
            return ElectrumBackend(url), "Electrum " + url
        if src == "core":
            from btcacct.backends.core import CoreBackend
            return CoreBackend(url, data.get("cookie") or None), "Bitcoin Core " + _redact(url)
        raise UserError("unknown source")

    def start_sync(self, data: dict) -> dict:
        if self.mode == "browser":
            raise UserError("Live sync can't run in the no-install preview: the page isn't allowed to "
                            "reach the blockchain. Use Load demo data here, or the installed app for real wallets.")
        with self.lock:
            if self.job.get("state") == "running":
                raise UserError("a sync is already running")
            with self.store() as st:
                ws = st.wallets()
                if not ws:
                    raise UserError("add a wallet first")
                only = data.get("wallet") or None
                nets = {w["network"] for w in ws if not only or w["name"] == only}
            backend, label = self._make_backend(data, nets)
            if self.mode == "hosted":          # no threads in the browser: run it now
                return self.run_sync_now(backend, label, only, data)
            self.job = {"state": "running", "started": time.time(), "source": label,
                        "log": [f"Connecting to {label}…"]}
            t = threading.Thread(target=self._run_sync, args=(backend, only, data), daemon=True)
            self._job_thread = t
            t.start()
            return self.job_status()

    def run_sync_now(self, backend, label: str, only=None, data=None) -> dict:
        """Synchronous sync (used by the browser version and the demo)."""
        self.job = {"state": "running", "started": time.time(), "source": label, "log": [f"Connecting to {label}…"]}
        self._run_sync(backend, only, data or {"source": "demo"})
        return self.job_status()

    def _run_sync(self, backend, only, data):
        log = self.job["log"]
        try:
            with self.store() as st:
                rep = chain_sync(st, backend, only)
            log.append(f"Chain tip {rep.tip}: {len(rep.posted)} new transaction(s) posted, "
                       f"{len(rep.pending)} waiting for confirmations.")
            for txid, kind, h in rep.posted:
                log.append(f"posted {kind} {txid[:16]}… at block {h}")
            for txid, c, need in rep.pending:
                log.append(f"waiting {c}/{need} confirmations: {txid[:16]}…")
            for m in rep.alerts:
                log.append("ALERT " + m)
            with self.lock, self.store() as st, self.ledger() as lg:
                posted, skipped = push_to_gl(st, lg)
            log.append(f"General ledger: {posted} entr{'y' if posted == 1 else 'ies'} added.")
            with self.lock:
                s = self.settings()
                s["last_sync"] = {"at": int(time.time()), "source": self.job["source"], "tip": rep.tip,
                                  "posted": len(rep.posted), "pending": len(rep.pending)}
                s["last_source"] = {"source": data.get("source", "public"),
                                    "url": _redact(data.get("url") or "")}
                self._write_json(self.settings_path, s)
            self.job["state"] = "done"
        except Exception as ex:  # shown to the person; full trace kept in the log
            log.append(f"Sync failed: {ex}")
            log.append(traceback.format_exc(limit=3))
            self.job["state"] = "failed"
        finally:
            self.job["finished"] = time.time()
            try:
                backend.close()
            except Exception:
                pass

    # --------------------------------------------------- on-chain journal
    def onchain_journal(self, review_only: bool = False, limit: int = 500) -> list[dict]:
        with self.store() as st:
            q = "SELECT * FROM journals" + (" WHERE needs_review=1" if review_only else "")
            q += " ORDER BY block_height DESC, posted_at DESC LIMIT ?"
            out = []
            for j in st.db.execute(q, (limit,)).fetchall():
                lines = [{"debit": r["dn"], "credit": r["cn"], "msat": _s(r["amount_msat"]), "memo": r["memo"]}
                         for r in st.db.execute("""
                    SELECT e.amount_msat, e.memo,
                      (SELECT name FROM accounts WHERE account_id=e.debit_account) dn,
                      (SELECT name FROM accounts WHERE account_id=e.credit_account) cn
                    FROM entries e WHERE journal_id=? ORDER BY rowid""", (j["journal_id"],))]
                out.append({"txid": j["reference"], "kind": j["kind"], "height": j["block_height"],
                            "time": _iso_local(j["block_time"]), "fee_sat": j["fee_sat"],
                            "verified": j["verified"], "review": bool(j["needs_review"]),
                            "note": j["note"], "lines": lines})
            return out

    def utxos(self, include_spent=False) -> list[dict]:
        with self.store() as st:
            q = "SELECT u.*, w.name wn FROM utxos u JOIN wallets w USING(wallet_id)"
            q += "" if include_spent else " WHERE status='confirmed'"
            return [{"wallet": r["wn"], "outpoint": f"{r['txid']}:{r['vout']}", "msat": _s(r["value_sat"] * 1000),
                     "script_type": r["script_type"], "address": r["address"], "height": r["block_height"],
                     "status": r["status"]}
                    for r in st.db.execute(q + " ORDER BY block_height DESC")]

    def alerts(self) -> list[dict]:
        with self.store() as st:
            return [{"id": r["alert_id"], "kind": r["kind"], "message": r["message"],
                     "at": _iso_local(r["created_at"])}
                    for r in st.db.execute("SELECT * FROM alerts WHERE resolved=0 ORDER BY alert_id DESC")]

    def resolve_alert(self, alert_id: int) -> None:
        with self.lock, self.store() as st:
            st.db.execute("UPDATE alerts SET resolved=1 WHERE alert_id=?", (int(alert_id),))
            st.commit()

    # ------------------------------------------------------ general ledger
    def gl_accounts(self) -> list[dict]:
        with self.ledger() as lg:
            accts = lg.accounts()
            roll = lg.rollup()
            by_id = {a.account_id: a for a in accts}

            def depth(a):
                n = 0
                while a.parent_id:
                    a, n = by_id[a.parent_id], n + 1
                return n
            return [{"code": a.code, "name": a.name, "type": a.type.value,
                     "parent": by_id[a.parent_id].code if a.parent_id else None,
                     "group": a.is_placeholder, "whole_sats": a.whole_sats_only, "active": a.active,
                     "depth": depth(a), "msat": _s(roll.get(a.account_id))} for a in accts]

    def add_gl_account(self, data: dict) -> None:
        code = (data.get("code") or "").strip()
        name = (data.get("name") or "").strip()
        if not code or not name:
            raise UserError("code and name are required")
        with self.lock, self.ledger() as lg:
            parent = lg.account_by_code(data["parent"]) if data.get("parent") else None
            typ = parent.type if parent else AccountType(data.get("type") or "asset")
            try:
                lg.add_account(Account(code=code, name=name, type=typ,
                                       parent_id=parent.account_id if parent else None,
                                       whole_sats_only=bool(data.get("whole_sats")),
                                       is_placeholder=bool(data.get("group"))))
            except LedgerError as ex:
                raise UserError(str(ex))

    def _entry_dict(self, lg: Ledger, e: Entry, names: dict, reversed_ids: set) -> dict:
        return {"id": e.entry_id, "seq": e.posted_seq, "date": _iso_local(e.occurred_at),
                "kind": e.reference_kind.value, "reference": e.reference, "memo": e.memo,
                "height": e.block_height, "reversed": e.entry_id in reversed_ids,
                "lines": [{"code": names[l.account_id][0], "name": names[l.account_id][1],
                           "side": l.side.value, "msat": _s(l.amount_msat), "memo": l.memo} for l in e.lines]}

    def gl_entries(self, limit: int = 300, account: str | None = None) -> list[dict]:
        with self.ledger() as lg:
            names = {a.account_id: (a.code, a.name) for a in lg.accounts()}
            acct_id = lg.account_by_code(account).account_id if account else None
            es = lg.entries(acct_id)
            reversed_ids = {e.reverses_entry_id for e in es if e.reverses_entry_id}
            if acct_id:
                reversed_ids |= {r[0] for r in lg.db.execute(
                    "SELECT reverses_entry_id FROM entries WHERE reverses_entry_id IS NOT NULL")}
            return [self._entry_dict(lg, e, names, reversed_ids) for e in reversed(es[-limit:])]

    def _parse_lines(self, lg: Ledger, lines: list[dict]) -> list[Line]:
        out = []
        for i, l in enumerate(lines or [], 1):
            if not (l.get("account") and l.get("amount")):
                continue
            try:
                acct = lg.account_by_code(str(l["account"]).split()[0])
            except LedgerError as ex:
                raise UserError(f"line {i}: {ex}")
            unit = {"sats": "sat", "btc": "btc", "msats": "msat"}.get(l.get("unit", "sats"), "sat")
            try:
                amt = to_msat(str(l["amount"]), unit)
            except AmountError as ex:
                raise UserError(f"line {i}: {ex}")
            side = Side.DEBIT if l.get("side", "D") == "D" else Side.CREDIT
            out.append(Line(acct.account_id, side, amt, l.get("memo", "")))
        return out

    def post_manual(self, data: dict) -> dict:
        with self.lock, self.ledger() as lg:
            lines = self._parse_lines(lg, data.get("lines"))
            entry = Entry(lines=lines, occurred_at=_local_ts(data.get("date", "")),
                          reference_kind=ReferenceKind.MANUAL,
                          reference=(data.get("reference") or "").strip(),
                          memo=(data.get("memo") or "").strip())
            try:
                lg.post(entry)
            except LedgerError as ex:
                raise UserError(str(ex))
            return {"id": entry.entry_id}

    def reverse(self, data: dict) -> None:
        with self.lock, self.ledger() as lg:
            try:
                lg.reverse(data["id"], _local_ts(data.get("date") or date.today().isoformat()),
                           data.get("memo", ""))
            except LedgerError as ex:
                raise UserError(str(ex))

    def trial_balance(self, as_of: str | None = None) -> dict:
        with self.ledger() as lg:
            ts = _local_ts(as_of, 23) + 3599 if as_of else None
            tb = lg.trial_balance(ts)
            return {"as_of": as_of or "", "balanced": tb.is_balanced, "equation_holds": tb.equation_holds,
                    "debits": _s(tb.total_debit_balances_msat), "credits": _s(tb.total_credit_balances_msat),
                    "rows": [{"code": r.account.code, "name": r.account.name, "type": r.account.type.value,
                              "debit": _s(r.net_debit_msat if r.net_debit_msat > 0 else 0),
                              "credit": _s(-r.net_debit_msat if r.net_debit_msat < 0 else 0)} for r in tb.rows]}

    def _suspense_items(self, lg: Ledger) -> list[tuple[Entry, list[Line]]]:
        try:
            susp = lg.account_by_code(SUSPENSE_CODE)
        except LedgerError:
            return []
        done = {r[0] for r in lg.db.execute(
            "SELECT reference FROM entries WHERE reference LIKE 'reclass:%'")}
        reversed_ids = {r[0] for r in lg.db.execute(
            "SELECT reverses_entry_id FROM entries WHERE reverses_entry_id IS NOT NULL")}
        out = []
        for e in lg.entries(susp.account_id):
            if e.reference_kind in (ReferenceKind.REVERSAL,) or e.reference.startswith("reclass:"):
                continue
            if f"reclass:{e.entry_id}" in done or e.entry_id in reversed_ids:
                continue
            out.append((e, [l for l in e.lines if l.account_id == susp.account_id]))
        return out

    def suspense(self) -> list[dict]:
        with self.ledger() as lg:
            names = {a.account_id: (a.code, a.name) for a in lg.accounts()}
            out = []
            for e, sl in self._suspense_items(lg):
                net = sum(l.amount_msat if l.side is Side.DEBIT else -l.amount_msat for l in sl)
                d = self._entry_dict(lg, e, names, set())
                d["direction"] = "in" if net < 0 else "out"
                d["suspense_msat"] = _s(abs(net))
                out.append(d)
            return out

    def reclassify(self, data: dict) -> None:
        """Move an on-chain item out of Suspense into the account it really
        belongs to (e.g. a receipt -> 4100 Sales Revenue or 3100 Owner
        Contributions; a payment -> an expense or 2100 Accounts Payable)."""
        with self.lock, self.ledger() as lg:
            susp = lg.account_by_code(SUSPENSE_CODE)
            items = {e.entry_id: (e, sl) for e, sl in self._suspense_items(lg)}
            if data.get("id") not in items:
                raise UserError("that item is not open in Suspense (already reclassified or reversed?)")
            e, sl = items[data["id"]]
            try:
                target = lg.account_by_code(str(data.get("account", "")).split()[0])
            except (LedgerError, IndexError):
                raise UserError("pick the account it belongs to")
            net = sum(l.amount_msat if l.side is Side.DEBIT else -l.amount_msat for l in sl)
            if net == 0:
                raise UserError("nothing to reclassify")
            memo = (data.get("memo") or "").strip() or f"Reclassify {e.reference[:16]} from Suspense"
            amt = abs(net)
            if net < 0:
                # Receipt: the import booked Dr Wallet / Cr Suspense. Clear it: Dr Suspense, Cr target.
                lines = [Line.debit(susp.account_id, amt, memo), Line.credit(target.account_id, amt, memo)]
            else:
                # Payment: the import booked Dr Suspense / Cr Wallet. Clear it: Dr target, Cr Suspense.
                lines = [Line.debit(target.account_id, amt, memo), Line.credit(susp.account_id, amt, memo)]
            try:
                lg.post(Entry(lines=lines, occurred_at=e.occurred_at, reference_kind=ReferenceKind.MANUAL,
                              reference=f"reclass:{e.entry_id}", memo=memo))
            except LedgerError as ex:
                raise UserError(str(ex))

    def gl_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["seq", "date (America/Chicago)", "entry_id", "kind", "reference", "block_height",
                    "entry memo", "account code", "account name", "debit_btc", "credit_btc",
                    "amount_msat", "line memo"])
        with self.ledger() as lg:
            names = {a.account_id: (a.code, a.name) for a in lg.accounts()}
            for e in lg.entries():
                for l in e.lines:
                    b = fmt_btc(l.amount_msat)
                    w.writerow([e.posted_seq, _iso_local(e.occurred_at), e.entry_id, e.reference_kind.value,
                                e.reference, e.block_height or "", e.memo, *names[l.account_id],
                                b if l.side is Side.DEBIT else "", b if l.side is Side.CREDIT else "",
                                l.amount_msat, l.memo])
        return buf.getvalue()

    # ---------------------------------------------------------------- lots
    def lots_doc(self) -> dict:
        return self._read_json(self.lots_path)

    def _save_lots(self, doc: dict) -> None:
        if self.lots_path.exists():
            bdir = self.dir / "backups"
            bdir.mkdir(exist_ok=True)
            shutil.copy2(self.lots_path, bdir / f"lots-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json")
        self._write_json(self.lots_path, doc)

    @staticmethod
    def _replay(doc: dict):
        try:
            return lot_events.load(copy.deepcopy(doc))
        except Exception as ex:
            raise UserError(str(ex))

    def lots_state(self) -> dict:
        doc = self.lots_doc()
        out = {"settings": doc.get("settings", {}), "wallets": doc.get("wallets", []),
               "standing_orders": doc.get("standing_orders", []),
               "events": [dict(e, index=i) for i, e in enumerate(doc.get("events", []))]}
        try:
            lg = self._replay(doc)
        except UserError as ex:
            out["error"] = str(ex)
            return out
        tz = get_tz(TZ)
        out["lots"] = [{"lot_id": l.lot_id, "origin": l.origin.value, "ref": l.origin_ref,
                        "date": l.origin_date.astimezone(tz).strftime("%Y-%m-%d"),
                        "qty_msat": _s(l.quantity_msat), "cost_usd": f"{l.cost_usd:.2f}",
                        "remaining_msat": _s(l.remaining_msat), "remaining_basis": f"{l.remaining_basis:.2f}",
                        "status": l.status, "purpose": l.purpose} for l in lg.s.lots.values()]
        held: dict[str, list] = {wid: [0, Decimal(0)] for wid in lg.s.wallets}
        for r in lg.mapping_rows():
            lot = lg.s.lots[r["lot_id"]]
            h = held[lg.s.containers[r["container"]].wallet_id]
            h[0] += r["quantity_msat"]
            if lot.remaining_msat:
                h[1] += lot.remaining_basis * r["quantity_msat"] / lot.remaining_msat
        out["holdings"] = [{"wallet": wid, "msat": _s(q), "basis": f"{b:.2f}"} for wid, (q, b) in held.items()]
        out["mapping"] = [{"container": r["container"], "wallet": lg.s.containers[r["container"]].wallet_id,
                           "lot_id": r["lot_id"], "msat": _s(r["quantity_msat"])} for r in lg.mapping_rows()]
        out["warnings"] = [{"ref": w.event_ref, "message": w.message} for w in lg.s.warnings]
        rows = build_rows(lg, None, TZ)
        years = sorted({r.date_sold.year for r in rows}, reverse=True)
        out["years"] = years
        summ = {}
        for y in years:
            yr = [r for r in rows if r.date_sold.year == y]
            st = sum((r.gain for r in yr if r.part == "I"), Decimal(0))
            lt = sum((r.gain for r in yr if r.part == "II"), Decimal(0))
            summ[str(y)] = {"short": f"{st:.2f}", "long": f"{lt:.2f}", "net": f"{st + lt:.2f}",
                            "boxes": [{"part": p, "box": b, **{k: f"{v:.2f}" for k, v in t.items()}}
                                      for (p, b), t in sorted(totals(yr).items())]}
        out["summary_by_year"] = summ
        out["rows"] = [{"part": r.part, "box": r.box, "description": r.description,
                        "acquired": r.date_acquired.isoformat(), "sold": r.date_sold.isoformat(),
                        "proceeds": f"{r.proceeds:.2f}", "basis": f"{r.basis:.2f}", "gain": f"{r.gain:.2f}",
                        "ref": r.event_ref, "lot_id": r.lot_id, "wallet": r.wallet_id, "kind": r.kind,
                        "method": r.method, "year": r.date_sold.year} for r in rows]
        return out

    def _clean_event(self, ev: dict) -> dict:
        if not isinstance(ev, dict) or "type" not in ev:
            raise UserError("event needs a type")
        ev = {k: v for k, v in ev.items() if v not in ("", None, [])}
        for k in ("time", "identified_at", "origin_date", "effective_from"):
            if k in ev:
                ev[k] = _with_tz(ev[k])
        for k in ("sats", "fee_sats"):
            if k in ev and isinstance(ev[k], str):
                ev[k] = ev[k].replace(",", "").replace("_", "")
        return ev

    def add_lot_event(self, ev: dict) -> None:
        with self.lock:
            doc = self.lots_doc()
            doc.setdefault("events", []).append(self._clean_event(ev))
            self._replay(doc)
            self._save_lots(doc)

    def delete_lot_event(self, index: int) -> None:
        with self.lock:
            doc = self.lots_doc()
            evs = doc.get("events", [])
            if not 0 <= int(index) < len(evs):
                raise UserError("no such event")
            evs.pop(int(index))
            self._replay(doc)   # refuse if later events depend on this one
            self._save_lots(doc)

    def add_lot_wallet(self, data: dict) -> None:
        wid = (data.get("id") or "").strip()
        if not wid or not wid.replace("-", "").replace("_", "").isalnum():
            raise UserError("wallet id: letters, numbers, - or _ only")
        with self.lock:
            doc = self.lots_doc()
            if any(w["id"] == wid for w in doc.get("wallets", [])):
                raise UserError(f"wallet {wid} already exists")
            doc.setdefault("wallets", []).append({
                "id": wid, "name": (data.get("name") or wid).strip(),
                "custody": data.get("custody", "self"),
                "form_1099da": data.get("form_1099da", "none")})
            self._replay(doc)
            self._save_lots(doc)

    def set_lot_settings(self, data: dict) -> None:
        if data.get("id_scope") not in ("wallet", "inputs"):
            raise UserError("id_scope must be wallet or inputs")
        with self.lock:
            doc = self.lots_doc()
            doc.setdefault("settings", {})["id_scope"] = data["id_scope"]
            self._replay(doc)
            self._save_lots(doc)

    def import_lots(self, doc: dict) -> None:
        if not isinstance(doc, dict):
            raise UserError("expected a JSON object with wallets and events")
        with self.lock:
            self._replay(doc)
            self._save_lots(doc)

    def form8949_csv(self, year: int | None) -> str:
        lg = self._replay(self.lots_doc())
        return to_csv(build_rows(lg, year, TZ))

    def lots_csv(self) -> str:
        lg = self._replay(self.lots_doc())
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["lot_id", "origin", "origin_ref", "origin_date", "quantity_btc", "cost_usd",
                    "remaining_btc", "remaining_basis_usd", "status", "purpose"])
        for l in lg.s.lots.values():
            w.writerow([l.lot_id, l.origin.value, l.origin_ref, l.origin_date.isoformat(),
                        fmt_btc(l.quantity_msat), f"{l.cost_usd:.2f}", fmt_btc(l.remaining_msat),
                        f"{l.remaining_basis:.2f}", l.status, l.purpose])
        return buf.getvalue()

    def onchain_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["kind", "txid", "block_height", "block_time (America/Chicago)", "debit_account",
                    "credit_account", "amount_btc", "amount_msat", "memo", "needs_review"])
        with self.store() as st:
            for r in st.db.execute("""
                SELECT j.kind, j.reference, j.block_height, j.block_time, e.amount_msat, e.memo, j.needs_review,
                  (SELECT name FROM accounts WHERE account_id=e.debit_account) dn,
                  (SELECT name FROM accounts WHERE account_id=e.credit_account) cn
                FROM entries e JOIN journals j USING(journal_id) ORDER BY j.block_height"""):
                w.writerow([r["kind"], r["reference"], r["block_height"], _iso_local(r["block_time"]),
                            r["dn"], r["cn"], fmt_btc(r["amount_msat"]), r["amount_msat"], r["memo"],
                            r["needs_review"]])
        return buf.getvalue()

    def backup_zip(self) -> bytes:
        """All books in one zip (SQLite files copied with the online backup API)."""
        import tempfile
        import zipfile
        buf = io.BytesIO()
        with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for p in (self.onchain_path, self.ledger_path):
                dst = Path(tmp) / p.name
                src = sqlite3.connect(str(p))
                out = sqlite3.connect(str(dst))
                with out:
                    src.backup(out)
                src.close()
                out.close()
                z.write(dst, p.name)
            for p in (self.lots_path, self.settings_path):
                z.write(p, p.name)
        return buf.getvalue()

    def restore_backup(self, blob: bytes) -> None:
        """Replace the books with a backup zip from Settings > Download a full backup."""
        import tempfile
        import zipfile
        names = {"onchain.sqlite", "ledger.sqlite", "lots.json", "settings.json"}
        try:
            z = zipfile.ZipFile(io.BytesIO(blob))
        except zipfile.BadZipFile:
            raise UserError("that file is not a BTC Books backup zip")
        if not names <= set(z.namelist()):
            raise UserError("the zip is missing some of: " + ", ".join(sorted(names)))
        with self.lock, tempfile.TemporaryDirectory() as tmp:
            for n in names:
                (Path(tmp) / n).write_bytes(z.read(n))
            for n in ("onchain.sqlite", "ledger.sqlite"):   # must open as real ledgers
                c = sqlite3.connect(str(Path(tmp) / n))
                try:
                    if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise UserError(f"{n} in the backup is damaged")
                except sqlite3.DatabaseError:
                    raise UserError(f"{n} in the backup is not a database")
                finally:
                    c.close()
            self._replay(json.loads((Path(tmp) / "lots.json").read_text(encoding="utf-8")))
            for n in names:
                for extra in ("-wal", "-shm"):
                    p = self.dir / (n + extra)
                    if p.exists():
                        p.unlink()
                shutil.copyfile(Path(tmp) / n, self.dir / n)

    def reset(self) -> None:
        """Erase the books (browser preview: start over)."""
        with self.lock:
            for n in ("onchain.sqlite", "ledger.sqlite", "lots.json", "settings.json"):
                for extra in ("", "-wal", "-shm", "-journal"):
                    p = self.dir / (n + extra)
                    if p.exists():
                        p.unlink()
        self.__init__(self.dir, self.mode)

    SCRIPT_TYPES = SCRIPT_TYPES
