"""Every API route, shared by the local server and the in-browser version."""
import base64
import json


# (method, path) -> fn(query, body) -> payload
def routes(b):
    return {
        ("GET", "/api/status"): lambda q, d: b.status(),
        ("POST", "/api/settings"): lambda q, d: b.update_settings(d),
        ("GET", "/api/dashboard"): lambda q, d: b.dashboard(),
        ("GET", "/api/wallets"): lambda q, d: b.wallets(),
        ("POST", "/api/wallets/preview"): lambda q, d: b.preview_xpub(d.get("xpub", ""), d.get("script_type")),
        ("POST", "/api/wallets"): lambda q, d: b.add_wallet(d),
        ("GET", "/api/sync"): lambda q, d: b.job_status(),
        ("POST", "/api/sync"): lambda q, d: b.start_sync(d),
        ("GET", "/api/onchain/journal"): lambda q, d: b.onchain_journal(q.get("review") == "1"),
        ("GET", "/api/onchain/utxos"): lambda q, d: b.utxos(q.get("all") == "1"),
        ("GET", "/api/onchain/alerts"): lambda q, d: b.alerts(),
        ("POST", "/api/onchain/alerts/resolve"): lambda q, d: b.resolve_alert(d.get("id")),
        ("GET", "/api/gl/accounts"): lambda q, d: b.gl_accounts(),
        ("POST", "/api/gl/accounts"): lambda q, d: b.add_gl_account(d),
        ("GET", "/api/gl/entries"): lambda q, d: b.gl_entries(int(q.get("limit", 300)), q.get("account") or None),
        ("POST", "/api/gl/entries"): lambda q, d: b.post_manual(d),
        ("POST", "/api/gl/reverse"): lambda q, d: b.reverse(d),
        ("GET", "/api/gl/trial-balance"): lambda q, d: b.trial_balance(q.get("as_of") or None),
        ("GET", "/api/gl/suspense"): lambda q, d: b.suspense(),
        ("POST", "/api/gl/reclassify"): lambda q, d: b.reclassify(d),
        ("GET", "/api/lots"): lambda q, d: b.lots_state(),
        ("POST", "/api/lots/events"): lambda q, d: b.add_lot_event(d),
        ("POST", "/api/lots/events/delete"): lambda q, d: b.delete_lot_event(d.get("index", -1)),
        ("POST", "/api/lots/wallets"): lambda q, d: b.add_lot_wallet(d),
        ("POST", "/api/lots/settings"): lambda q, d: b.set_lot_settings(d),
        ("POST", "/api/lots/import"): lambda q, d: b.import_lots(d),
        ("GET", "/api/lots/export.json"): lambda q, d: b.lots_doc(),
        ("POST", "/api/demo"): lambda q, d: __import__("btcbooks.demo", fromlist=["load_demo"]).load_demo(b),
        ("POST", "/api/reset"): lambda q, d: b.reset(),
        ("POST", "/api/restore"): lambda q, d: b.restore_backup(base64.b64decode(d.get("b64", ""))),
    }

def downloads(b):
    return {
        "/api/export/form8949.csv": lambda q: (b.form8949_csv(int(q["year"]) if q.get("year") else None),
                                               f"form8949{'-' + q['year'] if q.get('year') else ''}.csv",
                                               "text/csv"),
        "/api/export/lots.csv": lambda q: (b.lots_csv(), "lots.csv", "text/csv"),
        "/api/export/gl.csv": lambda q: (b.gl_csv(), "general-ledger.csv", "text/csv"),
        "/api/export/onchain.csv": lambda q: (b.onchain_csv(), "onchain-journal.csv", "text/csv"),
        "/api/export/lots.json": lambda q: (json.dumps(b.lots_doc(), indent=2), "lots.json",
                                            "application/json"),
        "/api/export/backup.zip": lambda q: (b.backup_zip(), "btcbooks-backup.zip", "application/zip"),
    }


