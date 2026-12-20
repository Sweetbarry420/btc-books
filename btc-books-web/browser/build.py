#!/usr/bin/env python3
"""Build the web versions of BTC Books.

  python build.py preview [OUT]   -> Claude artifact: index.html (all inlined) + engine.json
  python build.py hosted  [OUT]   -> static website (GitHub Pages etc.): index.html, app.js,
                                     app.css, hosted-bridge.js, worker.js, engine.json
Both run the same Python engine in the browser with Pyodide.
"""
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent
ROOT = APP.parent
STATIC = APP / "btcbooks" / "static"
target = sys.argv[1] if len(sys.argv) > 1 else "preview"
dist = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / ("dist" if target == "preview" else "dist-hosted")
dist.mkdir(parents=True, exist_ok=True)

html = (HERE / "shell.html").read_text(encoding="utf-8")
if target == "preview":
    html = html.replace("/*FOOTER*/", "No-install preview.")
    for marker, path in (("/*APP_CSS*/", STATIC / "app.css"), ("/*BRIDGE_JS*/", HERE / "bridge.js"),
                         ("/*APP_JS*/", STATIC / "app.js")):
        text = path.read_text(encoding="utf-8")
        assert "</script" not in text and "</style" not in text, path
        html = html.replace(marker, text)
elif target == "hosted":
    csp = ("default-src 'self'; script-src 'self' https://cdn.jsdelivr.net 'wasm-unsafe-eval'; "
           "worker-src 'self'; connect-src 'self' https:; style-src 'self'; img-src 'self' data:; "
           "base-uri 'none'; form-action 'none'; object-src 'none'")
    html = html.replace("/*FOOTER*/", "Runs in your browser. Nothing is sent to us: there is no server.")
    html = html.replace("<style>\n/*APP_CSS*/\n</style>",
                        f'<meta http-equiv="Content-Security-Policy" content="{csp}">\n'
                        '<meta name="referrer" content="no-referrer">\n<link rel="stylesheet" href="app.css">')
    html = html.replace("<script>\n/*BRIDGE_JS*/\n</script>", '<script src="hosted-bridge.js"></script>')
    html = html.replace("<script>\n/*APP_JS*/\n</script>", '<script src="app.js"></script>')
    for f in (STATIC / "app.js", STATIC / "app.css", HERE / "hosted-bridge.js", HERE / "worker.js"):
        shutil.copyfile(f, dist / f.name)
    (dist / ".nojekyll").write_text("")
else:
    sys.exit("target must be preview or hosted")
assert "/*" not in html.split("<body>")[0].replace("/*", "", 0) or target == "preview"
(dist / "index.html").write_text(html, encoding="utf-8")

files = {}
def add(base, pattern):
    for p in sorted((ROOT / base).glob(pattern)):
        if "__pycache__" not in p.parts:
            files[str(p.relative_to(ROOT))] = p.read_text(encoding="utf-8")
add("btc-ledger", "btcledger/*.py")
add("lot-ledger", "satledger/*.py")
add("lot-ledger", "examples/sample_events.json")
add("btcacct", "btcacct/**/*.py")
add("btcacct", "tests/chainsim.py")
add("btc-books-web", "btcbooks/*.py")
(dist / "engine.json").write_text(json.dumps(files), encoding="utf-8")
print(f"built {target} -> {dist}: {sorted(p.name for p in dist.iterdir())}")
