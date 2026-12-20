"use strict";
// Hosted web version: talks to the Python engine running in worker.js.
{
  const PYODIDE_BASE = window.PYODIDE_BASE || "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/";
  const worker = new Worker("worker.js", { type: "module" });
  const waiting = new Map();
  let seq = 0, started = false, onReady, onFail;
  const ready = new Promise((res, rej) => { onReady = res; onFail = rej; });
  const msg = (t) => { if (started) return; const el = document.getElementById("main"); el.innerHTML = `<div class="panel"><h2>Starting BTC Books</h2><p class="muted"></p></div>`; el.querySelector("p").textContent = t; };

  worker.onmessage = (e) => {
    const d = e.data;
    if (d.progress) msg(d.progress);
    else if (d.ready) { started = true; onReady(); }
    else if (d.fatal) {
      const el = document.getElementById("main");
      el.innerHTML = `<div class="note bad"></div>`; el.firstChild.textContent = "BTC Books couldn't start: " + d.fatal;
      onFail(new Error(d.fatal));
    } else if (waiting.has(d.id)) { waiting.get(d.id)(d.result); waiting.delete(d.id); }
  };
  worker.postMessage({ boot: PYODIDE_BASE });
  navigator.storage?.persist?.().catch(() => {});   // ask the browser not to evict the books

  const raw = async (method, path, body) => {
    await ready;
    const id = ++seq;
    return new Promise((res) => { waiting.set(id, res); worker.postMessage({ id, method, path, body }); });
  };
  const unb64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));

  window.BTCBOOKS_BRIDGE = {
    async call(path, body) {
      const r = await raw(body === undefined ? "GET" : "POST", path, body);
      if (r.status !== 200) throw new Error(r.data?.error || "HTTP " + r.status);
      return r.data;
    },
    async download(href) {
      const r = await raw("GET", href);
      if (!r.download) throw new Error(r.data?.error || "nothing to download");
      const url = URL.createObjectURL(new Blob([unb64(r.download.b64)], { type: r.download.type }));
      const a = document.createElement("a");
      a.href = url; a.download = r.download.name; document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    },
    whereSaved: () => "Saved only in this browser on this device. Clearing your browser data erases it, so download a backup now and then.",
  };
}
