#!/usr/bin/env python3
"""Start BTC Books:  python run.py   (options: --port 8765 --data FOLDER --no-browser)"""
import argparse
import socket
import sys
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("BTC Books needs Python 3.11 or newer. Get it from https://www.python.org/downloads/")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from btcbooks.paths import add_engines_to_path, default_data_dir  # noqa: E402

add_engines_to_path()
from btcbooks.server import serve  # noqa: E402
from btcbooks.services import Books  # noqa: E402


def free_port(start: int) -> int:
    for p in range(start, start + 20):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    sys.exit(f"No free port between {start} and {start + 19}")


def main():
    ap = argparse.ArgumentParser(prog="btcbooks")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--data", help="folder for your books (default: your user app-data folder)")
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    a = ap.parse_args()
    books = Books(Path(a.data).expanduser() if a.data else default_data_dir())
    serve(books, free_port(a.port), not a.no_browser)


if __name__ == "__main__":
    main()
