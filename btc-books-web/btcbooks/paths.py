"""Locate the engine packages and the user's data folder.

The app sits next to the three engine folders (btc-ledger, lot-ledger,
btcacct). Nothing is pip-installed: we put those folders on sys.path.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent          # btc-books-web/
ROOT = APP_DIR.parent                                      # folder holding all modules
ENGINE_DIRS = ["btc-ledger", "lot-ledger", "btcacct"]


def add_engines_to_path() -> None:
    missing = []
    for name in ENGINE_DIRS:
        d = ROOT / name
        if not d.is_dir():
            missing.append(str(d))
            continue
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))
    if missing:
        raise SystemExit("Missing engine folder(s): " + ", ".join(missing) +
                         "\nKeep btc-books-web next to btc-ledger, lot-ledger and btcacct.")


def default_data_dir() -> Path:
    """Per-user folder for the books. Never inside the program folder, so
    upgrading the program can't overwrite your data."""
    if os.environ.get("BTCBOOKS_DATA"):
        return Path(os.environ["BTCBOOKS_DATA"]).expanduser()
    home = Path.home()
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        return base / "BTCBooks"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "BTCBooks"
    base = Path(os.environ.get("XDG_DATA_HOME", home / ".local" / "share"))
    return base / "btcbooks"
