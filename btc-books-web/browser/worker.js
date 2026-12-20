// Hosted web version: the Python engine runs here, off the page's main thread,
// so a long sync can't freeze the screen and synchronous network calls are allowed.
const BOOKS_DIR = "/books";
const FILES = ["onchain.sqlite", "ledger.sqlite", "lots.json", "settings.json"];
let py, handle;

function idb(mode, fn) {
  return new Promise((res, rej) => {
    const r = indexedDB.open("btcbooks", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("files");
    r.onerror = () => rej(r.error);
    r.onsuccess = () => {
      const t = r.result.transaction("files", mode);
      const q = fn(t.objectStore("files"));
      t.oncomplete = () => res(q?.result);
      t.onerror = () => rej(t.error);
    };
  });
}
const lastSaved = {};
const same = (a, b) => a && b && a.length === b.length && a.every((x, i) => x === b[i]);

async function persist() {
  for (const n of FILES) {
    let u8; try { u8 = py.FS.readFile(`${BOOKS_DIR}/${n}`); } catch { continue; }
    if (same(lastSaved[n], u8)) continue;
    await idb("readwrite", (s) => s.put(u8, n));
    lastSaved[n] = u8;
  }
}

async function boot(base) {
  postMessage({ progress: "Loading the accounting engine (about 12 MB the first time, then cached)…" });
  const { loadPyodide } = await import(base + "pyodide.mjs");   // Pyodide 314 needs a module worker
  py = await loadPyodide({ indexURL: base });
  postMessage({ progress: "Loading the BTC Books engine…" });
  const files = await (await fetch("engine.json")).json();
  for (const [p, src] of Object.entries(files)) {
    const full = "/app/" + p;
    py.FS.mkdirTree(full.slice(0, full.lastIndexOf("/")));
    py.FS.writeFile(full, src);
  }
  py.runPython(`import sys; sys.path.insert(0, "/app/btc-books-web")
from btcbooks.paths import add_engines_to_path; add_engines_to_path()
from btcbooks import webapi`);
  postMessage({ progress: "Opening your books…" });
  py.FS.mkdirTree(BOOKS_DIR);
  for (const n of FILES) {
    const u8 = await idb("readonly", (s) => s.get(n));
    if (u8) { py.FS.writeFile(`${BOOKS_DIR}/${n}`, u8); lastSaved[n] = u8; }
  }
  py.runPython(`webapi.boot("${BOOKS_DIR}", "hosted")`);
  handle = py.globals.get("webapi").handle;
  await persist();
}

let ready = null;
onmessage = async (e) => {
  const { id, boot: base, method, path, body } = e.data;
  if (base) {
    ready = boot(base);
    try { await ready; postMessage({ ready: true }); } catch (err) { postMessage({ fatal: String(err.message || err) }); }
    return;
  }
  try {
    await ready;
    const r = JSON.parse(handle(method, path, body === undefined ? null : JSON.stringify(body)));
    if (method === "POST" && r.status === 200) await persist();
    postMessage({ id, result: r });
  } catch (err) {
    postMessage({ id, result: { status: 500, data: { error: String(err.message || err) } } });
  }
};
