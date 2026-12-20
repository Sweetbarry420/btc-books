"use strict";
// No-install version: runs the same Python engine in the page with Pyodide
// (Python compiled to WebAssembly) and answers the UI's /api calls itself.
// Books are saved to the viewer's private storage after every change.
{
  const PYODIDE_BASE = window.PYODIDE_BASE || "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/";
  const BOOKS_DIR = "/books";
  const FILES = ["onchain.sqlite", "ledger.sqlite", "lots.json", "settings.json"];
  const key = (n) => "file_" + n.replace(/\W/g, "_");
  let handle = null, py = null, store = null, canSave = false, savedText = "";
  const lastSaved = {};

  const msg = (t) => { const el = document.getElementById("main"); if (el && !handle) el.innerHTML = `<div class="panel"><h2>Starting BTC Books</h2><p class="muted"></p></div>`, el.querySelector("p").textContent = t; };

  // ----------------------------------------------------- bytes <-> storage
  const b64 = (u8) => { let s = ""; for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode(...u8.subarray(i, i + 0x8000)); return btoa(s); };
  const unb64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
  async function pipe(u8, stream) { return new Uint8Array(await new Response(new Blob([u8]).stream().pipeThrough(stream)).arrayBuffer()); }
  const gz = (u8) => typeof CompressionStream === "function" ? pipe(u8, new CompressionStream("gzip")).then((z) => "gz:" + b64(z)) : Promise.resolve("raw:" + b64(u8));
  const ungz = async (s) => s.startsWith("gz:") ? pipe(unb64(s.slice(3)), new DecompressionStream("gzip")) : unb64(s.slice(4));

  const withTimeout = (p, ms) => Promise.race([p, new Promise((r) => setTimeout(() => r(null), ms))]);

  async function claudeStore() {
    if (!window.claude?.use) return null;
    const db = await withTimeout(window.claude.use("db"), 20000);
    if (!db) return null;
    const user = await withTimeout(window.claude.use("user"), 20000);
    const id = user && await user.id();
    if (!id) return null;
    const doc = (n) => db.doc(`data/users/${id}/${key(n)}`);
    return {
      where: "Saved to your private storage in Claude after every change. Only you can read it; it follows your Claude account to other devices.",
      async load() {
        const out = {};
        for (const n of FILES) {
          const snap = await withTimeout(doc(n).get(), 15000);
          if (!snap) throw new Error("storage did not answer");
          if (snap.exists) out[n] = snap.data().v;
          else if (snap.metadata?.fromCache) throw new Error("storage is offline");
        }
        return out;
      },
      save: (n, v) => doc(n).set({ v, at: Date.now() }),
    };
  }

  function browserStore() {
    const open = () => new Promise((res, rej) => {
      const r = indexedDB.open("btcbooks", 1);
      r.onupgradeneeded = () => r.result.createObjectStore("files");
      r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error);
    });
    const tx = async (mode, fn) => { const db = await open(); return new Promise((res, rej) => { const t = db.transaction("files", mode); const q = fn(t.objectStore("files")); t.oncomplete = () => res(q?.result); t.onerror = () => rej(t.error); }); };
    return {
      where: "Saved only in this browser on this device. Clearing your browser data erases it, so download a backup now and then.",
      async load() { const out = {}; for (const n of FILES) { const v = await tx("readonly", (s) => s.get(n)); if (v) out[n] = v; } return out; },
      save: (n, v) => tx("readwrite", (s) => s.put(v, n)),
    };
  }

  // ------------------------------------------------------------------ boot
  async function loadEngine() {
    msg("Loading the accounting engine (about 12 MB the first time, then cached)…");
    await new Promise((res, rej) => { const s = document.createElement("script"); s.src = PYODIDE_BASE + "pyodide.js"; s.onload = res; s.onerror = () => rej(new Error("Couldn't load Python from " + PYODIDE_BASE)); document.head.appendChild(s); });
    py = await loadPyodide({ indexURL: PYODIDE_BASE });
    msg("Loading the BTC Books engine…");
    const files = await (await fetch("engine.json")).json();
    for (const [p, src] of Object.entries(files)) {
      const full = "/app/" + p;
      py.FS.mkdirTree(full.slice(0, full.lastIndexOf("/")));
      py.FS.writeFile(full, src);
    }
    py.runPython(`import sys; sys.path.insert(0, "/app/btc-books-web")
from btcbooks.paths import add_engines_to_path; add_engines_to_path()
from btcbooks import webapi`);
  }

  async function openBooks() {
    msg("Opening your books…");
    store = (await claudeStore().catch(() => null)) || browserStore();
    let saved = {};
    try { saved = await store.load(); canSave = true; }
    catch (e) { saved = {}; canSave = false; savedText = "Couldn't read your saved books (" + e.message + "). Changes won't be saved this session so nothing gets overwritten. Reload to try again."; }
    py.FS.mkdirTree(BOOKS_DIR);
    for (const [n, v] of Object.entries(saved)) { const u8 = await ungz(v); py.FS.writeFile(`${BOOKS_DIR}/${n}`, u8); lastSaved[n] = v; }
    py.runPython(`webapi.boot("${BOOKS_DIR}")`);
    handle = py.globals.get("webapi").handle;
    await persist();
  }

  async function persist() {
    if (!canSave) return;
    for (const n of FILES) {
      let u8; try { u8 = py.FS.readFile(`${BOOKS_DIR}/${n}`); } catch { continue; }
      const v = await gz(u8);
      if (lastSaved[n] === v) continue;
      try { await store.save(n, v); lastSaved[n] = v; }
      catch (e) { window.dispatchEvent(new CustomEvent("btcbooks-save-error", { detail: e.message })); return; }
    }
  }
  let saving = Promise.resolve();
  const queueSave = () => (saving = saving.then(persist));

  const ready = loadEngine().then(openBooks).catch((e) => {
    const el = document.getElementById("main");
    el.innerHTML = `<div class="note bad"></div>`; el.firstChild.textContent = "BTC Books couldn't start: " + e.message;
    throw e;
  });

  function raw(method, path, body) {
    return JSON.parse(handle(method, path, body === undefined ? null : JSON.stringify(body)));
  }

  window.BTCBOOKS_BRIDGE = {
    async call(path, body) {
      await ready;
      const r = raw(body === undefined ? "GET" : "POST", path, body);
      if (body !== undefined && r.status === 200) await queueSave();
      if (r.status !== 200) throw new Error(r.data?.error || "HTTP " + r.status);
      return r.data;
    },
    async download(href) {
      await ready;
      const r = raw("GET", href);
      if (!r.download) throw new Error(r.data?.error || "nothing to download");
      const dl = window.claude?.use ? await withTimeout(window.claude.use("downloads"), 10000) : null;
      if (!dl) throw new Error("Saving files isn't available in this view. Open the page in a browser on a computer.");
      try { await dl.save({ filename: r.download.name, data: unb64(r.download.b64) }); }
      catch (e) {
        if (e?.code === "declined") return;
        if (e?.code === "host_unavailable") throw new Error("This app can't save files. Open the page in a browser to download.");
        throw new Error(e?.message || "Download failed");
      }
    },
    whereSaved: () => savedText || store?.where || "",
  };
  window.addEventListener("btcbooks-save-error", (e) => {
    const t = document.getElementById("toast");
    if (t) { t.textContent = "Couldn't save your last change: " + e.detail; t.className = "toast bad"; }
  });
}
